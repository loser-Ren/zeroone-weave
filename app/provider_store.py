# -*- coding: utf-8 -*-
"""厂商与模型目录：两张表（provider / model）+ 一条凭据引用，落 `data/providers.json`。

改造前的三处痛点，正是这张表要收掉的：

1. **凭据跟模型混在一起。** `data/agents.json` 里每条助手都带一个明文 `_key`，
   `data/external_models.json` 里服务商又只认环境变量名。同一个「填个 Key」的动作
   有两套口径，谁也没法统一校验。现在凭据只留 `auth.secret_ref`，明文进
   `secrets_store`，主配置可以安全地打包发出排查。
2. **模型 id 不带厂商前缀。** 两家都叫 `seedance-1.0` 时，任务表里存的是同一个
   字符串，参数和计费就会串台（跨渠道不继承参数是同一条坑）。这里强制
   `"<provider>/<name>"`，id 本身即证据。
3. **「列出来的型号」和「你有权限的型号」分不清。** 目录结果带 `source` 与
   `warning`：只有真的问过厂商才写 `remote`；静态候选一律 `static_unverified`
   并在界面上标「未验证权限」。拉失败就按策略决定保留上次结果或列静态候选，
   **绝不假装刷新成功**。

写入口径与项目其它 json 一致：`tmp + os.replace` 原子写（R2）。
"""
from __future__ import annotations

import copy
import json
import os
import re
import tempfile
import time
from pathlib import Path
from typing import Any, Optional

from . import capability as capability_mod
from . import config, diag, domains as domains_mod, provider_policies, secrets_store

VERSION = 2
ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,39}$")
# 模型「主领域」的合法值由 domains 模块给（图片/文本/视频/音频/多模态）；
# 这里引用而不是再抄一份，加一个领域只改一处。
VALID_CAPABILITIES = domains_mod.MODEL_DOMAINS
VALID_BILLING = ("free", "credits", "unknown")
VALID_AUTH_MODES = ("header", "query", "none")


def _int(value: Any, lo: int = 0, hi: int = 0) -> int:
    """把表单里的数字收敛到合法区间：填错不要抛异常，静默落成 0（＝用自动值）。"""
    try:
        number = int(float(value or 0))
    except (TypeError, ValueError):
        return lo
    if number < lo:
        return lo
    return min(number, hi) if hi > 0 else number


# 用途：一个模型是给「AI 助手对话（含看图/听音理解）」用，还是给「生图 / 生视频 /
# 配音」这类生成入口用。2026-11-23 起两者分开；2026-11-26 把口径收进 `domains`
# 的两轴标准（用途 → 能力），这里只做转发，词表不再有第二份。
MODEL_USES = domains_mod.USE_IDS
VALID_KINDS = domains_mod.DOMAIN_IDS


def use_catalog() -> list[dict[str, Any]]:
    """用途词表（给 /vocab）。含每项可勾的能力与产物，前端照它渲染勾选块。"""
    return domains_mod.use_catalog()

EMPTY: dict[str, Any] = {"version": VERSION, "providers": [], "models": []}


class StoreError(ValueError):
    """配置不合法：给能照着改的中文提示。"""


def path() -> Path:
    return config.DATA_DIR / "providers.json"


def _now() -> int:
    return int(time.time() * 1000)


def _clean_id(value: Any, what: str = "id") -> str:
    text = str(value or "").strip().lower()
    if not text:
        raise StoreError(f"{what} 不能为空")
    if not ID_RE.match(text):
        raise StoreError(f"{what} 只能是小写字母、数字、点、下划线、连字符，且以字母数字开头：{text}")
    return text


def clean_id(value: Any, what: str = "id") -> str:
    """对外暴露一份 id 校验：厂商预设（`vendor_catalog`）也要按同一口径收 id。

    id 规则是「连接 / 模型 / 厂商」共用的契约，三处各写一份正则迟早会分叉，
    分叉的表现是「预设里能建、手填又说非法」。
    """
    return _clean_id(value, what)


def _load() -> dict[str, Any]:
    file = path()
    if not file.is_file():
        return copy.deepcopy(EMPTY)
    try:
        data = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return copy.deepcopy(EMPTY)
    if not isinstance(data, dict):
        return copy.deepcopy(EMPTY)
    out = copy.deepcopy(EMPTY)
    for key in ("providers", "models"):
        rows = data.get(key)
        if isinstance(rows, list):
            out[key] = [r for r in rows if isinstance(r, dict)]
    return out


