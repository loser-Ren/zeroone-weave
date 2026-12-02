# -*- coding: utf-8 -*-
# hardcode-audit: data-layer —— 内置来源清单（仓库 / 地址 / 展示名）是数据，不是逻辑
"""灵感市集的远端来源：把 GitHub 上的提示词库接进本地市集。

为什么不在前端直接 fetch
------------------------
浏览器直连 `raw.githubusercontent.com` 在国内一半请求会挂，
而且每次打开都重拉一遍。这里改成服务端拉、落盘缓存、按 TTL 复用：
  * 拉取在后台线程，前端请求永远不阻塞（没缓存时先返回空，几秒后计数自己长出来）；
  * 缓存落 `data/cache/prompt_sources/<源 id>.json`，删掉就是重新拉；
  * 封面图走 `/api/inspirations/cover` 按需下载并缓存到
    `assets/output/inspiration/remote/`，只有真正滚到的那几张才下载。

三条边界
--------
  * **不改上游数据**：提示词原样展示，标题空就退到提示词首句，绝不自己编一条；
  * **不生成图片**：远端条目只有上游给的封面图，没有就显示占位，不跑模型补图；
  * **自定义来源只存元信息**：`data/prompt_sources.json` 里只有名字与地址，
    条目正文始终来自上游，上游改了这边跟着变（刷新即生效）。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Iterable, Optional

from . import config

# 聚合仓库：每个源一个 JSON 数组
BASE_URL = "https://raw.githubusercontent.com/yukkcat/image-prompts/main/dist/sources"

BUILTIN_SOURCES: list[dict] = [
    {
        "id": "banana-prompt-quicker",
        "name": "Banana 提示词快取",
        "repo": "https://github.com/glidea/banana-prompt-quicker",
        "note": "官方示例与插件内置，海报 / 参考图改写居多",
    },
    {
        "id": "davidwu-gpt-image2-prompts",
        "name": "davidwu · GPT-Image2 提示词",
        "repo": "https://github.com/davidwuw0811-boop/awesome-gpt-image2-prompts",
        "note": "中文长提示词，人像与商业图多",
    },
    {
        "id": "freestylefly-gpt-image-2",
        "name": "freestylefly · gpt-image-2",
        "repo": "https://github.com/freestylefly/awesome-gpt-image-2",
        "note": "条目最多的一个，风格杂而全",
    },
    {
        "id": "awesome-gpt-image",
        "name": "ZeroLu · awesome-gpt-image",
        "repo": "https://github.com/ZeroLu/awesome-gpt-image",
        "note": "精选合集，条目少但质量整齐",
    },
    {
        "id": "awesome-gpt4o-image-prompts",
        "name": "ImgEdify · GPT-4o 图像提示词",
        "repo": "https://github.com/ImgEdify/Awesome-GPT4o-Image-Prompts",
        "note": "GPT-4o 时代的经典案例集",
    },
    {
        "id": "youmind-gpt-image-2",
        "name": "YouMind · gpt-image-2",
        "repo": "https://github.com/YouMind-OpenLab/awesome-gpt-image-2",
        "note": "带分类标签，适合按用途翻",
    },
    {
        "id": "youmind-nano-banana-pro",
        "name": "YouMind · Nano Banana Pro",
        "repo": "https://github.com/YouMind-OpenLab/awesome-nano-banana-pro-prompts",
        "note": "Nano Banana Pro 用例，参考图改写为主",
    },
    # ------------------------------------------------------------------
    # 第二批：直接接上游原始仓库（不再依赖 yukkcat 聚合的 dist）。
    # `url` 显式给出；`field_map` 把上游字段名翻到 normalize 认识的名字；
    # `cover_base` 把相对封面路径补成绝对 URL。都是数据，走 hardcode-audit 的 data-layer。
    # ------------------------------------------------------------------
    {
        "id": "benyshen-image-prompts",
        "name": "benyshen · 中文图像提示词",
        "repo": "https://github.com/benyshen/awesome-image-prompts",
        "url": "https://raw.githubusercontent.com/benyshen/awesome-image-prompts/main/data/prompts.json",
        "note": "1044 条中文提示词，社媒截图 / UI / 海报居多",
        # live_url 是上游自己的内网地址，不当出处展示；source_url 留空回退到 repo
        "field_map": {"prompt": "prompt", "title": "title", "cover": "image",
                      "tags": "category"},
        "cover_base": "https://raw.githubusercontent.com/benyshen/awesome-image-prompts/main/data/",
    },
    {
        "id": "nexra-ai-image-prompts",
        "name": "NeXra · 多语言图像提示词",
        "repo": "https://github.com/NeXra-AI/awesome-ai-image-prompts",
        "url": "https://raw.githubusercontent.com/NeXra-AI/awesome-ai-image-prompts/main/data/prompts.json",
        "note": "955 条，中英等多语言，含质量分与许可信息",
        "field_map": {"prompt": "prompt", "title": "title", "cover": "image_url",
                      "tags": "seo_keywords", "source_url": "source_url", "author": "author"},
        "cover_base": "https://raw.githubusercontent.com/NeXra-AI/awesome-ai-image-prompts/main/",
    },
    {
        "id": "useneospark-gpt-image-2",
        "name": "useneospark · GPT-Image-2 案例",
        "repo": "https://github.com/useneospark/awesome-gpt-image-2",
        "url": "https://raw.githubusercontent.com/useneospark/awesome-gpt-image-2/main/cases.json",
        "note": "576 条案例，分类标签齐全",
        "wrap": "cases",
        "field_map": {"prompt": "prompt", "title": "title", "cover": "image",
                      "tags": "styles", "source_url": "sourceUrl", "category": "category"},
        "cover_base": "https://raw.githubusercontent.com/useneospark/awesome-gpt-image-2/main/",
    },
    {
        "id": "bigpeng-gpt-image-2",
        "name": "BigPeng · GPT-Image-2 提示词",
        "repo": "https://github.com/BigPengSays/awesome-gpt-image-2-prompts",
        "url": "https://raw.githubusercontent.com/BigPengSays/awesome-gpt-image-2-prompts/main/data/gpt-image-2-prompts.json",
        "note": "约 500 条英文长提示词，带推文出处与作者",
        "field_map": {"prompt": "prompt", "title": "title", "cover": "image_url",
                      "tags": "category", "source_url": "source_url", "author": "author_name"},
        # image_url 已是绝对地址（pbs.twimg.com），无需 cover_base
    },
]

# 不写死成配置项：这三个路径都跟着 config 走，测试里能直接 patch
CUSTOM_FILE = config.DATA_DIR / "prompt_sources.json"
CACHE_DIR = config.DATA_DIR / "cache" / "prompt_sources"
# 远端封面缓存在 output 下：/assets/output/... 能被画布与 assets.capture 直接认出来，
# 用户「存入资产库」时就不用再下载一次。
COVER_DIR = config.OUTPUT_DIR / "inspiration" / "remote"

TTL_SECONDS = int(os.environ.get("SIMPLE_PROMPT_SOURCE_TTL") or 12 * 3600)
MAX_BYTES = 24 * 1024 * 1024
USER_AGENT = "libtvs-inspiration/1.0 (+local)"
ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{1,63}$")

_LOCK = threading.RLock()
_MEM: dict[str, tuple[float, list[dict]]] = {}
_FETCHING: set[str] = set()
_ERRORS: dict[str, str] = {}
_COVER_LOCKS: dict[str, threading.Lock] = {}
_COVER_FAIL: dict[str, float] = {}


# --------------------------------------------------------------------------- 来源表

def _read_custom() -> dict:
    """`{"custom": [...], "disabled": [id...]}`；坏文件当空表，不抛。"""
    try:
        raw = json.loads(CUSTOM_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"custom": [], "disabled": []}
    if not isinstance(raw, dict):
        return {"custom": [], "disabled": []}
    custom = [row for row in (raw.get("custom") or []) if isinstance(row, dict) and row.get("url")]
    disabled = [str(x) for x in (raw.get("disabled") or []) if x]
    return {"custom": custom, "disabled": disabled}


def _write_custom(data: dict) -> None:
    CUSTOM_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = CUSTOM_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, CUSTOM_FILE)


def all_sources() -> list[dict]:
    data = _read_custom()
    disabled = set(data["disabled"])
    rows: list[dict] = []
    for src in BUILTIN_SOURCES:
        row = dict(src)
        row["builtin"] = True
        # 大多数源走聚合仓库 dist/<id>.json；第二批源自己带绝对 url，直接用。
        row["url"] = str(src.get("url") or f"{BASE_URL}/{src['id']}.json")
        row["enabled"] = src["id"] not in disabled
        rows.append(row)
    for src in data["custom"]:
        sid = str(src.get("id") or "")
        if not sid:
            continue
        rows.append({
            "id": sid,
            "name": str(src.get("name") or sid),
            "url": str(src.get("url") or ""),
            "repo": str(src.get("repo") or ""),
            "note": str(src.get("note") or "自定义来源"),
            "builtin": False,
            "enabled": sid not in disabled,
        })
    return rows


def get_source(source_id: str) -> Optional[dict]:
    for row in all_sources():
        if row["id"] == source_id:
            return row
    return None


def _slug(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", str(text or "").lower()).strip("-")
    return slug[:40] or "source"


def normalize_url(url: str) -> str:
    """把 GitHub 网页地址翻成 raw 地址：用户更可能粘的是浏览器里那一串。"""
    text = str(url or "").strip()
    if not text:
        return ""
    parsed = urllib.parse.urlparse(text)
    if parsed.scheme not in ("http", "https"):
        return ""
    host = (parsed.netloc or "").lower()
    path = parsed.path or ""
    if host in ("github.com", "www.github.com") and "/blob/" in path:
        owner_repo, _, rest = path.lstrip("/").partition("/blob/")
        return f"https://raw.githubusercontent.com/{owner_repo}/{rest}"
    if host in ("gist.github.com", "www.gist.github.com") and "/raw" not in path:
        return text.rstrip("/") + "/raw"
    return text


def add_source(name: str, url: str, note: str = "") -> dict:
    """新增自定义来源。同步先拉一次做校验：拉不到就别存，免得列表里多一条永远空的。"""
    target = normalize_url(url)
    if not target:
        raise ValueError("来源地址必须是 http(s) 链接")
    try:
        payload = fetch_payload(target)
    except (urllib.error.URLError, urllib.error.HTTPError, OSError, ValueError) as exc:
        raise ValueError(f"拉取失败：{exc}") from exc
    if not payload:
        raise ValueError("这个地址没有返回非空的条目数组，检查一下是不是 raw JSON")
    sid = "custom-" + hashlib.sha1(target.encode("utf-8")).hexdigest()[:8]
    with _LOCK:
        data = _read_custom()
        name = str(name or "").strip() or urllib.parse.urlparse(target).netloc or sid
        for idx, row in enumerate(data["custom"]):
            if str(row.get("id")) == sid:
                data["custom"][idx] = {"id": sid, "name": name, "url": target, "note": note}
                break
        else:
            data["custom"].append({"id": sid, "name": name, "url": target, "note": note})
        if sid in (data.get("disabled") or []):
            data["disabled"] = [x for x in data["disabled"] if x != sid]
        _write_custom(data)
        _MEM.pop(sid, None)
    # 刚校验过的载荷直接落缓存，省一次请求
    _write_cache(sid, payload)
    return {"id": sid, "name": name, "url": target, "note": note,
            "builtin": False, "enabled": True}


def remove_source(source_id: str) -> dict:
    if get_source(source_id) and get_source(source_id).get("builtin"):
        raise ValueError("内置来源不能删除，只能停用")
    with _LOCK:
        data = _read_custom()
        data["custom"] = [row for row in data["custom"] if str(row.get("id")) != source_id]
        data["disabled"] = [x for x in (data.get("disabled") or []) if x != source_id]
        _write_custom(data)
        _MEM.pop(source_id, None)
    _cache_dir(source_id).joinpath("items.json").unlink(missing_ok=True)
    return {"id": source_id, "removed": True}


def set_source(source_id: str, enabled: Optional[bool] = None,
               name: Optional[str] = None, url: Optional[str] = None) -> dict:
    src = get_source(source_id)
    if not src:
        raise KeyError(source_id)
    invalidate = False
    with _LOCK:
        data = _read_custom()
        if enabled is not None:
            disabled = set(data.get("disabled") or [])
            if enabled:
                disabled.discard(source_id)
            else:
                disabled.add(source_id)
            data["disabled"] = sorted(disabled)
        for row in data["custom"]:
            if str(row.get("id")) != source_id:
                continue
            if name:
                row["name"] = str(name).strip()
            if url:
                target = normalize_url(url)
                if not target:
                    raise ValueError("来源地址必须是 http(s) 链接")
                # 换了地址就必须清缓存：旧缓存还新鲜的话，改动看起来「没生效」
                invalidate = target != row.get("url")
                row["url"] = target
        _write_custom(data)
    if invalidate:
        clear_cache(source_id)
    return get_source(source_id) or src


# --------------------------------------------------------------------------- 缓存

def _cache_dir(source_id: str) -> Path:
    safe = re.sub(r"[^a-z0-9._-]", "_", str(source_id or "").lower()) or "source"
    return CACHE_DIR / safe


def _write_cache(source_id: str, raw: list) -> None:
    folder = _cache_dir(source_id)
    folder.mkdir(parents=True, exist_ok=True)
    tmp = folder / "items.json.tmp"
    tmp.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, folder / "items.json")
    meta = {"fetched_at": int(time.time() * 1000), "count": len(raw), "error": ""}
    (folder / "meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    _MEM.pop(source_id, None)


def _read_cache(source_id: str) -> tuple[list, dict]:
    folder = _cache_dir(source_id)
    items_path = folder / "items.json"
    if not items_path.is_file():
        return [], {}
    try:
        mtime = items_path.stat().st_mtime
    except OSError:
        return [], {}
    cached = _MEM.get(source_id)
    if cached and cached[0] == mtime:
        return cached[1], _read_meta(folder)
    try:
        raw = json.loads(items_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return [], _read_meta(folder)
    raw = raw if isinstance(raw, list) else []
    _MEM[source_id] = (mtime, raw)
    return raw, _read_meta(folder)


def _read_meta(folder: Path) -> dict:
    try:
        meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
        return meta if isinstance(meta, dict) else {}
    except (OSError, ValueError):
        return {}


def _fresh(meta: dict) -> bool:
    stamp = int(meta.get("fetched_at") or 0) / 1000
    return stamp > 0 and (time.time() - stamp) < TTL_SECONDS and not meta.get("error")


# --------------------------------------------------------------------------- 拉取

def _http_get(url: str, timeout: int = 25, attempts: int = 2) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
    last: Optional[BaseException] = None
    for index in range(attempts):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = resp.read(MAX_BYTES + 1)
            if len(data) > MAX_BYTES:
                raise ValueError("响应超过 24MB，拒绝缓存")
            return data
        except (urllib.error.URLError, urllib.error.HTTPError, OSError, ValueError) as exc:
            last = exc
            if index + 1 < attempts:
                time.sleep(0.6 * (index + 1))
    raise last or OSError("请求失败")


def mirror_url(url: str) -> str:
    """raw.githubusercontent 在部分网络下会被掐；jsDelivr 同源可替代，作为兜底。"""
    parsed = urllib.parse.urlparse(url)
    if parsed.netloc.lower() not in ("raw.githubusercontent.com", "raw.github.com"):
        return ""
    parts = [p for p in (parsed.path or "").split("/") if p]
    if len(parts) < 4:
        return ""
    owner, repo, ref = parts[0], parts[1], parts[2]
    rest = "/".join(parts[3:])
    return f"https://cdn.jsdelivr.net/gh/{owner}/{repo}@{ref}/{rest}"


def fetch_payload(url: str, wrap: str = "") -> list:
    """拉一次并解析成条目数组。容忍 `{"items": [...]}`、`{"cases": [...]}` 这类包了一层的写法。

    `wrap` 来自来源声明，指定优先从哪个 key 取数组（如 useneospark 的 cases）。
    不给就按常见的 items/prompts/data/list/cases 顺序试探。

    raw.githubusercontent 偶发 `RemoteDisconnected`（实测 awesome-gpt-image 这个源），
    所以先重试，再换 jsDelivr 镜像重来一次 —— 换镜像比重试同一个地址更有效。
    """
    sources = [url]
    mirror = mirror_url(url)
    if mirror:
        sources.append(mirror)
    keys = ([wrap] if wrap else []) + ["items", "prompts", "data", "list", "cases", "records"]
    errors: list[str] = []
    for candidate in sources:
        try:
            raw = json.loads(_http_get(candidate).decode("utf-8", "replace"))
        except (urllib.error.URLError, urllib.error.HTTPError, OSError, ValueError) as exc:
            errors.append(f"{type(exc).__name__}: {exc}")
            continue
        if isinstance(raw, dict):
            for key in keys:
                if isinstance(raw.get(key), list):
                    raw = raw[key]
                    break
        if not isinstance(raw, list):
            errors.append("返回的不是条目数组")
            continue
        # 新源的提示词字段可能叫 prompt / extracted_prompt 等；这里只做「有内容」的粗筛，
        # 具体字段映射交给 normalize 的 field_map，不在这里硬编码字段名。
        rows = [row for row in raw if isinstance(row, dict)
                and any(str(row.get(k) or "").strip() for k in
                        ("prompt", "title", "extracted_prompt", "prompt_zh", "title_zh"))]
        if rows:
            return rows
        errors.append("条目全为空")
    raise ValueError("; ".join(errors[-2:]) or "拉取失败")


def refresh(source_id: str, force: bool = True) -> dict:
    src = get_source(source_id)
    if not src:
        raise KeyError(source_id)
    try:
        payload = fetch_payload(src["url"], wrap=str(src.get("wrap") or ""))
        if not payload:
            raise ValueError("上游没有返回可用条目")
        _write_cache(source_id, payload)
        _ERRORS.pop(source_id, None)
        return {"id": source_id, "count": len(payload), "error": ""}
    except (urllib.error.URLError, urllib.error.HTTPError, ValueError, OSError) as exc:
        message = f"{type(exc).__name__}: {exc}"
        _ERRORS[source_id] = message
        folder = _cache_dir(source_id)
        folder.mkdir(parents=True, exist_ok=True)
        meta = _read_meta(folder)
        meta.update({"error": message, "failed_at": int(time.time() * 1000),
                     "count": meta.get("count") or 0})
        (folder / "meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
        return {"id": source_id, "count": 0, "error": message}


def _warm(ids: Iterable[str]) -> None:
    """后台串行拉取：并发七个是七兆带宽，串行加一点间隔对网络更友好。"""
    for sid in list(ids):
        try:
            refresh(sid)
        except KeyError:
            pass
        time.sleep(0.25)


def start_warm(ids: Iterable[str]) -> None:
    todo = [sid for sid in ids if sid not in _FETCHING]
    if not todo:
        return
    with _LOCK:
        todo = [sid for sid in todo if sid not in _FETCHING]
        _FETCHING.update(todo)
    if not todo:
        return

    def run():
        try:
            _warm(todo)
        finally:
            with _LOCK:
                _FETCHING.difference_update(todo)

    threading.Thread(target=run, name="prompt-source-warm", daemon=True).start()


def ensure(source_id: str, force: bool = False) -> list:
    """要条目：有新鲜的直接用；否则返回旧缓存（可能为空）并顺手起一个后台刷新。"""
    raw, meta = _read_cache(source_id)
    if force or not _fresh(meta):
        start_warm([source_id])
    return raw


# --------------------------------------------------------------------------- 规范化

_CAT_RULES: list[tuple[str, tuple[str, ...]]] = [
    ("人物", ("人物", "人像", "肖像", "女孩", "女生", "男孩", "男性", "女性", "写真", "角色",
             "模特", "宝宝", "儿童", "婚纱", "自拍", "头像", "侧脸", "脸部", "面孔",
             "portrait", "woman", "girl", "boy", "character")),
    ("服装", ("服装", "穿搭", "汉服", "时装", "时尚", "鞋子", "箱包", "首饰", "美妆", "妆容",
             "outfit", "fashion", "dress")),
    ("道具", ("产品", "商品", "静物", "美食", "食物", "饮料", "咖啡", "甜点", "道具", "家具",
             "香水", "耳机", "手表", "product", "still life")),
    ("场景", ("场景", "风景", "城市", "建筑", "室内", "室外", "街道", "街景", "旅行", "房间",
             "天空", "海边", "海滩", "山谷", "雪山", "森林",
             "scene", "landscape", "city", "interior")),
    ("风格", ("插画", "海报", "风格", "艺术", "字体", "排版", "封面", "漫画", "动漫", "油画",
             "水彩", "像素", "poster", "illustration", "style")),
]


def _score(text: str) -> Optional[str]:
    """按命中词数打分，不按规则顺序取第一个命中。

    单字关键词会把「海报」判进「场景」（里面有个「海」），所以关键词一律两字起；
    命中最多的那类胜出，打平才按规则表顺序 —— 比「谁先写谁赢」稳。
    """
    best, best_hits = None, 0
    for name, words in _CAT_RULES:
        hits = sum(1 for word in words if word.lower() in text)
        if hits > best_hits:
            best, best_hits = name, hits
    return best


def classify(item: dict) -> str:
    """把上游的松散标签归到本地分类：不猜就落「其他」，不硬塞进某一类。

    先看标题 / 描述 / 标签（作者自己给的元信息最可信），都不中才去看提示词开头；
    反过来会把「画面里提到 woman」的通通塞进人物，分类就没意义了。
    """
    meta = " ".join([
        str(item.get("title") or ""),
        str(item.get("description") or ""),
        " ".join(str(t) for t in (item.get("tags") or [])[:6]),
    ]).lower()
    body = " ".join(str(item.get("prompt") or "")[:320].lower().split())
    for text in (meta, body):
        if not text:
            continue
        name = _score(text)
        if name:
            return name
    return "其他"


def _summary(text: str, limit: int = 88) -> str:
    flat = re.sub(r"[#*`>\-\s]+", " ", str(text or "")).strip()
    return flat[:limit] + ("…" if len(flat) > limit else "")


def _item_id(source_id: str, raw: dict) -> str:
    upstream = str(raw.get("id") or "")
    tail = upstream.split(":")[-1] if upstream else hashlib.sha1(
        str(raw.get("prompt") or raw.get("title") or "").encode("utf-8")).hexdigest()[:16]
    return f"src:{source_id}:{tail}"


def _fmap(raw: dict, source: dict, key: str, default: str = "") -> Any:
    """按来源的 field_map 取上游字段；没映射就走默认字段名。

    聚合仓库那批源没有 field_map，行为完全不变。第二批源靠这张表把
    `image` / `image_url` / `seo_keywords` 等各自叫法翻成统一语义。
    """
    fmap = source.get("field_map") or {}
    name = fmap.get(key) or default
    value = raw.get(name)
    if isinstance(value, (list, tuple)):
        return value
    return value if value is not None else ""


def _abs_cover(url: str, source: dict) -> str:
    """相对封面路径补成绝对地址，绝对地址原样返回。

    上游给的 `images/case2.jpg`、`/images/case1.jpg` 在浏览器里会指向市集自己的
    域名，必然 404；按来源声明的 cover_base 拼回它所在的 raw 目录才拿得到图。
    """
    text = str(url or "").strip()
    if not text or text.startswith(("http://", "https://", "//", "data:")):
        return text
    base = str(source.get("cover_base") or "").rstrip("/")
    if not base:
        return ""
    return base + "/" + text.lstrip("/")


def normalize(source: dict, raw: dict) -> dict:
    prompt = str(_fmap(raw, source, "prompt", "prompt") or "").strip()
    title = str(_fmap(raw, source, "title", "title") or "").strip() or _summary(prompt, 24) or "未命名"
    # 聚合源沿用 coverUrl / referenceImageUrls；新源用 field_map 指到 image 等字段。
    primary = _fmap(raw, source, "cover", "coverUrl")
    primary = primary[0] if isinstance(primary, (list, tuple)) and primary else primary
    covers = [_abs_cover(str(primary or "").strip(), source)]
    refs_raw = raw.get("referenceImageUrls") or []
    covers += [_abs_cover(str(u), source) for u in refs_raw if u]
    cover = next((u for u in covers if u.startswith("http")), "")
    tags_raw = _fmap(raw, source, "tags", "tags")
    if isinstance(tags_raw, str):
        tags_raw = [tags_raw]
    tags = [str(t).strip() for t in (tags_raw or []) if str(t).strip()][:6]
    # classify 认的是 title / description / tags / prompt；新源字段叫法不同，
    # 先拼一份规范化的视图给它，别为了分类去改上游数据本身。
    classify_view = {
        "title": title,
        "description": _fmap(raw, source, "description", "description"),
        "tags": tags,
        "prompt": prompt,
    }
    src_url = _fmap(raw, source, "source_url", "sourceUrl")
    return {
        "id": _item_id(source["id"], raw),
        "source": source["id"],
        "source_name": source.get("name") or source["id"],
        "remote": True,
        "title": title,
        "summary": str(_fmap(raw, source, "description", "description") or "").strip() or _summary(prompt),
        "category": classify(classify_view),
        "style": str(_fmap(raw, source, "style", "style") or ""),
        "kind": "image",
        "tags": tags,
        "prompt": prompt,
        "negative": "",
        "cover": cover,
        "aspect": "",
        "params": {},
        "model": str(_fmap(raw, source, "model", "imageModel") or ""),
        "author": str(_fmap(raw, source, "author", "author") or ""),
        "source_url": str(src_url or source.get("repo") or ""),
        "image_mode": str(_fmap(raw, source, "image_mode", "imageMode") or ""),
        "ref_count": max(0, len([u for u in covers[1:] if u])),
    }


def source_items(source_id: str, force: bool = False) -> list[dict]:
    src = get_source(source_id)
    if not src:
        raise KeyError(source_id)
    raw = ensure(source_id, force=force)
    return [normalize(src, row) for row in raw]


def decorate(item: dict, favorites: dict, collected: dict) -> dict:
    out = dict(item)
    out["image_url"] = cover_url(item.get("cover") or "")
    out["has_image"] = bool(item.get("cover"))
    out["favorite"] = item["id"] in favorites
    row = collected.get(item["id"]) or {}
    out["asset_id"] = row.get("asset_id") or ""
    out["collected"] = bool(out["asset_id"])
    out["collected_at"] = row.get("at") or 0
    return out


def cover_url(url: str, width: int = 0) -> str:
    if not url:
        return ""
    query = {"url": url}
    if width:
        query["w"] = str(width)
    return "/api/inspirations/cover?" + urllib.parse.urlencode(query)


# --------------------------------------------------------------------------- 封面

_EXT_BY_TYPE = {
    "image/jpeg": ".jpg", "image/jpg": ".jpg", "image/png": ".png",
    "image/webp": ".webp", "image/gif": ".gif", "image/avif": ".avif",
}


def _blocked_host(host: str) -> bool:
    host = (host or "").lower()
    if not host or host in ("localhost", "127.0.0.1", "0.0.0.0", "::1"):
        return True
    if re.match(r"^(10\.|127\.|169\.254\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.)", host):
        return True
    return host.endswith(".local") or host.endswith(".internal")


_COVER_EXTS = (".jpg", ".png", ".webp", ".gif", ".avif")


def _cover_key(url: str) -> str:
    return hashlib.sha1(str(url or "").strip().encode("utf-8")).hexdigest()[:20]


def cover_suffix(width: int = 0) -> str:
    return f"-w{width}" if width else ""


def cover_path(url: str, width: int = 0) -> Optional[Path]:
    """已经落盘就直接返回文件，没落盘返回 None —— 只查磁盘，绝不联网。

    批量预取（`prefetch_covers`）靠它判断「这张还用不用下」，
    所以这里不能顺手触发下载，否则统计一跑就变成全量拉图。
    """
    if not url:
        return None
    key = _cover_key(url)
    suffix = cover_suffix(width)
    for ext in _COVER_EXTS:
        candidate = COVER_DIR / f"{key}{suffix}{ext}"
        try:
            if candidate.is_file() and candidate.stat().st_size > 0:
                return candidate
        except OSError:
            continue
    return None


def cover_file(url: str, width: int = 0, timeout: int = 12) -> Path:
    """下载并缓存一张远端封面，返回本地文件。失败抛 ValueError（调用方决定怎么提示）。

    三条路依次试（实测国内网络）：
      1. 原地址直连 —— 大多数 GitHub / jsDelivr / GCS 都通；
      2. camo 代理地址解码后直连 —— GitHub 的 camo 自己会 403，但它把原地址
         十六进制编码在路径末段，解出来往往比 camo 本身更好连；
      3. wsrv.nl 镜像 —— pbs.twimg.com、cms-assets.youmind.com 这类直连被掐的，
         由国外节点代取并按 `w` 直接出缩略图，省一次本地缩放。
    三条都不行才算失败，失败后 5 分钟内不再重试同一张（避免一片卡片同时撞墙）。
    """
    text = str(url or "").strip()
    parsed = urllib.parse.urlparse(text)
    if parsed.scheme not in ("http", "https") or _blocked_host(parsed.netloc):
        raise ValueError("封面地址不可用")
    key = _cover_key(text)
    COVER_DIR.mkdir(parents=True, exist_ok=True)
    suffix = cover_suffix(width)
    hit = cover_path(text, width)
    if hit:
        return hit
    failed_at = _COVER_FAIL.get(f"{key}{suffix}") or 0
    if failed_at and time.time() - failed_at < 300:
        raise ValueError("这张封面刚刚下载失败，五分钟后重试")

    # 按 URL 各一把锁：一把全局锁会让 60 张封面排成一条队，
    # 只要有一个图床慢，整页卡片就全部停在占位图上。
    with _LOCK:
        lock = _COVER_LOCKS.setdefault(f"{key}{suffix}", threading.Lock())
    with lock:
        # 拿到锁再查一次：同一张图可能刚被并发的另一条请求下完
        target = None
        for ext in _COVER_EXTS:
            candidate = COVER_DIR / f"{key}{suffix}{ext}"
            if candidate.is_file() and candidate.stat().st_size > 0:
                return candidate
        last_error = "封面下载失败"
        for source_url, presized in _cover_candidates(text, width):
            try:
                data, ctype = _fetch_image(source_url, timeout)
            except ValueError as exc:
                last_error = str(exc)
                continue
            if len(data) > MAX_BYTES:
                last_error = "封面超过 24MB"
                continue
            ext = _EXT_BY_TYPE.get(ctype) or (Path(parsed.path).suffix.lower() or ".jpg")
            if ext not in _COVER_EXTS:
                ext = ".jpg"
            if width and not presized:
                data, ext = _resize(data, width, ext)
            target = COVER_DIR / f"{key}{suffix}{ext}"
            target.write_bytes(data)
            break
        if not target:
            _COVER_FAIL[f"{key}{suffix}"] = time.time()
            raise ValueError(last_error)
    _COVER_FAIL.pop(f"{key}{suffix}", None)
    return target


# 这两个图床在国内直连基本必挂（TLS 被掐 / 拒连），先试直连只会白等十几秒
DIRECT_BLOCKED_HOSTS = ("pbs.twimg.com", "cms-assets.youmind.com", "linux.do")
IMAGE_MIRROR = "https://wsrv.nl/"


def _mirror_url(url: str, width: int = 0) -> str:
    """wsrv.nl 代理：`url` 必须带 scheme，否则它按 http 取、上游回 403。"""
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https"):
        return ""
    query = {"url": url}
    if width:
        query["w"] = str(width)
    return IMAGE_MIRROR + "?" + urllib.parse.urlencode(query)


def _uncamo(url: str) -> str:
    """GitHub camo 代理把原地址十六进制编码在路径末段，解出来通常能直连。"""
    parsed = urllib.parse.urlparse(url)
    if parsed.netloc.lower() != "camo.githubusercontent.com":
        return ""
    tail = parsed.path.rstrip("/").split("/")[-1]
    if len(tail) < 16 or len(tail) % 2:
        return ""
    try:
        raw = bytes.fromhex(tail).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        return ""
    return raw if raw.startswith("http") else ""


def _cover_candidates(url: str, width: int = 0) -> list:
    """返回 (地址, 是否已经是目标尺寸)。按成功率从高到低排。"""
    host = urllib.parse.urlparse(url).netloc.lower()
    out: list = []
    unc = _uncamo(url)
    if unc:
        out.append((unc, False))
    if host not in DIRECT_BLOCKED_HOSTS:
        out.append((url, False))
    mirror = _mirror_url(url, width)
    if mirror:
        out.append((mirror, bool(width)))
    return out


def _fetch_image(url: str, timeout: int = 12) -> tuple:
    req = urllib.request.Request(url, headers={
        "User-Agent": USER_AGENT, "Accept": "image/*, */*;q=0.8",
        "Referer": "https://github.com/",
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            ctype = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if not (ctype.startswith("image/") or ctype in ("", "application/octet-stream")):
                raise ValueError(f"返回的不是图片（{ctype}）")
            return resp.read(MAX_BYTES + 1), ctype
    except (urllib.error.URLError, urllib.error.HTTPError, OSError) as exc:
        raise ValueError(f"封面下载失败：{type(exc).__name__}") from exc


def _resize(data: bytes, width: int, ext: str) -> tuple:
    """缩到 `width` 宽，并顺手把不透明的 PNG 转 JPEG（同画面差 5~10 倍体积）。

    返回 (数据, 扩展名)。缺 PIL 就原样返回：宁可用大图，
    也不能因为缺库让整条卡片挂掉。
    """
    try:
        from io import BytesIO

        from PIL import Image
    except Exception:  # noqa: BLE001 - 依赖缺失不该阻断展示
        return data, ext
    try:
        with Image.open(BytesIO(data)) as img:
            animated = bool(getattr(img, "is_animated", False))
            has_alpha = img.mode in ("RGBA", "LA") or (
                img.mode == "P" and "transparency" in img.info)
            out_ext = ext
            # 动图不能转（会丢帧），带透明的保留 PNG，其余一律走 JPEG：
            # 卡片是 3:4 小图，几百 KB 的 PNG 在这里纯浪费磁盘和带宽。
            if not animated and not has_alpha and ext in (".png", ".webp"):
                out_ext = ".jpg"
            if img.width <= width and out_ext == ext:
                return data, ext
            frame = img
            if img.width > width:
                ratio = width / float(img.width)
                frame = img.resize((width, max(1, int(img.height * ratio))), Image.LANCZOS)
            out = BytesIO()
            fmt = {".jpg": "JPEG", ".png": "PNG", ".webp": "WEBP"}.get(out_ext, "JPEG")
            if fmt == "JPEG":
                frame = frame.convert("RGB")
            frame.save(out, format=fmt, quality=86, optimize=True)
            return out.getvalue(), out_ext
    except Exception:  # noqa: BLE001 - 缩图失败退回原图
        return data, ext


# --------------------------------------------------------------------------- 状态

def status(sources: Optional[list[dict]] = None, auto_warm: bool = True) -> list[dict]:
    rows = sources if sources is not None else all_sources()
    out: list[dict] = []
    warming: list[str] = []
    for src in rows:
        raw, meta = _read_cache(src["id"]) if src["enabled"] else ([], {})
        count = len(raw) if raw else int(meta.get("count") or 0)
        error = _ERRORS.get(src["id"]) or meta.get("error") or ""
        state = "ready" if raw and _fresh(meta) else ("stale" if raw else "empty")
        if error and not raw:
            state = "error"
        if src["id"] in _FETCHING:
            state = "warming"
        elif src["enabled"] and (not raw or not _fresh(meta)):
            warming.append(src["id"])
        out.append({
            "id": src["id"], "name": src["name"], "url": src["url"], "repo": src["repo"],
            "note": src.get("note") or "", "builtin": bool(src.get("builtin")),
            "enabled": bool(src["enabled"]), "count": count,
            "fetched_at": int(meta.get("fetched_at") or 0), "state": state, "error": error,
        })
    if auto_warm and warming:
        start_warm(warming)
    return out


def clear_cache(source_id: Optional[str] = None) -> None:
    targets = [source_id] if source_id else [row["id"] for row in all_sources()]
    for sid in targets:
        _MEM.pop(sid, None)
        shutil.rmtree(_cache_dir(sid), ignore_errors=True)


# --------------------------------------------------------------------------- 封面本地化
# 远端封面默认「滚到才下」，图床一慢或一封，首屏就是一片灰。
# 这里给一个显式的「下载到本地」：把某个来源（或全部）的卡片封面先拉到盘上，
# 之后 `/api/inspirations/cover` 直接命中本地文件，不再走网络。
#
# 只预取卡片尺寸（360）：全量 1700+ 条按 360 约 60MB，
# 按详情尺寸 1100 会到 500MB 以上 —— 大图仍然按需，值得等那一下。

PREFETCH_WIDTH = 360
PREFETCH_WORKERS = 4
STATS_TTL = 5.0

_PREFETCH: dict = {
    "running": False, "scope": "", "scope_name": "", "width": PREFETCH_WIDTH,
    "total": 0, "done": 0, "ok": 0, "skip": 0, "fail": 0, "bytes": 0,
    "started_at": 0, "finished_at": 0, "error": "", "cancel": False,
}
_PREFETCH_LOCK = threading.Lock()
_STATS_CACHE: tuple = (0.0, {})


def prefetch_state() -> dict:
    with _PREFETCH_LOCK:
        return dict(_PREFETCH)


def _source_covers(source_id: str = "") -> list[str]:
    """某个来源（或全部启用来源）的封面地址，去重保序。"""
    rows = all_sources()
    if source_id:
        rows = [row for row in rows if row["id"] == source_id]
        if not rows:
            raise KeyError(source_id)
    urls: list[str] = []
    seen: set = set()
    for src in rows:
        if not src["enabled"]:
            continue
        raw, _meta = _read_cache(src["id"])
        for row in raw:
            cover = normalize(src, row).get("cover") or ""
            if cover and cover not in seen:
                seen.add(cover)
                urls.append(cover)
    return urls


def start_prefetch(source_id: str = "", force: bool = False,
                   width: int = PREFETCH_WIDTH) -> dict:
    """起一个后台任务把封面拉到本地。已有缓存默认跳过，`force` 才重下。"""
    urls = _source_covers(source_id)
    scope_name = "全部来源"
    if source_id:
        scope_name = (get_source(source_id) or {}).get("name") or source_id
    todo = [url for url in urls if force or not cover_path(url, width)]
    with _PREFETCH_LOCK:
        if _PREFETCH["running"]:
            raise ValueError("上一批封面还在下载，等它结束或先取消")
        _PREFETCH.update({
            "running": bool(todo), "scope": source_id, "scope_name": scope_name,
            "width": width, "total": len(urls), "done": 0, "ok": 0,
            "skip": len(urls) - len(todo), "fail": 0, "bytes": 0,
            "started_at": int(time.time() * 1000) if todo else 0,
            "finished_at": 0, "error": "", "cancel": False,
        })
        if not todo:
            _PREFETCH["finished_at"] = int(time.time() * 1000)
    if todo:
        threading.Thread(target=_prefetch_run, args=(list(todo), width),
                         name="cover-prefetch", daemon=True).start()
    return prefetch_state()


def _prefetch_one(url: str, width: int) -> tuple:
    try:
        path = cover_file(url, width=width, timeout=20)
        return True, path.stat().st_size
    except (ValueError, OSError):
        return False, 0


def _prefetch_run(urls: list, width: int) -> None:
    global _STATS_CACHE
    from concurrent.futures import ThreadPoolExecutor, as_completed

    pool = ThreadPoolExecutor(max_workers=PREFETCH_WORKERS)
    stopped = False
    try:
        futures = [pool.submit(_prefetch_one, url, width) for url in urls]
        for fut in as_completed(futures):
            with _PREFETCH_LOCK:
                if _PREFETCH["cancel"]:
                    stopped = True
                    break
            try:
                ok, size = fut.result()
            except Exception:  # noqa: BLE001 - 单张出错不该打断整批
                ok, size = False, 0
            with _PREFETCH_LOCK:
                _PREFETCH["done"] += 1
                _PREFETCH["ok" if ok else "fail"] += 1
                _PREFETCH["bytes"] += size
    finally:
        pool.shutdown(wait=not stopped, cancel_futures=stopped)
        with _PREFETCH_LOCK:
            _PREFETCH["running"] = False
            _PREFETCH["finished_at"] = int(time.time() * 1000)
    _STATS_CACHE = (0.0, {})


def cancel_prefetch() -> dict:
    with _PREFETCH_LOCK:
        if _PREFETCH["running"]:
            _PREFETCH["cancel"] = True
    return prefetch_state()


KEEP_WIDTHS = (PREFETCH_WIDTH, 1100)


def _file_width(name: str) -> int:
    match = re.search(r"-w(\d+)\.[a-z0-9]+$", name)
    return int(match.group(1)) if match else 0


def _dir_usage() -> dict:
    """扫一遍缓存目录，按宽度分桶统计（几百个文件，几十毫秒）。"""
    total = {"files": 0, "bytes": 0}
    widths: dict = {}
    legacy = {"files": 0, "bytes": 0}
    if not COVER_DIR.is_dir():
        return {"files": 0, "bytes": 0, "widths": [], "legacy": legacy,
                "dir": str(COVER_DIR)}
    for path in COVER_DIR.iterdir():
        try:
            size = path.stat().st_size
        except OSError:
            continue
        total["files"] += 1
        total["bytes"] += size
        width = _file_width(path.name)
        bucket = widths.setdefault(width, {"width": width, "files": 0, "bytes": 0})
        bucket["files"] += 1
        bucket["bytes"] += size
        if width not in KEEP_WIDTHS:
            legacy["files"] += 1
            legacy["bytes"] += size
    return {
        "files": total["files"], "bytes": total["bytes"],
        "widths": sorted(widths.values(), key=lambda row: -row["files"]),
        "legacy": legacy, "dir": str(COVER_DIR),
    }


def cache_stats(force: bool = False) -> dict:
    global _STATS_CACHE
    now = time.time()
    stamp, cached = _STATS_CACHE
    if not force and cached and now - stamp < STATS_TTL:
        return cached
    usage = _dir_usage()
    rows: list[dict] = []
    known: set = set()
    for src in all_sources():
        raw, _meta = _read_cache(src["id"])
        total = 0
        have = 0
        size = 0
        for row in raw:
            cover = normalize(src, row).get("cover") or ""
            if not cover:
                continue
            total += 1
            path = cover_path(cover, PREFETCH_WIDTH)
            if path:
                have += 1
                size += path.stat().st_size
                known.add(path.name)
        rows.append({
            "id": src["id"], "name": src["name"], "enabled": bool(src["enabled"]),
            "total": total, "cached": have, "bytes": size,
            "width": PREFETCH_WIDTH,
        })
    result = {
        **usage,
        "orphan": max(0, usage["files"] - len(known)),
        "sources": rows,
        "total_covers": sum(row["total"] for row in rows if row["enabled"]),
        "cached_covers": sum(row["cached"] for row in rows if row["enabled"]),
        "prefetch": prefetch_state(),
    }
    _STATS_CACHE = (now, result)
    return result


def clear_covers(source_id: str = "", legacy: bool = False) -> dict:
    """删本地封面缓存。

    不传来源就全清 —— 只是可再下载的缓存，不碰资产库里的副本；
    `legacy=True` 只删早期尺寸（420 / 560 / 无后缀原图），
    这些是当初反复换宽度留下的，卡片现在只用 360，留着纯占盘。
    """
    global _STATS_CACHE
    removed = 0
    freed = 0

    def drop(path: Path) -> None:
        nonlocal removed, freed
        try:
            freed += path.stat().st_size
            path.unlink()
            removed += 1
        except OSError:
            pass

    if legacy:
        if COVER_DIR.is_dir():
            for path in COVER_DIR.iterdir():
                if _file_width(path.name) not in KEEP_WIDTHS:
                    drop(path)
    elif not source_id:
        if COVER_DIR.is_dir():
            for path in COVER_DIR.iterdir():
                drop(path)
    else:
        urls = _source_covers(source_id)
        seen: set = set()
        for url in urls:
            key = _cover_key(url)
            if key in seen:
                continue
            seen.add(key)
            for path in COVER_DIR.glob(f"{key}-w*"):
                drop(path)
    _COVER_FAIL.clear()
    _STATS_CACHE = (0.0, {})
    return {"removed": removed, "freed": freed}
