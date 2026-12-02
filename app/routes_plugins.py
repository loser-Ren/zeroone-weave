# -*- coding: utf-8 -*-
"""渠道插件路由：导入 zip / 列表详情 / 插件级设置 / 连接检查 / 启停 / 卸载 / 配置备份。

全部用普通 ``def``：路由里有同步 httpx、zip 与文件读写（AGENTS R7）。
错误统一 400 + 中文原因，插件包里的坏配置不会变成 500。
"""
from __future__ import annotations

import os
import shutil
import time
import uuid
import zipfile

import httpx
from fastapi import APIRouter, Body, File, Form, HTTPException, UploadFile

from . import channel_plugins, config, diag, plugin_apps, plugin_spec

router = APIRouter()
PluginError = plugin_spec.PluginError
BUILTIN_IDS = plugin_spec.BUILTIN_IDS


def _bad(exc: Exception, code: int = 400):
    raise HTTPException(status_code=code, detail=str(exc)) from exc


def _sync_apps(pid: str, enabled: bool) -> None:
    """插件生命周期联动它引入的 AI 应用：停用 / 卸载下架，启用 / 重装恢复。"""
    appid = plugin_apps.resolve_appid(pid)
    if not appid:
        return
    try:
        plugin_apps.set_enabled(appid, enabled)
    except Exception as exc:  # noqa: BLE001 - 模型目录坏了不该挡住插件操作
        diag.note("plugins.apps", exc)


def _find(pid: str) -> dict:
    row = next((r for r in channel_plugins.list_plugins()["plugins"] if r["id"] == pid), None)
    if not row:
        raise HTTPException(status_code=404, detail="没有这个渠道插件")
    return row


# ------------------------------- 静态路径优先 -------------------------------

@router.get("/api/channel-plugins/config")
def export_config():
    """导出配置：只有 env 变量名与开关，不含任何密钥值。"""
    data = channel_plugins.list_plugins()
    return {"format": plugin_spec.CONFIG_FORMAT, "version": plugin_spec.VERSION,
            "exported_at": time.time(), "default_id": data["default_id"],
            "plugins": [{"id": r["id"], "enabled": r["enabled"],
                         "settings": channel_plugins.public_settings(r["id"])}
                        for r in data["plugins"]]}


@router.post("/api/channel-plugins/config")
def import_config(payload: dict = Body(default={})):
    """恢复设置与启用状态；不恢复插件包文件（包请重新导入 zip）。"""
    if str(payload.get("format") or "") != plugin_spec.CONFIG_FORMAT:
        raise HTTPException(status_code=400, detail="不是渠道插件配置文件")
    if int(payload.get("version") or 0) != plugin_spec.VERSION:
        raise HTTPException(status_code=400, detail="配置版本不匹配")
    rows = payload.get("plugins")
    if not isinstance(rows, list):
        raise HTTPException(status_code=400, detail="配置里缺 plugins 数组")
    restored = 0
    for row in rows:
        if not isinstance(row, dict):
            continue
        pid = str(row.get("id") or "")
        try:
            _find(pid)
        except HTTPException:
            continue
        if isinstance(row.get("settings"), dict):
            try:
                channel_plugins.save_settings(pid, row["settings"])
            except PluginError:
                pass
        if row.get("enabled") and pid not in BUILTIN_IDS:
            _enable(pid, force=True)
        restored += 1
    wanted = str(payload.get("default_id") or "")
    if wanted:
        try:
            _set_default(wanted)
        except PluginError:
            pass
    return {"ok": True, "restored": restored,
            "note": "只恢复设置与启用状态，不恢复插件包文件"}


