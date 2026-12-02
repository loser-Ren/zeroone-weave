# -*- coding: utf-8 -*-
"""对外 HTTP 的公共守卫：把「踩过一次才知道」的判定收在一个地方。

这个模块只做纯函数，不发请求，方便单测逐条钉住。执行器（`model_protocol.py`）
与老适配器（`external_api.py`）都从这里取判定，避免两套写法各自长歪。

八条规矩，每条都对应一次真实翻车：

1. **HTTP 200 不等于成功。** 一堆中转站把限流、欠费、模型下线都塞进 200 的
   `{"error": {...}}`（或 `{"code": 40001, "msg": ...}`）里返回。只看状态码就会
   把失败当成功落盘，用户在任务中心看到「已完成」却没有产物。
2. **错误正文里会回显 Key。** 部分服务商的报错是
   `invalid api key: sk-abc...`，直接把请求头拼进了 message。抛错前必须脱敏。
3. **重定向会把凭据带去别人的域名。** `httpx` 默认跟随重定向时**会保留自定义头**，
   一个 302 就能把 `Authorization` 送到第三方。只有「无自定义头、无 query、无 body
   的 GET/HEAD」才允许跨源跳，其余一律拒绝；HTTPS 不许降级成 HTTP。
4. 异步任务取消后不得重新提交（执行器负责，见 `model_protocol` 注释）。
5. 目录刷新失败不能显示成成功（`provider_store.catalog_result` 负责）。
6. **余额查询失败不能显示 0。** `0` 是合法余额（余额真的用完了），
   失败必须返回 `None` 让前端显示「—」而不是「0 元」。
7. 同名型号不等于同一份合同：模型 id 必须带 provider 前缀（`provider_store` 负责）。
8. 上传缓存身份 = 内容指纹 + 连接身份 + 处理策略，三者任一变化就不能复用。
"""
from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import quote, quote_plus, urlsplit

# 这些头不许被静态配置覆盖：要么由运行时注入（Authorization），
# 要么由 httpx 自己算（Host/Content-Length），要么是安全边界（Origin/Cookie）。
FORBIDDEN_HEADERS = frozenset({
    "authorization", "proxy-authorization", "host", "origin", "referer",
    "cookie", "content-length", "connection", "transfer-encoding",
    "upgrade", "te", "trailer",
})

# 错误体里出现这些键就当失败，即使状态码是 200
ERROR_KEYS = ("error", "errors", "err", "fail_reason", "error_message")
# 有些服务商 200 + {"code": 40001}：code 非 0 且非 2xx 数字就算失败
CODE_KEYS = ("code", "errcode", "status_code", "error_code")
SUCCESS_CODES = (0, 200, "0", "200", "success", "ok", "SUCCESS", "OK")

SK_LIKE = re.compile(r"\b(?:sk|pk|rk|xoxb|ghp|glpat)[-_][A-Za-z0-9_\-]{8,}\b")
BEARER_LIKE = re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._\-]{12,}")


class GuardError(RuntimeError):
    """守卫判定为「不能继续」：message 直接给人看，必须写人话。"""


def scrub(text: Any, key: str = "") -> str:
    """脱敏：本次请求的 Key 做原文 / URL 编码 / 表单编码三重替换，再扫通用 Key 形态。

    为什么要三种编码：同一个 Key 可能出现在 `Authorization: Bearer sk-x`、
    `?api_key=sk%2Dx`（URL 编码）、`api_key=sk-x&...`（表单编码）三种位置，
    少一种就漏一种。通用形态（`sk-...`）兜住「别人家的 Key 也漏进来」的情况，
    与本次请求无关但同样不该出现在日志里。
    """
    out = str(text or "")
    raw = str(key or "").strip()
    if raw:
        for variant in {raw, quote(raw, safe=""), quote_plus(raw), quote(raw)}:
            if variant and variant in out:
                out = out.replace(variant, "***")
    out = BEARER_LIKE.sub(r"\1***", out)
    out = SK_LIKE.sub("***", out)
    return out


def _json_or_text(text: str, ctype: str = "") -> Any:
    """按内容判定而不是按 Content-Type：有些服务商把 json 标成 text/html。"""
    body = str(text or "").strip()
    if not body:
        return None
    if not body.startswith(("{", "[")):
        if "json" not in str(ctype or "").lower():
            return None
    try:
        return json.loads(body)
    except ValueError:
        return None


def body_error(text: str, ctype: str = "") -> str:
    """从响应体里认出「其实是错误」。认出就返回人话，认不出返回空串。

    只有这一层能在 200 的情况下把失败揪出来，所以宁可宽一点：
    多报一个「上游返回了错误体」也好过落盘标成功。
    """
    data = _json_or_text(text, ctype)
    if data is None:
        return ""
    if isinstance(data, list):
        return ""
    if not isinstance(data, dict):
        return ""
    for name in ERROR_KEYS:
        value = data.get(name)
        if isinstance(value, str) and value.strip():
            return value.strip()[:300]
        if isinstance(value, dict):
            inner = value.get("message") or value.get("msg") or value.get("detail")
            if isinstance(inner, str) and inner.strip():
                return inner.strip()[:300]
            return json.dumps(value, ensure_ascii=False)[:200]
        if isinstance(value, list) and value:
            return json.dumps(value, ensure_ascii=False)[:200]
    for name in CODE_KEYS:
        if name not in data:
            continue
        code = data.get(name)
        if code in SUCCESS_CODES:
            continue
        if isinstance(code, int) and 200 <= code < 300:
            continue
        msg = data.get("msg") or data.get("message") or data.get("detail") or ""
        detail = str(msg).strip()[:200]
        return f"上游返回 code={code}{('：' + detail) if detail else ''}"
    # 明确的业务失败标记
    for name in ("success", "ok", "succeeded"):
        if data.get(name) is False:
            msg = data.get("msg") or data.get("message") or data.get("detail") or ""
            return str(msg).strip()[:200] or "上游返回 success=false"
    return ""


