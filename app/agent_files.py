# -*- coding: utf-8 -*-
"""非图片附件 → 模型真能消化的东西：正文、抽帧、音频。

为什么需要这一层
----------------
`agent_vision` 只解决「图片像素怎么送到模型眼前」。但用户往聊天框里扔的不只是
图：剧本 `.txt`、字幕 `.srt`、参数 `.json`、参考片 `.mp4`、配音 `.mp3`。过去这些
在提示词里只有一句话「名字（video，8213904 字节）本地地址 /assets/...」——
模型拿不到一个字的正文、也看不到一帧画面，于是只能回「我看不到视频内容」。

能力由模型声明决定，不由我们猜
------------------------------
同样的附件，发给不同模型得到不同处理：

* 视觉模型（接入页勾了「图片」）→ 视频抽 3 帧当图片发过去；
* 音频模型（勾了「音频」）→ 音频文件按 base64 发过去（只认 wav / mp3，
  其余格式先不转，明说原因）；
* 纯文本模型 → 一张图也不发，但**文字文件照样读正文**：这是能力无关心，
  任何模型都吃文本，没有理由因为「不支持多模态」就连剧本都不读。

发不出去的必须说清楚。沉默的降级比报错更糟：用户会以为助手看过那段视频，
然后照着它「没看过」的回答去改片子。
"""
from __future__ import annotations

import base64
import html
import re
import zipfile
from pathlib import Path
from typing import Any

from . import diag, media, media_tools

# 文本：直接读正文。上限不是磁盘限制，是上下文预算——一个 200KB 的日志塞进去，
# 模型会把整轮注意力花在日志上，用户原本的问题反而没人回答。
TEXT_SUFFIXES = {
    ".txt", ".md", ".markdown", ".rst", ".log", ".csv", ".tsv", ".json", ".jsonl",
    ".yaml", ".yml", ".toml", ".ini", ".cfg", ".xml", ".html", ".htm", ".css",
    ".js", ".ts", ".py", ".sh", ".bat", ".sql", ".srt", ".vtt", ".ass", ".lrc",
}
# 文档：用户从 Word / WPS 里直接拖出来的稿子。剧本和提示词合集几乎都是 docx，
# 只按纯文本处理等于「明明传了稿子，助手一个字没看到」。
DOC_SUFFIXES = {".docx", ".doc", ".pdf"}
MAX_TEXT_FILES = 24          # 只是防呆上限（一轮传几十个文件本身就反常）
MIN_FILE_CHARS = 1_200       # 一个文件读到不足这么多字就没有「读它」的意义了
MAX_FILE_CHARS = 4_000       # 没传预算时的兜底：单个纯文本文件
# 文档是整篇的活：分镜稿 7000 字，只读前 4000 字等于把后半段的负面约束
# 和段尾钩子全丢了。没传预算时按这个兜底；传了预算（见 `agent_context.doc_chars`）
# 就按模型窗口分配，不再有固定上限。
MAX_DOC_CHARS = 14_000
MAX_TOTAL_TEXT_CHARS = 16_000  # 没传预算时的一轮合计兜底

VIDEO_SUFFIXES = {".mp4", ".mov", ".m4v", ".webm", ".mkv", ".avi", ".flv", ".wmv", ".mpg", ".mpeg"}
AUDIO_SUFFIXES = {".wav", ".mp3", ".m4a", ".aac", ".flac", ".ogg", ".opus", ".wma", ".amr"}

# 抽帧：首 / 中 / 尾三帧足够回答「这镜头是什么景别、什么色调、有没有人物」，
# 再多只是把同一段画面重复收费。
FRAME_POINTS = (("首帧", "first"), ("中间一帧", 0.5), ("末帧", "last"))
MAX_FRAMES = 3

# 音频：OpenAI 兼容的 input_audio 只认这两种，且整段 base64 进请求体，
# 太大会直接撞网关的 body 上限（多数是 10MB，base64 还要膨胀 4/3）。
AUDIO_FORMATS = {".wav": "wav", ".mp3": "mp3"}
MAX_AUDIO_BYTES = 6 * 1024 * 1024

IMAGE_KINDS = ("image", "img", "picture", "photo")
VIDEO_KINDS = ("video", "movie", "clip")
AUDIO_KINDS = ("audio", "voice", "sound", "music")