@router.post("/api/channel-plugins/install")
def install_plugin(file: UploadFile = File(...), confirm: int = 0, overwrite: int = 0,
                   data_dir: str = Form(""), config_dir: str = Form("")):
    """拖入 zip：先只校验并回预览摘要，confirm=1 才真正落盘（未启用）。

    v2 包确认时可带 data_dir / config_dir（Form），overwrite 走 query；
    预览一律不落盘，路径与 appid 的校验都在 commit 的锁内完成。
    """
    options = {"data_dir": data_dir, "config_dir": config_dir,
               "overwrite": bool(overwrite)}
    upload_dir = config.PLUGIN_DIR / "_uploads"
    upload_dir.mkdir(parents=True, exist_ok=True)
    tmp = upload_dir / f"{uuid.uuid4().hex}.zip"
    try:
        with open(tmp, "wb") as sink:
            shutil.copyfileobj(file.file, sink)  # R8：不整读上传包
        mf, sha, summary = plugin_spec.inspect_zip(tmp)
        if not confirm:
            return {"ok": True, "installed": False, "preview": summary,
                    "options": {"data_dir": data_dir, "config_dir": config_dir},
                    "note": "确认无误后带 confirm=1 再提交"}
        incoming = plugin_spec.unpack(tmp)
        try:
            out = channel_plugins.commit(mf, incoming, sha, options)
            _sync_apps(str(mf.get("id") or ""), True)
            return out
        except Exception:
            shutil.rmtree(incoming, ignore_errors=True)
            raise
    except PluginError as exc:
        _bad(exc)
    except (zipfile.BadZipFile, OSError) as exc:
        _bad(PluginError(f"zip 读取失败：{exc}"))
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass


@router.get("/api/channel-plugins")
def list_plugins():
    return channel_plugins.list_plugins()


@router.get("/api/channels")
def list_channels():
    return channel_plugins.channels()


@router.post("/api/channels/default")
def set_default_channel(payload: dict = Body(default={})):
    try:
        return _set_default(str(payload.get("id") or ""))
    except PluginError as exc:
        _bad(exc)


# ------------------------------- 单插件动作 -------------------------------

def _network_hint(exc: Exception, base: str) -> str:
    """网络错误翻成能照着做的中文，不把 WinError / 英文堆栈透给前端。

    原始异常只进服务端 diag，排查时看日志；用户看到的是下一步该做什么。
    """
    from . import diag
    diag.note("channel_plugins.verify", exc, base)
    text = str(exc)
    if isinstance(exc, httpx.ConnectTimeout) or "timed out" in text.lower():
        return f"{base} 连接超时：执行端没响应，请确认服务已启动、地址与端口正确。"
    if isinstance(exc, httpx.ConnectError) or "10061" in text or "refused" in text.lower():
        return (f"{base} 连不上（连接被拒绝）：本机执行端请先启动 ComfyUI；"
                "云端地址请在「打开插件设置」里核对接口地址。")
    if isinstance(exc, httpx.TimeoutException):
        return f"{base} 请求超时：执行端响应太慢，请稍后重试。"
    return f"{base} 连接失败：请核对接口地址、端口与网络设置。"


@router.get("/api/channel-plugins/{pid}/settings")
def get_settings(pid: str):
    _find(pid)
    mf = plugin_spec.manifest_of(pid)
    return {"id": pid, "schema": mf.get("settings") or [],
            "values": channel_plugins.public_settings(pid, mf),
            "configured": channel_plugins.configured(mf, channel_plugins.settings_of(pid, mf))}


@router.put("/api/channel-plugins/{pid}/settings")
def put_settings(pid: str, payload: dict = Body(default={})):
    _find(pid)
    try:
        return channel_plugins.save_settings(pid, payload.get("settings") if "settings" in payload else payload)
    except PluginError as exc:
        _bad(exc)


@router.post("/api/channel-plugins/{pid}/verify")
def verify_plugin(pid: str):
    _find(pid)
    mf = plugin_spec.manifest_of(pid)
    values = channel_plugins.settings_of(pid, mf)
    base = str(values.get("base") or config.COMFY_URL).rstrip("/")
    env = str(values.get("token_env") or (mf.get("defaults") or {}).get("token_env") or "")
    key = os.getenv(env) if env else ""
    headers = {"Authorization": "Bearer " + key} if key else {}
    checks = []
    for item in mf.get("checks") or [{"name": "连接检查", "endpoint": "/system_stats"}]:
        url = base + str(item.get("endpoint") or "/")
        try:
            with httpx.Client(timeout=5, trust_env=False, headers=headers) as client:
                res = client.get(url)
            if res.status_code == 200:
                ok, detail = True, "HTTP 200 · 执行端在线"
            elif res.status_code < 500:
                ok, detail = True, f"HTTP {res.status_code} · 主机可达，接口路径可能不同"
            else:
                ok, detail = False, f"HTTP {res.status_code} · 执行端返回服务端错误"
        except httpx.HTTPError as exc:
            ok, detail = False, _network_hint(exc, base)
        checks.append({"name": item.get("name") or "连接检查", "ok": ok, "detail": detail})
    passed = all(c["ok"] for c in checks)
    channel_plugins.patch(pid, verified=passed)
    note = _verify_note(pid, passed)
    return {"ok": passed, "id": pid, "checks": checks, "note": note}