def check_response(status: int, text: str, ctype: str = "", key: str = "") -> str:
    """统一判定：返回空串表示成功，否则返回脱敏后的人话原因。

    调用约定：拿到响应先过这里，非空就直接失败，不要再看业务字段——
    否则「200 + 错误体」会在业务字段解析那一步变成「找不到 task_id」，
    用户看到的是一句莫名其妙的话，而不是上游真正说的原因。
    """
    if status >= 400:
        hint = {
            400: "（请求参数被拒）",
            401: "（Key 不对或已失效）",
            403: "（Key 没有这个模型的权限）",
            404: "（地址或模型名不对）",
            413: "（请求体过大，多半是参考图太大）",
            429: "（限流或额度不足）",
            500: "（上游内部错误）",
            502: "（上游网关错误）",
            503: "（上游暂不可用）",
            504: "（上游网关超时）",
        }.get(status, "")
        detail = body_error(text, ctype) or str(text or "").strip()[:160]
        return scrub(f"{status}{hint}{detail}", key)
    return scrub(body_error(text, ctype), key)


def redirect_allowed(method: str, url_from: str, url_to: str, *,
                     has_custom_headers: bool, has_query: bool, has_body: bool,
                     key: str = "") -> str:
    """能否跟随这次重定向。返回空串表示允许，否则返回拒绝原因。

    规则（宁可错杀）：
      - 只允许 GET/HEAD；
      - 不许有自定义头（Authorization 就在里面）、不许有 query（token 常在 query）、
        不许有 body；
      - HTTPS 不许降级到 HTTP；
      - 满足以上仍然只允许**同源**跳转，跨源一律拒绝。
    """
    verb = str(method or "GET").upper()
    if verb not in ("GET", "HEAD"):
        return f"拒绝跟随重定向：{verb} 请求带 body 或凭据"
    if has_custom_headers:
        return "拒绝跟随重定向：请求带了自定义头（可能包含凭据）"
    if has_query:
        return "拒绝跟随重定向：URL 带 query（token 可能在其中）"
    if has_body:
        return "拒绝跟随重定向：请求带 body"
    try:
        a, b = urlsplit(str(url_from or "")), urlsplit(str(url_to or ""))
    except ValueError:
        return "拒绝跟随重定向：地址不合法"
    if a.scheme == "https" and b.scheme != "https":
        return "拒绝跟随重定向：不允许 HTTPS 降级到 HTTP"
    if (a.scheme, a.netloc.lower()) != (b.scheme, b.netloc.lower()):
        return f"拒绝跨源重定向：{a.netloc or '?'} → {b.netloc or '?'}"
    return ""


def balance_of(raw: Any, path: str) -> dict[str, Any]:
    """余额解析：成功 `{"value": 12.5, "verified": True}`，失败 `value=None`。

    **失败绝不返回 0。** `0` 是有效余额，前端要能区分「真的没钱了」和
    「这次没查到」——两者对用户的动作完全不同（前者去充值，后者重试/查 Key）。
    """
    text = str(path or "").strip()
    if not text:
        return {"value": None, "verified": False, "reason": "未配置余额字段"}
    value = _walk(raw, text)
    if value is None:
        return {"value": None, "verified": False, "reason": "响应里没有余额字段"}
    if isinstance(value, bool):
        return {"value": None, "verified": False, "reason": "余额字段不是数字"}
    try:
        return {"value": float(value), "verified": True, "reason": ""}
    except (TypeError, ValueError):
        return {"value": None, "verified": False, "reason": f"余额字段不是数字：{str(value)[:40]}"}


def _walk(data: Any, path: str) -> Any:
    """按 `a.b.c` / `a.b[].c` 取值。

    `b[]` 只是「b 是数组」的书写标记：取到 list 后，后续部分对每个元素逐项取，
    结果是 list。少了这一支，`data.results[].url` 这种最常见的产物路径会永远
    解析成 None——表现为「任务明明成功了，却说产物地址为空」。
    """
    cur = data
    for part in [p for p in str(path or "").split(".") if p]:
        key = part[:-2] if part.endswith("[]") else part
        if isinstance(cur, dict):
            cur = cur.get(key)
        elif isinstance(cur, list):
            if key.isdigit() and int(key) < len(cur):
                cur = cur[int(key)]
            else:
                cur = [x.get(key) if isinstance(x, dict) else None for x in cur]
        else:
            return None
    return cur


def upload_identity(content_digest: str, provider_id: str, policy_id: str,
                    ref_style: str = "") -> str:
    """上传缓存的身份串。三者任一变化就必须重新上传，不能复用旧 URL。

    踩过的坑：同一个文件先按「URL 形态」传给了 A 家，改成 base64 后仍命中缓存，
    结果 B 家收到一个它访问不到的 http 链接，报「图片打不开」。
    """
    return "|".join([str(content_digest or ""), str(provider_id or ""),
                     str(policy_id or ""), str(ref_style or "")])
