# -*- coding: utf-8 -*-
"""应用侧执行选择：应用只选一个渠道，没选就跟随全局默认渠道（AGENTS 13.1）。

优先级：``channel_id`` → 旧 ``exec_targets`` 逐台勾选 → 全局默认渠道。
  - 渠道页：一个渠道可以挂多台 ComfyUI 节点，设一次全局默认。
  - 应用页：一个下拉选渠道；「跟随全局」时不写任何字段，全局默认一改全跟着变。

``exec_targets``（``["<pid>:<endpoint_id>", ...]``）保留为兼容快照 +
高级逐台勾选，保存勾选项时会清掉 ``channel_id``，保证只有一个真相源。
所有地址都动态解析，不写死 URL：插件改配置、渠道改默认后旧应用照样能跑。
"""
from __future__ import annotations

from typing import Any, Optional

from . import channel_plugins, channels, exec_pool, plugin_apps

FIELD = "exec_targets"
CHANNEL_FIELD = "channel_id"
AUTO = "auto"
MAX_TARGETS = 16


class AppExecError(ValueError):
    """执行端选择不合法。"""


def key_of(pid: str, endpoint_id: str) -> str:
    return f"{pid}:{endpoint_id}"


def _plugins() -> list[dict]:
    try:
        rows = channel_plugins.list_plugins().get("plugins") or []
    except Exception:  # noqa: BLE001 - 注册表坏不该让应用页 500
        return []
    return [r for r in rows if isinstance(r, dict)
            and r.get("protocol") == "comfyui"
            and r.get("enabled") and not r.get("removed")]


def _endpoints(pid: str) -> tuple[dict, list[dict]]:
    cfg = exec_pool.load(pid)
    return cfg, [ep for ep in cfg["endpoints"] if ep["enabled"]]


def default_key() -> str:
    """默认执行端 = 内置本机插件的第一个启用端点；配置变了自动跟着变。"""
    ordered = sorted(_plugins(), key=lambda r: (
        not r.get("builtin"), not r.get("default"), str(r.get("id") or "")))
    for row in ordered:
        _, eps = _endpoints(str(row["id"]))
        if eps:
            return key_of(str(row["id"]), str(eps[0]["id"]))
    return ""


def options() -> dict:
    """应用页下拉用的全量候选：按插件分组，带默认端与执行池启用标记。"""
    dkey = default_key()
    groups = []
    for row in _plugins():
        pid = str(row["id"])
        cfg, eps = _endpoints(pid)
        endpoints = []
        for ep in eps:
            key = key_of(pid, str(ep["id"]))
            endpoints.append({"key": key, "endpoint_id": ep["id"],
                              "label": ep["label"], "url": ep["url"],
                              "concurrency": ep["concurrency"],
                              "default": key == dkey})
        groups.append({"pid": pid, "plugin": row.get("name") or pid,
                       "builtin": bool(row.get("builtin")),
                       "pool_enabled": bool(cfg["enabled"] and cfg["mode"] == "thread"),
                       "endpoints": endpoints})
    return {"plugins": groups, "default_key": dkey,
            "total": sum(len(g["endpoints"]) for g in groups)}


def valid_keys() -> set[str]:
    return {ep["key"] for group in options()["plugins"] for ep in group["endpoints"]}


def _find(data: dict, model_id: str) -> Optional[dict]:
    return next((r for r in plugin_apps._rows(data)
                 if str(r.get("id") or "") == model_id), None)


def _listing() -> dict:
    try:
        return channels.listing()
    except Exception:  # noqa: BLE001 - 渠道文件坏不该让应用详情页 500
        return {"channels": [], "default": "", "default_name": "", "nodes": []}


def _external_model(model_id: str) -> Optional[dict]:
    """外部 REST 模型：它固定跑在自己的服务商渠道上，不参与 ComfyUI 选机。"""
    try:
        from . import external_api
        return external_api.model_of(model_id)
    except Exception:  # noqa: BLE001 - 外部配置坏了按普通应用处理
        return None


