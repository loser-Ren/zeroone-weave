# -*- coding: utf-8 -*-
"""全量 / 项目级 / 单画布导出导入（.zip 包）。

包结构：
  manifest.json            {format, version, kind, scope, project, exported_at, canvases, assets}
  canvases/<id>.json       画布（整份 JSON 原样保留，导入时重新分配 id）
  assets/<type>/<path>     画布引用到的素材（按原相对路径存放，URL 不变）

scope = "all"（默认，全部画布）| "project"（一个项目的画布）| "canvas"（指定 id 的画布）。

单画布包 = 这台画布的「关系 + 资源」：
  - 关系：整份画布 JSON，nodes / connections / viewport / params / logs / settings 全部原样带走
  - 资源：递归扫整份画布里的 /assets/ 与 /api/view 引用（不只 nodes，logs 里的成片也带走）
  - **不带**历史版本、快照、自动备份、生成任务记录——这些是运行历史，不是画布内容

项目包在 manifest 里写 project / projects，导入时即使画布没带 project 字段也能恢复分组；
导入还可以用 project_mode=target|clear 强制改挂到指定项目 / 完全不分组。

跨仓库兼容：导出仍写本仓库的 storyboard-package，但导入同时接受完整版
的 libtvs-package 包（两者结构一致，只有 format 标识不同）。

第三种布局：网页版「本地复刻」的 canvas.json + resources-manifest.json + resources/
（见 transfer_libtv.py），同一套 absorb 落盘，只是资源按包内清单定位。

设计取舍：
  - 媒体用 ZIP_STORED 且流式写入（图片/视频已压缩，再 deflate 只浪费 CPU，也不整读入内存）
  - 导入时素材“同路径同大小”直接跳过，可重复导入不产生多份
  - 画布总是生成新 id，避免覆盖本地已有画布
"""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import time
import uuid
import zipfile
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import parse_qs, unquote, urlparse

from fastapi import HTTPException

from . import canvas_store, config, media, node_spec, transfer_libtv

MANIFEST_NAME = "manifest.json"
PACKAGE_FORMAT = "storyboard-package"
# 完整版导出的包结构完全一样，只有 format 标识不同：允许互相交接
ACCEPTED_FORMATS = frozenset({PACKAGE_FORMAT, "libtvs-package"})
PACKAGE_VERSION = 1
MAX_ENTRIES = 20000
MAX_UNCOMPRESSED = 20 * 1024 * 1024 * 1024
PROJECT_MODES = {"keep", "target", "clear"}
LOCAL_HOSTS = {"127.0.0.1", "localhost", "0.0.0.0", "[::1]"}


