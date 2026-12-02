# -*- coding: utf-8 -*-
"""节点类型包：把一份类型声明装进本机扩展目录（`data/canvas-node-types/`）。

为什么要有这层：类型目录（`node_spec`）早就支持扩展目录，但「怎么把声明放进去」
一直只有两条路 —— 手动丢文件，或随插件 manifest 发。想在画布上直接「上传一个自己的
节点类型」就没有入口，于是每次加一个 Markdown 卡、一个外部接口卡，都得先知道
`data/` 在哪。这里补的只是入口，不新增语义：

  校验 → 落盘（一份声明一个文件）→ 目录下次读取就能看见。

三条边界：
  * 只写扩展目录，**不碰** `workflows/_spec/node_types.json`（内置契约是随仓库分发的）；
  * 内置 id 不可覆盖，写之前先挡掉（与 `node_spec._merge` 的规矩一致）；
  * 卸载按文件删 —— 一个文件里塞了多个类型时会一起消失，这是刻意的：
    文件是用户自己放的，删文件比按 id 抠声明更可预期。
"""
from __future__ import annotations

import json
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Body, HTTPException

from . import import_guard, node_spec

router = APIRouter()

MAX_INSTALL = 20


def _root() -> Path:
    return node_spec.ext_dir()


def _norm(payload: Any) -> list[dict]:
    """三种入参形态都收：单条声明 / {types:[...]} / {doc:{...}}。"""
    doc = payload if isinstance(payload, dict) else {}
    if isinstance(doc.get("doc"), dict):
        doc = doc["doc"]
    if isinstance(doc.get("types"), list):
        rows = doc["types"]
    else:
        rows = [doc]
    return [row for row in rows if isinstance(row, dict) and row.get("id")]


def _installed_file(type_id: str) -> Path:
    return _root() / f"{type_id}.json"


@router.get("/api/canvas/node-type-pack")
def list_installed():
    """本机扩展目录里装了哪些类型（按文件来源分组，方便界面列出「我装的节点」）。"""
    root = _root()
    rows: list[dict] = []
    problems: list[dict] = []
    disabled = node_spec.disabled_map()
    if root.is_dir():
        for path in sorted(root.glob("*.json")):
            if path.name.startswith((".", "_")):
                continue
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                problems.append({"file": path.name, "reason": f"不是合法 JSON：{exc}"})
                continue
            decls = raw.get("types") if isinstance(raw, dict) and isinstance(raw.get("types"), list) \
                else [raw]
            ids = [str(item.get("id") or "") for item in decls if isinstance(item, dict)]
            ids = [item for item in ids if item]
            rows.append({"file": path.name, "types": ids,
                         "disabled": [item for item in ids if item in disabled],
                         "path": path.as_posix()})
    return {"root": root.as_posix(), "files": rows,
            "types": [item["id"] for item in node_spec.registry()["types"]
                      if item.get("source", "").startswith("extension:")],
            # 禁用中的类型：文件还在、菜单里不出现，界面靠这份清单给「恢复」入口
            "disabled": [{"id": tid, **meta} for tid, meta in sorted(disabled.items())],
            "problems": problems}


