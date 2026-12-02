# -*- coding: utf-8 -*-
"""资产库路由：列表 / 分面 / 详情 / 编辑 / 回收站 / 手动入库钩子。

两条与本版本范围有关的约定：
  * 没有 `/api/assets/scan`（目录扫描）与 `/api/assets/sync/*`（自动同步）——
    库只收用户显式保存的素材，这是产品决定，不是没做完。
  * 全部用普通 `def`（FastAPI 放线程池）：路由里是同步 sqlite 与 PIL，
    写在 `async def` 里会卡住事件循环（AGENTS R7）。
"""
from __future__ import annotations

import json
import uuid
from typing import Optional

import time

from fastapi import APIRouter, Body, HTTPException
from fastapi.responses import FileResponse

from . import (asset_query, asset_templates, assets, canvas_store, inspiration,
               prompt_sources, style_catalog)

router = APIRouter()


# ------------------------------- 灵感市集 · 来源 -------------------------------
# 内置 7 个 GitHub 提示词库（经聚合仓库拉 JSON），支持自定义来源。
# 静态路径必须排在 `/api/inspirations/{item_id}` 之前，否则 "sources" 会被当成条目 id。

@router.get("/api/inspirations/sources")
def list_inspiration_sources():
    """来源清单 + 缓存状态。首次调用会把没有缓存的来源丢到后台去拉，不等它。"""
    rows = prompt_sources.status()
    return {"sources": rows, "enabled": sum(1 for row in rows if row["enabled"]),
            "cached": sum(1 for row in rows if row["state"] in ("ready", "stale")),
            "total": sum(row["count"] for row in rows if row["enabled"])}


@router.post("/api/inspirations/sources")
def add_inspiration_source(payload: dict = Body(default={})):
    """自定义来源：先真拉一次做校验，拉不到就不存，免得列表里多一条永远空的。"""
    try:
        source = prompt_sources.add_source(
            str(payload.get("name") or ""), str(payload.get("url") or ""),
            str(payload.get("note") or ""))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"source": source}


@router.post("/api/inspirations/sources/{source_id}/refresh")
def refresh_inspiration_source(source_id: str):
    try:
        return prompt_sources.refresh(source_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="来源不存在")


@router.patch("/api/inspirations/sources/{source_id}")
def patch_inspiration_source(source_id: str, payload: dict = Body(default={})):
    enabled = payload.get("enabled")
    try:
        source = prompt_sources.set_source(
            source_id,
            enabled=None if enabled is None else bool(enabled),
            name=payload.get("name"), url=payload.get("url"))
    except KeyError:
        raise HTTPException(status_code=404, detail="来源不存在")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"source": source}


@router.delete("/api/inspirations/sources/{source_id}")
def remove_inspiration_source(source_id: str):
    try:
        result = prompt_sources.remove_source(source_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    result.update(inspiration.forget_source(source_id))
    return result


@router.get("/api/inspirations/cover")
def inspiration_cover(url: str, w: int = 0):
    """远端封面：按需下载 + 本地缓存（`assets/output/inspiration/remote/`）。

    直接让浏览器打 raw.githubusercontent / jsdelivr 在国内一半是超时，
    这里由服务端取一次并落盘，之后同一张图不再走网络。
    """
    try:
        path = prompt_sources.cover_file(url, width=max(0, min(int(w or 0), 2048)))
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    return FileResponse(path)


@router.get("/api/inspirations/cache")
def inspiration_cache_stats(fresh: bool = False):
    """本地封面缓存：占多少盘、每个来源下到第几张、有没有正在跑的任务。"""
    return prompt_sources.cache_stats(force=fresh)


@router.post("/api/inspirations/cache/prefetch")
def inspiration_cache_prefetch(payload: dict = Body(default={})):
    """把封面下载到本地（后台跑，前端轮询进度）。`source` 为空即全部启用来源。"""
    try:
        return prompt_sources.start_prefetch(
            str(payload.get("source") or ""), bool(payload.get("force")))
    except KeyError:
        raise HTTPException(status_code=404, detail="来源不存在")
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc))


