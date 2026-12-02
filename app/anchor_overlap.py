# -*- coding: utf-8 -*-
"""锚点窗自动补偿：请求时长 +0.9167s，驱动音前接上一段尾音。

问题
----
H3 的段间锚点会占掉开头 22 帧（0.9167s @24fps），`H3AnchorTrim` 把这段从画面
**和**音频里一起裁掉。驱动音频按「本段起点」切、画面又被裁掉开头，接回母带就
整体晚 0.9167s（11-24 实测：段 2 从 12.5s 切，输出实际起点 13.42s，口型全错）。

半壶纱 B4 的解法：喂给模型的音频先含 0.9167s 上一段尾音，锚点裁掉的正好是这段
重叠，裁完音画都落回本段起点，零偏移。本模块把这一步做成提交前的自动处理：

    接续源尾音(0.9167s) + 本段驱动音  →  拼成一个 wav  →  写回 drive_audio
    请求时长 + 0.9167（132 自动加，224 按 17k+5 算帧，920 裁掉 22 帧）

契约声明（模板同名 `.config.json`，没有这条的模板完全不受影响）：

    "anchor_window": {"frames": 22, "fps": 24, "overlap_audio": true}

`overlap_audio=false` 的模板（WF-15 这种不吃驱动音的）只做时长补偿，音频不动。
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import tempfile
from pathlib import Path
from typing import Optional

from . import config, diag, media, media_tools


class AnchorError(Exception):
    """拼不出重叠音频（缺 ffmpeg / 素材读不到）。调用方翻成 400 中文原因。"""


# 输出默认档：拿不到驱动音参数时的兜底。48k 立体声是 ComfyUI 音频链的通用档。
DEFAULT_RATE = 48000
DEFAULT_CHANNELS = 2


def window_of(workflow: str) -> Optional[dict]:
    """读模板契约里的锚点窗声明；没有就返回 None。"""
    raw = _contract(workflow)
    win = raw.get("anchor_window") if isinstance(raw, dict) else None
    if not isinstance(win, dict):
        return None
    try:
        frames = int(win.get("frames") or 22)
        fps = float(win.get("fps") or 24)
    except (TypeError, ValueError):
        return None
    if frames <= 0 or fps <= 0:
        return None
    return {
        "frames": frames,
        "fps": fps,
        "seconds": round(frames / fps, 6),
        "overlap_audio": bool(win.get("overlap_audio")),
    }


def _contract(workflow: str) -> dict:
    """模板同名 `.config.json` 的内容；读不到就返回空 dict（当作没有锚点窗）。"""
    from .workflows import path_of

    try:
        wf_path = path_of(workflow)
    except Exception:  # noqa: BLE001 - 模板不存在时这里不该先炸，留给组图那步报
        return {}
    cfg_path = wf_path.with_name(wf_path.stem + ".config.json")
    if not cfg_path.is_file():
        return {}
    try:
        with open(cfg_path, "r", encoding="utf-8") as handle:
            return json.load(handle) or {}
    except (OSError, json.JSONDecodeError) as exc:
        diag.note("anchor_overlap.read", exc, str(cfg_path))
        return {}


def compensate(workflow: str, request: dict) -> dict:
    """按契约给请求补上锚点窗：重叠音频 + 时长。就地改 request 并返回它。

    只加时长不加音频是**错的**：模板的 920 会把音频一起裁掉，音频不含重叠时
    裁完就整体晚 0.9167s。所以「拼音频失败」必须报错，不能静默降级。

    两条落点都要覆盖（2026-11-25 补）：应用页/外部脚本走 `vars`（`drive_audio`
    是文件名、`duration_seconds` 是数值）；**画布走 `params`**（`drive_audio` 是
    `["9110", 0]` 这样的引用，指向一台 LoadAudio，时长落在 `132.value`）。
    早先只认 `vars`，于是在画布上点生成时整段补偿被静默跳过 —— 接口通、日志干净、
    出来还是整体晚 0.9167s。落点按契约 `standard` 表取，不写死节点号。
    """
    win = window_of(workflow)
    if not win:
        return request
    seconds = win["seconds"]
    merged = ""
    if win["overlap_audio"]:
        merged = _overlap_audio(request, workflow, seconds)
    # 时长补偿必须跟音频成对：没有重叠音就不要把请求拉长（那是旧错位）。
    if merged or not win["overlap_audio"]:
        _add_window(request, workflow, seconds)
    request["anchor_window"] = {
        "frames": win["frames"], "fps": win["fps"], "seconds": seconds,
        "overlap_audio": bool(merged), "source": Path(merged).name if merged else "",
    }
    return request


# --------------------------------------------------------------------- 内部


def _overlap_audio(request: dict, workflow: str, seconds: float) -> str:
    """把接续源尾音拼到驱动音前，返回执行端文件名；拼不出来返回空串。"""
    context = _context_name(request)
    variables = request.get("vars")
    if isinstance(variables, dict):
        drive = str(variables.get("drive_audio") or "").strip()
        if not (drive and context):
            return ""
        merged = _merge(context, drive, seconds)
        variables["drive_audio"] = merged
        return merged
    slot = _drive_slot(request, workflow)
    if not slot or not context:
        return ""
    merged = _merge(context, slot["name"], seconds)
    slot["node"].setdefault("inputs", {})["audio"] = merged
    return merged


def _add_window(request: dict, workflow: str, seconds: float) -> None:
    """把锚点窗加进请求时长（vars 与 params 两条落点都认）。"""
    variables = request.get("vars")
    if isinstance(variables, dict):
        if "duration_seconds" in variables:
            try:
                variables["duration_seconds"] = round(float(variables["duration_seconds"]) + seconds, 4)
            except (TypeError, ValueError):
                pass
        return
    params = request.get("params")
    if not isinstance(params, dict):
        return
    node_id, input_path = _standard(workflow, "duration_seconds")
    if not node_id:
        # 契约没声明时长落点就退回老模板的 132（WF-15 / WF-16 / 半壶纱都是这台）。
        node_id, input_path = "132", "value"
    holder = params.get(node_id)
    if not isinstance(holder, dict):
        return
    try:
        holder[input_path] = round(float(holder.get(input_path)) + seconds, 4)
    except (TypeError, ValueError):
        return


def _drive_slot(request: dict, workflow: str) -> Optional[dict]:
    """画布通道：按契约找到装驱动音的那台 LoadAudio，返回节点与当前文件名。

    `136.drive_audio` 的值是 `["9110", 0]`（引用），要再走一层到 9110 的
    `inputs.audio` 才是真正的文件名。契约里没有 drive_audio（WF-15 这种不吃
    驱动音的）时返回 None，调用方据此只做时长补偿。
    """
    params = request.get("params")
    if not isinstance(params, dict):
        return None
    node_id, input_path = _standard(workflow, "drive_audio")
    if node_id:
        holder = params.get(node_id)
        if isinstance(holder, dict):
            target = _ref_node(_dig(holder, input_path))
            node = params.get(target) if target else None
            if isinstance(node, dict):
                name = str((node.get("inputs") or {}).get("audio") or "").strip()
                if name:
                    return {"node": node, "name": name}
    # 退路：整张图只有一台 LoadAudio，那它只能是驱动音。
    audios = [value for value in params.values()
              if isinstance(value, dict) and value.get("class_type") == "LoadAudio"]
    if len(audios) == 1:
        name = str((audios[0].get("inputs") or {}).get("audio") or "").strip()
        if name:
            return {"node": audios[0], "name": name}
    return None


def _standard(workflow: str, var: str) -> tuple[str, str]:
    """契约 `standard` 表里某个标准变量的落点 (节点号, 输入名)。"""
    contract = _contract(workflow)
    for entry in contract.get("standard") or []:
        if not isinstance(entry, dict) or str(entry.get("var") or "") != var:
            continue
        return str(entry.get("node") or ""), str(entry.get("input") or "")
    return "", ""


def _dig(holder: dict, path: str):
    """按契约写法取值：`value` / `drive_audio` / `ref_images.ref_image_0` 都支持。"""
    current = holder
    for part in str(path or "").split("."):
        if not isinstance(current, dict):
            return None
        current = current.get(part)
    return current


def _ref_node(ref) -> str:
    """`["9110", 0]` / `"9110,0"` / `"9110"` 都取节点号。"""
    if isinstance(ref, (list, tuple)):
        head = str(ref[0]) if ref else ""
    else:
        head = str(ref or "").split(",")[0]
    head = head.strip()
    return head if head.isdigit() else ""


# --------------------------------------------------------------------- 内部

def _context_name(request: dict) -> str:
    """接续源在请求里的位置：画布补丁层写 params["900"].file，契约通道写 vars.context_video。"""
    params = request.get("params") if isinstance(request.get("params"), dict) else {}
    for key, value in params.items():
        if not isinstance(value, dict):
            continue
        name = str(value.get("file") or "").strip()
        if name and str(key).isdigit():
            stem = str(key)
            # 只认接续源那台 LoadVideo 的落点：契约里它叫 context_video，没契约的老模板
            # 靠节点号 900。别的 LoadVideo 参数不该被当成接续源。
            if stem == "900":
                return name
    variables = request.get("vars") if isinstance(request.get("vars"), dict) else {}
    return str(variables.get("context_video") or "").strip()


def _local_path(name: str) -> Optional[Path]:
    """ComfyUI 文件名 → 本地路径；本地没有再去执行端拉一份。"""
    if not name:
        return None
    path = media.resolve_comfy_local(name, "input")
    if path:
        return path
    try:
        from . import comfy
        got = comfy.view(name, "input")
    except Exception as exc:  # noqa: BLE001 - 拉不到就按「素材读不到」报
        diag.note("anchor_overlap.view", exc, name)
        return None
    if not got:
        return None
    data, _ctype = got
    fd, raw = tempfile.mkstemp(prefix="anchor_src_", suffix=Path(name).suffix or ".bin")
    os.close(fd)
    out = Path(raw)
    out.write_bytes(data)
    return out


def _probe_audio(path: Path) -> tuple[int, int]:
    """驱动音的采样率与声道数；探不到就退回通用档（48k 立体声）。"""
    probe = media_tools.ffprobe_exe()
    if probe:
        cmd = [probe, "-v", "error", "-select_streams", "a:0",
               "-show_entries", "stream=sample_rate,channels",
               "-of", "default=nw=1", str(path)]
        try:
            proc = subprocess.run(cmd, capture_output=True, timeout=20)
        except (OSError, subprocess.SubprocessError):
            proc = None
        if proc is not None and proc.returncode == 0:
            rate, channels = DEFAULT_RATE, DEFAULT_CHANNELS
            for line in (proc.stdout or b"").decode("utf-8", "ignore").splitlines():
                key, _, value = line.partition("=")
                value = value.strip()
                if not value.isdigit():
                    continue
                if key == "sample_rate":
                    rate = int(value)
                elif key == "channels":
                    channels = int(value)
            if 8000 <= rate <= 192000 and 1 <= channels <= 8:
                return rate, channels
    return DEFAULT_RATE, DEFAULT_CHANNELS


def _silence(seconds: float, rate: int, channels: int) -> Optional[Path]:
    ff = media_tools.ffmpeg_exe()
    if not ff:
        return None
    fd, raw = tempfile.mkstemp(prefix="anchor_sil_", suffix=".wav")
    os.close(fd)
    out = Path(raw)
    layout = "mono" if channels == 1 else "stereo"
    cmd = [ff, "-hide_banner", "-loglevel", "error", "-y",
           "-f", "lavfi", "-t", f"{seconds:.6f}",
           "-i", f"anullsrc=r={rate}:cl={layout}",
           "-c:a", "pcm_s16le", str(out)]
    if not _run_ok(cmd):
        _unlink(out)
        return None
    return out if _size_ok(out) else None


def _concat(tail: Path, drive: Path, rate: int, channels: int, seconds: float) -> Optional[Path]:
    """尾音 + 驱动音拼一条 wav，尾音长度**精确**补到锚点窗。

    为什么要在图里 `atrim+apad` 再算一遍长度：AAC 解码出来的尾段实测比标称短
    10~20ms（实测 2.52s 的片子取 0.917s 只拿到 0.897s）。短这 20ms，裁完 22 帧后
    驱动音就比画面早两成帧 —— 单看一帧不明显，连着几段接就累积成「口型追不上」。
    补的静音落在**尾音末尾**，正好在 920 裁掉的窗口里，不会进成片。
    """
    ff = media_tools.ffmpeg_exe()
    if not ff:
        return None
    fd, raw = tempfile.mkstemp(prefix="anchor_join_", suffix=".wav")
    os.close(fd)
    out = Path(raw)
    layout = "mono" if channels == 1 else "stereo"
    graph = (f"[0:a]aformat=sample_rates={rate}:channel_layouts={layout},"
             f"atrim=end={seconds:.6f},apad=whole_dur={seconds:.6f}[t];"
             f"[1:a]aformat=sample_rates={rate}:channel_layouts={layout}[d];"
             f"[t][d]concat=n=2:v=0:a=1[o]")
    cmd = [ff, "-hide_banner", "-loglevel", "error", "-y",
           "-i", str(tail), "-i", str(drive),
           "-filter_complex", graph, "-map", "[o]",
           "-c:a", "pcm_s16le", str(out)]
    if not _run_ok(cmd, 180):
        _unlink(out)
        return None
    return out if _size_ok(out) else None


def _merge(context: str, drive: str, seconds: float) -> str:
    """拼出带重叠的驱动音并传到执行端，返回 ComfyUI 侧文件名。"""
    ctx_path = _local_path(context)
    drive_path = _local_path(drive)
    if not ctx_path or not drive_path:
        raise AnchorError("锚点接续需要上一段成片与驱动音频，但有一个读不到；"
                          "请确认接续源与音频都已上传")
    rate, channels = _probe_audio(drive_path)
    name = _merged_name(ctx_path, drive_path, seconds)
    target = media.media_path_for_save(name, "input")
    if not (target.is_file() and _size_ok(target)):
        tail = _tail_audio(ctx_path, seconds, rate, channels)
        if not tail:
            raise AnchorError("锚点接续需要 ffmpeg 拼接重叠音频；先装 ffmpeg（或让它进 PATH）再重试")
        try:
            joined = _concat(tail, drive_path, rate, channels, seconds)
            if not joined:
                raise AnchorError("重叠音频拼接失败：驱动音频可能不是 ffmpeg 能解的格式")
            target.write_bytes(joined.read_bytes())
        finally:
            _unlink(tail)
    from . import comfy
    return comfy.upload_path(name, target, "audio/wav")


def _tail_audio(context: Path, seconds: float, rate: int, channels: int) -> Optional[Path]:
    """取接续源尾部 seconds 秒的音轨；接续源没音轨就补等长静音（不阻断出片）。"""
    if not media_tools.has_audio(context):
        diag.note("anchor_overlap.no_audio", Path(context).name, "接续源无音轨，锚点窗补静音")
        return _silence(seconds, rate, channels)
    total = media_tools.probe_duration(context) or 0.0
    if total <= seconds:
        # 接续源比锚点窗还短：裁不出够长的尾音，宁可补静音也不要错位
        return _silence(seconds, rate, channels)
    tail = media_tools.trim_audio(context, total - seconds, total)
    return tail or _silence(seconds, rate, channels)


def _merged_name(context: Path, drive: Path, seconds: float) -> str:
    """按「两个素材 + 锚点窗」算名字：同一对素材重复提交直接复用，不重复跑 ffmpeg。"""
    digest = hashlib.sha1()
    for path in (context, drive):
        try:
            stat = path.stat()
            digest.update(f"{path.name}|{stat.st_size}|{int(stat.st_mtime)}".encode("utf-8"))
        except OSError:
            digest.update(path.name.encode("utf-8"))
    digest.update(f"|{seconds:.6f}".encode("utf-8"))
    return f"anchor_{digest.hexdigest()[:12]}.wav"


def _run_ok(cmd: list[str], timeout: float = 180.0) -> bool:
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        diag.note("anchor_overlap.run", exc, " ".join(cmd[:3]))
        return False
    if proc.returncode == 0:
        return True
    diag.note("anchor_overlap.run",
              (proc.stderr or b"").decode("utf-8", "ignore")[-300:], " ".join(cmd[:3]))
    return False


def _size_ok(path: Path) -> bool:
    try:
        return path.is_file() and path.stat().st_size > 1024
    except OSError:
        return False


def _unlink(path: Optional[Path]) -> None:
    if not path:
        return
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass
