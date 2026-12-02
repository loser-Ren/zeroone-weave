# -*- coding: utf-8 -*-
"""模型执行协议 v2：一份声明，三段执行（submit / response / poll）。

为什么不再给每家写分支
----------------------
`external_api.py` 已经把「请求怎么拼、任务号在哪、产物在哪」做成了配置，但它把
模板和执行焊在一起，导致三件事一直没法做对：跨源路径没法拦、重试没法分级、
参数不支持时没法整字段省略。这一版把它们拆成**声明 + 校验 + 执行**三层：

  - ``validate()`` 在保存前就把「跑起来才会炸」的配置挡住（同源、禁头、密钥占位）；
  - ``render()`` 负责「缺变量就整字段省略」，一份模板同时适配「不支持某参数」的厂商；
  - ``submit()`` 一次不重试，``poll()`` 按状态码 + 退避重试，``run()`` 串起来。

三条硬约束（违反其一就不许保存，不是「警告」）：

1. **密钥只能运行时注入。** 协议文本里出现 ``{{apiKey}}`` / ``{{token}}`` 这类占位
   一律拒绝——它会被写进 json、被日志打出来、被复制到别人的配置里。凭据只从
   ``provider.auth`` 注入，编辑器连这个变量都不提供。
2. **路径只能同源。** ``pathMode: append`` 只能拼在 base 后面；``origin`` 允许
   绝对地址，但必须与 base 同源。否则一份配置就能把用户的 Key 发去任意域名。
3. **付费提交永不重试。** 超时后重发一次提交，可能生成两份、扣两次钱。只有
   ``poll`` 阶段可以重试（查询是幂等的）。

v1 → v2 是单向升级：老配置（``endpoint`` / ``method`` / ``response``）由 ``upgrade()``
自动补齐，执行器与编辑器只维护一套分支。
"""
from __future__ import annotations

import copy
import json
import re
import time
from typing import Any, Callable, Optional
from urllib.parse import urlencode, urljoin, urlsplit

import httpx

from . import http_guard, provider_policies

VERSION = 2
CONNECT_TIMEOUT = 10.0
READ_TIMEOUT = 120.0
POLL_TIMEOUT = 30.0

VALID_METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE")
VALID_MODES = ("sync", "async", "text")
VALID_PATH_MODES = ("append", "origin")
# 变量名里出现这些词，一律当成「想把密钥写进协议」——包含 authorization 是因为
# 有人会写 {"headers": {"Authorization": "{{authorization}}"}, ...} 来绕过检查。
SECRET_NAME_RE = re.compile(
    r"(?i)(api[_-]?key|apikey|secret|token|password|credential|bearer|authorization)")

# 渲染时「取不到值就整个字段不要」的哨兵。用一个私有对象而不是 None：
# None 是合法取值（用户可能真想发 null），不能让两者混淆。
OMIT = object()


class ProtocolError(ValueError):
    """协议配置不合法 / 执行失败：message 直接给人看。"""


# --------------------------------------------------------------------- 升级

def upgrade(protocol: Any) -> dict[str, Any]:
    """v1（扁平 endpoint/method/response）→ v2（三段）。已是 v2 则原样返回深拷贝。"""
    if not isinstance(protocol, dict):
        return {"version": VERSION}
    if int(protocol.get("version") or 0) >= VERSION:
        out = json.loads(json.dumps(protocol, ensure_ascii=False))
        out["version"] = VERSION
        return out
    response = protocol.get("response") or {}
    mode = str(response.get("mode") or "sync")
    out: dict[str, Any] = {
        "version": VERSION,
        "submit": {
            "method": str(protocol.get("method") or "POST").upper(),
            "path": str(protocol.get("endpoint") or ""),
            "pathMode": "append",
            "headers": {},
            "body": protocol.get("request") if isinstance(protocol.get("request"), dict) else {},
            "bodyMode": "json",
        },
        "response": {
            "mode": mode,
            "urls": str(response.get("urls") or ""),
            "taskId": str(response.get("task_id") or ""),
        },
    }
    if mode == "async":
        q = response.get("query") or {}
        out["poll"] = {
            "method": str(q.get("method") or "GET").upper(),
            "path": str(q.get("endpoint") or ""),
            "pathMode": "append",
        }
        status = response.get("status") or {}
        out["response"]["status"] = {
            "path": str(status.get("path") or "data.status"),
            "success": list(status.get("success") or ["succeeded", "success"]),
            "failed": list(status.get("failed") or ["failed", "error"]),
        }
    for key in ("usage_path", "error"):
        if response.get(key):
            out["response"]["usage" if key == "usage_path" else "error"] = response[key]
    return out


# --------------------------------------------------------------------- 校验

def _check_path(value: Any, path_mode: str, base: str, where: str) -> str:
    text = str(value or "").strip()
    if not text:
        raise ProtocolError(f"{where}.path 不能为空")
    if path_mode == "append":
        if "://" in text:
            raise ProtocolError(
                f"{where}.path 写了完整地址（{text[:40]}）。pathMode=append 时只写路径部分，"
                "要发去别的域名请改 pathMode=origin（仍需同源）")
        return text if text.startswith("/") else "/" + text
    # origin：允许绝对地址，但必须与 base 同源
    try:
        target, origin = urlsplit(text), urlsplit(str(base or ""))
    except ValueError as exc:
        raise ProtocolError(f"{where}.path 不是合法地址：{exc}") from None
    if target.scheme not in ("http", "https"):
        raise ProtocolError(f"{where}.path 必须是 http(s) 绝对地址")
    if not origin.netloc:
        raise ProtocolError(f"provider.base 还没填，无法校验 {where} 的同源")
    if (target.scheme, target.netloc.lower()) != (origin.scheme, origin.netloc.lower()):
        # 这条拦的是「把 Key 发去另一个域名」——中转站配置里最常见的抄错
        raise ProtocolError(
            f"{where}.path 与 base 不同源：{target.netloc} ≠ {origin.netloc}。"
            "要么改成同源地址，要么把 base 改成正确的厂商")
    return text