def targets_of(model_id: str) -> dict:
    """应用当前的生效执行端（含渠道 / 全局默认回落），应用页与生成链路共用。"""
    ext = _external_model(model_id)
    if ext is not None:
        listing = _listing()
        ch = channels.by_provider(str(ext.get("provider") or ""))
        rows = [c for c in listing.get("channels") or [] if c.get("enabled")]
        return {"model_id": model_id, "kind": "external",
                "channel_id": (ch or {}).get("id", ""),
                "channel_name": (ch or {}).get("name", ""),
                "effective_channel": (ch or {}).get("id", ""),
                "using": "provider", "auto": True, "fixed": True,
                "targets": [], "channels": rows,
                "default_channel": str(listing.get("default") or ""),
                "default_channel_name": str(listing.get("default_name") or ""),
                "default_key": default_key(), "options": options()}
    data = plugin_apps._read()
    row = _find(data, model_id)
    if row is None:
        raise AppExecError(f"目录里找不到应用：{model_id}")
    listing = _listing()
    rows = [c for c in listing.get("channels") or [] if c.get("enabled")]
    cids = {str(c.get("id") or "") for c in rows}
    global_default = str(listing.get("default") or "")
    cid = str(row.get(CHANNEL_FIELD) or "").strip()
    if cid == AUTO or cid not in cids:
        cid = ""

    valid = valid_keys()
    dkey = default_key()
    raw = row.get(FIELD)
    stored = [str(k) for k in raw if isinstance(k, str)] if isinstance(raw, list) else []
    explicit = [k for k in stored if k in valid and k != AUTO]
    if cid:
        picked = [k for k in channels.expand(cid) if k in valid]
        auto, using = False, "channel"
    elif explicit and explicit != [dkey]:
        # 只存了一个「本机默认端」的旧数据视为没自定义：同样跟随全局默认。
        picked, auto, using = explicit, False, "custom"
    else:
        picked = [k for k in channels.expand("") if k in valid]
        auto, using = True, "default"
    if not picked:
        picked = [dkey] if dkey else []

    effective = cid or global_default
    name_of = next((str(c.get("name") or "") for c in rows
                    if c.get("id") == effective), "")
    return {"model_id": model_id, "targets": picked, "auto": auto,
            "using": using, "channel_id": cid,
            "effective_channel": effective, "channel_name": name_of,
            "default_channel": global_default,
            "default_channel_name": str(listing.get("default_name") or ""),
            "channels": rows, "default_key": dkey, "options": options()}


def save_targets(model_id: str, keys: Any) -> dict:
    """保存勾选；空数组 / 只留 auto = 恢复默认（只勾本机）。"""
    if keys is None:
        keys = []
    if not isinstance(keys, list) or len(keys) > MAX_TARGETS:
        raise AppExecError(f"执行端选择必须是数组，最多 {MAX_TARGETS} 个")
    valid = valid_keys()
    clean: list[str] = []
    for raw in keys:
        key = str(raw).strip()
        if key == AUTO:
            continue
        if key not in valid:
            raise AppExecError(f"执行端不存在或已停用：{key}")
        if key not in clean:
            clean.append(key)
    dkey = default_key()
    if not clean:
        clean = [dkey] if dkey else []
    data = plugin_apps._read()
    row = _find(data, model_id)
    if row is None:
        raise AppExecError(f"目录里找不到应用：{model_id}")
    row[FIELD] = clean
    row.pop(CHANNEL_FIELD, None)          # 逐台勾选与选渠道互斥，只留一个真相源
    plugin_apps._write(data)
    return {"ok": True, "model_id": model_id, "targets": clean,
            "auto": clean == [dkey]}


def save_channel(model_id: str, channel_id: str) -> dict:
    """应用选渠道。空 / auto / 当前全局默认 = 跟随全局（不写字段）。

    跟随全局时不落盘任何字段，所以管理员把全局默认换成别的渠道后，
    所有没单独指定的应用立即跟着变，不需要逐个改。
    """
    cid = str(channel_id or "").strip()
    if cid == AUTO:
        cid = ""
    if _external_model(model_id) is not None:
        raise AppExecError("外部 API 模型固定在它自己的渠道上，不能改执行渠道")
    data = plugin_apps._read()
    row = _find(data, model_id)
    if row is None:
        raise AppExecError(f"目录里找不到应用：{model_id}")
    if cid:
        reg = channels.load()
        hit = channels.find(reg, cid)
        if hit is None:
            raise AppExecError(f"渠道不存在或已停用：{cid}")
        if hit.get("protocol") == "external":
            raise AppExecError("这是外部 API 渠道，只能给外部模型应用用；"
                              "ComfyUI 应用请选 ComfyUI 渠道")
        if cid == reg["default"]:
            cid = ""
    row.pop(FIELD, None)                  # 清掉旧的逐台勾选快照
    if cid:
        row[CHANNEL_FIELD] = cid
    else:
        row.pop(CHANNEL_FIELD, None)
    plugin_apps._write(data)
    return {"ok": True, "model_id": model_id, "channel_id": cid,
            "auto": not cid, "targets": targets_of(model_id)["targets"]}