def kind_of(item: dict[str, Any]) -> str:
    """这条附件到底是什么。前端给的 `kind` 优先，缺了才按后缀猜。

    为什么不能只信 kind：老记录里 `kind` 是 "file"（上传接口的兜底值），
    而文件名是 `.mp4`。信 kind 会把一段视频当「其它文件」处理，连抽帧都不做。
    反过来只按后缀也不行：剪贴板粘进来的图有时没有扩展名。
    """
    raw = str((item or {}).get("kind") or "").strip().lower()
    if raw in IMAGE_KINDS:
        return "image"
    if raw in VIDEO_KINDS:
        return "video"
    if raw in AUDIO_KINDS:
        return "audio"
    name = str((item or {}).get("name") or (item or {}).get("filename") or "")
    suffix = Path(name).suffix.lower()
    if suffix in VIDEO_SUFFIXES:
        return "video"
    if suffix in AUDIO_SUFFIXES:
        return "audio"
    if suffix in TEXT_SUFFIXES:
        return "text"
    if suffix in DOC_SUFFIXES:
        return "doc"
    if suffix in {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".tif", ".tiff"}:
        return "image"
    return "file"


def has_videos(attachments: Any) -> bool:
    """这一轮有没有视频（决定要不要为了抽帧去挑一个视觉模型）。"""
    if not isinstance(attachments, list):
        return False
    return any(isinstance(item, dict) and kind_of(item) == "video"
               for item in attachments)


def _path(item: dict[str, Any]) -> Path | None:
    ref = str((item or {}).get("url") or "").strip()
    if not ref:
        return None
    try:
        path = media.resolve_local_media(ref)
    except Exception:                       # noqa: BLE001 - 解析失败等同找不到
        return None
    return path if path and path.is_file() else None


def _docx_text(path: Path, limit: int) -> str:
    """docx 正文：它就是 zip 里的 `word/document.xml`，标准库够用。

    为什么不引 python-docx：只为读一段文字加一个依赖，安装包和离线环境都要
    跟着变；docx 的结构简单到「去标签 + 段落变换行」就能拿到可读正文。

    三处必须特殊处理，否则剧本会糊成一团：
      * `</w:p>` → 换行（段落边界，剧本的时间轴全靠它分行）；
      * `</w:tc>` → 制表符（表格里的「字段 | 值」不能粘成一个词）；
      * `<w:tab/>` / `<w:br/>` → 制表符 / 换行（WPS 导出的稿子大量用它们缩进）。
    连续空行最终压成一个：空行本身是排版噪声，模型读起来只是浪费预算。
    """
    try:
        with zipfile.ZipFile(path) as box:
            raw = box.read("word/document.xml")
    except (KeyError, OSError, zipfile.BadZipFile) as exc:
        # 加密 docx、损坏压缩包、其实是个改了后缀的 .doc，都会走到这里
        diag.note("agent.files.docx", exc, detail=path.name)
        return ""
    xml = raw.decode("utf-8", "ignore")
    xml = xml.replace("</w:p>", "\n").replace("</w:tc>", "\t").replace("</w:tr>", "\n")
    xml = re.sub(r"<w:tab[^>]*/>", "\t", xml)
    xml = re.sub(r"<w:br[^>]*/>", "\n", xml)
    text = html.unescape(re.sub(r"<[^>]+>", "", xml))
    rows: list[str] = []
    for line in text.splitlines():
        line = line.rstrip().replace("\u00a0", " ")
        if line or (rows and rows[-1]):
            rows.append(line)
    return "\n".join(rows).strip()[:limit]


def _read_text(path: Path, limit: int) -> str:
    """读正文：docx 走 XML，纯文本先 UTF-8 再 GBK，其它一律返回空。

    为什么 .doc / .pdf 不硬来：`.doc` 是老式 OLE 二进制，`.pdf` 要解压对象流，
    两个都得引第三方库。这里返回空、由 `describe()` 说清「另存为 docx 或 txt」，
    比塞一堆乱码让模型煞有介事地分析要诚实。
    """
    suffix = path.suffix.lower()
    if suffix == ".docx":
        return _docx_text(path, limit)
    if suffix in DOC_SUFFIXES:
        return ""
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            return path.read_text(encoding=encoding)[:limit]
        except UnicodeDecodeError:
            continue
        except OSError as exc:
            diag.note("agent.files.read", exc, detail=path.name)
            return ""
    return ""


