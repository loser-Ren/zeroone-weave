# -*- coding: utf-8 -*-
"""通用外部 REST 模型适配器：让外部 API 模型与本地 ComfyUI / 云端一样走统一任务表。

与协议 v2（模型接入）的区别
------------------------------
协议 v2 要用户按厂商文档写三段声明；这里把「请求怎么拼、任务号在哪、
结果 URL 在哪、状态怎么判」全部做成配置，用户注册一个外部 API 模型即可接入，不用改代码。

配置落 `data/external_models.json`（服务端单一事实源，key 不落明文，只写 env 名）：
{
  "providers": [
    {"id": "foo", "label": "Foo 云", "base": "https://api.foo.com",
     "auth_env": "FOO_API_KEY", "auth_header": "Authorization", "auth_prefix": "Bearer "}
  ],
  "models": [
    {"id": "foo/t2i", "provider": "foo", "label": "Foo 文生图",
     "capability": "image", "endpoint": "/v1/images", "method": "POST",
     "billing": "credits", "credit_hint": "约 2 积分/张",
     "request": {"prompt": "{{prompt}}", "size": "{{params.width}}x{{params.height}}"},
     "response": {"mode": "sync", "urls": "data.images[].url"},
     ... 或 {"mode": "async", "task_id": "data.task_id",
             "query": {"endpoint": "/v1/tasks/{{task_id}}", "method": "GET"},
             "status": {"path": "data.status", "success": ["succeeded"], "failed": ["failed"]},
             "urls": "data.results[].url"}}
  ]
}

设计取舍：
  - 只做「提交 → 轮询 → 下载产物」这条最小闭环，产物立刻落 assets/output（外链会失效）；
  - 不做账户/扣费系统：billing 只是展示元数据，运行时消耗从响应里抽出来回显；
  - 所有网络错误翻成中文，绝不把英文堆栈/错误码原样抛给前端。
"""
from __future__ import annotations

import base64
import json
import os
import re
import time
from pathlib import Path
from typing import Any, Optional

import httpx

from . import capability as capability_mod
from . import config, diag, media

def _file() -> Path:
    # 每次取 config（测试会临时改 DATA_DIR / EXTERNAL_MODELS_FILE）
    return config.EXTERNAL_MODELS_FILE
TIMEOUT = 30
POLL = 3
DEADLINE = 600


class ExternalError(RuntimeError):
    pass


# ---------------------------------------------------------------- 配置读取

