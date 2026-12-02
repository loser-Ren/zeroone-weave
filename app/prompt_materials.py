# -*- coding: utf-8 -*-
"""扩写前先看清素材：节点接到的图 / 视频 / 音频 → 模型真能看见的输入。

为什么单独一层：`/api/prompt-tasks` 以前只把参考素材的**文件名**发给大模型，
模型于是照着用户那句想法去编场景 —— 实测参考图是室内、扩写却写出「城市高楼
天台，夜晚」，生成的视频跟参考图完全是两个地方。文件名叫 `ref_01.png` 的图，
对模型来说等于什么都没说。

要让扩写「与实际参考一致」，四件事缺一不可：

1. **图真的进模型**（data URL，编码与缩放交给 `agent_vision`）；
2. **视频抽一帧进模型** —— 只给文件名的话它连横竖画幅都猜不出来；
3. **音频给时长与文件名，并明说听不到内容** —— 否则模型会替音频编歌词、
   编旋律，最后写进口型段与配乐段；
4. **写成清单说清「有几份、谁是谁」** —— 用户原文只写 `<Picture 1>` 时，
   模型得知道还有 P2 / A1 存在，不然扩写只用一张图。

解析失败不当成「没有素材」：清单里保留这一条并标注看不见，模型才知道自己
缺信息、该少写而不是瞎补。
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Any

from . import agent_vision, diag, media, media_tools

PICTURE_KINDS = {"picture", "pictures", "image", "images", "img", "photo"}
VIDEO_KINDS = {"video", "videos", "clip", "movie"}
AUDIO_KINDS = {"audio", "audios", "sound", "music", "voice", "wav", "mp3"}

MAX_PICTURES = 4          # 与聊天附件同一个预算：再多既贵也看不出差别
MAX_VIDEO_FRAMES = 2      # 视频只抽一帧，够判断场景、人物与画幅
MAX_IMAGE_BYTES = 24 * 1024 * 1024   # 参考图可能是相机直出 / 4K 截帧

REF_RX = re.compile(r"<\s*(picture|image|video|audio)s?\s+(\d+)\s*>", re.I)
KIND_LABEL = {"picture": "图", "video": "视频", "audio": "音频"}
KIND_TAG = {"picture": "P", "video": "V", "audio": "A"}


@dataclass
class Material:
    """节点实际接到的一份素材。`seen` 表示画面真的送到模型面前了。"""

    kind: str
    index: int
    name: str
    url: str
    seen: bool = False
    detail: str = ""
    seconds: float = 0.0


@dataclass
class Facts:
    materials: list[Material] = field(default_factory=list)
    images: list[str] = field(default_factory=list)   # data URL，顺序 = 附图序号
    notes: list[str] = field(default_factory=list)

    def count(self, kind: str) -> int:
        return sum(1 for m in self.materials if m.kind == kind)

    def audio_seconds(self) -> float:
        return sum(m.seconds for m in self.materials if m.kind == "audio")

    def as_dict(self) -> dict[str, Any]:
        return {"pictures": self.count("picture"), "videos": self.count("video"),
                "audios": self.count("audio"), "attached": len(self.images),
                "notes": self.notes}

    def pictures_only(self) -> "Facts":
        """只留图片素材的视图（图片节点的扩写用）。

        视频/音频素材挂进图片提示词的清单，模型会顺手写口型、音轨、镜头时长——
        图片节点根本没有这些输入槽，写进提示词只会让生成端认得一头雾水。
        """
        return Facts(materials=[m for m in self.materials if m.kind == "picture"],
                     images=list(self.images), notes=list(self.notes))


def _kind_of(item: dict[str, Any]) -> str:
    raw = str(item.get("kind") or "").strip().lower()
    if raw in PICTURE_KINDS:
        return "picture"
    if raw in VIDEO_KINDS:
        return "video"
    if raw in AUDIO_KINDS:
        return "audio"
    return ""


def _name_of(item: dict[str, Any], url: str) -> str:
    name = str(item.get("name") or "").strip()
    if name:
        return name
    return os.path.basename(str(url or "").split("?")[0]) or "未命名"


def _local(url: str):
    try:
        return media.resolve_local_media(url)
    except Exception as exc:                       # noqa: BLE001 - 解析失败等同找不到
        diag.note("prompt_materials.resolve", exc, str(url)[:200])
        return None


def _shape(width: int, height: int) -> str:
    if width <= 0 or height <= 0:
        return ""
    if width == height:
        return "%d×%d（方形）" % (width, height)
    return "%d×%d（%s）" % (width, height, "横幅" if width > height else "竖幅")


def _picture(mat: Material, facts: Facts) -> None:
    if len(facts.images) >= MAX_PICTURES:
        mat.detail = "超出附图上限（%d 张已满）" % MAX_PICTURES
        facts.notes.append("P%d 没能随请求发送：附图最多 %d 张" % (mat.index, MAX_PICTURES))
        return
    path = _local(mat.url)
    if not path:
        mat.detail = "远程素材，读不到像素"
        facts.notes.append("P%d 不是本地文件，这次看不到画面" % mat.index)
        return
    data = agent_vision.file_data_url(path, MAX_IMAGE_BYTES)
    if not data:
        mat.detail = "无法解码（不是图片或文件损坏）"
        facts.notes.append("P%d 打不开，这次看不到画面" % mat.index)
        return
    mat.seen = True
    facts.images.append(data)
    mat.detail = _shape(*media.image_size(path))


def _video(mat: Material, facts: Facts) -> None:
    path = _local(mat.url)
    if not path:
        mat.detail = "远程素材，读不到画面"
        facts.notes.append("V%d 不是本地文件，这次只看得到文件名" % mat.index)
        return
    seconds = media_tools.probe_duration(path)
    width, height = media_tools.probe_size(path)
    bits = []
    if seconds:
        bits.append("%.1f 秒" % seconds)
    if width and height:
        bits.append(_shape(width, height))
    if len(facts.images) >= MAX_PICTURES + MAX_VIDEO_FRAMES:
        bits.append("附图预算已满，未抽帧")
        mat.detail = "，".join(bits)
        return
    frame = media_tools.extract_frame(path, at="time", seconds=(seconds or 0.0) / 2)
    if not frame:
        bits.append("抽帧失败，看不到画面")
        mat.detail = "，".join(bits)
        return
    try:
        data = agent_vision.file_data_url(frame, MAX_IMAGE_BYTES)
    finally:
        try:
            os.remove(frame)
        except OSError:
            pass
    if not data:
        bits.append("画面解码失败")
        mat.detail = "，".join(bits)
        return
    mat.seen = True
    facts.images.append(data)
    bits.append("已附其中一帧")
    mat.detail = "，".join(bits)


def _audio(mat: Material, facts: Facts) -> None:
    path = _local(mat.url)
    if not path:
        mat.detail = "远程素材，读不到时长"
        return
    ms = media.duration_ms(path)
    mat.seconds = ms / 1000.0
    mat.detail = ("%.1f 秒" % mat.seconds) if ms else "时长未知"


def collect(refs: Any, max_pictures: int = MAX_PICTURES) -> Facts:
    """把前端报上来的素材清单解析成「模型能看的东西 + 一句句事实」。

    纯本地 IO（PIL 解码 + ffmpeg 抽帧），调用方要丢进线程跑。
    """
    facts = Facts()
    if not isinstance(refs, list):
        return facts
    seen: dict[str, int] = {"picture": 0, "video": 0, "audio": 0}
    for item in refs:
        if not isinstance(item, dict):
            continue
        kind = _kind_of(item)
        url = str(item.get("url") or "").strip()
        if not kind or not url:
            continue
        seen[kind] += 1
        mat = Material(kind=kind, index=seen[kind], name=_name_of(item, url), url=url)
        facts.materials.append(mat)
        if kind == "picture":
            _picture(mat, facts)
        elif kind == "video":
            _video(mat, facts)
        else:
            _audio(mat, facts)
    return facts


def brief(facts: Facts | None) -> str:
    """给模型看的素材清单。一行一份，把「看得到」与「看不到」写清楚。"""
    if not facts or not facts.materials:
        return ""
    lines = ["节点实际接入的素材（%d 张图 / %d 段视频 / %d 段音频）：" % (
        facts.count("picture"), facts.count("video"), facts.count("audio"))]
    shown = [m for m in facts.materials if m.seen]
    for i, mat in enumerate(shown, 1):
        lines.append("- %s%d（附图 %d）%s %s —— 画面已附上，以此为准" % (
            KIND_TAG[mat.kind], mat.index, i, KIND_LABEL[mat.kind], mat.detail))
    for mat in [m for m in facts.materials if not m.seen]:
        lines.append("- %s%d %s %s —— 看不到内容（%s），不要凭想象补写" % (
            KIND_TAG[mat.kind], mat.index, KIND_LABEL[mat.kind], mat.name, mat.detail))
    if facts.count("audio"):
        lines.append("音频只能看到时长与文件名，听不到声音：不要替它编歌词、旋律或说话内容；"
                     "台词/歌词只允许来自用户原文。")
        total = facts.audio_seconds()
        if total:
            lines.append("音频总长 %.1f 秒：台词/歌词总量按每秒最多 5 字估算，不要超过 %d 字。"
                         % (total, max(10, int(total * 5))))
    return "\n".join(lines)


def coverage(text: str, facts: Facts | None) -> list[str]:
    """扩写结果有没有把每一份素材都用上（返回没用上的 P2 / A1 这类编号）。

    只在素材存在时才有意义：P1×2 / A1×2 却只写 `<Picture 1>`，就是漏了半张图 ——
    生成时那张图白接，两个主体的长相还会互相污染。
    """
    if not facts or not facts.materials:
        return []
    hit: dict[str, set[int]] = {"picture": set(), "video": set(), "audio": set()}
    for kind, num in REF_RX.findall(str(text or "")):
        key = kind.lower()
        key = "picture" if key == "image" else key
        if key in hit:
            hit[key].add(int(num))
    missing: list[str] = []
    for kind in ("picture", "video", "audio"):
        have = {m.index for m in facts.materials if m.kind == kind}
        for index in sorted(have - hit[kind]):
            missing.append("%s%d" % (KIND_TAG[kind], index))
    return missing