def _iter_strings(value: Any) -> Iterable[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _iter_strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _iter_strings(item)


def _local_url(value: str) -> str:
    """只认本机资源 URL；外链 / data: / 普通文本一律不进包。

    画布里也会存 `http://127.0.0.1:3200/assets/...` 这种绝对地址，
    归一化成 `/assets/...` 后与相对 URL 共用一套落盘规则。
    """
    text = str(value or "").strip()
    if not text or len(text) > 2048:
        return ""
    if text.startswith(("http://", "https://")):
        parsed = urlparse(text)
        if (parsed.hostname or "").lower() not in LOCAL_HOSTS:
            return ""
        text = parsed.path + (("?" + parsed.query) if parsed.query else "")
    if text.startswith("/assets/") or text.startswith("/api/view"):
        return text
    return ""


def asset_urls(canvas: dict) -> set[str]:
    """扫整份画布：nodes / logs / settings / connections / 视口里都可能挂着素材 URL。

    旧实现只读 nodes，logs 里的成片与参考图会静默漏掉（实测 21 台画布有 20 处）。
    """
    found = set()
    for text in _iter_strings(canvas):
        url = _local_url(text)
        if url:
            found.add(url)
    return found


def _source_for_url(url: str) -> tuple[Path | None, str]:
    """URL → (磁盘路径, 包内相对 assets 的路径)。"""
    raw = url.split("?", 1)[0]
    if raw.startswith("/assets/"):
        rel = unquote(raw[len("/assets/"):]).replace("\\", "/").strip("/")
        if not rel or ".." in rel.split("/") or not os.path.splitext(rel)[1]:
            return None, ""
        return media.resolve_asset_url(url), rel
    if url.startswith("/api/view"):
        query = parse_qs(urlparse(url).query)
        filename = os.path.basename((query.get("filename") or [""])[0])
        file_type = "output" if (query.get("type") or ["input"])[0] == "output" else "input"
        subfolder = (query.get("subfolder") or [""])[0].strip("/")
        if not filename:
            return None, ""
        rel = f"{file_type}/{subfolder + '/' if subfolder else ''}{filename}"
        path = media.resolve_comfy_local(filename, file_type, subfolder)
        return path, rel
    return None, ""


def collect_canvases(kind: str = "h3", include_deleted: bool = False,
                     project: str | None = None,
                     canvas_ids: list[str] | None = None) -> list[dict]:
    """project 非空时只收该项目下的画布（精确匹配画布 JSON 的 project 字段）。

    canvas_ids 用于「单画布」导出：指定了 id 就不再按 kind / project 筛，
    免得非 h3 类型、未分组或回收站之外的画布被静默漏掉。
    """
    wanted = canvas_store.normalize_kind(kind) if kind else ""
    wanted_project = str(project or "").strip()
    wanted_ids = {str(item).strip() for item in (canvas_ids or []) if str(item).strip()}
    result = []
    for canvas in canvas_store.iter_canvases(include_deleted):
        if wanted_ids:
            if str(canvas.get("id") or "") in wanted_ids:
                result.append(canvas)
            continue
        if wanted and canvas_store.normalize_kind(canvas.get("kind")) != wanted:
            continue
        if wanted_project and str(canvas.get("project") or "").strip() != wanted_project:
            continue
        result.append(canvas)
    return result


def build_export_zip(kind: str = "h3", project: str | None = None,
                     canvas_ids: list[str] | None = None) -> tuple[Path, dict]:
    wanted_project = str(project or "").strip()
    wanted_ids = [str(item).strip() for item in (canvas_ids or []) if str(item).strip()]
    scope = "canvas" if wanted_ids else ("project" if wanted_project else "all")
    canvases = collect_canvases(kind, project=wanted_project, canvas_ids=wanted_ids)
    if not canvases:
        if wanted_ids:
            raise HTTPException(status_code=404,
                                detail="找不到画布「" + "、".join(wanted_ids[:3]) +
                                       "」，可能已删除或在回收站里")
        if wanted_project:
            raise HTTPException(status_code=404,
                                detail=f"项目「{wanted_project}」没有可导出的画布")
        raise HTTPException(status_code=404, detail="没有可导出的画布")

    config.ensure_dirs()
    fd, temp_name = tempfile.mkstemp(prefix="storyboard_export_", suffix=".zip")
    os.close(fd)
    target = Path(temp_name)

    copied: dict[str, int] = {}
    missing: list[str] = []
    try:
        with zipfile.ZipFile(target, "w", allowZip64=True) as archive:
            for canvas in canvases:
                name = f"canvases/{canvas['id']}.json"
                # 与单画布导出用同一份 v2 信封：包里也带 nodeTypes，别处才认得出扩展类型
                archive.writestr(name, json.dumps(canvas_store.export_document(canvas),
                                                 ensure_ascii=False, indent=2))
                for url in asset_urls(canvas):
                    source, rel = _source_for_url(url)
                    if not rel or rel in copied:
                        continue
                    if not source or not source.is_file():
                        missing.append(url)
                        continue
                    info = zipfile.ZipInfo(f"assets/{rel}")
                    info.compress_type = zipfile.ZIP_STORED
                    # R8：媒体不整读入内存，逐块流式写进 zip
                    with open(source, "rb") as handle, archive.open(info, "w") as sink:
                        shutil.copyfileobj(handle, sink)
                    copied[rel] = source.stat().st_size

            manifest = {
                "format": PACKAGE_FORMAT,
                "version": PACKAGE_VERSION,
                "kind": canvas_store.normalize_kind(kind) if kind else "h3",
                "scope": scope,
                # 单画布包不写 project：导入时别把一台未分组画布硬挂到某个项目
                "project": wanted_project if scope == "project" else "",
                # 包内出现过的项目名：旧画布可能没写 project，导入时用它兜底恢复分组
                "projects": sorted({str(item.get("project") or "").strip()
                                    for item in canvases if str(item.get("project") or "").strip()}),
                "exported_at": canvas_store.now_ms(),
                "canvases": [{"id": item["id"], "title": item.get("title") or ""} for item in canvases],
                "assets": [{"path": rel, "size": size} for rel, size in sorted(copied.items())],
                "missing": missing,
            }
            if scope == "canvas":
                manifest["canvas"] = {
                    "id": canvases[0]["id"],
                    "title": canvases[0].get("title") or "",
                    "assets": len(copied),
                }
            archive.writestr(MANIFEST_NAME, json.dumps(manifest, ensure_ascii=False, indent=2))
    except Exception:
        target.unlink(missing_ok=True)
        raise

    stats = {
        "canvases": len(canvases),
        "assets": len(copied),
        "bytes": sum(copied.values()),
        "missing": len(missing),
        "size": target.stat().st_size,
        "project": wanted_project,
        "scope": scope,
        "canvas_ids": [item["id"] for item in canvases] if scope == "canvas" else [],
        "canvas_title": str(canvases[0].get("title") or "") if scope == "canvas" else "",
    }
    return target, stats


def _safe_member(name: str) -> str | None:
    cleaned = str(name or "").replace("\\", "/").lstrip("/")
    if not cleaned or cleaned.endswith("/"):
        return None
    parts = [part for part in cleaned.split("/") if part not in ("", ".")]
    if any(part == ".." for part in parts):
        return None
    return "/".join(parts)


def normalize_project_mode(mode: str | None) -> str:
    value = str(mode or "keep").strip().lower()
    return value if value in PROJECT_MODES else "keep"


def parse_import_scope(project: str, project_mode: str) -> tuple[str, str]:
    """两个导入路由共用：target 模式必须带项目名，其余模式忽略 project。"""
    mode = normalize_project_mode(project_mode)
    name = str(project or "").strip()[:80]
    if mode == "target" and not name:
        raise HTTPException(status_code=400, detail="导入到项目时请指定项目名")
    return mode, name


def project_for_canvas(canvas: dict, *, mode: str = "keep", project: str = "",
                       manifest_project: str = "") -> str:
    """导入后画布挂到哪个项目。

    keep   —— 画布自带 project 优先，缺失时用 manifest 的 project 兜底（项目包恢复分组）
    target —— 强制挂到 project（前端「导入到当前项目」）
    clear  —— 全部不分组
    """
    mode = normalize_project_mode(mode)
    if mode == "target":
        return str(project or "").strip()[:80]
    if mode == "clear":
        return ""
    own = str(canvas.get("project") or "").strip()
    return (own or str(manifest_project or "").strip())[:80]


def _read_manifest(archive: zipfile.ZipFile) -> dict:
    """manifest 是可选的历史元数据：坏掉、缺失或来自完整版都不该阻断导入。"""
    try:
        if MANIFEST_NAME not in archive.namelist():
            return {}
        loaded = json.loads(archive.read(MANIFEST_NAME).decode("utf-8"))
        if not isinstance(loaded, dict):
            return {}
        fmt = str(loaded.get("format") or "")
        if fmt and fmt not in ACCEPTED_FORMATS:
            return {}
        return loaded
    except Exception:  # noqa: BLE001 - 包内 manifest 不属于可信输入
        return {}


def import_package(path: Path, overwrite: bool = False, on_progress=None,
                   project_mode: str = "keep", project: str = "") -> dict:
    """导入 zip 包：素材落 assets/，画布生成新 id 后入库。

    on_progress(processed, total, state) 用于导入任务上报进度；
    state 含 assets / canvases / current。
    project_mode / project 控制导入后的项目归属，见 project_for_canvas。
    """
    if not zipfile.is_zipfile(path):
        raise HTTPException(status_code=400, detail="不是有效的 zip 包")
    config.ensure_dirs()
    skipped_canvases: list[str] = []
    # 包内画布自带的扩展类型定义：登记汇总，导入报告里如实告诉用户
    node_types: dict[str, list] = {"accepted": [], "rejected": [], "external": []}
    total_uncompressed = 0
    # 进度状态：三种包布局共用一份，谁解包谁往里加（libtv 包由 transfer_libtv 加）
    state: dict = {"assets": 0, "assets_skipped": 0, "processed": 0,
                   "canvases": [], "current": ""}

    def report(total: int, current: str = "") -> None:
        if not on_progress:
            return
        state["current"] = current
        try:
            on_progress(state["processed"], total, state)
        except Exception:
            pass

    def absorb(payload, label: str) -> None:
        """归一 + 分配新 id + 落盘：canvases/*.json 与 libtv 的 canvas.json 共用一份。"""
        if isinstance(payload, dict):
            try:
                found = node_spec.register_document(payload.get("nodeTypes"))
            except Exception:  # noqa: BLE001 - 类型定义坏掉不该拦住宿主画布
                found = None
            if found:
                for key in ("accepted", "rejected", "external"):
                    node_types[key].extend(found.get(key) or [])
        try:
            canvas = canvas_store.normalize_import_payload(payload)
        except HTTPException:
            canvas = None
        if not isinstance(canvas, dict):
            skipped_canvases.append(label)
            return
        canvas = dict(canvas)
        canvas["id"] = uuid.uuid4().hex
        canvas["created_at"] = canvas_store.now_ms()
        canvas.pop("deleted_at", None)
        if not overwrite:
            canvas["title"] = str(canvas.get("title") or "导入的画布")[:80]
        final_project = project_for_canvas(
            canvas, mode=project_mode, project=project,
            manifest_project=manifest_project)
        if final_project:
            canvas["project"] = final_project
        else:
            canvas.pop("project", None)
        canvas_store.save_canvas(canvas)
        state["canvases"].append({
            "id": canvas["id"],
            "title": canvas.get("title") or "",
            "project": final_project,
        })

    try:
        with zipfile.ZipFile(path, "r") as archive:
            infos = archive.infolist()
            if len(infos) > MAX_ENTRIES:
                raise HTTPException(status_code=413, detail="包内文件过多")
            for info in infos:
                total_uncompressed += int(info.file_size or 0)
            if total_uncompressed > MAX_UNCOMPRESSED:
                raise HTTPException(status_code=413, detail="包解压后体积超过限制")
            total_entries = max(1, len(infos))
            report(total_entries, "开始解包")

            manifest = _read_manifest(archive)
            manifest_project = str(manifest.get("project") or "").strip()[:80]

            if transfer_libtv.looks_like([info.filename for info in infos]):
                # libtv 网页版「本地复刻」包：资源按包内清单定位，画布仍走 absorb
                transfer_libtv.import_archive(archive, infos, state, report, absorb)
                state["processed"] = total_entries
            else:
                for info in infos:
                    state["processed"] += 1
                    name = _safe_member(info.filename)
                    if name:
                        if name.startswith("assets/"):
                            rel = name[len("assets/"):]
                            kind = rel.split("/", 1)[0] if rel else ""
                            if os.path.splitext(rel)[1] and kind in {"input", "output"}:
                                target = config.ASSET_DIR / rel
                                if (target.exists()
                                        and target.stat().st_size == int(info.file_size or 0)):
                                    state["assets_skipped"] += 1
                                else:
                                    target.parent.mkdir(parents=True, exist_ok=True)
                                    with archive.open(info, "r") as source, open(target, "wb") as handle:
                                        shutil.copyfileobj(source, handle)
                                    state["assets"] += 1
                        elif name.startswith("canvases/") and name.endswith(".json"):
                            # 包内画布可能是 v2 信封（带 nodeTypes），也可能是裸画布/
                            # 画布页的 infinite-canvas 文档 —— 三种都走同一个归一化，
                            # 只有信封里的类型定义要在归一化前先登记（归一化会把它剥掉）。
                            try:
                                payload = json.loads(archive.read(info).decode("utf-8"))
                            except (UnicodeDecodeError, json.JSONDecodeError):
                                skipped_canvases.append(name)
                            else:
                                absorb(payload, name)
                    report(total_entries, os.path.basename(name or info.filename))
    except zipfile.BadZipFile as exc:
        raise HTTPException(status_code=400, detail=f"zip 解析失败：{exc}") from exc

    imported_canvases = state["canvases"]
    report(total_entries, "收尾")
    mode = normalize_project_mode(project_mode)
    return {
        "canvases": imported_canvases,
        "canvas_ids": [item["id"] for item in imported_canvases],
        "assets": state["assets"],
        "assets_skipped": state["assets_skipped"],
        "skipped_canvases": skipped_canvases,
        # 包里自带的扩展类型定义：只在当前进程登记（不落盘），重启即忘 —— 想长期用
        # 得把类型装到 data/canvas-node-types/（画布「上传节点类型…」）
        "node_types": node_types,
        "indexed": count_media_files(),
        "bytes": total_uncompressed,
        "imported_at": int(time.time() * 1000),
        "project_mode": mode,
        "project": str(project or "").strip()[:80] if mode == "target" else "",
        "source_project": manifest_project,
        "scope": str(manifest.get("scope") or "all"),
        "projects": [str(item)[:80] for item in (manifest.get("projects") or [])
                     if isinstance(item, str)][:50],
    }


def count_media_files() -> int:
    """素材数量（本版本没有资产库索引，直接数盘上的文件，给导入报告用）。"""
    total = 0
    for root in (config.INPUT_DIR, config.OUTPUT_DIR):
        if not root.is_dir():
            continue
        for item in root.rglob("*"):
            try:
                if item.is_file():
                    total += 1
            except OSError:
                continue
    return total