def _verify_note(pid: str, passed: bool) -> str:
    if passed:
        return "连接检查通过，执行端在线" if pid == "builtin.comfyui" else "连接检查通过，可以启用"
    if pid == "builtin.comfyui":
        return ("检查未通过：本机 ComfyUI 没启动或地址不对。画布、资产与插件管理不受影响，"
                "只有提交生成任务时才需要执行端在线；请先启动 ComfyUI，"
                "或在「打开插件设置」里改成实际地址。")
    return "检查未通过，请核对接口地址与凭据；确认无误也可强制启用。"


@router.post("/api/channel-plugins/{pid}/enable")
def enable_plugin(pid: str, payload: dict = Body(default={})):
    _find(pid)
    try:
        return _enable(pid, force=bool(payload.get("force")))
    except PluginError as exc:
        _bad(exc)


@router.post("/api/channel-plugins/{pid}/disable")
def disable_plugin(pid: str):
    _find(pid)
    try:
        return _disable(pid)
    except PluginError as exc:
        _bad(exc)


@router.post("/api/channel-plugins/{pid}/default")
def default_plugin(pid: str):
    try:
        return _set_default(pid)
    except PluginError as exc:
        _bad(exc)


@router.get("/api/channel-plugins/{pid}")
def plugin_detail(pid: str):
    return _find(pid)


@router.delete("/api/channel-plugins/{pid}")
def remove_plugin(pid: str, purge: int = 0):
    _find(pid)
    if pid in BUILTIN_IDS:
        raise HTTPException(status_code=400, detail="内置渠道不能卸载")
    try:
        _disable(pid)
    except PluginError:
        pass
    with channel_plugins.LOCK:
        channel_plugins.patch(pid, removed=True, enabled=False)
        # 包目录马上要移进回收站，趁 manifest 还在先把自己的应用下架
        _sync_apps(pid, False)
        target = plugin_spec.dir_of(pid)
        if target.is_dir():
            stamp = f"{pid}-{int(time.time())}-{uuid.uuid4().hex[:6]}"
            if purge:
                shutil.rmtree(target, ignore_errors=True)
            else:
                trash = config.PLUGIN_DIR / ".trash"
                trash.mkdir(parents=True, exist_ok=True)
                os.replace(target, trash / stamp)
        channel_plugins.sync_protocols()
        _sync_apps(pid, False)
    return {"ok": True, "id": pid, "purged": bool(purge),
            "note": "已彻底删除" if purge else "已移入回收站（可重新安装）"}


# ------------------------------- 动作实现 -------------------------------

def _enable(pid: str, force: bool = False) -> dict:
    if pid == BUILTIN_IDS[0]:
        return {"ok": True, "id": pid, "enabled": True, "note": "兜底执行端常开"}
    row = _find(pid)
    mf = plugin_spec.manifest_of(pid)
    if not force:
        if not channel_plugins.configured(mf, channel_plugins.settings_of(pid, mf)):
            raise PluginError("还没配置好：请先「打开插件设置」补齐必填项")
        if not row["verified"]:
            raise PluginError("还没通过「检查连接配置」；确认无误可强制启用（force=1）")
    channel_plugins.patch(pid, enabled=True)
    channel_plugins.sync_protocols()
    _sync_apps(pid, True)
    return {"ok": True, "id": pid, "enabled": True, "note": "已启用"}


def _disable(pid: str) -> dict:
    if pid == BUILTIN_IDS[0]:
        raise PluginError("本机 ComfyUI 是兜底执行端，不能停用")
    channel_plugins.patch(pid, enabled=False)
    reg = channel_plugins.read_registry()
    if reg["default_id"] == pid:
        reg["default_id"] = BUILTIN_IDS[0]
        channel_plugins.write_registry(reg)
    channel_plugins.sync_protocols()
    _sync_apps(pid, False)
    return {"ok": True, "id": pid, "enabled": False, "note": "已停用"}


def _set_default(pid: str) -> dict:
    row = _find(pid)
    if not row["enabled"] or row["protocol"] != "comfyui":
        raise PluginError("默认执行端只能是已启用且为 comfyui 协议的渠道")
    with channel_plugins.LOCK:
        reg = channel_plugins.read_registry()
        reg["default_id"] = pid
        channel_plugins.write_registry(reg)
    return {"ok": True, "default_id": pid, "base": channel_plugins.resolve(pid)["base"]}