@router.get("/api/inspirations/cache/prefetch")
def inspiration_cache_prefetch_state():
    return prompt_sources.prefetch_state()


@router.post("/api/inspirations/cache/prefetch/cancel")
def inspiration_cache_prefetch_cancel():
    return prompt_sources.cancel_prefetch()


@router.delete("/api/inspirations/cache")
def inspiration_cache_clear(source: str = "", legacy: bool = False):
    """清掉本地封面缓存（可再下载，不动资产库里已入库的副本）。"""
    return prompt_sources.clear_covers(source, legacy=legacy)


@router.get("/api/inspirations")
def list_inspirations(q: str = "", category: str = "", style: str = "", tag: str = "",
                      favorite: Optional[bool] = None, source: str = "",
                      limit: int = 0, offset: int = 0):
    return inspiration.list_items(q=q, category=category, style=style, tag=tag,
                                  favorite=favorite, source=source,
                                  limit=limit, offset=offset)


@router.get("/api/inspirations/facets")
def inspiration_facets(source: str = ""):
    return inspiration.facets(source=source)



@router.get("/api/inspirations/{item_id}")
def get_inspiration(item_id: str):
    try:
        return {"item": inspiration.get_item(item_id)}
    except KeyError:
        raise HTTPException(status_code=404, detail="灵感条目不存在")


@router.get("/api/inspirations/{item_id}/pack")
def inspiration_pack(item_id: str):
    """复刻载荷：提示词 / 负面词 / 推荐尺寸 / 模型偏好。"""
    try:
        return inspiration.prompt_pack(item_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="灵感条目不存在")


@router.get("/api/inspirations/{item_id}/image")
def inspiration_image(item_id: str):
    """原图（详情用）。列表走 /api/media-preview 的缩略图，别每张都拉原图。"""
    try:
        path = inspiration.image_file(item_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="灵感条目不存在")
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="示例图未随包分发")
    return FileResponse(path)


@router.get("/api/inspirations/{item_id}/asset-url")
def inspiration_asset_url(item_id: str):
    """给画布节点用的地址：必须是 /assets/... 的本地静态路径。

    画布渲染会把它再套一层 `/api/media-preview`，那个只认本地文件；
    直接塞 `/api/inspirations/...` 会 404 成一张破图（踩过）。
    远端条目在这里顺手落一次盘，之后走缓存。
    """
    try:
        path = inspiration.image_file(item_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="灵感条目不存在")
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=f"封面还没落到本地：{exc}")
    url = inspiration.media_url(path)
    if not url:
        raise HTTPException(status_code=404, detail="封面不在 output 目录下，无法给画布引用")
    return {"item_id": item_id, "url": url}


@router.post("/api/inspirations/{item_id}/favorite")
def favorite_inspiration(item_id: str, payload: dict = Body(default={})):
    value = payload.get("favorite")
    try:
        return {"item": inspiration.set_favorite(item_id, None if value is None else bool(value))}
    except KeyError:
        raise HTTPException(status_code=404, detail="灵感条目不存在")


@router.post("/api/inspirations/{item_id}/collect")
def collect_inspiration(item_id: str):
    """存入资产库：示例图 + 提示词 + 标签 + 推荐参数，一条 DB 记录。"""
    try:
        return inspiration.collect(item_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="灵感条目不存在")
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="示例图未随包分发，无法入库")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