@router.post("/api/canvas/node-type-pack/install")
def install_node_type(payload: Any = Body(default={})):
    """装一份类型声明。全部不合规就 400，部分合规则装能装的那些并在 rejected 里报剩的。"""
    decls = _norm(payload)
    if not decls:
        raise HTTPException(status_code=400, detail={
            "code": "no_type", "message": "没有可安装的类型声明（至少要有 id）"})
    if len(decls) > MAX_INSTALL:
        raise HTTPException(status_code=400, detail={
            "code": "too_many", "message": f"一次最多装 {MAX_INSTALL} 个类型，收到 {len(decls)} 个"})
    builtin = node_spec.builtin_ids()
    accepted: list[str] = []
    files: list[str] = []
    rejected: list[dict] = []
    warnings: dict[str, list[dict]] = {}
    root = _root()
    for decl in decls:
        tid = str(decl.get("id") or "").strip()
        try:
            # 沙箱：先消毒（x-* / default 长度、外链 endpoint、嵌套深度），再走正式校验
            decl = import_guard.scrub_node_decl(decl)
            item = node_spec.validate(decl)
        except node_spec.NodeSpecError as exc:
            rejected.append({"id": tid[:64], "code": exc.code, "reason": exc.message})
            continue
        except HTTPException as exc:
            detail = exc.detail if isinstance(exc.detail, dict) else {"message": str(exc.detail)}
            rejected.append({"id": tid[:64], "code": detail.get("code", "unsafe_decl"),
                             "reason": detail.get("message", "声明不合规")})
            continue
        if item["id"] in builtin:
            rejected.append({"id": item["id"], "code": "builtin_locked",
                             "reason": "内置类型 id 不可覆盖"})
            continue
        # 能装上、但界面上不会按预期生效的地方：不拦安装，但要跟着结果一起回给用户
        rows = node_spec.lint(decl, item)
        if rows:
            warnings[item["id"]] = rows
        try:
            root.mkdir(parents=True, exist_ok=True)
            path = _installed_file(item["id"])
            body = {"format": node_spec.FORMAT, "version": node_spec.VERSION, "types": [decl]}
            path.write_text(json.dumps(body, ensure_ascii=False, indent=2) + "\n",
                            encoding="utf-8")
        except OSError as exc:
            rejected.append({"id": item["id"], "code": "write_failed",
                             "reason": f"写不进扩展目录：{exc}"})
            continue
        accepted.append(item["id"])
        files.append(path.as_posix())
    if not accepted:
        raise HTTPException(status_code=400, detail={
            "code": "all_rejected", "message": "没有一条类型通过校验", "rejected": rejected})
    return {"ok": True, "installed": accepted, "files": files, "rejected": rejected,
            "warnings": warnings,
            "types": [node_spec.get(tid) for tid in accepted]}


