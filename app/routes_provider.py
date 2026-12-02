# -*- coding: utf-8 -*-
"""厂商 / 模型目录 / 协议预览的 HTTP 门面。

这一层只做三件事：
1. 把 `provider_store` 的结果按前端契约包成响应；
2. **守住 Key**：任何出口都不带明文，写 Key 用单独端点；
3. 把协议校验的错误原样翻成人话（400 + detail），前端直接弹。

约定与 `routes_agent.py` 一致：配置类错误一律 400，找不到一律 404，
不把 `ValueError` 漏成 500 堆栈。

**为什么前缀是 `/api/model-providers` 而不是 `/api/providers`**：后者已经被画布
占用，契约是 `{"providers": []}`（提示词模型下拉，本版本恒空），改它会同时破坏
`h3-canvas.js` 与 `test_core` 里的断言。新能力另起一条路径，旧契约一字不动。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, HTTPException

from . import (capability, capability_profile, domains, model_protocol, ops,
               provider_policies, provider_store, secrets_store, vendor_catalog)

router = APIRouter()
ERRORS = (provider_store.StoreError, model_protocol.ProtocolError,
          secrets_store.SecretError)


def _bad(exc: Exception) -> None:
    raise HTTPException(status_code=400, detail=str(exc)) from exc


# --------------------------------------------------------------------- 连接

@router.get("/api/model-providers")
def list_providers():
    """三张表的对外视图：连接 + 模型 + 策略 + 计数。永远不含明文凭据。"""
    return provider_store.summary()


@router.get("/api/model-providers/policies")
def list_policies():
    return {"policies": provider_policies.summarizes(),
            "default": provider_policies.DEFAULT_POLICY}


@router.get("/api/model-providers/vocab")
def provider_vocab():
    """下拉选项的唯一真相。

    前端如果自己抄一份 `["image","video",...]`，后台加一个能力就得记得改两个地方，
    漏改的表现是「新能力在界面上选不到」，而且不会报错——最难查的那类。
    认证方式也一并给出，省得前端猜 `header/query/none` 三个词的写法。
    """
    return {"capabilities": list(provider_store.VALID_CAPABILITIES),
            "billings": list(provider_store.VALID_BILLING),
            "auth_modes": ["header", "query", "none"],
            # 动作清单也从这里出：前端不许再抄一份 op 名字与中文名
            "ops": ops.catalog(),
            "roles": [{"role": key, "label": value, "accept": ops.ROLE_ACCEPT.get(key, "image")}
                      for key, value in ops.ROLE_LABELS.items()],
            # 用途（对话 / 生成）的词表也从这里出：模型保存表单里的两个勾选项
            # 和模型卡上的「对话 · 生成」徽标，读的都是这一份。
            "uses": provider_store.use_catalog(),
            # 领域（图片/文本/视频/音频）与「多模态可选类型」的分组，全部来自
            # domains.py 那一份数据：接入页只负责渲染，不自己维护一张分类表。
            "domains": domains.catalog()}


@router.get("/api/model-providers/capability-profiles")
def capability_profiles():
    """内置 ComfyUI 的能力画像（只读）。

    放在 `/api/model-providers/` 下是因为它和「模型接入」回答同一个问题：
    这个模型到底能干什么。改动只改 `workflows/_spec/capability_profiles.json`，
    不提供写接口——画像属于随版本分发的配置，用户要覆盖就写 `capabilities.ops`。
    """
    return capability_profile.catalog()


@router.post("/api/model-providers")
def create_provider(payload: dict = Body(default={})):
    try:
        return {"provider": provider_store.upsert_provider(payload)}
    except ERRORS as exc:
        _bad(exc)


# ------------------------------------------------------- 厂商预设（新建连接向导）
# 只读一条：厂商清单本身是配置（`workflows/_spec/vendors.json`），落盘仍然只有
# `/api/provider-wizard/commit` 那一条路。路径声明在 `/{provider_id}` 系列之前：
# 路径里出现 "vendors" 时不该被当成某个连接 id 去查。

@router.get("/api/model-providers/vendors")
def list_vendors():
    """内置厂商表：加一家 = 改那份配置，存盘即生效（按 mtime 重读）。"""
    return vendor_catalog.catalog()


@router.put("/api/model-providers/{provider_id}")
def update_provider(provider_id: str, payload: dict = Body(default={})):
    if provider_store.provider_of(provider_id) is None:
        raise HTTPException(status_code=404, detail=f"找不到 provider {provider_id}")
    try:
        return {"provider": provider_store.upsert_provider(payload, provider_id)}
    except ERRORS as exc:
        _bad(exc)


@router.delete("/api/model-providers/{provider_id}")
def delete_provider(provider_id: str):
    if provider_store.provider_of(provider_id) is None:
        raise HTTPException(status_code=404, detail=f"找不到 provider {provider_id}")
    try:
        return provider_store.remove_provider(provider_id)
    except ERRORS as exc:
        _bad(exc)


@router.post("/api/model-providers/{provider_id}/key")
def set_provider_key(provider_id: str, payload: dict = Body(default={})):
    """设置/清除凭据。**入参是明文，出参永远不含明文。**

    `key` 传 `__clear__` 表示删除（与助手侧同一哨兵）。空串也当作删除，
    避免「点了保存但没填」把旧 Key 悄悄洗成空值。
    """
    if provider_store.provider_of(provider_id) is None:
        raise HTTPException(status_code=404, detail=f"找不到 provider {provider_id}")
    value = payload.get("key")
    if value is None:
        raise HTTPException(status_code=400, detail="缺少 key 字段（清除请传 __clear__）")
    try:
        return {"provider": provider_store.set_key(provider_id, str(value))}
    except ERRORS as exc:
        _bad(exc)


@router.post("/api/model-providers/{provider_id}/test")
def test_provider(provider_id: str, payload: dict = Body(default={})):
    """测试连接：默认打 `/models`（只读、不扣费），可用 body.path 改。"""
    provider = provider_store.provider_of(provider_id)
    if provider is None:
        raise HTTPException(status_code=404, detail=f"找不到 provider {provider_id}")
    path = str(payload.get("path") or "/models")
    result = model_protocol.probe(provider, path, "GET", provider_store.key_of(provider))
    result.pop("raw", None)  # 响应体可能很大，也可能含账号信息，不回前端
    return result


@router.post("/api/model-providers/{provider_id}/catalog/refresh")
def refresh_catalog(provider_id: str, payload: dict = Body(default={})):
    """刷新目录。拉失败**不会**显示成成功——按策略落 keep_last / static_unverified。"""
    provider = provider_store.provider_of(provider_id)
    if provider is None:
        raise HTTPException(status_code=404, detail=f"找不到 provider {provider_id}")
    policy = provider_policies.get(str(provider.get("policy_id") or ""))
    if (policy.get("catalog") or {}).get("source") != "remote":
        # 静态目录的厂商：没有「刷新」这回事，直接告诉用户候选来自本地登记
        return {"catalog": provider_store.catalog_result(
            provider_id, fetched=None, error="这个连接没有目录接口")}
    path = str(payload.get("path") or "/models")
    probe = model_protocol.probe(provider, path, "GET", provider_store.key_of(provider))
    if not probe.get("ok"):
        return {"catalog": provider_store.catalog_result(
            provider_id, fetched=None, error=str(probe.get("reason") or "拉取失败"))}
    models = [m for m in (probe.get("models") or [])]
    # 目录里带的窗口 / 输出上限一起落盘：采纳型号时写进模型行，助手预算就不用
    # 按模型名猜（猜不出来的只能按 32K 保守估，等于把 128K 的模型当 32K 用）。
    return {"catalog": provider_store.catalog_result(
        provider_id, fetched=models, meta=probe.get("meta") or {})}


@router.get("/api/model-providers/{provider_id}/catalog")
def get_catalog(provider_id: str):
    if provider_store.provider_of(provider_id) is None:
        raise HTTPException(status_code=404, detail=f"找不到 provider {provider_id}")
    return {"catalog": provider_store.catalog_of(provider_id)}


@router.post("/api/model-providers/{provider_id}/catalog/adopt")
def adopt_catalog(provider_id: str, payload: dict = Body(default={})):
    """把目录里的型号一键变成模型：**先预演，确认才落盘**。

    为什么需要这条：目录给的是厂商的显示名（`Image 2.5 Sunburst`、`Image-2.5-Sunburst-原生API`），
    而模型 id 只允许 `[a-z0-9._-]`，手填必被拒——这就是「目录里有 5 个型号、模型 0 个」的由来。
    这里做三件事：id 规范化、产物分类按名字/策略分组猜、动作先按分类推导并标 `declared=false`。

    `apply` 默认 false：只回预演清单（每个型号的 id / 分类 / 动作 / 是否已存在），
    与 `workflow-exchange` 的 `dry_run`、插件包的 `inspect_zip` 同一个口径。
    """
    provider = provider_store.provider_of(provider_id)
    if provider is None:
        raise HTTPException(status_code=404, detail=f"找不到 provider {provider_id}")
    policy = provider_policies.get(str(provider.get("policy_id") or ""))
    group = str((policy.get("menu") or {}).get("group") or "")
    listed = [str(item) for item in (provider_store.catalog_of(provider_id).get("models") or [])]
    wanted = payload.get("names")
    if wanted in (None, "", "*") or wanted == ["*"]:
        names = listed
    elif isinstance(wanted, list):
        # 只认目录里真有的名字：前端拼错一个字就造出一个永远拉不到的幽灵模型
        names = [name for name in (str(item).strip() for item in wanted) if name in listed]
    else:
        raise HTTPException(status_code=400, detail="names 要么是型号名数组，要么是 *")
    existing = [str(item.get("id") or "").split("/", 1)[-1]
                for item in provider_store.models(provider_id)]
    # 连接的领域声明也参与分类兜底：只声明「图片」的连接，目录里出现没有语义的
    # 型号名（Demo Gamma / m1）时不该被策略分组兜成对话（2026-11-26 实测）。
    plan = capability.adopt_plan(names, existing, provider=provider_id, group=group,
                                 domains=provider.get("domains") or [])
    if not plan:
        return {"plan": [], "added": [], "skipped": [], "failed": [],
                "note": "目录里没有可加的型号：先拉一次目录，或检查型号名是否被目录收录"}
    if not bool(payload.get("apply")):
        return {"plan": plan, "dry_run": True, "added": [],
                "skipped": [item["id"] for item in plan if item.get("exists")], "failed": []}
    added: list[str] = []
    skipped: list[str] = []
    failed: list[dict] = []
    # 目录里带的窗口元数据：采纳时一并落库，省得用户再手填一遍。
    meta = provider_store.catalog_of(provider_id).get("meta") or {}
    for item in plan:
        if item.get("exists"):
            skipped.append(item["id"])
            continue
        try:
            # 只写 id/分类会造出跑不起来的空壳：列表「0 参数」、详情页没提示词框、
            # 运行报「submit.path 不能为空」。按策略补一份最小可跑契约再落盘。
            starter = model_protocol.starter_contract(
                str(provider.get("policy_id") or ""), item["name"], provider)
            extra = meta.get(str(item.get("name") or "")) or {}
            provider_store.upsert_model({**item, "provider": provider_id,
                                         **starter, **extra})
            added.append(item["id"])
        except ERRORS as exc:   # 一条失败不影响其余（型号名冲突等），逐条回报
            failed.append({"id": item["id"], "error": str(exc)})
    return {"plan": plan, "added": added, "skipped": skipped, "failed": failed}


# --------------------------------------------------------------------- 模型

@router.get("/api/model-providers/{provider_id}/models")
def list_models(provider_id: str):
    if provider_store.provider_of(provider_id) is None:
        raise HTTPException(status_code=404, detail=f"找不到 provider {provider_id}")
    return {"models": provider_store.models(provider_id)}


@router.post("/api/model-providers/{provider_id}/models")
def create_model(provider_id: str, payload: dict = Body(default={})):
    if provider_store.provider_of(provider_id) is None:
        raise HTTPException(status_code=404, detail=f"找不到 provider {provider_id}")
    body = dict(payload)
    body["provider"] = provider_id
    try:
        return {"model": provider_store.upsert_model(body)}
    except ERRORS as exc:
        _bad(exc)


@router.put("/api/model-providers/{provider_id}/models/{model_name:path}")
def update_model(provider_id: str, model_name: str, payload: dict = Body(default={})):
    model_id = f"{provider_id}/{model_name}"
    if provider_store.model_of(model_id) is None:
        raise HTTPException(status_code=404, detail=f"找不到模型 {model_id}")
    body = dict(payload)
    body["provider"] = provider_id
    try:
        return {"model": provider_store.upsert_model(body, model_id)}
    except ERRORS as exc:
        _bad(exc)


@router.delete("/api/model-providers/{provider_id}/models/{model_name:path}")
def delete_model(provider_id: str, model_name: str):
    model_id = f"{provider_id}/{model_name}"
    try:
        return provider_store.remove_model(model_id)
    except ERRORS as exc:
        _bad(exc)


# --------------------------------------------------------------------- 协议

@router.get("/api/model-protocol/presets")
def list_presets():
    return {"presets": model_protocol.presets()}


@router.post("/api/model-protocol/validate")
def validate_protocol(payload: dict = Body(default={})):
    """保存前校验：红线不满足就是 400，不是「警告」。"""
    base = str(payload.get("base") or "")
    protocol = payload.get("protocol") or payload
    try:
        clean = model_protocol.validate(protocol, base)
    except ERRORS as exc:
        _bad(exc)
    return {"protocol": clean}


@router.post("/api/model-protocol/preview")
def preview_protocol(payload: dict = Body(default={})):
    """零网络本地试跑：不发请求，跑生产同一套渲染，Key 固定显示成掩码。"""
    provider = payload.get("provider") or {}
    if isinstance(provider, str):
        provider = provider_store.provider_of(provider) or {}
    model = payload.get("model") or {"protocol": payload.get("protocol") or {}}
    context = payload.get("context") or {}
    if not isinstance(context, dict):
        raise HTTPException(status_code=400, detail="context 必须是对象")
    return model_protocol.preview(provider, model, context)


@router.post("/api/model-providers/migrate")
def migrate_legacy():
    """把老 `external_models.json` 的登记导入三张表（幂等，不改旧文件）。"""
    return provider_store.migrate_legacy()


@router.get("/api/model-providers/summary")
def provider_summary():
    """给其它页面用的一行摘要：有几个连接、几个可用、几条 Key 已配。"""
    data = provider_store.summary()
    missing = [p["id"] for p in data["providers"] if not p.get("has_key")
               and (p.get("auth") or {}).get("mode") != "none"]
    return {"counts": data["counts"], "missing_key": missing,
            "policies": [p["id"] for p in data["policies"]]}