def _canvas_node_for_media(kind: str, url: str, name: str, prompt: str,
                           node_id: str, x: int, y: int, **identity) -> dict:
    """上画布的节点形状：有提示词 = 一个生成节点，没提示词 = 一个素材节点。

    提示词和素材放同一个节点里（图片进 images[0]、视频进 segments[0].refs /
    materials），不再拆成「提示词卡 + 参考图卡」两个节点，也不猜连线——
    用户从详情弹窗点「加入画布」要的是能直接改提示词继续生成的一台节点。

    nodeKind 必须是 'gen'：素材卡的 isAssetCard() 会把输入框藏掉，
    生成节点写成 asset 就没地方改提示词（test_core 有这条回归）。
    """
    ident = {k: v for k, v in identity.items() if v}
    ref = {"url": url, "kind": kind or "image", "name": name or ""}
    ref.update(ident)
    if not prompt:
        return {
            "id": node_id, "type": "output",
            "x": x, "y": y, "w": 332, "h": 244,
            "name": name or "", "images": [ref],
        }
    if str(kind or "").lower() == "video":
        seg_id = uuid.uuid4().hex[:8]
        return {
            "id": node_id, "type": "minimax", "nodeKind": "gen",
            "x": x, "y": y, "w": 430, "h": 266,
            "duration": 5, "aspectRatio": "16:9", "megapixels": 0.7,
            "selectedSegmentId": seg_id, "playhead": 0,
            "segments": [{
                "id": seg_id, "start": 0, "duration": 5, "prompt": prompt,
                "aspectRatio": "16:9", "megapixels": 0.7,
                "refs": [dict(ref)], "result": None, "results": [],
                "trimIn": 0, "trimOut": 5,
            }],
            "materials": [dict(ref)], "inputs": [], "running": False,
            "name": name or "",
        }
    return {
        "id": node_id, "type": "image", "nodeKind": "gen",
        "x": x, "y": y, "w": 332, "h": 244,
        "prompt": prompt, "images": [ref], "name": name or "",
    }


@router.post("/api/inspirations/{item_id}/to-canvas")
def inspiration_to_canvas(item_id: str, payload: dict = Body(default={})):
    """加入画布：有提示词就建一台生成节点（按条目 kind 选图/视频），
    没有就只放参考图素材。提示词与参考图在同一个节点里，不额外连线。
    """
    canvas_id = str(payload.get("canvas_id") or "")
    if not canvas_id:
        raise HTTPException(status_code=400, detail="缺少 canvas_id")
    try:
        pack = inspiration.prompt_pack(item_id)
        item = inspiration.get_item(item_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="灵感条目不存在")

    # 参考图取本地落盘副本（远端封面在这一步下载并缓存），拿不到就只放提示词节点：
    # 缺一张参照图不该让「加入画布」整个失败。
    image_url = ""
    try:
        image_url = inspiration.media_url(inspiration.image_file(item_id))
    except FileNotFoundError:
        if not pack.get("remote"):
            raise HTTPException(status_code=404, detail="示例图未随包分发")

    stamp = int(time.time() * 1000)
    prompt = str(pack.get("prompt") or "").strip()
    if image_url:
        node = _canvas_node_for_media(
            kind=str(item.get("kind") or "image"), url=image_url,
            name=pack["title"], prompt=prompt,
            node_id=f"ins_{stamp:x}", x=120, y=120,
            inspirationId=item_id,
        )
    else:
        # 封面没落盘：别往生成节点里塞一张空图显示破图，退回纯提示词卡
        node = {
            "id": f"prompt_{stamp:x}", "type": "prompt", "nodeKind": "gen",
            "x": 120, "y": 120, "w": 320, "h": 220,
            "text": prompt, "title": pack["title"],
        }
    nodes = [node]
    try:
        canvas_store.append_node(canvas_id, node)
    except KeyError:
        raise HTTPException(status_code=404, detail="画布不存在")
    return {"canvas_id": canvas_id, "nodes": nodes,
            "canvas_url": f"/h3/{canvas_id}"}


# ------------------------------- 提示词模板 -------------------------------
# 模板没有物理文件，独立于文件型资产库；资产页「模板」tab 用它。

@router.get("/api/asset-templates")
def list_asset_templates(kind: str = ""):
    return {"templates": asset_templates.list_templates(kind)}