def read_texts(attachments: Any, budget: int = 0) -> list[tuple[str, str]]:
    """文字 / 文档类附件 → ``[(名字, 正文)]``。

    ``budget`` 是这一轮的正文预算（字数），由 `agent_context.doc_chars()` 按模型
    官方窗口算出来；不传才用模块级兜底值。**不再按文件个数或固定字数砍**：
    128K 窗口的模型读得下两份完整剧本，就不该因为常量写死 1.4 万字只给它一半。

    多个文件平分预算（谁也不会被第一个文件吃光），每个文件被截断时都在正文里
    留一句「还有多少没读」——模型拿半篇剧本当全篇排出来的分镜，在成片前看不出来。

    视频/音频/图片不走这里：它们的内容不是字符串，硬读只会得到二进制。
    """
    if not isinstance(attachments, list):
        return []
    picks = [item for item in attachments
             if isinstance(item, dict) and kind_of(item) in ("text", "doc")]
    if not picks:
        return []
    total = int(budget or 0) or MAX_TOTAL_TEXT_CHARS
    share = max(MIN_FILE_CHARS, total // max(1, len(picks)))
    out: list[tuple[str, str]] = []
    used = 0
    for item in picks[:MAX_TEXT_FILES]:
        room = min(share, total - used)
        if room <= 0:
            break
        path = _path(item)
        if not path:
            continue
        # 有预算时按预算走；没预算时用「纯文本 4k / 文档 14k」的兜底口径。
        cap = share if budget else (MAX_DOC_CHARS if kind_of(item) == "doc"
                                    else MAX_FILE_CHARS)
        room = min(room, cap)
        body = _read_text(path, room)
        if not body.strip():
            continue
        if len(body) >= room:
            # 被截断必须写在正文里：模型读到这里才知道「后面还有」，不会
            # 拿半篇剧本当全篇排分镜；用户也看得出该拆两次发。
            body += ("\n……（这一段只读到前 %d 字，后面的没进上下文。"
                     "要继续读，把它拆成两部分分两次发，或在 设置 → 模型接入 "
                     "把模型的「上下文窗口」填成官方值。）" % room)
        used += len(body)
        name = str(item.get("name") or path.name)
        out.append((name, body))
    return out


def video_frames(attachments: Any, limit: int = MAX_FRAMES) -> list[tuple[str, str, str]]:
    """视频附件 → ``[(视频名, 标签, data URL)]``，用首 / 中 / 尾三帧代表整段画面。

    为什么是抽帧而不是「把视频发过去」：OpenAI 兼容的 Chat Completions 没有
    视频 part，能收视频的是另一套（Responses / 各家私有字段），接进来等于给
    每个厂商写一个分支。抽帧走的是已经跑通的 image_url 通道，视觉模型都能看。
    """
    if not isinstance(attachments, list):
        return []
    from . import agent_vision           # 延迟导入：agent_vision 不该依赖本模块

    cap = max(1, int(limit or MAX_FRAMES))
    out: list[tuple[str, str, str]] = []
    for item in attachments:
        if not isinstance(item, dict) or kind_of(item) != "video":
            continue
        if len(out) >= cap:
            break
        path = _path(item)
        if not path:
            continue
        name = str(item.get("name") or path.name)
        duration = media_tools.probe_duration(path)
        for label, at in FRAME_POINTS:
            if len(out) >= cap:
                break
            if at == "first":
                frame = media_tools.extract_frame(path, at="first")
            elif at == "last":
                frame = media_tools.extract_frame(path, at="last")
            else:
                moment = max(0.0, duration * float(at))
                frame = media_tools.extract_frame(path, at="time", seconds=moment) \
                    if duration > 0.2 else None
            if not frame:
                continue
            try:
                data = agent_vision.file_data_url(frame, agent_vision.MAX_BYTES)
            finally:
                # 抽帧产物是临时文件：谁抽谁删，别指望系统临时目录自己收拾
                try:
                    frame.unlink(missing_ok=True)
                except (OSError, SystemExit):
                    pass
            if data:
                out.append((name, f"「{name}」{label}", data))
    return out


def audio_parts(attachments: Any) -> list[tuple[str, str, str]]:
    """音频附件 → ``[(名字, base64 正文, format)]``，只收 wav / mp3。

    其它格式（m4a / flac / 微信的 amr）不在这里转码：转码要跑 ffmpeg，一轮
    对话里为一段 3 分钟的配音花十几秒不值得；调用方会拿到「没发出去」的原因，
    用户改用 wav/mp3 再传就是了。
    """
    if not isinstance(attachments, list):
        return []
    out: list[tuple[str, str, str]] = []
    for item in attachments:
        if not isinstance(item, dict) or kind_of(item) != "audio":
            continue
        path = _path(item)
        if not path:
            continue
        fmt = AUDIO_FORMATS.get(path.suffix.lower())
        if not fmt:
            continue
        try:
            size = path.stat().st_size
            if size <= 0 or size > MAX_AUDIO_BYTES:
                continue
            raw = path.read_bytes()
        except OSError as exc:
            diag.note("agent.files.audio", exc, detail=path.name)
            continue
        out.append((str(item.get("name") or path.name),
                    base64.b64encode(raw).decode("ascii"), fmt))
    return out


def describe(attachments: Any, *, vision: bool = False, audio: bool = False,
             budget: int = 0) -> dict[str, Any]:
    """本轮附件处理计划：怎么处理、处理成什么、哪些没发出去以及为什么。

    返回 ``{"texts": [...], "frames": [...], "audios": [...], "notes": {名字: 一句话}}``。
    `notes` 直接进文字清单——每个附件后面接一句实话，模型和用户看到的是同一句。

    ``budget`` 表示这轮的正文预算（见 `agent_context.doc_chars`）：调用方按当前
    模型窗口给，读多读少由窗口决定，不由常量决定。
    """
    plan: dict[str, Any] = {"texts": [], "frames": [], "audios": [], "notes": {}}
    if not isinstance(attachments, list):
        return plan
    plan["texts"] = read_texts(attachments, budget)
    if vision:
        plan["frames"] = video_frames(attachments)
    if audio:
        plan["audios"] = audio_parts(attachments)

    frames_by_name: dict[str, int] = {}
    for name, _label, _data in plan["frames"]:
        frames_by_name[name] = frames_by_name.get(name, 0) + 1
    text_names = {name for name, _ in plan["texts"]}
    audio_names = {name for name, _, _ in plan["audios"]}

    for item in attachments:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or item.get("filename") or "附件")
        kind = kind_of(item)
        if kind == "text":
            plan["notes"][name] = "正文已读入下面的「附件正文」" if name in text_names \
                else "读不到正文（文件找不到或不是 UTF-8/GBK 文本）"
        elif kind == "doc":
            suffix = Path(name).suffix.lower()
            if name in text_names:
                plan["notes"][name] = "已解出正文，贴在下面的「附件正文」"
            elif suffix == ".docx":
                plan["notes"][name] = "docx 解不开（可能是加密文档，或后缀被改过）"
            else:
                plan["notes"][name] = (f"{suffix} 读不了正文：先另存为 .docx 或 .txt 再传，"
                                       "助手就能读到全文")
        elif kind == "video":
            count = frames_by_name.get(name, 0)
            if count:
                plan["notes"][name] = f"已抽 {count} 帧作为图片随本条消息附上"
            elif not vision:
                plan["notes"][name] = "当前模型看不了图，就没有抽帧（换成视觉模型能看画面）"
            else:
                plan["notes"][name] = ("抽帧失败：本地没有可用的 ffmpeg，或这个文件解不开"
                                       "（装 ffmpeg 后重传即可）")
        elif kind == "audio":
            if name in audio_names:
                plan["notes"][name] = "音频已随本条消息附上"
            elif not audio:
                plan["notes"][name] = ("当前模型的接入配置里没勾「音频」，这段声音它听不到；"
                                       "要让它听，到 设置 → 模型接入 给模型勾上「音频」")
            else:
                plan["notes"][name] = "这段音频没能附上：只支持 wav / mp3，且不超过 6 MB"
        elif kind == "image":
            plan["notes"][name] = ""      # 图片有专门的 image_note，不在这里重复
        else:
            plan["notes"][name] = "这类文件的内容读不到（只给文件名和大小）"
    return plan