def _load() -> dict:
    try:
        if not _file().is_file():
            return {"providers": [], "models": []}
        raw = json.loads(_file().read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        diag.note("external_api.read", exc, str(_file()))
        return {"providers": [], "models": []}
    if not isinstance(raw, dict):
        return {"providers": [], "models": []}
    return {"providers": raw.get("providers") if isinstance(raw.get("providers"), list) else [],
            "models": raw.get("models") if isinstance(raw.get("models"), list) else []}


def _atomic_write(raw: dict) -> None:
    path = _file()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = __import__("tempfile").mkstemp(dir=str(path.parent), suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(raw, handle, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def providers() -> list[dict]:
    rows = []
    for item in _load()["providers"]:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        row = dict(item)
        # key 只回显「配没配」，绝不回显值
        env_name = str(row.pop("auth_env", "") or "")
        secret = str(row.pop("auth_secret", "") or "")  # 引用名不回显，更不回显内容
        row["api_key_env"] = env_name
        if env_name:
            row["configured"] = bool(os.getenv(env_name))
        else:
            row["configured"] = bool(secret) and _secret_file(str(row.get("id") or "")).is_file()
        rows.append(row)
    return rows


def models() -> list[dict]:
    """把注册的模型转成 gen_catalog 目录条目（统一字段，前端无需知道来源）。"""
    out = []
    for item in _load()["models"]:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        mid = str(item["id"])
        provider = str(item.get("provider") or "external")
        capability = str(item.get("capability") or "image").lower()
        out.append({
            "id": mid,
            "provider": provider,
            "kind": _kind_of(capability),
            "label": str(item.get("label") or mid),
            "note": str(item.get("description") or "外部 API 模型"),
            "mode": capability if capability in ("image", "video", "audio", "text") else "image",
            "params": item.get("params") or {},
            "inputs": item.get("inputs") or {},
            "capabilities": _caps_out(item, capability),
            "pinned": {"rev": "external", "source": "external"},
            # 统一元数据：分类 / 来源 / 计费
            "capability": capability,
            "source_kind": "external",
            "billing": str(item.get("billing") or "unknown"),
            "credit_hint": str(item.get("credit_hint") or ""),
            "provider_label": str((provider_of(provider) or {}).get("label") or provider),
            "endpoint": str(item.get("endpoint") or ""),
            "tags": item.get("tags") or [],
            "enabled": item.get("enabled") is not False,
        })
        capability_mod.attach(out[-1])
    return out


def _caps_out(item: dict[str, Any], capability: str) -> dict[str, Any]:
    """能力声明合并：用户写在模型里的 `ops / roles / limits` 不许被内部标记冲掉。

    与 `provider_store._caps_out` 同口径——两张表都是目录的来源，
    任何一处重建都会让「填了能力却没生效」，而且两边表现还不一样。
    """
    declared = item.get("capabilities") if isinstance(item.get("capabilities"), dict) else {}
    out: dict[str, Any] = {"external": True, "multimodal": capability == "multimodal"}
    out.update(declared)
    out.setdefault("multimodal", capability == "multimodal")
    return out


def _kind_of(capability: str) -> str:
    return {"image": "image", "video": "video-generic", "audio": "audio",
            "text": "text", "multimodal": "image"}.get(capability, "image")


def model_of(model_id: str) -> Optional[dict]:
    for item in _load()["models"]:
        if isinstance(item, dict) and str(item.get("id") or "") == model_id:
            return item
    return None


def provider_of(provider_id: str) -> Optional[dict]:
    for item in _load()["providers"]:
        if isinstance(item, dict) and str(item.get("id") or "") == provider_id:
            return item
    return None


# ---------------------------------------------------------------- 登记 / 校验

VALID_CAPABILITIES = {"image", "video", "text", "audio", "multimodal"}
VALID_BILLING = {"free", "credits", "unknown"}
VALID_METHODS = {"GET", "POST", "PUT"}


def validate(raw: Any) -> dict:
    """登记/更新前的契约校验：写错一处就给能照着改的中文提示，不让坏配置静默落盘。"""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ExternalError(f"配置不是合法 JSON：{exc}") from exc
    if not isinstance(raw, dict):
        raise ExternalError("配置必须是对象")
    if "model" in raw:
        # 单模型登记（前端弹窗用）
        model = raw.get("model")
        if not isinstance(model, dict):
            raise ExternalError("model 必须是对象")
        _validate_model(model)
        return {"kind": "model", "model": model}
    if "provider" in raw:
        provider = raw.get("provider")
        if not isinstance(provider, dict):
            raise ExternalError("provider 必须是对象")
        _validate_provider(provider)
        return {"kind": "provider", "provider": provider}
    raise ExternalError("配置里要有 model 或 provider")


def _validate_provider(p: dict) -> None:
    if not str(p.get("id") or "").strip():
        raise ExternalError("provider 缺 id")
    if not str(p.get("base") or "").startswith(("http://", "https://")):
        raise ExternalError("provider.base 必须是 http(s) 地址")


def _validate_model(m: dict) -> None:
    if not str(m.get("id") or "").strip():
        raise ExternalError("模型缺 id")
    if not str(m.get("provider") or "").strip():
        raise ExternalError("模型缺 provider")
    if str(m.get("capability") or "image") not in VALID_CAPABILITIES:
        raise ExternalError("capability 只能是 image / video / text / audio / multimodal")
    if str(m.get("billing") or "unknown") not in VALID_BILLING:
        raise ExternalError("billing 只能是 free / credits / unknown")
    if not str(m.get("endpoint") or "").strip():
        raise ExternalError("模型缺 endpoint")
    method = str(m.get("method") or "POST").upper()
    if method not in VALID_METHODS:
        raise ExternalError("method 只能是 GET / POST / PUT")
    m["method"] = method
    # 素材形态：这条渠道要 URL 还是要 base64（auto = 有公网基址发 URL，否则内联）
    style = str(m.get("ref_style") or "auto").strip().lower()
    if style not in REF_STYLES:
        raise ExternalError("ref_style 只能是 auto / url / b64 / name")
    m["ref_style"] = style
    response = m.get("response")
    if not isinstance(response, dict) or str(response.get("mode") or "sync") not in ("sync", "async"):
        raise ExternalError("response.mode 只能是 sync / async")
    if not str(response.get("urls") or "").strip():
        raise ExternalError("response.urls 要写产物 URL 的提取路径")


def _secret_file(pid: str) -> Path:
    """密钥文件：<运行数据>/external_secrets/<provider>.key（0600，data/ 不入库）。"""
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", str(pid or "provider"))[:40] or "provider"
    return _file().parent / "external_secrets" / (safe + ".key")


def _absorb_secret(item: dict) -> dict:
    """provider.auth_key 三种形态（渐进式披露的落盘口径）：

    - ``env:FOO_KEY``：只记变量名，值仍在环境里（原行为）；
    - 明文 ``sk-xxxx``：写进运行数据目录的密钥文件（0600），配置里只留文件名引用；
    - 空：不动。任何形态都不回显、不进配置 JSON 明文（R14）。
    """
    raw = str(item.pop("auth_key", "") or "").strip()
    if not raw:
        return item
    if raw.lower().startswith("env:"):
        item["auth_env"] = raw[4:].strip()
        item.pop("auth_secret", None)
        return item
    path = _secret_file(str(item.get("id") or ""))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(raw + "\n", encoding="utf-8")
    try:
        path.chmod(0o600)
    except OSError:
        pass
    item["auth_secret"] = path.name
    item.pop("auth_env", None)
    return item


def register(kind: str, item: dict, overwrite: bool = False) -> dict:
    item = dict(item or {})
    if kind == "provider":
        item = _absorb_secret(item)
    raw = _load()
    key = "models" if kind == "model" else "providers"
    rows = [r for r in raw[key] if isinstance(r, dict)]
    item_id = str(item.get("id"))
    hit = next((r for r in rows if str(r.get("id") or "") == item_id), None)
    if hit and not overwrite:
        raise ExternalError(f"{item_id} 已存在；要覆盖请带 overwrite=true")
    if hit:
        rows = [{**r, **item} if str(r.get("id") or "") == item_id else r for r in rows]
    else:
        rows.append(item)
    raw[key] = rows
    _atomic_write(raw)
    return {"ok": True, "id": item_id, "kind": kind, "updated": bool(hit)}


def remove(kind: str, item_id: str) -> dict:
    raw = _load()
    key = "models" if kind == "model" else "providers"
    before = len(raw[key])
    raw[key] = [r for r in raw[key]
                if not (isinstance(r, dict) and str(r.get("id") or "") == item_id)]
    if len(raw[key]) == before:
        raise ExternalError(f"没有这个{'模型' if kind == 'model' else 'provider'}：{item_id}")
    _atomic_write(raw)
    return {"ok": True, "id": item_id, "kind": kind, "note": "已移除（不改其它模型）"}


def config_summary() -> dict:
    """给前端管理页用：不回显 key，只回结构。"""
    raw = _load()
    return {"providers": providers(), "models": models(),
            "totals": {"providers": len(raw["providers"]), "models": len(raw["models"])}}


# ---------------------------------------------------------------- 请求 / 响应

WHOLE_PLACEHOLDER = re.compile(r"^\s*\{\{\s*([^{}]+?)\s*\}\}\s*$")


def _lookup(ctx: Any, path: str) -> Any:
    cur = ctx
    for part in str(path or "").strip().split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        elif isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
            cur = cur[int(part)]
        else:
            return None
    return cur


def _tpl(text: Any, ctx: dict) -> Any:
    """极简模板：{{prompt}} / {{params.xxx}} / {{task_id}} / {{refs.images.0}}。

    **整串只有一个占位符时保留原类型**：`"duration": "{{params.duration}}"` 且
    duration=5 时渲染成 5（int），不是 "5"——严格校验的 API 会把字符串拒掉。
    混合串（"尺寸 {{params.width}}x…"）仍然按字符串拼接，行为与旧版一致。

    素材占位符取到的是 `{name,url,b64,default}` 对象时，整串用法取 `default`
    （按渠道 ref_style 选好的那种形态）；要指定形态就写 `.url` / `.b64` / `.name`。
    """
    if not isinstance(text, str):
        return text
    whole = WHOLE_PLACEHOLDER.match(text)
    if whole:
        value = _ref_scalar(_lookup(ctx, whole.group(1)))
        return "" if value is None else value
    out = text
    for key, value in ctx.items():
        out = out.replace("{{" + key + "}}", "" if value is None else str(value))

    def repl(match: re.Match) -> str:
        value = _ref_scalar(_lookup(ctx, match.group(1)))
        return "" if value is None else str(value)

    return re.sub(r"\{\{([^}]+)\}\}", repl, out)


def _ref_scalar(value: Any) -> Any:
    """素材对象 → 字符串。取 default（渠道形态），空则按 url → b64 → name 兜底。"""
    if isinstance(value, dict):
        for key in ("default", "url", "b64", "name"):
            if value.get(key):
                return value[key]
        return ""
    return value



def _walk(data: Any, path: str) -> Any:
    """按 a.b.c / a.b[].c 提取字段。

    `b[]` 表示 b 是数组：先取到数组，之后的部分对数组里每个 dict 逐项取，
    最终返回标量或扁平化的列表。例：data.images[].url → ['url1','url2']。
    """
    parts = [p for p in str(path or "").split(".") if p]
    cur = data
    for part in parts:
        # `b[]` 的 [] 只是「b 是数组」的书写标记，按 key 取到 list 即可，
        # 下一轮 cur 是 list 时会自动逐项取。
        key = part[:-2] if part.endswith("[]") else part
        if isinstance(cur, list):
            cur = [x.get(key) if isinstance(x, dict) else None for x in cur]
        elif isinstance(cur, dict):
            cur = cur.get(key)
        else:
            return None
    return cur


def _flatten(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value] if value.startswith(("http://", "https://")) else []
    if isinstance(value, list):
        out = []
        for item in value:
            out.extend(_flatten(item))
        return out
    return []


def _headers(provider: dict) -> dict:
    out = {"Accept": "application/json", "Content-Type": "application/json"}
    env_name = str(provider.get("auth_env") or "")
    key = os.getenv(env_name) if env_name else ""
    if not key:
        secret = str(provider.get("auth_secret") or "")
        if secret:
            try:
                key = _secret_file(str(provider.get("id") or "")).read_text(encoding="utf-8").strip()
            except OSError:
                key = ""
    if key:
        header = str(provider.get("auth_header") or "Authorization")
        prefix = str(provider.get("auth_prefix") or "Bearer ")
        out[header] = prefix + key
    for k, v in (provider.get("headers") or {}).items():
        if isinstance(v, str):
            out[str(k)] = v
    return out


def _request(provider: dict, method: str, endpoint: str, body: Optional[dict]) -> dict:
    base = str(provider.get("base") or "").rstrip("/")
    url = endpoint if endpoint.startswith(("http://", "https://")) else base + endpoint
    if not url.startswith(("http://", "https://")):
        raise ExternalError("provider.base 未配置或不是 http(s) 地址")
    try:
        with httpx.Client(timeout=TIMEOUT, trust_env=False) as client:
            res = client.request(method, url, json=body if method != "GET" else None,
                                 params=body if method == "GET" else None,
                                 headers=_headers(provider))
    except httpx.HTTPError as exc:
        raise ExternalError(f"外部模型请求失败：{exc}") from exc
    if res.status_code >= 400:
        raise ExternalError(f"外部模型返回 {res.status_code}：{res.text[:200]}")
    try:
        data = res.json()
    except ValueError as exc:
        raise ExternalError("外部模型返回的不是 JSON") from exc
    if not isinstance(data, dict):
        raise ExternalError("外部模型返回的 JSON 不是对象")
    return data


def build_body(model: dict, prompt: str, params: dict, image_refs: list) -> dict:
    template = model.get("request")
    if isinstance(template, dict):
        return {k: _tpl(v, {"prompt": prompt, "params": params or {},
                            "refs": {"images": image_refs or []}})
                for k, v in template.items()}
    # 没写 request 模板就按通用字段发（素材取渠道形态的字符串，不把内部对象发出去）
    flat = [_ref_scalar(item) for item in (image_refs or [])]
    return {"prompt": prompt, **(params or {}),
            **({"images": flat} if flat else {})}


# ------------------------------------------------------------ 素材形态转换
# 本地 ComfyUI 只认自己 input 目录里的**文件名**；外部 API 要么要一个它能下载的
# URL，要么要 base64。三种形态在这里统一准备好，谁用哪种由模型声明（ref_style）。
REF_STYLES = ("auto", "url", "b64", "name")
# 内联上限：再大的素材塞进 JSON 只会把请求撑爆，宁可退回 URL/文件名。
REF_INLINE_LIMIT = 12 * 1024 * 1024


def ref_style_of(model: dict) -> str:
    """这条渠道要哪种素材形态。auto = 有公网基址就发 URL，没有就内联 base64。"""
    style = str((model or {}).get("ref_style") or "auto").strip().lower()
    if style not in REF_STYLES:
        style = "auto"
    if style != "auto":
        return style
    return "url" if config.PUBLIC_BASE_URL else "b64"


def _ref_path(name: str) -> Optional[Path]:
    """素材文件名 → 磁盘路径。画布上传落在 input，历史素材可能只在 output。"""
    text = str(name or "").strip()
    if not text:
        return None
    if text.startswith("/assets/"):
        return media.resolve_asset_url(text)
    bare = os.path.basename(text.replace("\\", "/"))
    if not bare:
        return None
    return (media.resolve_comfy_local(bare, "input")
            or media.resolve_comfy_local(bare, "output"))


def _ref_url(name: str) -> str:
    """给对方一个可下载的地址。没配公网基址就返回空（由 base64 兜底）。"""
    text = str(name or "").strip()
    if text.startswith(("http://", "https://")):
        return text
    if not config.PUBLIC_BASE_URL:
        return ""
    return config.PUBLIC_BASE_URL + media.output_url(os.path.basename(text), "input")


def _ref_b64(name: str) -> str:
    """内联 data URI。远程素材不下载内联——对方本来就能直接取那个 URL。"""
    text = str(name or "").strip()
    if text.startswith("data:"):
        return text
    if text.startswith(("http://", "https://")):
        return ""
    path = _ref_path(text)
    if not path:
        return ""
    try:
        if path.stat().st_size > REF_INLINE_LIMIT:
            return ""
        blob = path.read_bytes()
    except OSError:
        return ""
    return "data:" + media.content_type_for(path) + ";base64," + base64.b64encode(blob).decode("ascii")


def prepare_refs(model: dict, names: list) -> list[dict]:
    """把画布素材名转成这条渠道认得的形态（同时保留三种，模板按需取）。

    返回 `{name, url, b64, default}`；`default` 是按 ref_style 选好的那种。
    素材在本地找不到时三种形态都可能为空，此时 default 退回原文件名——
    让对方的报错说「文件不存在」，比我们自己静默丢一张参考图好排查。
    """
    style = ref_style_of(model)
    out: list[dict] = []
    for item in names or []:
        if isinstance(item, dict):
            text = str(item.get("url") or item.get("name") or "").strip()
        else:
            text = str(item or "").strip()
        if not text:
            continue
        url = _ref_url(text)
        b64 = _ref_b64(text)
        bare = os.path.basename(text.replace("\\", "/"))
        default = {"url": url, "b64": b64, "name": bare}.get(style) or url or b64 or bare
        out.append({"name": bare, "url": url, "b64": b64, "default": default})
    return out



# ---------------------------------------------------------------- 任务审计

SENSITIVE_KEY = re.compile(r"(token|key|secret|authorization|password|credential)", re.I)
SK_LIKE = re.compile(r"\bsk-[A-Za-z0-9_\-]{8,}\b")
# 内联素材会把审计报文撑成几 MB 的乱码：只留「是什么类型、多大」，不留内容
DATA_URI = re.compile(r"(data:[A-Za-z0-9.+-]+/[A-Za-z0-9.+-]+;base64,)([A-Za-z0-9+/=]{64,})")
AUDIT_LIMIT = 2048


def _mask(value: Any) -> Any:
    """递归脱敏：敏感键名与 sk- 形态的字符串替换为 ***，报文才能留痕给用户看。"""
    if isinstance(value, dict):
        return {k: ("***" if SENSITIVE_KEY.search(str(k)) else _mask(v))
                for k, v in value.items()}
    if isinstance(value, list):
        return [_mask(v) for v in value]
    if isinstance(value, str):
        text = SK_LIKE.sub("***", value)
        return DATA_URI.sub(lambda m: m.group(1) + "<%d 字节 base64 已省略>" % len(m.group(2)), text)
    return value


def _clip(value: Any, limit: int = AUDIT_LIMIT) -> str:
    try:
        text = json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError):
        text = str(value)
    return text if len(text) <= limit else text[:limit] + "…(已截断)"


def _full_url(provider: dict, model: dict) -> str:
    base = str(provider.get("base") or "").rstrip("/")
    return str(model.get("method") or "POST") + " " + base + str(model.get("endpoint") or "")


def audit_request(provider: dict, model: dict, body: dict) -> dict:
    """提交报文（脱敏 + 2KB 截断）：任务详情里给用户看「到底发了什么」。"""
    return {"endpoint": _full_url(provider, model), "body": _clip(_mask(body))}


def audit_response(raw: dict) -> str:
    """原始响应（脱敏 + 2KB 截断）：排错时先看这个，再怀疑自己的映射配置。"""
    return _clip(_mask((raw or {}).get("raw") or {}))


def submit(model_id: str, prompt: str, params: dict, image_refs: list) -> dict:
    model = model_of(model_id)
    if not model:
        raise ExternalError(f"外部模型 {model_id} 未注册")
    provider = provider_of(str(model.get("provider") or "")) or {}
    refs = prepare_refs(model, image_refs)
    body = build_body(model, prompt, params, refs)
    audit = audit_request(provider, model, body)
    # 素材到底按哪种形态发出去的：排「对方说图打不开」时先看这一行
    audit["refs"] = {"style": ref_style_of(model), "count": len(refs),
                     "missing": [r["name"] for r in refs if not r["url"] and not r["b64"]]}
    response = model.get("response") or {}
    mode = str(response.get("mode") or "sync")
    data = _request(provider, str(model.get("method") or "POST"),
                    str(model.get("endpoint") or ""), body)
    if mode == "sync":
        urls = _flatten(_walk(data, str(response.get("urls") or "")))
        if not urls:
            raise ExternalError("外部模型同步响应里没找到产物 URL")
        return {"mode": "sync", "urls": urls, "raw": data,
                "usage": _usage(data, response), "audit": audit}
    task_id = _walk(data, str(response.get("task_id") or "data.task_id"))
    if not task_id:
        raise ExternalError("外部模型异步响应里没找到 task_id")
    return {"mode": "async", "task_id": str(task_id), "raw": data,
            "usage": _usage(data, response), "audit": audit}


def query(model_id: str, task_id: str) -> dict:
    model = model_of(model_id)
    response = (model or {}).get("response") or {}
    provider = provider_of(str((model or {}).get("provider") or "")) or {}
    q = response.get("query") or {}
    endpoint = _tpl(str(q.get("endpoint") or "/tasks/{{task_id}}"),
                    {"task_id": task_id})
    data = _request(provider, str(q.get("method") or "GET"), endpoint, None)
    status_path = str((response.get("status") or {}).get("path") or "data.status")
    success = [str(x) for x in (response.get("status") or {}).get("success", ["succeeded", "success"])]
    failed = [str(x) for x in (response.get("status") or {}).get("failed", ["failed", "error"])]
    state = str(_walk(data, status_path) or "").lower()
    urls = _flatten(_walk(data, str(response.get("urls") or "")))
    return {"raw": data, "state": state, "success": state in [s.lower() for s in success],
            "failed": state in [f.lower() for f in failed], "urls": urls,
            "usage": _usage(data, response),
            "audit": {"endpoint": str(q.get("method") or "GET") + " " + endpoint,
                      "response": audit_response({"raw": data})}}


def _usage(data: dict, response: dict) -> dict:
    """运行时消耗回显：配置里写了 usage_path 就抽出来（如 consumeCoins / credits）。"""
    path = str(response.get("usage_path") or "")
    if not path:
        return {}
    value = _walk(data, path)
    return {"credits": value, "raw": data.get("usage") or {}} if value is not None else {}


def progress(raw: dict, elapsed: float = 0) -> dict:
    """轮询进度。`remote` 让画布知道这不是本机 ComfyUI 队列：
    同一条「排队中」在外部 API 上是「已提交，等对方受理」，文案不能共用。"""
    ok = bool((raw or {}).get("success"))
    secs = int(max(0, float(elapsed or 0)))
    text = "已完成" if ok else ("第三方生成中" + (f" · 已等待 {secs}s" if secs else ""))
    return {"state": "finished" if ok else "running", "percent": 100 if ok else 0,
            "text": text, "remote": "external", "elapsed": secs}


def fail_reason(raw: dict) -> str:
    data = raw.get("raw") or {}
    for key in ("message", "msg", "error", "detail"):
        if isinstance(data.get(key), str) and data[key]:
            return data[key][:200]
    return "外部模型任务失败（无错误信息）"


def download(url: str, prefix: str = "ext_") -> tuple[str, str]:
    """产物立刻落 assets/output（外链会失效，绝不直接抛给前端）。"""
    try:
        with httpx.Client(timeout=60, trust_env=False, follow_redirects=True) as client:
            res = client.get(url)
            res.raise_for_status()
            content = res.content
    except httpx.HTTPError as exc:
        raise ExternalError(f"下载外部模型产物失败：{exc}") from exc
    ext = ".png"
    ctype = res.headers.get("content-type", "")
    if "video" in ctype or url.lower().split("?")[0].endswith((".mp4", ".webm", ".mov")):
        ext = ".mp4"
    elif "audio" in ctype or url.lower().split("?")[0].endswith((".mp3", ".wav", ".m4a")):
        ext = ".mp3"
    elif "json" in ctype or "text" in ctype:
        ext = ".txt"
    name = f"{prefix}{int(time.time()*1000)}_{abs(hash(url)) % 100000:05d}{ext}"
    path = media.media_path_for_save(name, "output")
    path.write_bytes(content)
    return name, media.output_url(name, "output")
