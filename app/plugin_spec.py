# -*- coding: utf-8 -*-
"""渠道插件包规范：manifest 契约、内置执行端声明、zip 安全检查与流式解包。

只放纯定义与纯校验，不碰注册表状态（状态在 ``channel_plugins.py``）。
包内不携带可执行代码：插件是数据，协议驱动全部由仓库内的可审计模块提供。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import uuid
import zipfile
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from . import config, diag, transfer

FORMAT = "storyboard-channel-plugin"
CONFIG_FORMAT = FORMAT + "-config"
VERSION = 1  # 注册表 / 导出配置的格式版本；manifest 版本见 plugin_v2.MANIFEST_VERSIONS
FEATURE = "channel-plugins"
MANIFEST = "manifest.json"
SETTINGS_FILE = "settings.json"
# .html / .js 只对 manifest.version=2 开放（见 plugin_v2.check_entries）
ALLOWED_EXT = {".json", ".md", ".txt", ".svg", ".png", ".css", ".html", ".js"}
MAX_ENTRIES = 64
MAX_UNCOMPRESSED = 16 * 1024 * 1024
MAX_MANIFEST = 256 * 1024
MAX_RATIO = 200
PROTOCOLS = {"comfyui", "rest"}
CAPABILITIES = {"image", "video", "audio", "text"}
SETTING_TYPES = {"url", "text", "number", "select", "bool"}
ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
KEY_RE = re.compile(r"^[a-z_][a-z0-9_]{0,39}$")
ENV_RE = re.compile(r"^[A-Z_][A-Z0-9_]{0,63}$")
BUILTIN_IDS = ("builtin.comfyui", "builtin.rest")


class PluginError(RuntimeError):
    pass


def _setting(key: str, label: str, kind: str, **kw: Any) -> dict:
    return {"key": key, "label": label, "type": kind, **kw}


_BASE_SETTINGS = [
    _setting("base", "接口地址", "url", required=True),
    _setting("token_env", "Token 环境变量名", "text", hint="只填变量名，值写在 .env，不落盘"),
    _setting("timeout", "超时（秒）", "number", default=20),
]

_BUILTIN: dict[str, dict] = {
    "builtin.comfyui": {
        "name": "本机 ComfyUI", "protocol": "comfyui",
        "capabilities": ["image", "video", "audio", "text"],
        "description": "直连 ComfyUI 原生 REST 端点：上传素材、提交工作流、轮询历史并下载产物。",
        "settings": _BASE_SETTINGS,
        "checks": [{"name": "执行端在线", "protocol": "comfyui", "endpoint": "/system_stats"}],
        "inject": {"models": False, "workflows": False, "group": "本机"},
    },
    "builtin.rest": {
        "name": "通用 REST 模型", "protocol": "rest",
        "capabilities": ["image", "video", "audio", "text"],
        "description": "按模板映射请求/响应，把外部 REST 模型接入统一任务表（同步返回或异步 taskId 轮询）。",
        "settings": _BASE_SETTINGS,
        "checks": [{"name": "主机可达", "protocol": "rest", "endpoint": "/"}],
        "inject": {"models": True, "workflows": False, "group": "外部 API"},
    },
}


def dir_of(pid: str) -> Path:
    return config.PLUGIN_DIR / pid


def settings_path(pid: str) -> Path:
    if pid in BUILTIN_IDS:
        return config.DATA_DIR / "channel_settings" / f"{pid}.json"
    return dir_of(pid) / SETTINGS_FILE


def normalize_base(value: Any) -> str:
    raw = str(value or "").strip().rstrip("/")
    if raw and "://" not in raw:
        raw = "http://" + raw
    parts = urlsplit(raw)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise PluginError("接口地址必须是 http(s) 地址")
    if "@" in (parts.netloc or ""):
        raise PluginError("地址里不要带账号密码，请用 Token 环境变量名")
    if len(raw) > 300:
        raise PluginError("接口地址过长")
    return raw


def _validate_settings(rows: Any) -> list[dict]:
    if not isinstance(rows, list) or len(rows) > 20:
        raise PluginError("settings 必须是数组，且不超过 20 项")
    out, seen = [], set()
    for row in rows:
        if not isinstance(row, dict):
            raise PluginError("settings 每一项必须是对象")
        key, kind = str(row.get("key") or "").strip(), str(row.get("type") or "text").lower()
        if not KEY_RE.match(key) or key in seen:
            raise PluginError(f"settings 的 key 不合法或重复：{key[:40]}")
        if kind not in SETTING_TYPES:
            raise PluginError(f"settings[{key}] 的 type 只能是 url/text/number/select/bool")
        seen.add(key)
        out.append({"key": key, "label": str(row.get("label") or key)[:60], "type": kind,
                    "required": bool(row.get("required")), "default": row.get("default"),
                    "hint": str(row.get("hint") or "")[:200],
                    "options": row.get("options") if isinstance(row.get("options"), list) else []})
    return out


def _validate_checks(rows: Any) -> list[dict]:
    if not isinstance(rows, list) or len(rows) > 8:
        raise PluginError("checks 必须是数组，且不超过 8 项")
    out = []
    for row in rows:
        if not isinstance(row, dict) or str(row.get("protocol") or "") not in PROTOCOLS:
            raise PluginError("checks 里的 protocol 必须是 comfyui / rest")
        endpoint = str(row.get("endpoint") or "/")
        if not endpoint.startswith("/") or ".." in endpoint or len(endpoint) > 120:
            raise PluginError("checks 里的 endpoint 必须是以 / 开头的站内路径")
        out.append({"name": str(row.get("name") or "连接检查")[:60],
                    "protocol": str(row["protocol"]), "endpoint": endpoint})
    return out


def _validate_nodes(rows: Any, namespace: str) -> list[dict]:
    """插件可以自带画布节点类型（manifest.nodes）。命名空间锁死在 appid 下：

    第三方接入与内置类型用同一套描述（见 app/node_spec.py），差别只有 id 前缀——
    插件声明 `image` 这类内置 id 会被拒，避免插件改写主程序语义。
    """
    if rows is None:
        return []
    from . import node_spec

    if not isinstance(rows, list) or len(rows) > 40:
        raise PluginError("nodes 必须是数组，且不超过 40 项")
    out = []
    for row in rows:
        try:
            out.append(node_spec.validate(row, namespace=namespace))
        except node_spec.NodeSpecError as exc:
            raise PluginError(f"节点类型 {str(row.get('id') or '')[:40]} 不合规：{exc.message}") from exc
    return out


def _validate_models(mf: dict) -> None:
    rows = mf.get("models") or []
    if not isinstance(rows, list) or len(rows) > 40:
        raise PluginError("models 必须是数组，且不超过 40 项")
    if not rows or mf.get("protocol") != "rest":
        return
    from . import external_api
    for row in rows:
        try:
            external_api.validate({"model": row})
        except external_api.ExternalError as exc:
            raise PluginError(f"模型 {str(row.get('id') or '')[:40]} 配置有误：{exc}") from exc


def validate_manifest(raw: Any) -> dict:
    """Fail-loud：写错一处就给能照着改的中文提示，绝不让坏配置静默落盘。

    v1 仍是纯声明式数据（拒绝 ui / script）；v2 允许包内纯前端资源，
    但拒绝任何后端入口字段，字段校验交给 ``plugin_v2.validate``。
    """
    from . import plugin_v2  # 延迟导入：plugin_v2 顶层要读本模块的常量

    if not isinstance(raw, dict):
        raise PluginError("manifest.json 必须是对象")
    if str(raw.get("format") or "") != FORMAT:
        raise PluginError(f"manifest.format 必须是 {FORMAT}")
    try:
        ver = int(raw.get("version") or 0)
    except (TypeError, ValueError) as exc:
        raise PluginError("manifest.version 必须是 1 或 2") from exc
    if ver not in plugin_v2.MANIFEST_VERSIONS:
        raise PluginError("manifest.version 目前只支持 1 / 2")
    pid = str(raw.get("id") or "").strip()
    if not ID_RE.match(pid) or pid.startswith("builtin."):
        raise PluginError("id 只能用小写字母/数字/._-，且 builtin.* 是保留前缀")
    protocol = str(raw.get("protocol") or "")
    if protocol not in PROTOCOLS:
        raise PluginError("protocol 只能是 comfyui / rest")
    if ver == 1 and ("ui" in raw or "script" in raw):
        raise PluginError("v1 插件暂不支持前端脚本（ui / script）；请升到 version 2")
    if ver == 2:
        for key in plugin_v2.BACKEND_KEYS:
            if key in raw:
                raise PluginError(f"v2 包不许声明后端入口 {key}；只允许纯前端资源")
    caps = raw.get("capabilities") or []
    if not isinstance(caps, list) or not set(caps) <= CAPABILITIES:
        raise PluginError("capabilities 只能是 image / video / audio / text")
    defaults = raw.get("defaults") if isinstance(raw.get("defaults"), dict) else {}
    if defaults.get("base"):
        normalize_base(defaults["base"])
    if defaults.get("token_env") and not ENV_RE.match(str(defaults["token_env"])):
        raise PluginError("defaults.token_env 只能是大写环境变量名")
    # 插件可以自带执行契约（多 URL / 并发 / 调度策略 / 四档超时）作初值。
    # 校验复用 exec_pool.normalize，包里写错照样 Fail-loud；运行期改的值落在
    # data/channel_execution/<pid>.json，升级插件包不会覆盖用户配置。
    execution: dict = {}
    if raw.get("execution") is not None:
        from . import exec_pool
        try:
            execution = exec_pool.normalize(raw.get("execution"))
        except exec_pool.ExecPoolError as exc:
            raise PluginError(f"manifest.execution 不合法：{exc}") from exc
    inject = raw.get("inject") if isinstance(raw.get("inject"), dict) else {}
    mf = {**raw, "id": pid, "version": ver, "protocol": protocol,
          "name": str(raw.get("name") or pid)[:60],
          "vendor": str(raw.get("vendor") or "community")[:40],
          "description": str(raw.get("description") or "")[:500],
          "capabilities": [c for c in caps if c in CAPABILITIES],
          "settings": _validate_settings(raw.get("settings") or []),
          "checks": _validate_checks(raw.get("checks") or []),
          "models": raw.get("models") or [],
          "nodes": _validate_nodes(raw.get("nodes"), str(raw.get("appid") or pid)),
          "inject": {"models": bool(inject.get("models")),
                     "workflows": bool(inject.get("workflows")),
                     "group": str(inject.get("group") or "未分类")[:40]},
          "defaults": defaults, "execution": execution}
    _validate_models(mf)
    return plugin_v2.validate(mf, raw)


def builtin_manifest(pid: str) -> dict:
    spec = _BUILTIN[pid]
    return {**spec, "format": FORMAT, "version": VERSION, "id": pid,
            "vendor": "builtin", "models": [], "defaults": {}, "builtin": True}


def manifest_of(pid: str) -> dict:
    """读插件目录里的 manifest；损坏只记一笔并回退成最小可用对象。"""
    if pid in BUILTIN_IDS:
        return builtin_manifest(pid)
    try:
        raw = json.loads((dir_of(pid) / MANIFEST).read_text(encoding="utf-8"))
        return validate_manifest(raw)
    except (OSError, ValueError, UnicodeDecodeError, PluginError) as exc:
        diag.note("plugin_spec.manifest", exc, pid)
        return {"format": FORMAT, "version": VERSION, "id": pid, "appid": pid, "name": pid,
                "protocol": "comfyui", "capabilities": [], "description": "配置文件损坏",
                "settings": [], "checks": [], "models": [], "vendor": "community",
                "nodes": [],
                "defaults": {}, "entry": "", "permissions": [], "registration": {},
                "layout": {"data": "data", "config": "user-config"}, "v2": False,
                "inject": {"models": False, "workflows": False, "group": "未分类"}}


def default_settings(pid: str, mf: dict) -> dict:
    out: dict = {}
    for row in mf.get("settings") or []:
        if row.get("default") is not None:
            out[row["key"]] = row["default"]
    if not out.get("base") and (mf.get("defaults") or {}).get("base"):
        out["base"] = normalize_base((mf.get("defaults") or {}).get("base"))
    # 任何 comfyui 协议插件没写地址时，都跟随 SIMPLE_COMFY_URL：
    # 随仓库分发的示例包因此开箱即用，不必把本机地址写死进 manifest。
    if not out.get("base") and mf.get("protocol") == "comfyui":
        out["base"] = config.COMFY_URL
    return out


# ---------------------------------------------------------------- zip 包

def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def safe_name(name: str) -> str:
    cleaned = transfer._safe_member(name)  # 复用全量 zip 导入的防穿越口径
    if not cleaned or re.match(r"^[A-Za-z]:", cleaned) or "\x00" in cleaned:
        raise PluginError(f"包内含不安全路径：{str(name)[:80]}")
    if os.path.splitext(cleaned)[1].lower() not in ALLOWED_EXT:
        raise PluginError(f"不允许的文件类型：{cleaned[:80]}")
    return cleaned


def inspect_zip(path: Path) -> tuple[dict, str, dict]:
    """只校验不落盘：给导入确认弹窗看的摘要，也挡住 zip 炸弹与路径穿越。"""
    if not zipfile.is_zipfile(path):
        raise PluginError("不是有效的 zip 包")
    size = path.stat().st_size
    if size > max(1, config.PLUGIN_MAX_ZIP_MB) * 1024 * 1024:
        raise PluginError(f"插件包超过 {config.PLUGIN_MAX_ZIP_MB} MB 上限")
    with zipfile.ZipFile(path) as archive:
        infos = archive.infolist()
        if len(infos) > MAX_ENTRIES:
            raise PluginError("包内文件过多")
        if sum(int(i.file_size or 0) for i in infos) > MAX_UNCOMPRESSED:
            raise PluginError("包解压后体积超过限制")
        names = []
        for info in infos:
            if info.is_dir() or str(info.filename).endswith("/"):
                continue
            if (info.external_attr >> 16) & 0o170000 == 0o120000:
                raise PluginError("不支持符号链接")
            if int(info.file_size or 0) / max(1, int(info.compress_size or 1)) > MAX_RATIO:
                raise PluginError("压缩包压缩比异常，疑似 zip 炸弹")
            names.append(safe_name(info.filename))
        if MANIFEST not in names:
            raise PluginError("包里缺 manifest.json")
        hit = next(i for i in infos if transfer._safe_member(i.filename) == MANIFEST)
        if int(hit.file_size or 0) > MAX_MANIFEST:
            raise PluginError("manifest.json 过大")
        try:
            raw = json.loads(archive.read(hit).decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise PluginError(f"manifest.json 不是合法 JSON：{exc}") from exc
        mf = validate_manifest(raw)
    from . import plugin_v2
    plugin_v2.check_entries(names, mf)
    summary = {"id": mf["id"], "name": mf["name"], "version": mf["version"],
               "protocol": mf["protocol"], "capabilities": mf["capabilities"],
               "models": len(mf.get("models") or []), "files": len(names),
               "size_kb": round(size / 1024, 1), "sha256": sha256(path),
               "note": ("v2 包的前端资源会在沙箱中运行；请只安装你信任的来源。"
                        if mf.get("v2") else
                        "插件是声明式配置，本版本不会执行包内脚本；请只安装你信任的来源。")}
    summary.update(plugin_v2.brief(mf))
    return mf, summary["sha256"], summary


def unpack(path: Path) -> Path:
    incoming = config.PLUGIN_DIR / "_incoming" / uuid.uuid4().hex
    incoming.mkdir(parents=True, exist_ok=True)
    try:
        root = incoming.resolve()
        with zipfile.ZipFile(path) as archive:
            for info in archive.infolist():
                if info.is_dir() or str(info.filename).endswith("/"):
                    continue
                target = (root / safe_name(info.filename)).resolve()
                if root != target and root not in target.parents:
                    raise PluginError("路径越出插件目录")
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(info) as source, open(target, "wb") as sink:
                    shutil.copyfileobj(source, sink)
        return incoming
    except Exception:
        shutil.rmtree(incoming, ignore_errors=True)
        raise