@router.post("/api/asset-templates/render")
def render_asset_template(payload: dict = Body(default={})):
    """把用户填的字段套进模板，返回最终提示词 / 负面词 / 推荐参数。"""
    tid = str(payload.get("id") or payload.get("template_id") or "")
    values = payload.get("values") if isinstance(payload.get("values"), dict) else payload
    try:
        return asset_templates.render(tid, values)
    except KeyError:
        raise HTTPException(status_code=404, detail=f"模板不存在：{tid}")


# ------------------------------- 画面风格 / 角色版式 -------------------------------
# 项目级风格与节点级覆盖共用这一份词表：前端只渲染，不再抄一份词。

@router.get("/api/styles")
def list_styles():
    return style_catalog.payload()


@router.post("/api/styles/layout-prompt")
def render_layout_prompt(payload: dict = Body(default={})):
    """版式模板套人物描述，返回可直接写进节点的提示词。

    和 asset-templates/render 的区别：那份是按「模板 id + 字段」渲染的资产模板，
    这份只服务画布面板里的版式快选（{desc} 一个占位符）。
    """
    lid = str(payload.get("id") or payload.get("layout_id") or "")
    desc = str(payload.get("desc") or "").strip()
    item = style_catalog.layout_of(lid)
    if not item:
        raise HTTPException(status_code=404, detail=f"版式不存在：{lid}")
    prompt = str(item.get("prompt") or "").replace("{desc}", desc or "（待填人物描述）")
    return {"id": lid, "name": item["name"], "aspect": item.get("aspect") or "16:9",
            "prompt": prompt}


# ------------------------------- 只读 -------------------------------

@router.get("/api/assets")
def list_assets(kind: str = "", q: str = "", source: str = "", category: str = "",
                model: str = "", tag: str = "", limit: int = 200, offset: int = 0,
                sort: str = "updated", prompt: Optional[bool] = None,
                favorite: Optional[bool] = None, trash: bool = False,
                deleted: bool = False):
    return asset_query.list_assets(
        kind=kind, query=q, source=source, category=category, model=model, tag=tag,
        limit=limit, offset=offset, sort=sort, has_prompt=prompt, favorite=favorite,
        include_deleted=False, only_deleted=trash or deleted)


@router.get("/api/assets/facets")
def asset_facets():
    """左栏分类树 / 标签云 / 来源计数，一次给全。"""
    return asset_query.facets()


@router.get("/api/assets/stats")
def asset_stats():
    return asset_query.stats()


# ------------------------------- 批量 -------------------------------
# 静态路径必须排在 `/{asset_id}` 之前，否则 "batch" 会被当成资产 id。

@router.post("/api/assets/batch")
def batch_assets(payload: dict = Body(default={})):
    """批量删除 / 恢复：`action` 取 trash（默认）、purge、restore。"""
    ids = payload.get("ids")
    if not isinstance(ids, list):
        raise HTTPException(status_code=400, detail="ids 必须是数组")
    return assets.batch(ids, str(payload.get("action") or "trash"),
                        force=bool(payload.get("force")))


@router.post("/api/assets/trash/empty")
def empty_asset_trash(payload: dict = Body(default={})):
    """清空回收站：被画布引用的跳过并回报。"""
    return assets.empty_trash(int(payload.get("limit") or 500))


# ------------------------------- 手动入库 -------------------------------

@router.post("/api/hooks/capture")
def hook_capture(payload: dict = Body(default={})):
    """画布右键「保存到我的资产」走这里：一个节点一条，按 URL/sha1 去重。

    这是本版本**唯一**的画布 → 资产库通道；没有自动收取。
    """
    try:
        asset = assets.capture(payload)
    except FileNotFoundError:
        raise HTTPException(status_code=404,
                            detail=f"文件不存在：{payload.get('path') or payload.get('url')}")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"asset": asset, "id": asset["id"], "url": asset["url"]}


# ------------------------------- 单条 -------------------------------

