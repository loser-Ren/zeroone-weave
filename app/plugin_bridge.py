# -*- coding: utf-8 -*-
"""插件 v2 的数据传输接口：会话凭证、权限闸门与命名空间读写。

P1 实装「插件自己的资源 / 配置 / 数据」读写与 `gen.models.read`；
P2 追加 `apps.import`（由插件界面发起的显式引入）与 `gen.tasks.submit` /
`gen.tasks.read`（只操作本插件命名空间内的应用与任务，见 AGENTS 11.1）。
再往后 `apps.import` 支持用 `rel` 读包内 `config/` 工作流、`app` 声明 AI 应用出入参；
`apps.list` / `apps.revoke` 让插件管理自己引入的应用，归属与上下架由
`app/plugin_apps.py` 统一负责。

安全边界：iframe 是 opaque origin 且 CSP 禁掉 connect-src，插件脚本拿不到主站
身份；服务端仍独立校验 HMAC 会话凭证（appid + 通道 + 有效期）、权限白名单与
路径命名空间——前端桥被绕过也不越权。`apps.import` 额外把模型 id 与工作流
文件名锁进「插件命名空间」，插件既不能覆盖主程序或别的插件的应用，也不能
借 `overwrite` 越界写文件。生成任务另由 `app/plugin_tasks.py` 代理：复用主程序
执行器，但 model_id 与 task_id 都按同一前缀复核归属。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import time
import uuid
from pathlib import Path
from typing import Any

from . import (app_schema, channel_plugins, plugin_apps, plugin_spec, plugin_v2,
               transfer)

TOKEN_TTL = 3600
MAX_FILE_BYTES = 512 * 1024
MAX_IMPORT_BYTES = 2 * 1024 * 1024
MAX_IMPORT_PER_PLUGIN = 20
IMPORT_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
SAFE_EXT = {".json", ".txt", ".md", ".csv", ".yaml", ".yml"}
ASSET_EXT = {".html", ".js", ".css", ".svg", ".png", ".webp", ".jpg", ".jpeg",
             ".ico", ".json", ".md", ".txt"}
# 十项权限已全部实装；留空集合给后续登记尚未落地的新方法。
P2_METHODS = frozenset()
CSP = ("default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
       "img-src 'self' data:; font-src 'self'; connect-src 'none'; "
       "form-action 'none'; base-uri 'none'")


class BridgeError(RuntimeError):
    def __init__(self, message: str, code: int = 400):
        super().__init__(message)
        self.code = code


# ---------------------------------------------------------------- 身份

def record(appid: str) -> dict:
    reg = channel_plugins.read_registry()
    hit = next((r for r in reg["plugins"] if not r.get("removed") and
                str(r.get("appid") or r.get("id") or "") == appid), None)
    if not hit:
        raise BridgeError("插件不存在或已移除", 404)
    return hit


def key_of(appid: str) -> str:
    rec = record(appid)
    env = str(rec.get("key_env") or "")
    value = os.getenv(env) if env else ""
    if value:
        return value
    path = plugin_v2.key_path(appid)
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                value = line.split("=", 1)[1].strip()
                break
    except (OSError, UnicodeDecodeError) as exc:
        raise BridgeError("注册密钥读不出来，请重新导入插件：%s" % exc, 403) from exc
    if not value:
        raise BridgeError("注册密钥还没生成，请重新导入插件", 403)
    return value


def issue(appid: str) -> dict:
    """宿主页加载时签发一次短期凭证；明文密钥始终留在服务端。"""
    rec = record(appid)
    if not rec.get("key_hash"):
        raise BridgeError("这个插件没有注册密钥，请重新导入", 403)
    key = key_of(appid)
    cid = secrets.token_hex(8)
    body = {"appid": appid, "cid": cid, "exp": int(time.time()) + TOKEN_TTL,
            "nonce": secrets.token_hex(6)}
    raw = _b64(json.dumps(body, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    sig = hmac.new(key.encode("utf-8"), raw.encode("utf-8"), hashlib.sha256).hexdigest()
    return {"token": raw + "." + sig, "channel_id": cid, "expires": body["exp"],
            "permissions": rec.get("permissions") or []}


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def verify(appid: str, token: str, cid: str) -> dict:
    if not token or "." not in token:
        raise BridgeError("缺少会话凭证，请刷新插件界面", 403)
    raw, sig = token.rsplit(".", 1)
    want = hmac.new(key_of(appid).encode("utf-8"), raw.encode("utf-8"),
                    hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, want):
        raise BridgeError("会话凭证无效或已被改动", 403)
    try:
        padded = raw + "=" * (-len(raw) % 4)
        body = json.loads(base64.urlsafe_b64decode(padded))
    except (ValueError, TypeError) as exc:
        raise BridgeError("会话凭证格式不对", 403) from exc
    if body.get("appid") != appid or body.get("cid") != cid:
        raise BridgeError("会话凭证与插件 / 通道不匹配", 403)
    if int(body.get("exp") or 0) < int(time.time()):
        raise BridgeError("会话凭证已过期，请刷新插件界面", 403)
    return body


def check_permission(rec: dict, method: str) -> None:
    if method not in plugin_v2.PERMISSIONS:
        raise BridgeError("不认识的接口方法：%s" % method[:40], 400)
    if method not in (rec.get("permissions") or []):
        raise BridgeError("这个插件没声明 %s 权限，请改 manifest.permissions" % method, 403)
    if method in P2_METHODS:
        raise BridgeError("%s 计划后续开放，本阶段还未实装" % method, 501)


# ---------------------------------------------------------------- 命名空间

def _rel(raw: Any) -> str:
    clean = transfer._safe_member(str(raw or ""))
    if not clean:
        raise BridgeError("文件路径不能为空")
    if Path(clean).suffix.lower() not in SAFE_EXT:
        raise BridgeError("只允许读写 json / txt / md / csv / yaml 数据文件")
    if any(part.startswith(".") for part in clean.split("/")):
        raise BridgeError("路径里不许有隐藏文件")
    return clean


def _resolve(root: Any, rel: str) -> Path:
    base = Path(str(root)).resolve()
    target = (base / rel).resolve()
    if not target.is_relative_to(base):
        raise BridgeError("路径越出插件命名空间")
    return target


def _atomic_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + "." + uuid.uuid4().hex[:8] + ".tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()


def _write(target: Path, content: Any, rel: str) -> dict:
    text = str(content or "")
    size = len(text.encode("utf-8"))
    if size > MAX_FILE_BYTES:
        raise BridgeError("内容超过 512 KB 上限")
    _atomic_text(target, text)
    return {"ok": True, "rel": rel, "bytes": size}


def _data(rec: dict, method: str, data: dict) -> dict:
    root = (rec.get("dirs") or {}).get("data_dir")
    if not root:
        raise BridgeError("这个插件没有数据目录")
    rel = _rel(data.get("rel"))
    target = _resolve(root, rel)
    if method == "data.write":
        return _write(target, data.get("content"), rel)
    if not target.is_file():
        return {"exists": False, "rel": rel, "content": ""}
    if target.stat().st_size > MAX_FILE_BYTES:
        raise BridgeError("文件超过 512 KB，请拆小再读")
    return {"exists": True, "rel": rel,
            "content": target.read_text(encoding="utf-8")}


def _config(rec: dict, method: str, data: dict) -> dict:
    runtime = (rec.get("dirs") or {}).get("config_dir")
    if not runtime:
        raise BridgeError("这个插件没有配置目录")
    rel = _rel(data.get("rel"))
    target = _resolve(runtime, rel)
    if method == "config.write":
        return _write(target, data.get("content"), rel)
    if target.is_file():
        return {"exists": True, "source": "runtime", "rel": rel,
                "content": target.read_text(encoding="utf-8")}
    packaged = _resolve(plugin_spec.dir_of(str(rec.get("id") or "")) / "config", rel)
    if packaged.is_file():
        return {"exists": True, "source": "package", "rel": rel,
                "content": packaged.read_text(encoding="utf-8")}
    return {"exists": False, "source": "", "rel": rel, "content": ""}


def _models() -> dict:
    from . import gen_catalog
    rows = gen_catalog.models()[:200]
    keys = ("id", "label", "capability", "source_kind", "billing")
    return {"models": [{k: row.get(k) for k in keys} for row in rows],
            "total": len(rows)}


def _import_namespace(appid: str) -> str:
    """插件专属前缀：模型 id 与工作流文件名都落在这里，跨不过去。"""
    text = re.sub(r"[^a-z0-9_-]+", "-", str(appid).lower()).strip("-")[:24].strip("-")
    return "plugin-" + (text or "app") + "-"


def _packaged_workflow(rec: dict, rel: Any) -> bytes:
    """从包内 config/ 读工作流：只读、防穿越、限额，插件不必自己拼 JSON。"""
    clean = _rel(rel)
    if Path(clean).suffix.lower() != ".json":
        raise BridgeError("包内工作流必须是 .json 文件")
    target = _resolve(plugin_spec.dir_of(str(rec.get("id") or "")) / "config", clean)
    if not target.is_file():
        raise BridgeError("包内没有这份工作流：" + clean, 404)
    if target.stat().st_size > MAX_IMPORT_BYTES:
        raise BridgeError("包内工作流超过 2 MB")
    return target.read_bytes()


def _apps_import(rec: dict, data: dict) -> dict:
    """插件界面发起的显式引入：复用主程序导入校验，绝不自动入库。

    工作流可以内联，也可以用 `rel` 指向包内 `config/` 的 JSON；`app` 是这份工作流
    对外封装成 AI 应用时的出入参契约。model_id 与 name 都由 appid 前缀重写，
    调用方传什么都不改变落点；`overwrite` 也只能覆盖本插件自己那一份。
    """
    from . import workflow_import

    if data.get("rel"):
        raw = _packaged_workflow(rec, data["rel"])
    else:
        raw_wf = data.get("workflow")
        if raw_wf is None:
            raw_wf = data.get("data")
        if isinstance(raw_wf, str):
            raw = raw_wf.encode("utf-8")
        elif isinstance(raw_wf, dict) and raw_wf:
            raw = json.dumps(raw_wf, ensure_ascii=False).encode("utf-8")
        else:
            raise BridgeError("apps.import 需要 workflow 或包内 rel（ComfyUI 工作流 JSON）", 400)
        if len(raw) > MAX_IMPORT_BYTES:
            raise BridgeError("工作流超过 2 MB，请先精简节点再引入", 400)
    try:
        document = workflow_import.read_bytes(raw)
    except workflow_import.ImportFailure as exc:
        raise BridgeError(str(exc), 400) from exc

    slug = str(data.get("slug") or data.get("model_id") or "").strip().split("/")[-1].lower()
    if not IMPORT_SLUG_RE.fullmatch(slug):
        raise BridgeError("slug 只能是 1–32 位小写字母 / 数字 / - _（用来命名引入后的应用）", 400)
    title = str(data.get("title") or data.get("name") or slug).strip()[:60]
    try:
        app_decl = app_schema.normalize(data.get("app"))
    except app_schema.SchemaError as exc:
        raise BridgeError("应用契约不合法：" + str(exc), 400) from exc

    appid = str(rec.get("appid") or rec.get("id") or "")
    prefix = _import_namespace(appid)
    namespaced = prefix + slug
    owned = [row for row in workflow_import.imported_models()
             if str(row.get("id") or "").startswith("custom/" + prefix)]
    if len(owned) >= MAX_IMPORT_PER_PLUGIN and "custom/" + namespaced not in [
            str(row.get("id") or "") for row in owned]:
        raise BridgeError("每个插件最多引入 %d 个工作流，请先撤下不用的" % MAX_IMPORT_PER_PLUGIN, 400)

    try:
        out = workflow_import.import_workflow(
            document, model_id="custom/" + namespaced, title=title, name=namespaced,
            overwrite=bool(data.get("overwrite")),
            auto_design=bool(data.get("auto_design")))
    except workflow_import.ImportFailure as exc:
        raise BridgeError(str(exc), 400) from exc
    entry = out["model"]
    try:
        owned = plugin_apps.attach(appid, entry["id"], app_decl)
    except plugin_apps.AppOwnerError as exc:
        raise BridgeError(str(exc), 403) from exc
    # 执行根：插件引入的应用也挂回自己的插件，任务才能走该插件的执行池。
    # 引入本身已经落盘成功，挂载失败只记警告，不把成功变成失败。
    root_warning = ""
    try:
        from . import plugin_roots
        plugin_roots.attach_root(str(rec.get("id") or ""), entry["id"])
    except Exception as exc:  # noqa: BLE001
        root_warning = str(exc)[:160]
    # 合并了应用契约的最终 schema：插件界面与画布看到同一套出入参控件
    schema = owned.get("param_schema") or entry.get("params") or {}
    return {"ok": True, "source": "plugin", "appid": appid,
            "model_id": entry["id"], "label": entry.get("label"),
            "params": sorted(schema.keys()),
            # 把自动反推出来的默认值一并回给插件：界面要能渲染参数控件，
            # 提交时把值放进 vars。只给名字会让工作流按原始大尺寸跑，
            # 放大节点可能几分钟都出不了图（真机实测 211s 仍 running）。
            "param_schema": schema,
            "app": app_decl or {}, "owner_appid": appid,
            "root_plugin": str(rec.get("id") or "") if not root_warning else "",
            "workflow": out["workflow"], "contract": out["contract"],
            "notes": (out.get("notes") or []) + ([f"执行根未挂载：{root_warning}"]
                                                 if root_warning else [])}


def _apps_manage(rec: dict, method: str, data: dict) -> dict:
    """列出 / 撤下本插件引入的 AI 应用；归属校验在 plugin_apps 里做。"""
    appid = str(rec.get("appid") or rec.get("id") or "")
    if method == "apps.list":
        return plugin_apps.list_apps(appid)
    model_id = str(data.get("model_id") or "").strip()
    if not model_id:
        raise BridgeError("apps.revoke 需要 model_id")
    try:
        return plugin_apps.revoke(appid, model_id)
    except plugin_apps.AppOwnerError as exc:
        raise BridgeError(str(exc), 403) from exc


# ---------------------------------------------------------------- 对外入口

def host_context(appid: str) -> dict:
    rec = record(appid)
    mf = plugin_spec.manifest_of(str(rec.get("id") or ""))
    if int(mf.get("version") or 0) < 2 or not str(mf.get("entry") or "").startswith("ui/"):
        raise BridgeError("只有带入口页的 v2 插件才有自己的界面", 404)
    issued = issue(appid)
    entry = str(mf["entry"])[3:]
    return {"appid": appid, "name": str(mf.get("name") or appid),
            "pid": str(rec.get("id") or ""),
            "entry_url": "/plugin/%s/assets/%s" % (appid, entry),
            "permissions": issued["permissions"], "token": issued["token"],
            "channel_id": issued["channel_id"], "expires": issued["expires"]}


def execute(appid: str, method: str, payload: Any, token: str, cid: str) -> dict:
    rec = record(appid)
    verify(appid, token, cid)
    check_permission(rec, method)
    data = payload if isinstance(payload, dict) else {}
    if method == "gen.models.read":
        return _models()
    if method == "apps.import":
        return _apps_import(rec, data)
    if method in ("apps.list", "apps.revoke"):
        return _apps_manage(rec, method, data)
    if method in ("gen.tasks.submit", "gen.tasks.read"):
        from . import plugin_tasks
        return (plugin_tasks.submit if method == "gen.tasks.submit"
                else plugin_tasks.read)(rec, data)
    if method.startswith("config."):
        return _config(rec, method, data)
    return _data(rec, method, data)