def resolve(model: dict) -> list[str]:
    """生成链路：应用记录 → 本次允许的执行端 key 列表（外部模型不参与选机）。

    渠道优先、旧逐台勾选次之、最后跟随全局默认；读失败交回落逻辑。
    """
    mid = str((model or {}).get("id") or "")
    if not mid or _external_model(mid) is not None:
        return []
    try:
        return targets_of(mid)["targets"]
    except AppExecError:
        return []


def resolve_run(model: dict, channel_id: str = "", node_key: str = "") -> list[str]:
    """调试运行页的「本次渠道」：只展开目标，不写应用配置。

    和 ``save_channel`` 的区别是**不落盘**——上一页存的是长期默认，调试页选的
    只作用于这一次提交，刷新页面就回到应用设置。选择无效（渠道不存在、停用、
    外部渠道）时回落到应用自己的配置，不让一次临时选择把提交搞失败。

    ``node_key`` 是画布级「只用一台」的钉子（见 ``_pin``），只在候选里收窄。
    """
    cid = str(channel_id or "").strip()
    node = str(node_key or "").strip()
    if not cid or cid == AUTO:
        return _pin(resolve(model), node)
    if _external_model(str((model or {}).get("id") or "")) is not None:
        return []
    try:
        reg = channels.load()
        hit = channels.find(reg, cid)
        if hit is None or hit.get("enabled") is False or \
                str(hit.get("protocol") or "") == "external":
            return _pin(resolve(model), node)
        picked = [k for k in channels.expand(cid) if k in valid_keys()]
    except Exception:  # noqa: BLE001 - 临时选择不该拖垮提交
        return _pin(resolve(model), node)
    return _pin(picked or resolve(model), node)


def target_of_keys(keys: Any) -> list[dict]:
    """执行端 key 列表 → 上传用的目标（只认启用端点，同 base 只留一份）。

    上传要打到「有可能被派到」的每一台，所以这里是**多台**语义；
    停用端点 / 没有 URL / 同一个 base 写了两遍都要在这里滤掉。
    """
    out: list[dict] = []
    seen: set[str] = set()
    for key in keys or []:
        pid, _, eid = str(key).partition(":")
        if not pid or not eid:
            continue
        try:
            pool = exec_pool.pool_for(pid)
        except Exception:  # noqa: BLE001 - 读不到池就当没绑，回落默认地址
            pool = None
        if pool is None:
            continue
        for endpoint in (pool.cfg.get("endpoints") or []):
            if str(endpoint.get("id")) != eid or endpoint.get("enabled", True) is False:
                continue
            if not str(endpoint.get("url") or ""):
                continue
            target = exec_pool.target_of(endpoint, pool.cfg, pid)
            base = str(target.get("base") or "").rstrip("/")
            if not base or base in seen:
                continue
            seen.add(base)
            out.append(target)
    return out


def enabled_keys() -> list[str]:
    """执行池里所有启用的 ComfyUI 端点（跨插件），顺序与插件注册表一致。"""
    out: list[str] = []
    for row in _plugins():
        pid = str(row.get("id") or "")
        if not pid:
            continue
        cfg, eps = _endpoints(pid)
        out.extend(key_of(pid, str(ep["id"])) for ep in eps)
    return out


def _note_fallback(cid: str, keys: list[str]) -> None:
    """显式渠道的节点全被停用时 ``channels.expand`` 会回落本机——留一条痕迹。

    回落本身是既有契约（宁可跑本机也不要整条链路断），但它**静默**：用户在 A
    渠道上点生成，任务跑到 B 渠道/本机的机器上，界面上没有任何迹象。这里把
    回落记进 diag，排查「明明选了云却打本机」时至少有一条线头。
    任何异常都不许影响选机。
    """
    try:
        ch = channels.find(channels.load(), cid) or {}
        if set(ch.get("nodes") or []) & channels.available_keys():
            return
        from . import diag
        diag.note("channel.fallback",
                  RuntimeError(f"渠道 {cid} 没有可用节点，已回落 {keys}"), detail=cid)
    except Exception:  # noqa: BLE001 - 记日志失败不能拖累任务
        pass


