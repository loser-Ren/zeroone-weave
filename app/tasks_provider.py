# -*- coding: utf-8 -*-
"""「模型接入」模型的执行器：协议 v2 提交 + 轮询，产物落 assets/output。

与 `tasks_external.py` 的关系：两条路径的落脚点一样——共用任务表、状态值、结果结构，
前端不用区分。区别在"请求怎么发"：老路径读 `external_models.json` 的扁平映射，
这条读 `providers.json` 的协议 v2（submit / poll / response 三段声明）。

为什么不复用 `external_api.submit`：那份实现只认它自己的字段名；协议 v2 的
`pathMode` / `bodyMode` / 状态码重试这些语义都要在 `model_protocol` 里才成立。
硬合并会把两边的约束都揉糊，宁可多一个薄执行器。

取消语义：`should_stop` 命中只停止轮询，**不重新提交**——重发可能生成两份、扣两次费
（这条在 `model_protocol.run` 的注释里已经钉过，这里只是把同一个信号接进来）。
"""
from __future__ import annotations

import time

from . import config, external_api, model_protocol, provider_store


def _params(request: dict) -> dict:
    return dict(((request or {}).get("params") or {}))


def _model_id(request: dict) -> str:
    return str(_params(request).get("model") or (request or {}).get("workflow_json") or "")


def run(task_id: str, request: dict, *, update, cancel_requested) -> None:
    """跑一条协议 v2 任务。异常原样抛给 tasks.py 兜底写 failed。"""
    model_id = _model_id(request)
    model = provider_store.model_of(model_id)
    if not model:
        raise RuntimeError(f"模型 {model_id} 已不在「模型接入」里（可能被删除或改名）")
    provider = provider_store.provider_of(str(model.get("provider") or ""))
    if not provider:
        raise RuntimeError(f"模型 {model_id} 的连接已不存在，去「模型接入」重新登记")
    key = provider_store.key_of(provider)
    if not key and str((provider.get("auth") or {}).get("mode")) != "none":
        raise RuntimeError(
            f"连接「{provider.get('label') or provider.get('id')}」还没有 Key："
            "先到「模型接入」里设置，或配置它声明的环境变量")

    params = _params(request)
    ctx = {
        "prompt": str((request or {}).get("prompt") or ""),
        "params": dict(params.get("values") or {}),
        "refs": {"images": list(params.get("images") or [])},
    }
    started = time.time()
    update(task_id, status="submitting", workflow_name=model_id, started_at=started,
           remote_provider="protocol-v2", remote_endpoint=model_id)

    def on_progress(info: dict) -> None:
        if cancel_requested(task_id):
            return
        update(task_id, progress={"state": info.get("state") or "running",
                                  "text": info.get("text") or "第三方生成中",
                                  "remote": "external",
                                  "elapsed": int(info.get("elapsed") or 0)})

    try:
        out = model_protocol.run(provider, model, ctx, key=key,
                                 on_progress=on_progress,
                                 should_stop=lambda: cancel_requested(task_id))
    except model_protocol.ProtocolError as exc:
        raise RuntimeError(str(exc)) from exc

    audit = {"provider": model_id, "submit_ms": int((time.time() - started) * 1000),
             "request": out.get("audit") or {}}
    update(task_id, audit=audit)

    state = str(out.get("state") or "")
    if state == "canceled":
        update(task_id, status="canceled", error="已取消等待（任务没有重新提交）",
               finished_at=time.time())
        return
    if state == "timeout":
        raise RuntimeError(str(out.get("message") or "第三方生成超时，可凭 task_id 续查"))
    if state == "failed":
        raise RuntimeError(str(out.get("message") or "第三方生成失败"))

    # 文本模型：没有产物文件，直接把文本放进结果，不假装下载
    if out.get("mode") == "text":
        text = str(out.get("text") or "")
        update(task_id, status="succeeded", finished_at=time.time(), error="", result={
            "prompt": ctx["prompt"], "images": [], "videos": [], "audios": [],
            "texts": [text] if text else [], "files": [], "items": [],
            "outputs": [], "workflow_json": "", "type": "external",
            "provider": "external",
            "params": params, "remote_task_id": str(out.get("task_id") or ""),
            "usage": out.get("usage") or {},
            "text": text,
        })
        return

    urls = list(out.get("urls") or [])
    if not urls:
        raise RuntimeError("模型返回成功，但响应里没有产物地址（去「模型接入」用本地预览核对字段路径）")
    # 产物一律落到本地资产库：外链可能过期、可能带鉴权串，不能直接交给前端
    items, buckets = [], {"image": [], "video": [], "audio": [], "file": []}
    for url in urls:
        try:
            name, local_url = external_api.download(url)
        except Exception as exc:  # noqa: BLE001 - 单个产物失败不该毁掉整次任务
            raise RuntimeError(f"产物下载失败：{exc}") from exc
        kind = config.kind_of(name)
        items.append({"url": local_url, "kind": kind, "name": name,
                      "node_id": "", "class_type": "external"})
        buckets.setdefault(kind, []).append(local_url)

    update(task_id, status="succeeded", finished_at=time.time(), error="", result={
        "prompt": ctx["prompt"],
        "images": buckets.get("image", []),
        "videos": buckets.get("video", []),
        "audios": buckets.get("audio", []),
        "texts": [],
        "files": buckets.get("file", []),
        "items": items,
        "outputs": [item["url"] for item in items],
        "workflow_json": "",
        "type": "external",
        "provider": "external",
        "params": params,
        "remote_task_id": str(out.get("task_id") or ""),
        "usage": out.get("usage") or {},
        "protocol_version": 2,
    })