@router.get("/api/canvas/node-type-pack/export")
def export_pack():
    """把本机装过的类型声明打成一个包 —— 换台机器一次装上，不用逐个找文件。

    导出的是**扩展目录里的原始声明**（不是注册表归一化后的那份）：`note`、`x-` 键、
    原始 `version` 都原样带走，装回去与原来逐字一致。插件声明的类型不在扩展目录里，
    不导出 —— 它们随插件分发，写进包里会被装成一份「插件的副本」，插件卸了它还在。
    """
    root = _root()
    types: list[dict] = []
    seen: set[str] = set()
    problems: list[dict] = []
    files = 0
    if root.is_dir():
        for path in sorted(root.glob("*.json")):
            if path.name.startswith((".", "_")):
                continue
            files += 1
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                problems.append({"file": path.name, "reason": f"不是合法 JSON：{exc}"})
                continue
            decls = raw.get("types") if isinstance(raw, dict) and isinstance(raw.get("types"), list) \
                else [raw]
            for decl in decls:
                if not isinstance(decl, dict) or not decl.get("id"):
                    continue
                tid = str(decl["id"])
                if tid in seen:
                    problems.append({"file": path.name, "id": tid[:64], "reason": "重复 id，已跳过"})
                    continue
                seen.add(tid)
                types.append(decl)
    return {"format": node_spec.FORMAT, "version": node_spec.VERSION,
            "exported_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "root": root.as_posix(), "files": files, "types": types, "problems": problems}


@router.post("/api/canvas/node-type-pack/register")
def register_document_types(payload: Any = Body(default={})):
    """把「画布文件自带的类型定义」登记到内存，**不落盘**。

    画布页「导入画布」走的是前端建画布那条路（先 POST 空画布再 PUT 节点），
    不经过 `POST /api/canvases/import`，所以那份登记逻辑轮不到它 —— 文件里的
    `nodeTypes` 会被前端的 parseCanvasDocument() 丢掉，别人机器上导进来的笔记卡
    就退回空图卡。这里把同一条登记通道单独露出来给前端用。

    与安装的区别：这是「看一眼这个文件」的临时登记（进程内有效，重启即忘），
    长期使用仍要 `node-type-pack/install` 落到 `data/canvas-node-types/`。
    """
    decls = payload.get("types") if isinstance(payload, dict) else payload
    report = node_spec.register_document(decls)
    return {**report, "ok": True, "persisted": False}


@router.delete("/api/canvas/node-type-pack/{type_id}")
def uninstall_node_type(type_id: str):
    """按类型 id 删掉对应的扩展文件。内置类型没有文件可删，直接 400 说清楚。

    连带清理两样东西，否则「卸载」只是半个动作、用户还得手动翻目录：
      * 禁用清单里这个 id 的记录（文件都没了，留着只会让以后重装莫名其妙是禁用态）；
      * 以这个类型为节点的工具包目录 `data/canvas-tools/<id>/`（配方 + manifest）。
    卸载是用户明确要「从本机拿掉」，连带清理才符合预期；数据仍在画布文件里。
    """
    tid = str(type_id or "").strip()
    if not node_spec.ID_RE.match(tid):
        raise HTTPException(status_code=400, detail={
            "code": "bad_id", "message": f"类型 id 不合法：{tid[:64]}"})
    if tid in node_spec.builtin_ids():
        raise HTTPException(status_code=400, detail={
            "code": "builtin_locked", "message": "内置类型没有扩展文件，不能卸载"})
    path = _installed_file(tid)
    if not path.is_file():
        raise HTTPException(status_code=404, detail={
            "code": "not_installed", "message": f"扩展目录里没有 {tid}.json"})
    try:
        path.unlink()
    except OSError as exc:
        raise HTTPException(status_code=500, detail={
            "code": "remove_failed", "message": f"删不掉：{exc}"}) from exc
    # 禁用记录随文件一起消失：留着它，以后重新装同一个类型会「装上却看不见」
    if tid in node_spec.disabled_ids():
        try:
            node_spec.set_disabled(tid, False)
        except node_spec.NodeSpecError:
            pass
    removed_tools = _remove_tools_for_node(tid)
    node_spec.reset_cache()
    return {"ok": True, "removed": tid, "file": path.as_posix(),
            "removed_tools": removed_tools,
            "still_defined": not node_spec.get(tid).get("external")}


def _remove_tools_for_node(node_id: str) -> list[str]:
    """删掉 node 段指向这个类型的工具包目录。返回被删的工具包 id。"""
    from . import routes_canvas_tools

    root = routes_canvas_tools.tool_root()
    removed: list[str] = []
    if not root.is_dir():
        return removed
    for manifest in sorted(root.glob("*/manifest.json")):
        try:
            raw = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        node = raw.get("node") if isinstance(raw, dict) else {}
        if not isinstance(node, dict) or str(node.get("id") or "") != node_id:
            continue
        tid = manifest.parent.name
        shutil.rmtree(manifest.parent, ignore_errors=True)
        removed.append(tid)
    return removed


@router.post("/api/canvas/node-type-pack/{type_id}/disable")
def disable_node_type(type_id: str):
    """禁用：文件不动，只是不让它进注册表（菜单不出现、不接管已有节点）。"""
    return _set_disabled(type_id, True)


@router.post("/api/canvas/node-type-pack/{type_id}/enable")
def enable_node_type(type_id: str):
    """恢复：从禁用清单里划掉，下次读目录就重新可见。"""
    return _set_disabled(type_id, False)


def _set_disabled(type_id: str, on: bool):
    tid = str(type_id or "").strip()
    installed = _installed_file(tid).is_file()
    if on:
        # 插件声明的类型有自己的一套启停（插件管理），这里再开一个开关只会让人
        # 搞不清哪个生效；禁用清单只服务于「扩展目录里的那一份声明」。
        src = str(node_spec.get(tid).get("source") or "")
        if src.startswith("plugin:"):
            raise HTTPException(status_code=400, detail={
                "code": "plugin_managed",
                "message": "这个类型来自插件：请到插件管理里停用插件，而不是在这里禁用"})
    label = str(node_spec.get(tid).get("label") or "") if (on and installed) else ""
    try:
        node_spec.set_disabled(tid, on, label=label)
    except node_spec.NodeSpecError as exc:
        raise HTTPException(status_code=400, detail={
            "code": exc.code, "message": exc.message}) from exc
    return {"ok": True, "id": tid, "disabled": on, "installed": installed,
            "disabled_ids": sorted(node_spec.disabled_ids())}
