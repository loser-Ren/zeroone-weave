# -*- coding: utf-8 -*-
"""版本更新检查与 ComfyUI 显存这两个轻量运维接口。

为什么单独一个文件：这两件事都不属于厂商层（`routes_provider`）也不属于生成
链路（`routes_gen`），但它们都是「用户偶尔点一下」的运维动作，放在一起比各
自散落更好找。接口约定与 `routes_agent.py` 一致：配置类错误 400，找不到 404。

这两个接口都**不碰任务链路**：不占执行位、不进队列、不影响在跑的任务。
"""
from __future__ import annotations

from fastapi import APIRouter, Body, HTTPException, Query

from . import channels, comfy, distribution, exec_pool, update_check

router = APIRouter()


# ---------------------------------------------------------------- 版本更新
# `force=1` 跳过缓存：用户手动点「检查更新」时不该看到一个六小时前的结果。
# 不带 force 时按缓存走，前端可以在启动时无成本地调一次。
@router.get("/api/update")
def read_update(force: int = 0) -> dict:
    """只查有没有新版本，不下载、不安装。"""
    return {"ok": True, **update_check.status(force=bool(force))}


# ---------------------------------------------------------------- 安装包下载
# 「最新安装包在哪」只有一份配置（数据目录的 distribution.json），网页版与桌面版
# 都从这一处取。这里只读不写：改配置是用户/发布脚本直接编辑那个 JSON 的事，
# 不给 HTTP 开一个能改下载地址的写口子。
@router.get("/api/dist")
def read_dist(ensure_file: int = 0) -> dict:
    """返回安装包分发配置。

    `ensure_file=1` 时顺带把默认配置落成文件 —— 前端首次打开「关于」时用，
    让用户立刻有一份可以照着改的东西可看。
    """
    if ensure_file:
        distribution.ensure_file()
    return {"ok": True, **distribution.status()}


# ---------------------------------------------------------------- ComfyUI 显存
FREE_MODES = ("unload", "free")


def _node_target(key: str) -> dict:
    """把渠道页的节点 key（`<pid>:<endpoint_id>`）解析成 comfy 能吃的路由对象。

    **认不出来就报错，绝不回落默认执行端。** 多端点池下「以为在 A 机释放、其实打了
    B 机」的后果是：用户看着 A 机的显存没降，又去点第二次、第三次，而 B 机上的
    模型被反复卸载。宁可让前端弹一句「这个节点已经不在了」。
    """
    wanted = str(key or "").strip()
    if not wanted:
        raise HTTPException(status_code=400, detail="node 不能为空")
    node = next((n for n in channels.available_nodes() if n.get("key") == wanted), None)
    if node is None:
        raise HTTPException(status_code=404,
                            detail="这个节点已不在渠道里（可能刚被删除或停用），刷新页面再试")
    pid = str(node.get("pid") or "")
    cfg = exec_pool.load(pid)
    endpoint = next((ep for ep in cfg.get("endpoints") or []
                     if ep.get("id") == node.get("endpoint_id")), None)
    if endpoint is None:
        raise HTTPException(status_code=404, detail="这个节点的执行端配置已经不存在了")
    return exec_pool.target_of(endpoint, cfg, pid)


# 手动释放是**整台服务级**操作：共享机器上会连带影响别人。所以：
#   - 默认 `mode=unload`（只卸模型，保留执行缓存），清缓存必须显式要；
#   - 队列里有任务时默认跳过（wait_idle），并如实说明跳过了；
#   - 结果里带回 queue 条数与释放前后读数，让用户知道发生了什么。
# 为什么不直接用两个布尔：布尔默认值一旦写反就是不可逆的副作用。用模式名，
# 调用方必须从两个词里挑一个，没有「不说就全清」这条路。
@router.post("/api/comfy/free")
def free_comfy_memory(payload: dict = Body(default={})) -> dict:
    mode = str(payload.get("mode") or "unload").strip().lower()
    if mode not in FREE_MODES:
        raise HTTPException(status_code=400, detail="mode 只能是 unload（卸模型）或 free（连缓存一起清）")
    wait_idle = bool(payload.get("wait_idle", True))
    node = str(payload.get("node") or "").strip()
    target = _node_target(node) if node else None
    result = comfy.free_memory(unload_models=True, free_cache=(mode == "free"),
                               wait_idle=wait_idle, target=target)
    return {"ok": bool(result.get("ok")), "mode": mode, "node": node, **result}


@router.get("/api/comfy/memory")
def read_comfy_memory(node: str = Query("", description="节点 key；留空读默认执行端")) -> dict:
    """只读显存占用。无副作用，前端可以放心轮询（比如释放后再点一次看降没降）。"""
    target = _node_target(node.strip()) if node.strip() else None
    stats = comfy.vram(target=target)
    return {"ok": bool(stats.get("ok")), "node": node, **stats}