@router.get("/api/assets/{asset_id}")
def get_asset(asset_id: str):
    try:
        return asset_query.detail(asset_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="资产不存在")


@router.patch("/api/assets/{asset_id}")
def patch_asset(asset_id: str, payload: dict = Body(default={})):
    try:
        asset = assets.update_asset(
            asset_id, name=payload.get("name"), tags=payload.get("tags"),
            category=payload.get("category"), prompt=payload.get("prompt"),
            favorite=payload.get("favorite"))
    except KeyError:
        raise HTTPException(status_code=404, detail="资产不存在")
    return {"asset": asset}


@router.delete("/api/assets/{asset_id}")
def remove_asset(asset_id: str, force: bool = False, purge: bool = False,
                 payload: dict = Body(default={})):
    """默认进回收站（软删）；`purge=1` 才删文件，被画布引用时要 `force=1`。"""
    try:
        return assets.delete_asset(asset_id, force=force or bool(payload.get("force")),
                                   purge=purge or bool(payload.get("purge")))
    except KeyError:
        raise HTTPException(status_code=404, detail="资产不存在")
    except PermissionError as exc:
        raise HTTPException(status_code=409, detail=json.loads(str(exc)))


@router.post("/api/assets/{asset_id}/restore")
def restore_asset(asset_id: str):
    if not assets.get_asset(asset_id):
        raise HTTPException(status_code=404, detail="资产不存在")
    return assets.restore_asset(asset_id)


@router.post("/api/assets/{asset_id}/to-canvas")
def asset_to_canvas(asset_id: str, payload: dict = Body(default={})):
    """资产上画布：有提示词 = 一台生成节点，没提示词 = 一个素材节点。

    从灵感市集存进来的资产是「图 + 提示词」成对的。以前拆成提示词卡 + 参考图卡
    两个节点、不连线，用户还得自己把提示词粘进生成节点；现在直接按素材 kind
    建图片/视频生成节点，提示词写进去、素材作参考图放同一个节点，拿到就能继续跑。

    `with_prompt=False` 是显式「只插素材」；省略或 True 都按「有提示词就带」。
    落点接在已有节点右侧，不叠在老内容上。
    """
    asset = assets.get_asset(asset_id)
    if not asset:
        raise HTTPException(status_code=404, detail="资产不存在")
    canvas_id = str(payload.get("canvas_id") or "")
    if not canvas_id:
        raise HTTPException(status_code=400, detail="缺少 canvas_id")
    try:
        canvas = canvas_store.load_canvas(canvas_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="画布不存在")

    prompt_text = str(asset.get("prompt") or "").strip()
    want_prompt = payload.get("with_prompt")
    want_prompt = bool(prompt_text) if want_prompt is None else (bool(want_prompt) and bool(prompt_text))

    # 落点：接在已有节点右侧，竖向对齐最上面那个（不是固定 120 —— 会叠在老内容上）
    right = 0.0
    top = None
    for node in canvas.get("nodes") or []:
        if not isinstance(node, dict):
            continue
        right = max(right, float(node.get("x") or 0) + float(node.get("w") or 332))
        node_y = float(node.get("y") or 0)
        top = node_y if top is None else min(top, node_y)
    x = (right + 80) if right else 120.0
    y = 120.0 if top is None else top

    tag = uuid.uuid4().hex[:8]
    node = _canvas_node_for_media(
        kind=asset.get("kind") or "image",
        url=asset.get("url") or "",
        name=asset.get("name") or "",
        # with_prompt=False 是用户点「插入素材」，显式不要生成节点
        prompt=prompt_text if want_prompt else "",
        node_id=f"asset_{tag}", x=round(x), y=round(y),
        assetId=asset_id,
    )
    canvas_store.append_node(canvas_id, node)
    return {"canvas_id": canvas_id, "asset_id": asset_id, "nodes": [node],
            "with_prompt": want_prompt, "canvas_url": f"/h3/{canvas_id}"}