def _atomic(data: dict[str, Any]) -> None:
    file = path()
    file.parent.mkdir(parents=True, exist_ok=True)
    data["version"] = VERSION
    payload = json.dumps(data, ensure_ascii=False, indent=2)
    fd, tmp = tempfile.mkstemp(dir=str(file.parent), prefix=".providers-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, file)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# --------------------------------------------------------------------------- 读

def providers(include_disabled: bool = True) -> list[dict[str, Any]]:
    rows = _load()["providers"]
    if not include_disabled:
        rows = [r for r in rows if r.get("enabled", True)]
    return [public_provider(r) for r in rows]


def models(provider_id: str = "", include_disabled: bool = True) -> list[dict[str, Any]]:
    rows = _load()["models"]
    if provider_id:
        rows = [r for r in rows if r.get("provider") == provider_id]
    if not include_disabled:
        rows = [r for r in rows if r.get("enabled", True)]
    return [copy.deepcopy(r) for r in rows]


def provider_of(provider_id: str) -> Optional[dict[str, Any]]:
    pid = str(provider_id or "").strip()
    if not pid:
        return None
    for row in _load()["providers"]:
        if row.get("id") == pid:
            return copy.deepcopy(row)
    return None


def model_of(model_id: str) -> Optional[dict[str, Any]]:
    mid = str(model_id or "").strip()
    if not mid:
        return None
    for row in _load()["models"]:
        if row.get("id") == mid:
            return copy.deepcopy(row)
    return None


def _normalize_uses(raw: Any) -> list[str]:
    """用途声明：只收 chat / generate，去重保序；空数组＝让 `uses_of()` 推。"""
    return domains_mod.normalize_uses(raw)


def uses_of(row: dict[str, Any]) -> list[str]:
    """这个模型能用在哪些入口（chat / generate）。判定在 `domains.uses_of`。

    为什么必须分开：一个下拉里混着「会写字的」和「会画画的」，用户选中哪个都
    可能报 400；反过来，生图菜单里出现 deepseek-chat 会让人以为它能画图。
    """
    return domains_mod.uses_of(row)


def gen_models() -> list[dict[str, Any]]:
    """把本表转成 `/api/gen/models` 的目录条目（与 external_api.models() 同一形状）。

    为什么要有这一步：模型接入页曾经是「登记了但生成链路不读」的空壳——用户在
    那里加完连接和模型，画布里的模型菜单一个都看不到。现在目录并集里多了这一份，
    登记即生效。`protocol_v2: True` 是给执行侧认路的：任务分派靠它把请求交给
    `model_protocol.run`，而不是老的外部适配器。
    """
    out: list[dict[str, Any]] = []
    provs = {row.get("id"): row for row in _load()["providers"]}
    for item in _load()["models"]:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        if item.get("enabled") is False:
            continue
        provider = provs.get(item.get("provider")) or {}
        if provider and provider.get("enabled") is False:
            continue          # 连接停用 = 它下面的模型也一起下线
        mid = str(item["id"])
        # 只给对话用的模型不进生成目录：以前它也会被列进画布的生图菜单，
        # 选中后提交必然 400（见 `uses_of` 的注释）。
        if "generate" not in uses_of(item):
            continue
        capability = str(item.get("capability") or "image").lower()
        if capability not in VALID_CAPABILITIES:
            capability = "image"
        # 节点菜单按「产物」挑模型（AGENTS 14 的硬互斥）：勾了多个产物就是
        # 多模态条目，两边都留；只勾一个就只进那一页。
        kinds = domains_mod.kinds_of(item) or ["image"]
        mkind = {"image": "image", "video": "video-generic", "audio": "audio",
                 "text": "text"}
        kind = mkind.get(kinds[0], "image") if len(kinds) == 1 else "multimodal"
        out.append({
            "id": mid,
            "provider": str(item.get("provider") or ""),
            "provider_label": str(provider.get("label") or item.get("provider") or ""),
            "kind": kind,
            "kinds": kinds,
            "label": str(item.get("label") or mid),
            "note": str(item.get("notes") or "模型接入登记的模型"),
            # 效果示例图（setCover 写入）：登记的模型也是一等公民，目录要能读回 cover，
            # 否则应用页点了结果图设封面，刷新后又变回「还没有效果示例」。
            "cover": str(item.get("cover") or ""),
            "mode": kinds[0] if kinds else "image",
            "params": item.get("params") or {},
            "inputs": item.get("inputs") or {},
            "capabilities": _caps_out(item, capability),
            "pinned": {"rev": "provider-store", "source": "provider"},
            "capability": capability,
            "domains": domains_mod.normalize(item.get("domains")),
            "uses": uses_of(item),
            "source_kind": "external",
            "billing": str(item.get("billing") or "unknown"),
            "credit_hint": str(item.get("credit_hint") or ""),
            "tags": item.get("tags") or [],
            "enabled": True,
            # 执行侧认这个字段：有它就走 model_protocol，而不是 external_api
            "protocol_v2": True,
            "needs_config": not _has_key_row(provider),
        })
        capability_mod.attach(out[-1])
        domains_mod.attach(out[-1])
    return out


def _caps_out(item: dict[str, Any], capability: str) -> dict[str, Any]:
    """合并能力声明：**用户写的优先，内部标记只补缺**。

    以前这里直接重建一份 `{external, protocol_v2, multimodal}`，把用户在模型行里
    声明的 `ops / roles / limits` 全冲掉——表现是「填了能力，目录里还是没有」。
    """
    declared = item.get("capabilities") if isinstance(item.get("capabilities"), dict) else {}
    out: dict[str, Any] = {"external": True, "protocol_v2": True,
                           "multimodal": capability == "multimodal"}
    out.update(declared)
    out.setdefault("multimodal", capability == "multimodal")
    return out


def _has_key_row(provider: dict[str, Any]) -> bool:
    """不看进程内缓存，直接按 provider 行判断有没有可用凭据（env 或密钥文件）。"""
    return bool(provider) and bool(key_of(provider))


def domains_declared_of(provider_id: str, name: str = "") -> list[str]:
    """这个连接下某个模型**用户勾过的**领域（没勾过返回空数组）。

    与 `summary()` 里的派生字段不同：这里只回用户声明，认不出就空着——调用方
    （如 `agent_vision`）要能区分「用户说它能看图」和「按主领域推出来的」，
    后者不该被当成事实。

    `name` 认全 id（`conn/model`）与短名（`model`）两种写法：聊天请求里带的是
    短名，接入页存的是全名。
    """
    pid = str(provider_id or "").strip()
    if not pid:
        return []
    want = str(name or "").strip()
    for row in models(pid):
        rid = str(row.get("id") or "")
        short = rid.split("/", 1)[-1] if "/" in rid else rid
        if want and want not in (rid, short):
            continue
        return domains_mod.normalize(row.get("domains"))
    return []


def public_provider(row: dict[str, Any]) -> dict[str, Any]:
    """对外形状：带 has_key / key_hint / 目录来源，永远不带明文。"""
    out = copy.deepcopy(row)
    auth = out.get("auth") or {}
    key = secrets_store.resolve(str(auth.get("env") or ""), str(auth.get("secret_ref") or ""))
    out["has_key"] = bool(key)
    out["key_hint"] = secrets_store.hint_of(key)
    # 明文可能被历史数据带进来（老 external_models.json 有 auth_secret 字段），
    # 出口一律摘掉，宁可让用户重填一次，也不让它在响应体里绕一圈。
    out.pop("auth_secret", None)
    if isinstance(out.get("auth"), dict):
        out["auth"].pop("value", None)
    out["model_count"] = len([m for m in _load()["models"] if m.get("provider") == out.get("id")])
    return out


# --------------------------------------------------------------------------- 写

def _normalize_auth(payload: dict[str, Any], existing: dict[str, Any]) -> dict[str, Any]:
    src = dict(existing or {})
    given = payload.get("auth") if isinstance(payload.get("auth"), dict) else {}
    mode = str(given.get("mode") or src.get("mode") or "header").strip().lower()
    if mode not in VALID_AUTH_MODES:
        raise StoreError("auth.mode 只能是 header / query / none")
    out = {
        "mode": mode,
        "env": str(given.get("env") if given.get("env") is not None
                   else src.get("env") or "").strip()[:80],
        "header": str(given.get("header") if given.get("header") is not None
                      else src.get("header") or "Authorization").strip()[:64],
        "prefix": str(given.get("prefix") if given.get("prefix") is not None
                      else src.get("prefix") or "Bearer "),
        "query": str(given.get("query") if given.get("query") is not None
                     else src.get("query") or "api_key").strip()[:64],
        "secret_ref": str(src.get("secret_ref") or ""),
    }
    if mode == "header" and not out["header"]:
        raise StoreError("auth.mode=header 时必须填 header 名（通常 Authorization）")
    if mode == "query" and not out["query"]:
        raise StoreError("auth.mode=query 时必须填 query 参数名")
    return out


def upsert_provider(payload: dict[str, Any], provider_id: str = "") -> dict[str, Any]:
    data = _load()
    pid = _clean_id(provider_id or payload.get("id") or payload.get("label"), "provider id")
    existing = next((p for p in data["providers"] if p.get("id") == pid), None)
    base = str(payload.get("base") if payload.get("base") is not None
               else (existing or {}).get("base") or "").strip().rstrip("/")
    if base and not base.startswith(("http://", "https://")):
        raise StoreError(f"base 必须以 http:// 或 https:// 开头：{base}")
    policy_id = str(payload.get("policy_id") or (existing or {}).get("policy_id")
                    or provider_policies.DEFAULT_POLICY).strip()
    if policy_id not in provider_policies.POLICIES:
        raise StoreError(f"未知的 policy_id：{policy_id}")
    record = {
        "id": pid,
        "label": str(payload.get("label") if payload.get("label") is not None
                     else (existing or {}).get("label") or pid).strip()[:60],
        "base": base,
        "enabled": bool(payload.get("enabled", (existing or {}).get("enabled", True))),
        "policy_id": policy_id,
        "auth": _normalize_auth(payload, (existing or {}).get("auth") or {}),
        "headers": {str(k): str(v) for k, v in
                    (payload.get("headers") if isinstance(payload.get("headers"), dict)
                     else (existing or {}).get("headers") or {}).items()},
        "notes": str(payload.get("notes") if payload.get("notes") is not None
                     else (existing or {}).get("notes") or "").strip()[:400],
        # 这条连接覆盖哪些领域（可多选）：界面按它分组、应用按它筛。
        # 空数组 = 不声明，读的时候按它下面的模型推（见 domains_effective）。
        "domains": domains_mod.normalize(
            payload.get("domains") if payload.get("domains") is not None
            else (existing or {}).get("domains") or []),
        "created_at": (existing or {}).get("created_at") or _now(),
        "updated_at": _now(),
    }
    # 目录结果属于这条连接：换 Key 是否作废由策略决定（第 5 条的落地）
    if existing and existing.get("catalog"):
        keep = not (provider_policies.get(policy_id).get("key_change") or {}).get("invalidate")
        record["catalog"] = copy.deepcopy(existing["catalog"]) if keep else {}
    if payload.get("catalog") is not None:
        record["catalog"] = copy.deepcopy(payload["catalog"])
    if existing is None:
        data["providers"].append(record)
    else:
        data["providers"] = [record if p.get("id") == pid else p for p in data["providers"]]
    _atomic(data)
    return public_provider(record)


def upsert_model(payload: dict[str, Any], model_id: str = "") -> dict[str, Any]:
    data = _load()
    pid = _clean_id(payload.get("provider") or "", "model.provider")
    if not any(p.get("id") == pid for p in data["providers"]):
        raise StoreError(f"provider {pid} 还没登记，先建连接再挂模型")
    name = str(payload.get("name") or "").strip()
    raw_id = str(model_id or payload.get("id") or name).strip().lower()
    if not raw_id:
        raise StoreError("模型需要一个 id 或 name")
    # 第 7 条：id 必须带 provider 前缀，同名型号跨渠道不继承任何东西
    mid = raw_id if raw_id.startswith(pid + "/") else f"{pid}/{raw_id}"
    if not ID_RE.match(mid.split("/", 1)[1]):
        raise StoreError(f"模型名只能用字母数字加 . _ -：{mid}")
    existing = next((m for m in data["models"] if m.get("id") == mid), None)
    # 能力声明优先：用户写了 `capabilities.ops` 就按它定 capability，
    # 没写才看老字段。这条顺序不能反——反过来会让「声明了却仍是 image」永远修不好。
    caps = payload.get("capabilities") if isinstance(payload.get("capabilities"), dict) else None
    if caps is None:
        caps = (existing or {}).get("capabilities") if isinstance((existing or {}).get("capabilities"), dict) else {}
    # 2026-11-26 两轴标准：能力清单（kinds，可多选）是**唯一可编辑源**，
    # 主产物 `capability` 由它推（取第一项），界面上不再单独让用户选。
    raw_kinds = (payload.get("kinds") if payload.get("kinds") is not None
                 else (existing or {}).get("kinds"))
    kinds = domains_mod.normalize_kinds(raw_kinds)
    raw_uses = (payload.get("uses") if payload.get("uses") is not None
                else (existing or {}).get("uses"))
    uses = _normalize_uses(raw_uses)
    derived_cap = capability_mod.ops_def.capability_of(caps.get("ops"))
    capability = str(payload.get("capability") or derived_cap
                     or (existing or {}).get("capability") or "").strip()
    if kinds:
        capability = kinds[0]
    elif capability in domains_mod.DOMAIN_IDS:
        kinds = [capability]
    # 助手模型的产物恒为文字：勾「图片」是「能看图」，不是「能出图」。
    # 只勾了「对话」却存着 image，会让它在画布生图菜单里冒出来（AGENTS 14）。
    if uses == ["chat"]:
        kinds, capability = ["text"], "text"
    if not capability:
        capability = "image"
        kinds = kinds or ["image"]
    if capability not in VALID_CAPABILITIES:
        raise StoreError(f"capability 只能是 {'/'.join(VALID_CAPABILITIES)}")
    billing = str(payload.get("billing") or (existing or {}).get("billing") or "unknown").strip()
    if billing not in VALID_BILLING:
        raise StoreError(f"billing 只能是 {'/'.join(VALID_BILLING)}")
    record = {
        "id": mid,
        "provider": pid,
        "name": name or mid.split("/", 1)[1],
        "label": str(payload.get("label") if payload.get("label") is not None
                     else (existing or {}).get("label") or name or mid).strip()[:80],
        "capability": capability,
        # 能力（文本 / 图片 / 音频 / 视频，可多选）：先看用途——生成是产物，
        # 助手是「能理解什么」。主产物 capability 由它推，见上文。
        "kinds": kinds,
        # 可被哪些领域调用（多选）。留空则按主领域 + 动作推，见 domains.of()。
        "domains": domains_mod.normalize(
            payload.get("domains") if payload.get("domains") is not None
            else (existing or {}).get("domains") or []),
        # 用在哪些入口（对话 / 生成，多选）。留空按主领域 + 动作推，见 uses_of()。
        "uses": uses,
        "billing": billing,
        "enabled": bool(payload.get("enabled", (existing or {}).get("enabled", True))),
        "protocol": copy.deepcopy(payload.get("protocol") if payload.get("protocol") is not None
                                  else (existing or {}).get("protocol") or {}),
        "params": copy.deepcopy(payload.get("params") if payload.get("params") is not None
                                else (existing or {}).get("params") or {}),
        # 能力声明与素材槽：以前这个白名单里没有它们，前端填了也存不下来，
        # 于是「模型能干什么」只能靠 capability 一个词概括（2026-11-16 补）。
        "capabilities": copy.deepcopy(caps),
        "inputs": copy.deepcopy(payload.get("inputs") if payload.get("inputs") is not None
                                else (existing or {}).get("inputs") or {}),
        "credit_hint": str(payload.get("credit_hint") if payload.get("credit_hint") is not None
                           else (existing or {}).get("credit_hint") or "").strip()[:120],
        # 上下文窗口 / 单次输出上限（token）。0 = 没声明，交由 `agent_context`
        # 按上游目录或内置表推。为什么必须能填：自建网关与改名发布的模型，
        # 名字里认不出窗口，助手就会按 32K 保守估算——用户填一次就对齐官方值。
        "context_window": _int(payload.get("context_window")
                               if payload.get("context_window") is not None
                               else (existing or {}).get("context_window"), 0, 10_000_000),
        "max_output": _int(payload.get("max_output")
                           if payload.get("max_output") is not None
                           else (existing or {}).get("max_output"), 0, 2_000_000),
        "created_at": (existing or {}).get("created_at") or _now(),
        "updated_at": _now(),
    }
    if existing is None:
        data["models"].append(record)
    else:
        data["models"] = [record if m.get("id") == mid else m for m in data["models"]]
    _atomic(data)
    return record


def update_model_facade(model_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    """改「模型接入」登记模型的门面字段（目前只有 cover / 效果示例）。

    为什么单独写一个、而不是复用 workflow_import.update_model：那边的门面写入
    建在 `data/gen_catalog.json` 的导入模型上，登记模型住在 providers.json，
    两边数据源不同。以前应用页点结果图设封面，PATCH 打到那边，被当成「目录里的
    只读模型」拒绝（2026-11-18 截图：a2afans-gpt2/image-2 设不了效果示例）。

    只开放用户可安全自定的门面字段，**不碰协议 / params / capability**——那些是
    接入页的职责，从应用页误改会让跑通的模型瞬间废掉。cover 校验沿用与
    workflow_import 同一口径（只收本站 /assets/ 地址），不在这里复制一份规则。
    """
    from . import workflow_import

    mid = str(model_id or "").strip()
    data = _load()
    hit = next((m for m in data["models"] if m.get("id") == mid), None)
    if hit is None:
        raise StoreError(f"模型接入里没有这个模型：{mid}")
    if "cover" in payload:
        hit["cover"] = workflow_import._normalize_cover(payload.get("cover"))
    hit["updated_at"] = _now()
    _atomic(data)
    # 前端 setCover 用 Object.assign 合回 state.model，只需回它关心的门面字段。
    return {"id": mid, "cover": hit.get("cover") or ""}


def remove_provider(provider_id: str) -> dict[str, Any]:
    """删连接前必须先清空它下面的模型：否则任务表里会留下一堆指向空气的 model_id。"""
    data = _load()
    pid = str(provider_id or "").strip()
    if not any(p.get("id") == pid for p in data["providers"]):
        raise StoreError(f"找不到 provider {pid}")
    left = [m for m in data["models"] if m.get("provider") == pid]
    if left:
        raise StoreError(f"这个连接下还有 {len(left)} 个模型，先删模型再删连接")
    hit = next(p for p in data["providers"] if p.get("id") == pid)
    had_key = bool((hit.get("auth") or {}).get("secret_ref"))
    data["providers"] = [p for p in data["providers"] if p.get("id") != pid]
    _atomic(data)
    # 凭据最后删：配置先落盘，凭据再清。两个存储介质不假装是一个事务，
    # 顺序反过来（先删 Key）时若中途失败，用户会看到「连接在、Key 没了」的空壳。
    secrets_store.remove(_secret_ref(pid))
    return {"ok": True, "id": pid, "removed": True, "had_key": had_key}


def remove_model(model_id: str) -> dict[str, Any]:
    data = _load()
    mid = str(model_id or "").strip()
    hit = next((m for m in data["models"] if m.get("id") == mid), None)
    if hit is None:
        raise StoreError(f"找不到模型 {mid}")
    data["models"] = [m for m in data["models"] if m.get("id") != mid]
    _atomic(data)
    return {"ok": True, "id": mid}


# ----------------------------------------------------------------------- 凭据

def _secret_ref(provider_id: str) -> str:
    return "prov_" + secrets_store.safe_ref(provider_id) if provider_id else ""


def set_key(provider_id: str, value: str) -> dict[str, Any]:
    """写入凭据（空串或 `__clear__` 等于清除）。返回 public 形状，不含明文。"""
    pid = str(provider_id or "").strip()
    data = _load()
    hit = next((p for p in data["providers"] if p.get("id") == pid), None)
    if hit is None:
        raise StoreError(f"找不到 provider {pid}")
    text = "" if str(value or "").strip() == "__clear__" else str(value or "")
    ref = secrets_store.save(_secret_ref(pid), text)
    auth = dict(hit.get("auth") or {})
    auth["secret_ref"] = ref
    hit["auth"] = auth
    hit["updated_at"] = _now()
    policy = provider_policies.get(str(hit.get("policy_id") or ""))
    if (policy.get("key_change") or {}).get("invalidate"):
        # 换 Key 后旧目录可能整份失效（权限变了），按策略作废并要求重拉
        hit["catalog"] = {}
    _atomic(data)
    return public_provider(hit)


def key_of(provider: dict[str, Any] | str) -> str:
    """一条连接当前生效的明文：环境变量优先，其次密钥文件。只给运行时用。"""
    row = provider_of(provider) if isinstance(provider, str) else dict(provider or {})
    auth = (row or {}).get("auth") or {}
    return secrets_store.resolve(str(auth.get("env") or ""), str(auth.get("secret_ref") or ""))


def has_key(provider_id: str) -> bool:
    row = provider_of(provider_id)
    return bool(row) and bool(key_of(row))


# ------------------------------------------------------------------- 目录结果

def record_catalog(provider_id: str, model_ids: list[str], *,
                   source: str, warning: str = "",
                   meta: dict[str, Any] | None = None) -> dict[str, Any]:
    """记下这次目录结果，并**如实标注来源**。

    `source` 只有 `remote` 表示「刚问过厂商且成功」，其余（`static_unverified` /
    `keep_last` / `none`）都必须带 warning，界面据此提示「未验证权限」。

    `meta` 是目录响应里带的型号元数据（目前是 ``{型号: {context_window,
    max_output}}``）：上游肯给窗口就不用按模型名猜，采纳型号时直接落库。
    """
    if source not in ("remote", "static_unverified", "keep_last", "none"):
        raise StoreError(f"未知的目录来源：{source}")
    if source != "remote" and not warning:
        raise StoreError("非 remote 的目录结果必须带 warning（否则界面上会当成已验证）")
    data = _load()
    hit = next((p for p in data["providers"] if p.get("id") == provider_id), None)
    if hit is None:
        raise StoreError(f"找不到 provider {provider_id}")
    hit["catalog"] = {
        "source": source,
        "fetched_at": _now() if source == "remote" else int((hit.get("catalog") or {}).get("fetched_at") or 0),
        "models": [str(m) for m in (model_ids or [])],
        "warning": str(warning or "")[:300],
    }
    clean = {str(k): dict(v) for k, v in (meta or {}).items() if isinstance(v, dict)}
    if clean:
        hit["catalog"]["meta"] = clean
    hit["updated_at"] = _now()
    _atomic(data)
    return copy.deepcopy(hit["catalog"])


def catalog_of(provider_id: str) -> dict[str, Any]:
    row = provider_of(provider_id) or {}
    return copy.deepcopy(row.get("catalog") or {})


def catalog_result(provider_id: str, *, fetched: list[str] | None,
                   error: str = "", meta: dict[str, Any] | None = None) -> dict[str, Any]:
    """把「拉目录」的结局翻译成策略允许的落盘结果。

    `fetched is None` 表示这次没拉成。按 policy.catalog.on_failure 决定：
      keep_last          保留上次成功的清单，warning 说明这次没拉到
      static_unverified  列出已有的静态候选，明确标未验证
      deny_all           一个都不列
    """
    row = provider_of(provider_id)
    if row is None:
        raise StoreError(f"找不到 provider {provider_id}")
    rule = provider_policies.catalog_rule(str(row.get("policy_id") or ""))
    fallback = str(rule.get("on_failure") or "keep_last")
    if fetched is not None:
        return record_catalog(provider_id, fetched, source="remote", meta=meta)
    last = catalog_of(provider_id)
    cause = str(error or "拉取目录失败").strip()
    if fallback == "deny_all":
        return record_catalog(provider_id, [], source="none",
                              warning=f"{cause}（没有可用的模型清单）")
    if fallback == "static_unverified":
        static = [str(m.get("id") or "") for m in models(provider_id) if m.get("id")]
        return record_catalog(provider_id, static, source="static_unverified",
                              warning=f"{cause}（以下为本地登记，未验证权限）")
    return record_catalog(provider_id, last.get("models") or [], source="keep_last",
                          warning=f"{cause}（显示上次成功的结果）")


# ----------------------------------------------------------------------- 迁移

def migrate_legacy() -> dict[str, Any]:
    """把老 `external_models.json` 的 provider/model 导入这张表（幂等）。

    只搬字段、不删旧文件：老适配器还在读它，先并行跑一段，确认没人用了再清。
    """
    legacy_file = config.EXTERNAL_MODELS_FILE
    imported = {"providers": 0, "models": 0, "skipped": 0}
    if not legacy_file.is_file():
        return imported
    try:
        raw = json.loads(legacy_file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        diag.note("provider_store.migrate", exc)
        return imported
    for item in raw.get("providers") or []:
        if not isinstance(item, dict):
            continue
        pid = str(item.get("id") or "").strip()
        if not pid:
            imported["skipped"] += 1
            continue
        if provider_of(pid):
            imported["skipped"] += 1
            continue
        try:
            upsert_provider({
                "id": pid, "label": item.get("label") or pid, "base": item.get("base") or "",
                "policy_id": provider_policies.DEFAULT_POLICY,
                "auth": {"mode": "header", "env": item.get("auth_env") or "",
                         "header": item.get("auth_header") or "Authorization",
                         "prefix": item.get("auth_prefix") or "Bearer "},
                "headers": item.get("headers") or {},
            })
            imported["providers"] += 1
        except StoreError as exc:
            diag.note("provider_store.migrate.provider", exc, pid)
            imported["skipped"] += 1
    for item in raw.get("models") or []:
        if not isinstance(item, dict):
            continue
        pid = str(item.get("provider") or "").strip()
        if not pid or not provider_of(pid):
            imported["skipped"] += 1
            continue
        name = str(item.get("id") or "").split("/")[-1] or str(item.get("label") or "")
        if not name:
            imported["skipped"] += 1
            continue
        try:
            upsert_model({"provider": pid, "name": name, "label": item.get("label") or name,
                          "capability": item.get("capability") or "image",
                          "billing": item.get("billing") or "unknown",
                          "protocol": _protocol_from_legacy(item),
                          "params": {"legacy_request": item.get("request") or {}}})
            imported["models"] += 1
        except StoreError as exc:
            diag.note("provider_store.migrate.model", exc, name)
            imported["skipped"] += 1
    return imported


def _protocol_from_legacy(item: dict[str, Any]) -> dict[str, Any]:
    """老的扁平字段（endpoint/method/response）→ v2 三段协议的最小映射。"""
    response = item.get("response") or {}
    mode = str(response.get("mode") or "sync")
    proto: dict[str, Any] = {
        "version": 2,
        "submit": {"method": str(item.get("method") or "POST"),
                   "path": str(item.get("endpoint") or ""),
                   "pathMode": "append", "headers": {}, "body": {}},
        "response": {"mode": mode, "urls": str(response.get("urls") or "")},
    }
    if mode == "async":
        proto["response"]["taskId"] = str(response.get("task_id") or "data.task_id")
        q = response.get("query") or {}
        proto["poll"] = {"method": str(q.get("method") or "GET"),
                         "path": str(q.get("endpoint") or "/tasks/{{task_id}}"),
                         "pathMode": "append"}
        status = response.get("status") or {}
        proto["response"]["status"] = {
            "path": str(status.get("path") or "data.status"),
            "success": list(status.get("success") or ["succeeded"]),
            "failed": list(status.get("failed") or ["failed"]),
        }
    return proto


# ----------------------------------------------------------------------- 汇总

def summary() -> dict[str, Any]:
    rows = providers()
    all_models = models()
    for row in all_models:
        # 用途先落（声明优先，没声明才推），`attach` 里的产物判定要读它：
        # 助手模型的产物恒为文字，顺序反过来会把「能看图」当成「能出图」。
        declared_uses = _normalize_uses(row.get("uses"))
        row["uses"] = declared_uses or domains_mod.uses_of(row)
        row["uses_declared"] = bool(declared_uses)
        # 只读派生：给界面一个 `ops`（动作清单 + 是否推导来的）与 `domains` /
        # `io` / `kinds` / `outputs`，不写回落盘数据。
        # 放在这里而不是 `models()`，是因为 `models()` 是内部读取入口，
        # 往它上面加派生字段会让「读到的」和「存着的」长得不一样。
        capability_mod.attach(row)
        domains_mod.attach(row)
    # 连接的覆盖领域：显式声明优先；没声明就按它下面的模型汇总——
    # 用户在别处（导入目录、批量添加）加过模型时，连接卡不该一直显示「未声明领域」。
    by_provider: dict[str, list[str]] = {}
    for row in all_models:
        by_provider.setdefault(str(row.get("provider") or ""), []).extend(row.get("domains") or [])
    for row in rows:
        declared = domains_mod.normalize(row.get("domains"))
        effective = declared or domains_mod.normalize(by_provider.get(str(row.get("id") or ""), []))
        effective = [item for item in domains_mod.DOMAIN_IDS if item in effective]
        row["domains_effective"] = effective
        row["domains_label"] = [domains_mod.label_of(item) for item in effective]
    return {
        "providers": rows,
        "models": all_models,
        "policies": provider_policies.summarizes(),
        "vocab": domains_mod.catalog(),
        "counts": {"providers": len(rows), "models": len(all_models),
                   "with_key": sum(1 for r in rows if r.get("has_key"))},
    }