def _check_headers(headers: Any, where: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for key, value in (headers or {}).items():
        name = str(key or "").strip()
        if not name:
            continue
        low = name.lower()
        if low in http_guard.FORBIDDEN_HEADERS:
            raise ProtocolError(
                f"{where}.headers 不许写 {name}：它由运行时注入或由 httpx 计算，"
                "静态写死会被忽略（凭据请填在连接的 Key 里）")
        out[name] = str(value)
    return out


def _scan_secret_placeholders(node: Any, where: str) -> None:
    """扫模板里有没有把密钥当变量用。"""
    if isinstance(node, dict):
        for key, value in node.items():
            _scan_secret_placeholders(value, f"{where}.{key}")
        return
    if isinstance(node, list):
        for index, value in enumerate(node):
            _scan_secret_placeholders(value, f"{where}[{index}]")
        return
    if not isinstance(node, str):
        return
    for token in _placeholders(node):
        if SECRET_NAME_RE.search(token):
            raise ProtocolError(
                f"{where} 里出现了凭据占位 {{{{{token}}}}}：协议不许引用密钥，"
                "凭据只从连接的 Key 字段运行时注入")


def _placeholders(text: str) -> list[str]:
    out: list[str] = []
    index = 0
    raw = str(text or "")
    while True:
        start = raw.find("{{", index)
        if start < 0:
            return out
        end = raw.find("}}", start + 2)
        if end < 0:
            return out
        out.append(raw[start + 2:end].strip())
        index = end + 2


def _number(source: dict[str, Any], key: str, low: float, high: float,
            fallback: float) -> float:
    try:
        value = float(source.get(key, fallback))
    except (TypeError, ValueError):
        return fallback
    if value != value:  # NaN
        return fallback
    return max(low, min(high, value))


def validate(protocol: Any, base: str = "") -> dict[str, Any]:
    """把协议收敛成可执行形状；任何一条红线不满足就抛 ProtocolError。"""
    proto = upgrade(protocol)
    submit = proto.get("submit") if isinstance(proto.get("submit"), dict) else {}
    method = str(submit.get("method") or "POST").upper()
    if method not in VALID_METHODS:
        raise ProtocolError(f"submit.method 只能是 {'/'.join(VALID_METHODS)}")
    path_mode = str(submit.get("pathMode") or "append").lower()
    if path_mode not in VALID_PATH_MODES:
        raise ProtocolError("submit.pathMode 只能是 append 或 origin")
    body_mode = str(submit.get("bodyMode") or "json").lower()
    if body_mode not in ("json", "form"):
        raise ProtocolError("submit.bodyMode 只能是 json 或 form")
    submit_clean = {
        "method": method,
        "path": _check_path(submit.get("path"), path_mode, base, "submit"),
        "pathMode": path_mode,
        "headers": _check_headers(submit.get("headers"), "submit"),
        "body": submit.get("body") if isinstance(submit.get("body"), dict) else {},
        "bodyMode": body_mode,
    }

    response = proto.get("response") if isinstance(proto.get("response"), dict) else {}
    mode = str(response.get("mode") or "sync").lower()
    if mode not in VALID_MODES:
        raise ProtocolError("response.mode 只能是 sync / async / text")
    response_clean: dict[str, Any] = {
        "mode": mode,
        "urls": str(response.get("urls") or ""),
        "taskId": str(response.get("taskId") or ""),
        "text": str(response.get("text") or ""),
        "error": str(response.get("error") or ""),
        "usage": str(response.get("usage") or ""),
        "balance": str(response.get("balance") or ""),
    }
    if mode == "async":
        if not response_clean["taskId"]:
            raise ProtocolError("异步协议必须声明 response.taskId（任务号在响应里的路径）")
        status = response.get("status") if isinstance(response.get("status"), dict) else {}
        response_clean["status"] = {
            "path": str(status.get("path") or "data.status"),
            "success": [str(x) for x in (status.get("success") or ["succeeded", "success"])],
            "pending": [str(x) for x in (status.get("pending") or ["pending", "queued", "running", "processing"])],
            "failed": [str(x) for x in (status.get("failed") or ["failed", "error", "canceled"])],
        }
    elif mode == "sync" and not response_clean["urls"]:
        raise ProtocolError("同步协议必须声明 response.urls（产物地址在响应里的路径）")
    elif mode == "text":
        # 文本返回（对话 / 改写类）：产物就是正文，不需要 urls。
        # 只有这一种协议允许进对话，判定在 `provider_policies.chat_allowed`。
        if not response_clean["text"]:
            response_clean["text"] = "data.choices[0].message.content"

    poll_clean: dict[str, Any] = {}
    if mode == "async":
        poll = proto.get("poll") if isinstance(proto.get("poll"), dict) else {}
        poll_mode = str(poll.get("pathMode") or "append").lower()
        if poll_mode not in VALID_PATH_MODES:
            raise ProtocolError("poll.pathMode 只能是 append 或 origin")
        retry = poll.get("retryStatuses")
        statuses = [int(x) for x in (retry if isinstance(retry, list) else [429, 500, 502, 503, 504])
                    if str(x).isdigit()]
        poll_clean = {
            "method": str(poll.get("method") or "GET").upper(),
            "path": _check_path(poll.get("path") or "/tasks/{{task_id}}", poll_mode, base, "poll"),
            "pathMode": poll_mode,
            "headers": _check_headers(poll.get("headers"), "poll"),
            "interval": _number(poll, "interval", 0.5, 30.0, 3.0),
            "backoff": _number(poll, "backoff", 1.0, 3.0, 1.5),
            "maxInterval": _number(poll, "maxInterval", 1.0, 60.0, 15.0),
            "maxWait": _number(poll, "maxWait", 10.0, 7200.0, 600.0),
            "maxRetries": int(_number(poll, "maxRetries", 0, 10, 4)),
            "retryStatuses": statuses or [429, 500, 502, 503, 504],
        }
        if poll_clean["method"] not in VALID_METHODS:
            raise ProtocolError(f"poll.method 只能是 {'/'.join(VALID_METHODS)}")
        if "{{task_id}}" not in poll_clean["path"]:
            raise ProtocolError("poll.path 必须包含 {{task_id}}（否则每次都在查同一个固定地址）")

    _scan_secret_placeholders(submit_clean["body"], "submit.body")
    _scan_secret_placeholders(submit_clean["headers"], "submit.headers")
    _scan_secret_placeholders(submit_clean["path"], "submit.path")
    if poll_clean:
        _scan_secret_placeholders(poll_clean["path"], "poll.path")
        _scan_secret_placeholders(poll_clean["headers"], "poll.headers")

    return {"version": VERSION, "submit": submit_clean, "response": response_clean,
            "poll": poll_clean} if poll_clean else {
                "version": VERSION, "submit": submit_clean, "response": response_clean}


# --------------------------------------------------------------------- 渲染

def _lookup(ctx: dict[str, Any], path: str) -> Any:
    cur: Any = ctx
    for part in [p for p in str(path or "").split(".") if p]:
        if isinstance(cur, dict):
            cur = cur.get(part)
        elif isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
            cur = cur[int(part)]
        else:
            return None
    return cur


def _whole(text: str) -> Optional[str]:
    """整串只有一个占位符时返回变量名，否则 None。"""
    raw = str(text or "")
    if not raw.strip().startswith("{{") or not raw.strip().endswith("}}"):
        return None
    inner = _placeholders(raw)
    if len(inner) != 1:
        return None
    stripped = raw.strip()
    return inner[0] if stripped == "{{" + inner[0] + "}}" or stripped == "{{ " + inner[0] + " }}" else None


def render(node: Any, ctx: dict[str, Any]) -> Any:
    """按模板渲染。**任何占位符取不到值，整个字段省略**（返回 OMIT）。

    这就是「一份模板适配不支持某参数的厂商」的做法：厂商 A 没有 `duration`，
    用户不填，`{"duration": "{{params.duration}}"}` 整个键消失，A 收到的 body
    里根本没有该字段——比发 `null` 或 `0` 安全得多（严格校验的 API 会拒 null）。

    混合串同理：`"size": "{{params.width}}x{{params.height}}"` 在 height 缺失时
    **整段省略**，而不是拼成 `"1024x"`。后者会被厂商当成非法尺寸拒掉，报错信息
    还只指向 size 字段，用户根本想不到是自己没填 height。
    """
    if isinstance(node, dict):
        out: dict[str, Any] = {}
        for key, value in node.items():
            rendered = render(value, ctx)
            if rendered is OMIT:
                continue
            out[str(key)] = rendered
        return out
    if isinstance(node, list):
        items = []
        for value in node:
            rendered = render(value, ctx)
            if rendered is OMIT:
                continue
            items.append(rendered)
        # 空数组在很多接口里也不合法（"reference_images": [] 会被拒），一并省掉
        return items
    if not isinstance(node, str):
        return node
    tokens = _placeholders(node)
    for token in tokens:
        value = _lookup(ctx, token)
        if value is None or value == "":
            return OMIT
    whole = _whole(node)
    if whole is not None:
        value = _lookup(ctx, whole)
        if isinstance(value, (dict, list)):
            return json.dumps(value, ensure_ascii=False)
        return value
    out = node
    for token in tokens:
        value = _lookup(ctx, token)
        out = out.replace("{{" + token + "}}", str(value))
    return out


def _omitted_paths(node: Any, ctx: dict[str, Any], path: str = "") -> list[str]:
    """列出「因为取不到值，实际会被整段省略」的字段路径。

    **预览必须用真 `render()` 渲染**，不能另写一套"把省略标出来"的渲染：
    那样渲染出来的 body 里会出现 `"size": "⟨省略⟩"` 这种值，而生产时这个字段
    根本不存在。用户照着预览去核对字段，核对的是一个不存在的请求。
    所以这里只做「事后统计」：渲染照旧走生产函数，省略了什么单独列出来。
    """
    out: list[str] = []
    if isinstance(node, dict):
        for key, value in node.items():
            out.extend(_omitted_paths(value, ctx, f"{path}.{key}" if path else str(key)))
        return out
    if isinstance(node, list):
        for index, value in enumerate(node):
            out.extend(_omitted_paths(value, ctx, f"{path}[{index}]"))
        return out
    if not isinstance(node, str):
        return out
    whole = _whole(node)
    if whole is not None:
        value = _lookup(ctx, whole)
        if value is None or value == "":
            out.append(path)
        return out
    for token in _placeholders(node):
        value = _lookup(ctx, token)
        if value is None or value == "":
            out.append(path)
            break
    return out


# --------------------------------------------------------------------- 组装

def _join(base: str, path: str, path_mode: str) -> str:
    if path_mode == "origin":
        return str(path)
    base = str(base or "").rstrip("/")
    if not base:
        raise ProtocolError("provider.base 还没填")
    return base + str(path)


def _auth_headers(provider: dict[str, Any], key: str) -> dict[str, str]:
    auth = (provider or {}).get("auth") or {}
    mode = str(auth.get("mode") or "header").lower()
    if not key or mode == "none":
        return {}
    if mode == "header":
        header = str(auth.get("header") or "Authorization")
        return {header: str(auth.get("prefix") or "") + key}
    return {}


def _auth_query(provider: dict[str, Any], key: str) -> dict[str, str]:
    auth = (provider or {}).get("auth") or {}
    if not key or str(auth.get("mode") or "").lower() != "query":
        return {}
    return {str(auth.get("query") or "api_key"): key}


def build(provider: dict[str, Any], model: dict[str, Any], ctx: dict[str, Any],
          key: str = "") -> dict[str, Any]:
    """把协议渲染成一次可发的请求。不发网络，纯计算（预览与实际执行共用）。"""
    base = str((provider or {}).get("base") or "")
    proto = validate((model or {}).get("protocol") or {}, base)
    submit = proto["submit"]
    url = _join(base, submit["path"], submit["pathMode"])
    headers = dict(submit["headers"])
    headers.update(_auth_headers(provider, key))
    body = render(submit["body"], ctx)
    if body is OMIT:
        body = {}
    params: dict[str, str] = dict(_auth_query(provider, key))
    if submit["method"] == "GET":
        # GET 没有 body：渲染出来的字段一律转 query，否则用户填了也发不出去
        for k, v in (body or {}).items():
            params[str(k)] = json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else str(v)
        body = None
    mode = submit["bodyMode"]
    if body is not None and mode == "form":
        payload = body
        body = None
        return {"url": url, "method": submit["method"], "headers": headers,
                "params": params, "json": None, "data": _flatten_form(payload),
                "protocol": proto}
    return {"url": url, "method": submit["method"], "headers": headers,
            "params": params, "json": body, "data": None, "protocol": proto}


def _flatten_form(payload: Any) -> dict[str, str]:
    out: dict[str, str] = {}
    for key, value in (payload or {}).items():
        out[str(key)] = json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else str(value)
    return out


def preview(provider: dict[str, Any], model: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    """零网络本地试跑：不发请求，跑生产同一套渲染，让用户先看清楚要发什么。

    Key 固定显示成掩码——预览的用途是检查「地址对不对、字段有没有漏」，
    不是核对 Key。
    """
    row = dict(provider or {})
    key = "********"
    try:
        request = build(row, model, ctx, key)
    except ProtocolError as exc:
        return {"ok": False, "reason": str(exc)}
    proto = request.pop("protocol")
    url = request["url"] + (("?" + urlencode(request["params"])) if request.get("params") else "")
    body_src = (proto.get("submit") or {}).get("body") or {}
    omitted = _omitted_paths(body_src, ctx)
    return {
        "ok": True,
        # 与生产同源：body 直接用 build() 渲染好的那份，不二次加工
        "request": {"method": request["method"], "url": url,
                    "headers": request["headers"],
                    "json": request.get("json"),
                    "form": request.get("data")},
        "response": proto["response"],
        "poll": proto.get("poll") or {},
        "omitted": omitted,
        "notes": _preview_notes(proto, ctx, omitted),
    }


def _preview_notes(proto: dict[str, Any], ctx: dict[str, Any],
                   omitted: Optional[list[str]] = None) -> list[str]:
    notes: list[str] = []
    if proto["response"]["mode"] == "async":
        poll = proto.get("poll") or {}
        notes.append(f"异步：提交后每 {poll.get('interval')}s 查一次，"
                     f"退避 ×{poll.get('backoff')}，最多 {poll.get('maxWait')}s")
        notes.append("提交阶段不重试（避免重复扣费），只有查询阶段按状态码重试")
    else:
        notes.append("同步：提交即拿结果，失败不重试")
    if omitted:
        notes.append("以下字段因为变量没有值，实际不会发出去（不是发空值）："
                     + "、".join(omitted))
    missing = [k for k in ("prompt", "params") if _lookup(ctx, k) in (None, "")]
    if missing and not omitted:
        notes.append("以下变量这次没有值：" + "、".join(missing))
    return notes


# --------------------------------------------------------------------- 执行

def _client(url: str, timeout: float) -> httpx.Client:
    """回环地址绕开代理，其余按环境变量走。

    和 `agent_providers.openai_http` 同一口径：国内网络访问境外 API 基本都要代理，
    但 `127.0.0.1:11434` 这种本地服务被送去代理就会「连得上但永远没数据」。
    """
    host = ""
    try:
        host = (urlsplit(url).hostname or "").lower()
    except ValueError:
        host = ""
    loopback = host in ("127.0.0.1", "localhost", "::1", "0.0.0.0")
    return httpx.Client(timeout=httpx.Timeout(CONNECT_TIMEOUT, read=timeout),
                        trust_env=not loopback, follow_redirects=False)


def _transport_reason(exc: Exception) -> str:
    """把 httpx 的异常名翻成人话。

    `ProxyError` 尤其要先说清楚：这台机器常见 `HTTP_PROXY` 指向本地代理，
    代理挂了之后所有「测试连接」都会失败，现象看着像厂商地址填错了。
    提示里不写具体代理地址（它来自环境变量，不该出现在界面和日志里）。
    """
    name = type(exc).__name__
    if "proxy" in name.lower():
        return ("代理连接失败：本机设了 HTTP_PROXY / HTTPS_PROXY，但代理到不了这个地址。"
                "修好代理，或给目标域名配 NO_PROXY 后重试")
    message = str(exc).strip()
    return f"请求失败：{name}" + (f"（{message[:120]}）" if message else "")


def _send(request: dict[str, Any], timeout: float, key: str) -> tuple[int, str, str]:
    """发一次，返回 (status, text, content_type)。重定向在这里被判定，不交给 httpx。"""
    with _client(request["url"], timeout) as client:
        res = client.request(request["method"], request["url"],
                             params=request.get("params") or None,
                             json=request.get("json"),
                             data=request.get("data"),
                             headers=request["headers"])
        if res.is_redirect:
            target = urljoin(str(res.url), res.headers.get("location") or "")
            reason = http_guard.redirect_allowed(
                request["method"], str(res.url), target,
                has_custom_headers=bool(request["headers"]),
                has_query=bool(request.get("params")),
                has_body=bool(request.get("json") or request.get("data")),
                key=key)
            if reason:
                raise ProtocolError(reason)
            # 同源、GET/HEAD、无凭据无 query 无 body：可以跟一次
            follow = dict(request)
            follow["url"] = target
            with _client(target, timeout) as client2:
                res2 = client2.request(follow["method"], target, headers=follow["headers"])
                return res2.status_code, res2.text, res2.headers.get("content-type", "")
        return res.status_code, res.text, res.headers.get("content-type", "")


def _parse(text: str, key: str) -> Any:
    try:
        return json.loads(text) if text.strip() else {}
    except ValueError:
        raise ProtocolError(
            http_guard.scrub(f"上游返回的不是 JSON：{str(text)[:180]}", key)) from None


def submit(provider: dict[str, Any], model: dict[str, Any], ctx: dict[str, Any],
           key: str = "") -> dict[str, Any]:
    """提交一次。**失败不重试**——超时后重发可能生成两份、扣两次钱。"""
    request = build(provider, model, ctx, key)
    proto = request.pop("protocol")
    # 预览留痕：排「对方说参数不对」时，先看我们到底发了什么
    audit = {"method": request["method"], "url": request["url"],
             "headers": {k: http_guard.scrub(v, key) for k, v in request["headers"].items()},
             "body": http_guard.scrub(json.dumps(request.get("json") or request.get("data") or {},
                                                 ensure_ascii=False), key)[:1200]}
    try:
        status, text, ctype = _send(request, READ_TIMEOUT, key)
    except ProtocolError:
        raise
    except httpx.TimeoutException:
        raise ProtocolError(
            "提交超时（对方没在 120s 内响应）。**没有自动重试**：重发可能生成两份并重复扣费，"
            "请先到厂商后台确认有没有生成，再决定要不要手动重试") from None
    except httpx.ConnectError as exc:
        raise ProtocolError(http_guard.scrub(f"连不上 {request['url']}：{exc}", key)) from None
    except httpx.HTTPError as exc:
        raise ProtocolError(http_guard.scrub(_transport_reason(exc), key)) from None

    reason = http_guard.check_response(status, text, ctype, key)
    if reason:
        raise ProtocolError(reason)
    data = _parse(text, key)
    response = proto["response"]
    if response["mode"] == "text":
        value = http_guard._walk(data, response.get("text") or "")
        return {"mode": "text", "text": "" if value is None else str(value),
                "raw": data, "audit": audit, "usage": _usage(data, response),
                "protocol": proto}
    if response["mode"] == "sync":
        urls = _urls(data, response.get("urls") or "")
        if not urls:
            raise ProtocolError(
                f"响应里没找到产物地址（按 {response.get('urls')} 解析）。"
                "带上「本地预览」里看到的响应结构核对一下字段路径")
        return {"mode": "sync", "urls": urls, "raw": data, "audit": audit,
                "usage": _usage(data, response), "protocol": proto}
    task_id = http_guard._walk(data, response.get("taskId") or "")
    if task_id in (None, ""):
        raise ProtocolError(
            f"响应里没找到任务号（按 {response.get('taskId')} 解析）。"
            "如果对方是同步返回的，把 response.mode 改成 sync")
    return {"mode": "async", "task_id": str(task_id), "raw": data, "audit": audit,
            "usage": _usage(data, response), "protocol": proto}


def _urls(data: Any, path: str) -> list[str]:
    value = http_guard._walk(data, path) if path else None
    out: list[str] = []

    def eat(item: Any) -> None:
        if isinstance(item, str):
            if item.startswith(("http://", "https://")):
                out.append(item)
        elif isinstance(item, list):
            for child in item:
                eat(child)
        elif isinstance(item, dict):
            for child in item.values():
                eat(child)

    eat(value)
    return out


def _usage(data: Any, response: dict[str, Any]) -> dict[str, Any]:
    path = str(response.get("usage") or "")
    if not path:
        return {}
    value = http_guard._walk(data, path)
    return {"credits": value} if value is not None else {}


def poll(provider: dict[str, Any], model: dict[str, Any], task_id: str,
         proto: Optional[dict[str, Any]] = None, key: str = "") -> dict[str, Any]:
    """查一次状态。**一次**网络请求；重试与退避在 `run()` 里做，方便单测分开钉。"""
    base = str((provider or {}).get("base") or "")
    proto = proto or validate((model or {}).get("protocol") or {}, base)
    rule = proto.get("poll") or {}
    path = str(rule.get("path") or "").replace("{{task_id}}", str(task_id))
    url = _join(base, path, str(rule.get("pathMode") or "append"))
    headers = dict(rule.get("headers") or {})
    headers.update(_auth_headers(provider, key))
    request = {"url": url, "method": str(rule.get("method") or "GET"), "headers": headers,
               "params": _auth_query(provider, key), "json": None, "data": None}
    status, text, ctype = _send(request, POLL_TIMEOUT, key)
    response = proto["response"]
    retry = [int(x) for x in (rule.get("retryStatuses") or [])]
    if status in retry:
        return {"state": "retry", "status": status, "urls": [], "raw": None,
                "reason": http_guard.scrub(f"{status} 上游暂不可用", key)}
    reason = http_guard.check_response(status, text, ctype, key)
    if reason:
        return {"state": "failed", "status": status, "urls": [], "raw": None, "reason": reason}
    data = _parse(text, key)
    status_rule = response.get("status") or {}
    state = str(http_guard._walk(data, status_rule.get("path") or "data.status") or "").lower()
    success = [s.lower() for s in (status_rule.get("success") or [])]
    failed = [s.lower() for s in (status_rule.get("failed") or [])]
    urls = _urls(data, response.get("urls") or "")
    if state in failed:
        detail = http_guard.scrub(
            str(http_guard._walk(data, response.get("error") or "") or ""), key)
        return {"state": "failed", "status": status, "urls": [], "raw": data,
                "reason": detail[:200] or f"任务失败（状态 {state or '?'}）"}
    if state in success or (not success and urls):
        if not urls:
            return {"state": "failed", "status": status, "raw": data,
                    "reason": "任务显示成功，但产物地址为空（检查 response.urls 路径）"}
        return {"state": "finished", "status": status, "urls": urls, "raw": data,
                "usage": _usage(data, response)}
    return {"state": "running", "status": status, "urls": [], "raw": data,
            "message": state or "等待中"}


def run(provider: dict[str, Any], model: dict[str, Any], ctx: dict[str, Any], *,
        key: str = "", on_progress: Optional[Callable[[dict[str, Any]], None]] = None,
        should_stop: Optional[Callable[[], bool]] = None,
        sleep: Callable[[float], None] = time.sleep) -> dict[str, Any]:
    """提交 + 轮询到完成。`should_stop` 命中时**只停止轮询，不重新提交**。

    取消语义（踩过的坑）：取消后如果图省事重新提交一次，用户会看到同一个任务
    生成两遍、扣两次费。取消只代表「不再等」，任务身份始终保留，用户可以随时
    再用原 task_id 续查。
    """
    started = time.time()
    handle = submit(provider, model, ctx, key)
    if handle["mode"] == "sync":
        return handle
    proto = handle["protocol"]
    rule = proto.get("poll") or {}
    interval = float(rule.get("interval") or 3.0)
    backoff = float(rule.get("backoff") or 1.5)
    max_interval = float(rule.get("maxInterval") or 15.0)
    max_wait = float(rule.get("maxWait") or 600.0)
    max_retry = int(rule.get("maxRetries") or 0)
    retries = 0
    last = "已提交，等待对方受理"
    while True:
        if should_stop and should_stop():
            return {"mode": "async", "task_id": handle["task_id"], "state": "canceled",
                    "urls": [], "elapsed": int(time.time() - started),
                    "message": "已取消等待（任务没有重新提交，可凭 task_id 续查）"}
        elapsed = time.time() - started
        if elapsed > max_wait:
            return {"mode": "async", "task_id": handle["task_id"], "state": "timeout",
                    "urls": [], "elapsed": int(elapsed),
                    "message": f"等待超过 {int(max_wait)}s，任务可能还在对方队列里，"
                               "可凭 task_id 续查"}
        sleep(interval)
        try:
            result = poll(provider, model, handle["task_id"], proto, key)
        except ProtocolError as exc:
            result = {"state": "retry", "reason": str(exc)}
        except httpx.HTTPError as exc:
            result = {"state": "retry", "reason": http_guard.scrub(f"查询失败：{exc}", key)}
        if result["state"] == "retry":
            retries += 1
            if retries > max_retry:
                return {"mode": "async", "task_id": handle["task_id"], "state": "failed",
                        "urls": [], "elapsed": int(time.time() - started),
                        "message": f"连续 {retries} 次查询失败：{result.get('reason') or '上游不可用'}"}
            interval = min(max_interval, interval * backoff)
            last = f"{result.get('reason') or '上游暂不可用'}，{int(interval)}s 后重试"
            if on_progress:
                on_progress({"state": "running", "text": last,
                             "elapsed": int(time.time() - started)})
            continue
        if result["state"] == "finished":
            return {"mode": "async", "task_id": handle["task_id"], "state": "finished",
                    "urls": result["urls"], "raw": result.get("raw"),
                    "usage": result.get("usage") or {},
                    "elapsed": int(time.time() - started), "protocol": proto}
        if result["state"] == "failed":
            return {"mode": "async", "task_id": handle["task_id"], "state": "failed",
                    "urls": [], "elapsed": int(time.time() - started),
                    "message": result.get("reason") or "任务失败"}
        last = result.get("message") or last
        if on_progress:
            on_progress({"state": "running", "text": f"第三方生成中 · {last}",
                         "elapsed": int(time.time() - started)})


def probe(provider: dict[str, Any], path: str = "/models", method: str = "GET",
          key: str = "") -> dict[str, Any]:
    """连通性自检 / 拉目录：打一次只读端点，把结论翻成人话。

    刻意只做 GET：`/models` 这类端点不会扣费，也不会生成东西。要「测试对话」
    就传 path=/chat/completions 并自己给 body——那是另一件事，不在通用探测里做，
    免得有人在设置页点一下「测试」就被扣了钱。
    """
    base = str((provider or {}).get("base") or "").rstrip("/")
    if not base:
        return {"ok": False, "reason": "还没填 API 地址"}
    url = base + ("/" + str(path or "/models").lstrip("/"))
    headers = dict((_provider_static_headers(provider)))
    headers.update(_auth_headers(provider, key))
    request = {"url": url, "method": str(method or "GET").upper(), "headers": headers,
               "params": _auth_query(provider, key), "json": None, "data": None}
    started = time.time()
    try:
        status, text, ctype = _send(request, POLL_TIMEOUT, key)
    except ProtocolError as exc:
        return {"ok": False, "reason": str(exc)}
    except httpx.TimeoutException:
        return {"ok": False, "reason": "连接超时（30s）"}
    except httpx.ConnectError as exc:
        return {"ok": False, "reason": http_guard.scrub(f"连不上地址：{exc}", key)}
    except httpx.HTTPError as exc:
        return {"ok": False, "reason": http_guard.scrub(_transport_reason(exc), key)}
    latency = int((time.time() - started) * 1000)
    reason = http_guard.check_response(status, text, ctype, key)
    if reason:
        return {"ok": False, "status": status, "latency_ms": latency, "reason": reason}
    try:
        data = json.loads(text) if text.strip() else {}
    except ValueError:
        data = None
    return {"ok": True, "status": status, "latency_ms": latency, "raw": data,
            "models": _model_ids(data), "meta": model_meta(data)}


def _provider_static_headers(provider: dict[str, Any]) -> dict[str, str]:
    out: dict[str, str] = {}
    for name, value in ((provider or {}).get("headers") or {}).items():
        if str(name or "").strip().lower() in http_guard.FORBIDDEN_HEADERS:
            continue
        out[str(name)] = str(value)
    return out


def _model_ids(data: Any) -> list[str]:
    """从常见的目录响应里抽模型名（OpenAI 的 data[].id，或 results/items 同形）。"""
    if not isinstance(data, (dict, list)):
        return []
    rows = data if isinstance(data, list) else None
    if rows is None:
        for key in ("data", "models", "items", "results"):
            if isinstance(data.get(key), list):
                rows = data[key]
                break
    out: list[str] = []
    for row in rows or []:
        if isinstance(row, str):
            name = row
        elif isinstance(row, dict):
            name = str(row.get("id") or row.get("name") or row.get("model") or "")
        else:
            continue
        name = name.strip()
        if name and name not in out:
            out.append(name)
    return out


# 各家目录响应里「窗口 / 输出上限」的字段名。OpenRouter 放在 top_provider 里，
# vLLM 叫 max_model_len，Mistral 叫 max_context_length —— 各家都不统一，
# 所以按名字逐个试，而不是只认 context_length 一个。
_CONTEXT_KEYS = ("context_length", "context_window", "max_context_length",
                 "max_model_len", "max_input_tokens", "input_token_limit",
                 "context_size", "n_ctx")
_OUTPUT_KEYS = ("max_output_tokens", "max_completion_tokens", "max_output")


def _meta_of_row(row: dict[str, Any]) -> dict[str, int]:
    """从一条目录记录里抽 {context_window, max_output}，抽不到就不放键。"""
    out: dict[str, int] = {}

    def _pick(bag: dict[str, Any], keys: tuple[str, ...]) -> int:
        for key in keys:
            try:
                value = int(float(bag.get(key) or 0))
            except (TypeError, ValueError):
                continue
            if value > 0:
                return value
        return 0

    nested = [row]
    for key in ("top_provider", "limits", "capabilities"):
        if isinstance(row.get(key), dict):
            nested.append(row[key])
    for bag in nested:
        if "context_window" not in out:
            value = _pick(bag, _CONTEXT_KEYS)
            if value:
                out["context_window"] = value
        if "max_output" not in out:
            value = _pick(bag, _OUTPUT_KEYS)
            if value:
                out["max_output"] = value
    return out


def model_meta(data: Any) -> dict[str, dict[str, int]]:
    """目录响应 → ``{型号名: {context_window, max_output}}``。

    为什么要抽：助手预算是按窗口算的（`agent_context`）。上游肯给窗口就别再按
    模型名猜——改名发布、自建网关的模型名猜不出来，只能保守按 32K 估，等于把
    一个 128K 的模型当 32K 用。抽到的值随目录一起落盘，采纳型号时写进模型行。
    """
    if not isinstance(data, (dict, list)):
        return {}
    rows = data if isinstance(data, list) else None
    if rows is None:
        for key in ("data", "models", "items", "results"):
            if isinstance(data.get(key), list):
                rows = data[key]
                break
    out: dict[str, dict[str, int]] = {}
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        name = str(row.get("id") or row.get("name") or row.get("model") or "").strip()
        if not name:
            continue
        info = _meta_of_row(row)
        if info:
            out.setdefault(name, {}).update(info)
    return out


def presets() -> dict[str, dict[str, Any]]:
    """协议草稿：只放真跑通过的几种，别塞一堆没验证的模板。"""
    return {
        "openai-chat": validate({
            "version": VERSION,
            "submit": {"method": "POST", "path": "/chat/completions", "pathMode": "append",
                       "headers": {}, "bodyMode": "json",
                       "body": {"model": "{{params.model}}",
                                "messages": "{{params.messages}}",
                                "stream": False}},
            "response": {"mode": "text", "text": "data.choices[0].message.content"},
        }),
        "rest-async": validate({
            "version": VERSION,
            "submit": {"method": "POST", "path": "/v1/generate", "pathMode": "append",
                       "headers": {}, "bodyMode": "json",
                       "body": {"prompt": "{{prompt}}",
                                "size": "{{params.width}}x{{params.height}}"}},
            "response": {"mode": "async", "taskId": "data.task_id",
                         "urls": "data.results[].url",
                         "status": {"path": "data.status",
                                    "success": ["succeeded"], "failed": ["failed"]},
                         "usage": "data.usage.credits"},
            "poll": {"method": "GET", "path": "/v1/tasks/{{task_id}}", "pathMode": "append"},
        }),
        "rest-sync": validate({
            "version": VERSION,
            "submit": {"method": "POST", "path": "/v1/images", "pathMode": "append",
                       "headers": {}, "bodyMode": "json",
                       "body": {"prompt": "{{prompt}}", "n": 1}},
            "response": {"mode": "sync", "urls": "data[].url"},
        }),
    }


# ---------------------------------------------------------------- A2A Fans 生图契约
#
# 2026-11-18 事故：a2afans 的连接在「模型接入」里 policy_id=openai-compatible
# （它的目录接口 /models 确实是 OpenAI 风格），一键添加就按 openai-chat 草稿写成
# /chat/completions —— 上游压根没这个端点，生成全 404。真相以官方 Skill 文档
# v1.0.0 与 GET /api/v1/images/models 为准：生图走 /images/generations?mode=async
# 提交，再轮询 /images/tasks/{task_id} 取 data[].url。
# 这里按 provider.base 的厂商域名纠正策略分流；别家厂商仍走原来的策略草稿。

# 上游文档给出的推荐尺寸：8 种比例 × 1K/2K/4K，全部是 16 的倍数、比例 1:3~3:1。
_A2A_SIZES: dict[str, dict[str, str]] = {
    "21:9": {"aspect_label": "21:9 · 超宽", "1K": "1456x624", "2K": "3024x1296", "4K": "3808x1632"},
    "16:9": {"aspect_label": "16:9 · 横屏", "1K": "1536x864", "2K": "2560x1440", "4K": "3840x2160"},
    "3:2":  {"aspect_label": "3:2 · 摄影", "1K": "1536x1024", "2K": "2496x1664", "4K": "3504x2336"},
    "4:3":  {"aspect_label": "4:3 · 方屏", "1K": "1344x1008", "2K": "2304x1728", "4K": "3264x2448"},
    "1:1":  {"aspect_label": "1:1 · 正方形", "1K": "1024x1024", "2K": "2048x2048", "4K": "2880x2880"},
    "3:4":  {"aspect_label": "3:4 · 竖幅", "1K": "1008x1344", "2K": "1728x2304", "4K": "2448x3264"},
    "2:3":  {"aspect_label": "2:3 · 竖幅", "1K": "1024x1536", "2K": "1664x2496", "4K": "2336x3504"},
    "9:16": {"aspect_label": "9:16 · 手机竖屏", "1K": "864x1536", "2K": "1440x2560", "4K": "2160x3840"},
}

# GET /api/v1/images/models 实测能力。未知型号走下面的保守默认值，不摆不支持的档。
_A2A_CAPS: dict[str, dict[str, list[str]]] = {
    "Image 2":                    {"tiers": ["1K", "2K", "4K"], "quality": ["auto", "low", "medium", "high"]},
    "Image 2.5 Sunburst":         {"tiers": ["1K", "2K", "4K"], "quality": ["auto", "low", "medium", "high", "xhigh", "max"]},
    "Image 2.6 Sunburst":         {"tiers": ["1K", "2K", "4K"], "quality": ["high", "max"]},
    "Image-2.5-Sunburst-原生API": {"tiers": ["4K"], "quality": ["auto", "low", "medium", "high", "xhigh", "max"]},
    "Image-2.6-Sunburst-原生API": {"tiers": ["1K", "2K", "4K"], "quality": ["auto", "low", "medium", "high", "xhigh", "max"]},
}


def is_a2a_fans_base(base: Any) -> bool:
    """这条连接是不是 A2A Fans 官方 OpenAPI（按 host，不按用户填的 label）。"""
    host = (urlsplit(str(base or "")).hostname or "").lower()
    return host == "a2afans.cn" or host.endswith(".a2afans.cn")


def a2a_image_contract(model_name: str) -> dict[str, Any]:
    """A2A Fans 生图型号的可跑契约：真实端点 + 异步轮询 + 分辨率/画质/张数参数。

    与「模型接入」页手填的协议完全同构，采纳后不需要用户再改一个字。分辨率走
    `resolution` 虚拟参数：外部 provider 的 resolution 在 gen_api.submit 里原样透传，
    前端凭 aspect_value / tier 渲成「比例 + 清晰度」双下拉，提交时写成上游的 size。
    """
    caps = _A2A_CAPS.get(str(model_name)) or {
        "tiers": ["1K", "2K", "4K"], "quality": ["auto", "low", "medium", "high"]}
    tiers = caps["tiers"]

    options: list[dict[str, Any]] = []
    for aspect, row in _A2A_SIZES.items():
        for tier in tiers:
            width, height = (int(part) for part in row[tier].split("x"))
            mp = round(width * height / 1_000_000, 2)
            options.append({
                "value": row[tier],
                "label": f"{width}×{height} · {aspect} · {mp}MP · {tier}",
                "aspect_value": aspect,
                "aspect_label": row["aspect_label"],
                "mp": mp,
                "mp_label": f"{mp}MP",
                "pixels": f"{width}×{height}",
                "tier": tier,
            })
    # 每个比例里最接近 1MP 的那档为推荐档：选了比例不该静默落到最贵的 4K。
    for aspect in _A2A_SIZES:
        group = [item for item in options if item["aspect_value"] == aspect]
        if group:
            min(group, key=lambda item: abs(item["mp"] - 1.0))["standard"] = True
    # 默认 1:1；型号只支持 4K 时也要落在正方形，而不是第一项的超宽幅。
    default_size = "1024x1024" if "1K" in tiers else next(
        item["value"] for item in options if item["aspect_value"] == "1:1")

    return {
        "protocol": {
            "version": VERSION,
            "submit": {
                "method": "POST",
                "path": "/images/generations?mode=async",
                "pathMode": "append",
                "headers": {},
                "bodyMode": "json",
                "body": {
                    "model": model_name,
                    "prompt": "{{prompt}}",
                    "size": "{{params.resolution}}",
                    "quality": "{{params.quality}}",
                    "n": "{{params.n}}",
                    "response_format": "url",
                },
            },
            "response": {
                "mode": "async",
                "taskId": "task_id",
                "urls": "data[].url",
                "status": {"path": "status", "success": ["succeeded"],
                           "pending": ["queued", "running", "processing"],
                           "failed": ["failed", "error", "canceled"]},
                "error": "error.message",
                "usage": "agt_cost",
            },
            "poll": {
                "method": "GET",
                "path": "/images/tasks/{{task_id}}",
                "pathMode": "append",
                "interval": 3,
                "backoff": 1.2,
                "maxInterval": 10,
                "maxWait": 900,
                "maxRetries": 8,
                "retryStatuses": [429, 500, 502, 503, 504],
            },
        },
        "params": {
            "prompt": {"label": "提示词", "type": "text", "default": ""},
            "resolution": {
                "label": "画面尺寸", "type": "select", "default": default_size,
                "hint": "1K / 2K / 4K 是上游计费档位；宽高均为 16 的倍数",
                "options": options,
            },
            "quality": {
                "label": "画质", "type": "select", "default": caps["quality"][0],
                "options": caps["quality"], "hint": "该型号实际支持的画质档",
            },
            "n": {
                "label": "出图张数", "type": "select", "default": 1,
                "options": [1, 2, 3, 4, 5], "hint": "按张数计费，最多 5 张",
            },
        },
    }


def starter_contract(policy_id: str, model_name: str,
                     provider: Any = None) -> dict[str, Any]:
    """给「目录采纳 / 向导登记」的型号一份能跑起来的最小契约：protocol + params。

    为什么必须有这个函数：以前采纳目录只写 id / 分类（`capability.declare`），
    protocol 和 params 都是空。于是应用库显示「0 参数」、详情页没有提示词框，
    一点运行就在 `build() -> validate({})` 处报「submit.path 不能为空」——
    登记进来的模型全是跑不起来的空壳（2026-11-16 a2afans 五个型号踩到）。

    这里按连接的策略取默认协议草稿，做两件预设没做的事：
      1. 把 `{{params.model}}` 烤成厂商目录里的真实型号名——上游不认我们的 id；
      2. 声明一个 `prompt` 参数，应用页才会渲染提示词框；openai-chat 草稿的
         `messages` 占位符换成用 `{{prompt}}` 的正文，否则提示词框填了也发不出去。

    2026-11-18 补：策略不能代表厂商的全部端点。A2A Fans 的目录接口是 OpenAI
    风格，但生图端点是 /images/generations；传进 provider（或它的 base）后按域名
    纠正分流，避免一键添加把已修好的生图模型再写回 /chat/completions。
    """
    provider_base = provider if isinstance(provider, str) else (
        (provider or {}).get("base") if isinstance(provider, dict) else "")
    if is_a2a_fans_base(provider_base):
        return a2a_image_contract(model_name)
    preset_name = str(((provider_policies.get(policy_id).get("protocol") or {})
                       .get("default") or ""))
    preset = presets().get(preset_name)
    if not preset:
        return {"protocol": {}, "params": {}}
    proto = copy.deepcopy(preset)
    body = ((proto.get("submit") or {}).get("body") or {})
    if isinstance(body, dict):
        for key, value in list(body.items()):
            if value == "{{params.model}}":
                body[key] = model_name
            elif value == "{{params.messages}}":
                # 目录型号是文生图/文生视频：提示词就是一条 user 消息。
                # 留着 {{params.messages}} 会因为没有这个参数被整段省略，请求体里
                # 只剩 model + stream，上游拿到空 messages 直接 400。
                body[key] = [{"role": "user", "content": "{{prompt}}"}]
    return {
        "protocol": proto,
        "params": {"prompt": {"label": "提示词", "type": "text", "default": ""}},
    }