def _pin(keys: list[str], node_key: str, allowed: Any = None) -> list[str]:
    """把候选端点收成用户点名的那一台；钉子不在候选内就**原样返回**。

    画布级「只用一台（单发）」钉的是 ``<pid>:<endpoint_id>``。那台机器下线、被踢出
    渠道、端点换了 id 之后钉子就对不上 —— 这时宁可回到渠道原来的候选（自动分流），
    也不能让整张画布的节点一起报「执行端不存在」。

    ``keys`` 为空表示「不限端点」（交给执行池调度），这时改在 ``allowed``（全部启用
    的端点）里核对钉子；没给 ``allowed`` 就当无从核对，原样放行。
    """
    key = str(node_key or "").strip()
    if not key:
        return keys
    if key in list(keys or []) or (allowed is not None and key in list(allowed)):
        return [key]
    return keys


def channel_keys(channel_id: str = "", node_key: str = "") -> list[str]:
    """本次任务允许的执行端 key；**空列表 = 不限端点**（交给执行池调度）。

    画布节点/旧契约没有 model 可查，只能按渠道算。三条规则：

    * 显式渠道 → 该渠道展开出的端点（钉死，用户点名了就别乱跑）；
    * 跟随全局 → 全局默认渠道的端点；
    * 例外：全局默认还是内置「本机 ComfyUI」、而执行池里有多台机器时，返回空
      —— 老配置（从没建过渠道的多机池）本来就是池内负载均衡，钉到 `local_key()`
      的第一台等于把另外几台废掉。只有真的建了渠道才收窄。

    ``node_key`` 非空时再收成这一台（见 ``_pin``）：一条任务只发一台，不群发。
    """
    cid = str(channel_id or "").strip()
    node = str(node_key or "").strip()
    if cid:
        keys = [k for k in channels.expand(cid)]
        _note_fallback(cid, keys)
        return _pin(keys, node)
    try:
        default = str(channels.load().get("default") or "")
    except Exception:  # noqa: BLE001 - 渠道文件坏了按「没渠道」处理
        default = ""
    if default in ("", channels.LOCAL_ID) and len(enabled_keys()) > 1:
        return _pin([], node, enabled_keys())
    return _pin([k for k in channels.expand(default)], node)


def upload_targets_for_channel(channel_id: str = "", node_key: str = "") -> list[dict]:
    """按渠道取**素材上传**目标：画布那条链路没有 model，只能按渠道算。

    以前画布上传走的是「ComfyUI 设置」里的单机地址（没有这份配置时退回
    ``SIMPLE_COMFY_URL``），于是渠道里配着云端、上传照样打 127.0.0.1 ——
    本机没开 ComfyUI 就报 WinError 10061，看着像渠道没生效，其实是上传
    这一步根本不认渠道。

    「不限端点」（``channel_keys`` 返回空）时要把池里**每一台**都传一遍：
    提交时池子可能派给任意一台，少传一台就是「Invalid image file」。
    """
    keys = channel_keys(channel_id, node_key)
    return target_of_keys(keys or enabled_keys())


def upload_targets(model: dict, channel_id: str = "", node_key: str = "") -> list[dict]:
    """本次提交的**素材上传**要打到的全部候选执行端。

    素材上传发生在提交之前（``gen_api`` 组请求时就要把参考图传到 ComfyUI
    input），那时执行池还没选机。以前这一步走的是插件默认地址——
    一旦默认地址和执行端不是同一台（换过端口、加了渠道、多 URL 池），
    生图不带参考图照样成功，一编辑参考图就报「Invalid image file」，
    看起来像工作流坏了，实际是图传到了另一台机器。

    再往前只传第一台，多端点时执行池仍可能挑中另一台。现在把候选端全给出去，
    由 ``comfy.upload_multi_scope`` 逐台传一遍：上传幂等（同名覆盖、名字带
    时间戳+uuid 全局唯一），多传一次远比「任务派到没图的那台」便宜。
    """
    return target_of_keys(resolve_run(model, channel_id, node_key))


def upload_target(model: dict, channel_id: str = "", node_key: str = "") -> Optional[dict]:
    """单端版本：候选执行端的第一个（保留给只需要一台的场景与既有测试）。"""
    targets = upload_targets(model, channel_id, node_key)
    return targets[0] if targets else None
