# -*- coding: utf-8 -*-
# hardcode-audit: data-layer —— 协议/分类/变量表本身是数据，审计跳过
"""资产分类法：一级类目（固定）+ 层级标签（自由）。

类目是「它是什么」的粗分，全库一致才好横向比；标签是「它还有什么特征」，
永远不够用，所以只约定格式、不限定词表。标签用 `/` 分层：
`人物/美女/宋朝` 筛「人物」时按前缀把整棵子树带出来。

本版本资产库靠人工维护（不做目录扫描），类目只当编辑时的下拉建议，
判不出来就留空，前端显示「未分类」。
"""
from __future__ import annotations

import re
import sqlite3
from typing import Iterable

# 类目按「常用度」排序，前端照这个顺序渲染。kinds 决定它出现在哪类资产的筛选里。
CATEGORIES: list[dict] = [
    {"name": "人物", "kinds": ["image", "video"], "hint": "角色定妆、参考脸、半身全身"},
    {"name": "场景", "kinds": ["image", "video"], "hint": "环境、背景、外景内景"},
    {"name": "道具", "kinds": ["image", "video"], "hint": "手持物、陈设、关键物件"},
    {"name": "动物", "kinds": ["image", "video"], "hint": "宠物、坐骑、野生动物"},
    {"name": "服装", "kinds": ["image", "video"], "hint": "戏服、配饰、妆造"},
    {"name": "风格", "kinds": ["image"], "hint": "画风、色调、参考氛围"},
    {"name": "音色", "kinds": ["audio"], "hint": "角色音色参考、配音样本"},
    {"name": "音乐", "kinds": ["audio"], "hint": "配乐、歌曲、母带"},
    {"name": "音效", "kinds": ["audio"], "hint": "环境声、拟音"},
    {"name": "镜头", "kinds": ["video"], "hint": "单段成片、镜头素材"},
    {"name": "其他", "kinds": ["image", "video", "audio", "text", "file"], "hint": "暂未归类"},
]

CATEGORY_NAMES = [item["name"] for item in CATEGORIES]
TAG_MAX_LEN = 64
MAX_TAGS = 24

# 入库时的弱推断：只在文件名/提示词里出现强特征词时才给初值，判不出来就留空由人补。
_GUESS = [
    ("人物", ("角色", "人物", "人像", "定妆", "face", "portrait", "char", "actor")),
    ("场景", ("场景", "背景", "外景", "内景", "scene", "bg", "background", "环境")),
    ("道具", ("道具", "prop", "物件", "手持")),
    ("动物", ("动物", "猫", "狗", "马", "鸟", "animal", "cat", "dog")),
    ("服装", ("服装", "戏服", "妆造", "costume", "outfit", "dress")),
    ("音色", ("音色", "voice", "配音", "口播")),
    ("音乐", ("音乐", "配乐", "歌曲", "music", "song", "bgm")),
    ("音效", ("音效", "sfx", "环境声")),
]
_AUDIO_ONLY = {"音色", "音乐", "音效"}


def normalize_tag(tag: str) -> str:
    """规范化标签：去空白、压缩分隔符、限长。层级分隔统一成 `/`。"""
    raw = str(tag or "").replace("｜", "/").replace("|", "/").replace("\\", "/")
    parts = [re.sub(r"\s+", " ", part).strip() for part in raw.split("/")]
    return "/".join(part for part in parts if part)[:TAG_MAX_LEN]


def normalize_tags(tags: Iterable[str]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for tag in tags or []:
        value = normalize_tag(tag)
        if not value or value in seen:
            continue
        seen.add(value)
        result.append(value)
        if len(result) >= MAX_TAGS:
            break
    return result


def ancestors(tag: str) -> list[str]:
    """`人物/美女/宋朝` → ['人物', '人物/美女']（不含自己）。"""
    parts = normalize_tag(tag).split("/")
    return ["/".join(parts[:index]) for index in range(1, len(parts))]


def expand(tag: str) -> list[str]:
    """自己 + 所有祖先：父级筛选靠它命中子级。"""
    value = normalize_tag(tag)
    return ancestors(value) + ([value] if value else [])


def tree(tags_with_counts: Iterable[tuple[str, int]]) -> list[dict]:
    """把 (标签, 计数) 摊成树，父节点计数含子孙；没有子节点就不出现。"""
    counts: dict[str, int] = {}
    for tag, count in tags_with_counts:
        for node in expand(tag):
            counts[node] = counts.get(node, 0) + int(count)
    children: dict[str, list[str]] = {}
    for node in counts:
        parent = node.rsplit("/", 1)[0] if "/" in node else ""
        children.setdefault(parent, []).append(node)

    def build(parent: str) -> list[dict]:
        rows = []
        for node in sorted(children.get(parent, []), key=lambda item: (-counts[item], item)):
            rows.append({
                "tag": node,
                "label": node.rsplit("/", 1)[-1],
                "level": node.count("/") + 1,
                "count": counts[node],
                "children": build(node),
            })
        return rows

    return build("")


def guess_category(name: str, kind: str = "image", prompt: str = "") -> str:
    """按文件名/提示词里的强特征词给个初值；判不出来返回空串。"""
    haystack = f"{name or ''} {str(prompt or '')[:200]}".lower()
    for category, words in _GUESS:
        if category in _AUDIO_ONLY and kind != "audio":
            continue
        if any(word in haystack for word in words):
            return category
    return ""


def valid_category(category: str) -> str:
    value = str(category or "").strip()
    if value in CATEGORY_NAMES:
        return value
    return value[:24]


def sql_tag_clause(tag: str) -> tuple[str, list[str]]:
    """标签筛选的 SQL 片段：命中该节点及其所有子孙（前缀匹配）。"""
    value = normalize_tag(tag)
    if not value:
        return "", []
    return "(t.tag = ? OR t.tag LIKE ? ESCAPE '\\')", [value, value.replace("%", "\\%") + "/%"]


def tags_for_asset(conn: sqlite3.Connection, asset_id: str) -> list[str]:
    rows = conn.execute("SELECT tag FROM asset_tags WHERE asset_id = ? ORDER BY tag",
                        (asset_id,)).fetchall()
    return [row["tag"] for row in rows]
