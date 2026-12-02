# -*- coding: utf-8 -*-
"""音频分段规划：找闭口（静音）→ 推荐分几段 → 切点落在闭口上。

背景（2026-11-21 用户：「有没有音频自动分段工具，方便将一个完整音频分成多段
生成视频，一般视频最多 15s，如果音频大于 15s 就需要分段，而且分段最好要在闭口处，
需要波形检测，推荐分段，比如分几段人，然后自动分段」）：

H3 单段真实上限是 `h3_engine.timing.MAX_SECONDS`（12s，17k+5 帧网格），
超出会被 `timing.validate` 直接拒，不会悄悄截断。所以长音频必须先切。
但「切在哪儿」不是随便均分就行：切在字中间，下一段的第一个字是半个音，
口型/字幕全对不上。真正的切点应当落在**闭口**——也就是波形上那段安静的间隙。

这个模块只做三件事，全是纯函数（不碰磁盘以外的世界）：
  1. `decode_pcm` / `rms_db`：把音频解成 16k 单声道，算 20ms 步长的 RMS 包络；
  2. `find_silences`：自适应阈值找出闭口区间（给每个闭口一个宽度，宽度决定优先级）；
  3. `plan`：按「每段不超过 max_sec」定段数，在闭口候选点里挑切点，
     段长尽量均衡，选不出来就多切一段，实在没有闭口才等分硬切并明确告知。

为什么阈值要自适应：同一个阈值对母带和手机录音差 20dB。用「底噪 + 6dB」且
不低于「峰值 - 35dB」的双约束，安静素材和响素材都能找到自己的闭口。

为什么不直接用 ffmpeg silencedetect：它的 dB 阈值是相对满刻度的绝对值，
换一个素材就要重新试参数；而且拿不到逐帧包络，前端画不出「切点离字有多近」。
自己算 20ms 包络只多花一次解码，换来的是可解释的切点和可复现的测试。
"""
from __future__ import annotations

import array
import math
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Optional

from . import diag

# 解码规格：16k 单声道足够判断「有没有声音」，比 48k 省 2/3 内存与解码时间。
PCM_SR = 16000
FRAME_MS = 20
FRAME_LEN = PCM_SR * FRAME_MS // 1000          # 320 采样/帧

# 切点两侧留一点余量：静音中点到字的起音之间通常还有齿音/呼吸，
# 贴着静音边缘切会把它们切碎，所以往里收 60ms。
CUT_PAD = 0.06

# 小于这个宽度的安静段不算闭口：句中的塞音闭塞（b/p/t 前的 30-80ms）
# 波形也很平，但它不是气口，切在这里下一段开口就是半个辅音。
MIN_SILENCE = 0.18

# 静音合并：两个安静段之间只隔一帧有声（爆音、口水音）就当同一段
MERGE_GAP = 0.12

DEFAULT_MAX_SEC = 12.0     # 与 h3_engine.timing.MAX_SECONDS 对齐
MIN_SEG_RATIO = 0.15       # 单段不短于上限的 15%，否则「有声音的段」太碎
MAX_PLAN_COUNT = 60        # 与 routes_media.MAX_SPLIT_SEGMENTS 同口径：再多就是逐字切了
W_LEN = 1.0                # 段长偏差权重
W_CUT = 3.0                # 切点质量权重（大于 W_LEN：宁可不均衡，也要切在闭口）
W_HARD = 8.0               # 硬切（附近没有闭口）的代价，远高于任何闭口
MIN_SEG_OF_TARGET = 0.5    # 单段不短于目标段长的一半，否则就是空镜


def ffmpeg_exe() -> Optional[str]:
    return shutil.which("ffmpeg")


# --------------------------------------------------------------------------- #
# 解码与包络
# --------------------------------------------------------------------------- #

def decode_pcm(path: Path | str, sr: int = PCM_SR) -> Optional[tuple[array.array, int]]:
    """解成单声道 16bit PCM。返回 (samples, sample_rate)，失败返回 None。

    走 stdout 而不是临时 wav：几十分钟的音频写盘再读一遍纯属浪费，
    `-f s16le -` 直接管道回来，内存占用与文件大小同量级（16k 单声道 32KB/s）。
    """
    ff = ffmpeg_exe()
    if not ff or not Path(path).is_file():
        return None
    cmd = [ff, "-hide_banner", "-loglevel", "error", "-i", str(path),
           "-vn", "-ac", "1", "-ar", str(int(sr)), "-f", "s16le", "-"]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=300)
    except (OSError, subprocess.SubprocessError) as exc:
        diag.note("audio_segment.decode", exc, Path(path).name)
        return None
    if proc.returncode != 0:
        diag.note("audio_segment.decode",
                  (proc.stderr or b"").decode("utf-8", "ignore")[-500:],
                  Path(path).name)
        return None
    raw = proc.stdout or b""
    raw = raw[: len(raw) // 2 * 2]           # 半截采样会让 array 长度错位
    samples = array.array("h")
    samples.frombytes(raw)
    if sys.byteorder == "big":
        samples.byteswap()                   # ffmpeg 出的是小端
    if not len(samples):
        return None
    return samples, int(sr)


def rms_db(samples: array.array, frame_len: int = FRAME_LEN) -> list[float]:
    """逐个 20ms 帧算 RMS，转 dBFS（满刻度 = 0）。空帧记 -96（静音地板）。"""
    out: list[float] = []
    total = len(samples)
    for start in range(0, total, frame_len):
        end = min(total, start + frame_len)
        # 每 4 个采样抽一个：20ms 内的包络判断不需要全采样，
        # 抽样把最坏情况（3 分钟 48k）从千万级循环压到百万级
        acc = 0.0
        n = 0
        for i in range(start, end, 4):
            v = samples[i] / 32768.0
            acc += v * v
            n += 1
        if not n:
            out.append(-96.0)
            continue
        rms = math.sqrt(acc / n)
        out.append(20.0 * math.log10(rms) if rms > 1e-6 else -96.0)
    return out


def _percentile(values: list[float], q: float) -> float:
    if not values:
        return -96.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round(q * (len(ordered) - 1)))))
    return ordered[idx]


# 动态范围小于这个值就认为「整段一样响」：连续音乐 / 强底噪 / 纯噪声。
# 没有动态范围就没有可分辨的闭口，硬找只会把整段判成静音（实测：连续正弦
# 素材用 p10 当底噪时 threshold 落到 -19，所有帧都低于它，切点全变等分）。
FLAT_RANGE = 12.0


def noise_stats(db: list[float]) -> dict:
    """底噪 / 峰值 / 自适应阈值 + 是否连续音。前端把「判定依据」显示出来。

    底噪用**最小值**而不是百分位：真实素材里静音往往只占 3-5%，
    p10 会落到有声帧上（30s 里只有 0.9s 停顿的素材实测 p10 = -10dB，
    和峰值几乎相等，阈值彻底失效）。最小值天然就是最安静的那一帧，
    再用 `peak - 35dB` 兜住「最小值低到不合理」（开头 0.05s 空白就是 -96）。
    """
    quiet = min(db) if db else -96.0
    peak = _percentile(db, 0.95)
    flat = (peak - quiet) < FLAT_RANGE
    threshold = max(quiet + 6.0, peak - 35.0)
    threshold = min(-20.0, max(-55.0, threshold))
    return {"floor_db": round(quiet, 2), "peak_db": round(peak, 2),
            "threshold_db": round(threshold, 2), "flat": flat}


# --------------------------------------------------------------------------- #
# 闭口检测
# --------------------------------------------------------------------------- #

def find_silences(db: list[float], *, threshold_db: float, min_silence: float = MIN_SILENCE,
                  merge_gap: float = MERGE_GAP) -> list[dict]:
    """找出所有闭口区间。

    返回 [{start, end, span, level_db, at}]，`at` 是切点建议位置（区间中点）。
    判据三步：逐帧低于阈值 → 连续长度够 min_silence → 相隔太近的合并。
    """
    frame_sec = FRAME_MS / 1000.0
    raw: list[list[int]] = []
    run = None
    for i, v in enumerate(db):
        if v <= threshold_db:
            if run is None:
                run = [i, i]
            else:
                run[1] = i
        elif run is not None:
            raw.append(run)
            run = None
    if run is not None:
        raw.append(run)

    # 合并被单帧杂音打断的同一段气口
    merged: list[list[int]] = []
    for seg in raw:
        if merged:
            gap = (seg[0] - merged[-1][1] - 1) * frame_sec
            if gap <= merge_gap:
                merged[-1][1] = seg[1]
                continue
        merged.append(seg)

    out: list[dict] = []
    for start_i, end_i in merged:
        start = start_i * frame_sec
        end = (end_i + 1) * frame_sec
        span = end - start
        if span < min_silence:
            continue
        level = sum(db[start_i:end_i + 1]) / max(1, end_i - start_i + 1)
        out.append({
            "start": round(start, 3),
            "end": round(end, 3),
            "span": round(span, 3),
            "level_db": round(level, 1),
            "at": round((start + end) / 2.0, 3),
        })
    return out


# --------------------------------------------------------------------------- #
# 分段规划
# --------------------------------------------------------------------------- #

def _clamp(v: float, lo: float, hi: float) -> float:
    return lo if v < lo else (hi if v > hi else v)


def feasible_counts(total: float, *, max_sec: float = DEFAULT_MAX_SEC,
                    min_sec: Optional[float] = None) -> tuple[int, int]:
    """给定总长与单段上下限，返回**可行段数区间** (最少, 最多)。

    这条区间是「用户指定段数」的唯一合法性依据：少于最少段数就塞不进单段上限，
    多于最多段数则每段短到只剩一口气。前端拿它生成下拉选项，后端拿它校验，
    两边同一个函数算，不各写一份。
    """
    total = max(0.0, float(total or 0))
    max_sec = max(1.0, float(max_sec or DEFAULT_MAX_SEC))
    min_sec = float(min_sec) if min_sec else max(1.0, max_sec * MIN_SEG_RATIO)
    min_sec = min(min_sec, max_sec)
    if total <= 0:
        return 1, 1
    lo = max(1, int(math.ceil(total / max_sec - 1e-9)))
    hi = max(lo, int(math.floor(total / min_sec + 1e-9)))
    return min(lo, MAX_PLAN_COUNT), min(max(hi, lo), MAX_PLAN_COUNT)


def _build_segments(total: float, count: int, cuts: list[dict]) -> list[dict]:
    """把切点展开成段列表。第 i 段的结尾就是第 i 个切点（最后一刀是 total）。"""
    bounds = [0.0] + [c["t"] for c in cuts] + [total]
    out: list[dict] = []
    for idx in range(count):
        point = cuts[idx] if idx < len(cuts) else None
        if point is None:
            kind, span = "edge", None
        elif point["span"] > 0:
            kind, span = "silence", point["span"]
        else:
            kind, span = "hard", None
        out.append(_segment(idx + 1, bounds[idx], bounds[idx + 1], total, kind, span))
    return out


def _candidates(total: float, count: int, silences: list[dict],
                min_sec: float, with_hard: bool = False) -> list[dict]:
    """给「切成 count 段」这件事生成切点候选。

    理想边界是 k*total/count。每个闭口只服务**离它最近**的那条理想边界，
    并在闭口区间内取离理想位置最近的点（长静音时不会把 1.5s 空白全留给前一段）。
    这样候选数量与闭口数量同阶，DP 不至于爆炸，也保证每个切点都在闭口里。

    with_hard=True 时把理想位置本身也当候选（span=0，代价更贵）。这是兜底用的：
    真实素材常出现「前 20s 有气口、后 15s 一口气念完」，硬约束「所有切点都在闭口」
    会让整段退回全等分，把已经找到的闭口白白丢掉。允许混合之后 DP 自己权衡
    「贵一点的硬切 + 用上闭口」和「全硬切」哪个总代价低。
    """
    ideal = [total * k / count for k in range(1, count)]
    cands: list[dict] = []
    for sil in silences:
        mid = sil["at"]
        k = min(range(len(ideal)), key=lambda i: abs(ideal[i] - mid))
        want = ideal[k]
        lo = sil["start"] + CUT_PAD
        hi = sil["end"] - CUT_PAD
        if hi < lo:                       # 闭口刚过 min_silence 时两侧余量会打架
            lo = hi = mid
        point = _clamp(want, lo, hi)
        # 段太短没有意义：贴着首尾的切点直接丢掉
        if point < min_sec or point > total - min_sec:
            continue
        cands.append({"t": round(point, 3), "span": sil["span"],
                      "level_db": sil["level_db"]})

    if with_hard:
        for t in ideal:
            if t < min_sec or t > total - min_sec:
                continue
            # 已有闭口点就在旁边时不重复加：闭口点更便宜也更该被选中
            if any(abs(t - c["t"]) <= 0.15 for c in cands):
                continue
            cands.append({"t": round(t, 3), "span": 0.0, "level_db": None})

    # 同一位置可能被两个闭口产出来（极少），保留闭口更宽的那条
    best: dict[float, dict] = {}
    for c in cands:
        key = round(c["t"], 2)
        if key not in best or c["span"] > best[key]["span"]:
            best[key] = c
    return sorted(best.values(), key=lambda c: c["t"])


def _solve(total: float, count: int, cands: list[dict], max_sec: float,
           min_sec: float, target: float) -> Optional[tuple[list[dict], float]]:
    """恰好切成 count 段的 DP。返回 (切点列表, 代价)，无解返回 None。

    代价 = 段长偏离目标（小权重） + 切点质量（大权重）：
    闭口越宽越便宜（0.5s 以上视为从容），硬切点最贵（W_HARD）。

    单段下限除了 min_sec，还要求不短于目标段长的 MIN_SEG_OF_TARGET 倍。
    不加这条时实测会出现「为了用上一个宽闭口，硬生生切出 2 秒的一段」——
    段内几乎没内容，生成出来就是一条空镜。
    """
    floor_sec = max(min_sec, target * MIN_SEG_OF_TARGET)
    floor_sec = min(floor_sec, max_sec)
    pts = [{"t": 0.0, "span": 0.0}] + cands + [{"t": total, "span": 0.0}]
    n = len(pts)
    inf = float("inf")
    dp = [[inf] * n for _ in range(count + 1)]
    back = [[-1] * n for _ in range(count + 1)]
    dp[0][0] = 0.0

    for k in range(1, count + 1):
        for j in range(1, n):
            last = (k == count)
            if last != (j == n - 1):
                continue                  # 最后一段必须正好收到 total，前面的段不能先到
            span_j = pts[j]["t"]
            for i in range(j):
                if dp[k - 1][i] == inf:
                    continue
                seg = span_j - pts[i]["t"]
                if seg > max_sec + 1e-6 or seg < floor_sec - 1e-6:
                    continue
                cost = dp[k - 1][i] + W_LEN * ((seg - target) / max_sec) ** 2
                if j != n - 1:
                    if pts[j]["span"] <= 0:
                        cost += W_HARD
                    else:
                        cost += W_CUT * (1.0 - min(1.0, pts[j]["span"] / 0.5))
                if cost < dp[k][j]:
                    dp[k][j] = cost
                    back[k][j] = i

    if dp[count][n - 1] == inf:
        return None
    cuts: list[dict] = []
    j = n - 1
    for k in range(count, 0, -1):
        i = back[k][j]
        if i < 0:
            return None
        if i > 0:
            cuts.append(pts[i])
        j = i
    cuts.reverse()
    return cuts, dp[count][n - 1]



def _plan_count(total: float, silences: list[dict], count: int, max_sec: float,
                min_sec: float, edge_notes: list[str]) -> dict:
    """用户指定段数时的规划：**恰好 count 段**，不再「为落在闭口上多切一段」。

    指定段数是创作决策（5 句台词做 5 个镜头、3 个分镜），不能在推荐阶段被
    自动加一段改掉——用户数卡片时会发现多出来一张，且末段的音频对不上。
    所以这里宁可多几刀硬切，也要把段数钉死，并在 notes 里说清哪几刀没落在闭口上。
    """
    lo, hi = feasible_counts(total, max_sec=max_sec, min_sec=min_sec)
    if count < 1:
        raise ValueError("段数至少要 1 段。")
    if count > MAX_PLAN_COUNT:
        raise ValueError("最多切 %d 段，再多就是逐字切了。" % MAX_PLAN_COUNT)
    if count < lo:
        raise ValueError("全长 %.2fs、单段上限 %.0fs，至少要 %d 段；"
                         "%d 段必有一段超出上限，生成时会被引擎拒掉。"
                         % (total, max_sec, lo, count))
    if count > hi:
        raise ValueError("全长 %.2fs 切 %d 段，每段只有 %.2fs，短于 %.2fs 的单段下限；"
                         "想切这么碎就把单段上限调小。"
                         % (total, count, total / max(1, count), min_sec))

    if count == 1:
        return {"count": 1, "mode": "single", "max_sec": max_sec,
                "target_sec": round(total, 3), "fixed": True,
                "segments": [_segment(1, 0.0, total, total, "edge", None)],
                "notes": ["按你指定的 1 段，不切。"] + edge_notes}

    tgt = _clamp(total / count, min_sec, max_sec)

    # 先试「恰好 count 段、每一刀都落在闭口」
    cands = _candidates(total, count, silences, min_sec)
    sol = _solve(total, count, cands, max_sec, min_sec, tgt)
    if sol is not None:
        cuts = sol[0]
        notes = ["按指定 %d 段切，%d 刀全部落在闭口上。" % (count, count - 1)]
        narrow = [c for c in cuts if 0 < c["span"] < 0.25]
        if narrow:
            notes.append("有 %d 个闭口偏窄（<0.25s），切点已尽量靠中间；"
                         "生成后听一下段头段尾。" % len(narrow))
        return {"count": count, "mode": "silence", "max_sec": max_sec,
                "target_sec": round(tgt, 3), "fixed": True,
                "segments": _build_segments(total, count, cuts),
                "notes": notes + edge_notes}

    # 闭口不够：段数不让步，让步的是切点位置
    cands = _candidates(total, count, silences, min_sec, with_hard=True)
    sol = _solve(total, count, cands, max_sec, min_sec, tgt)
    if sol is not None:
        cuts = sol[0]
    else:
        # 理论上到不了（等分位在可行区间内必有解），留着防 DP 的浮点边界
        cuts = [{"t": round(total * k / count, 3), "span": 0.0, "level_db": None}
                for k in range(1, count)]
    segments = _build_segments(total, count, cuts)
    hit = sum(1 for s in segments[:-1] if s["cut_kind"] == "silence")
    missing = max(0, count - 1 - hit)
    note = ("按指定 %d 段切：闭口只够 %d 刀，另外 %d 刀落在等分位（硬切）；"
            "建议试听段头段尾，或把切点拖到附近的气口上。"
            % (count, hit, missing) if hit else
            "按指定 %d 段切，但这段里没有可用的闭口（连续音乐/强底噪），"
            "%d 刀全部等分硬切。" % (count, count - 1))
    return {"count": count, "mode": "hard", "max_sec": max_sec,
            "target_sec": round(total / count, 3), "fixed": True,
            "segments": segments, "notes": [note] + edge_notes}


def plan(total: float, silences: list[dict], *, max_sec: float = DEFAULT_MAX_SEC,
         target_sec: Optional[float] = None, min_sec: Optional[float] = None,
         extra_count: int = 2, count: Optional[int] = None) -> dict:
    """推荐分段方案。

    - total 不超过 max_sec：不切，一段（mode=single）；
    - 否则从 ceil(total/max_sec) 段起试，找不到合格切点就允许**多切一段**
      （mode=relaxed，并明确告诉用户「为落在闭口上多切了 N 段」）；
    - 到顶仍无解：等分硬切（mode=hard，warning 建议手动微调）；
    - 传 `count` 则走「指定段数」：恰好那么多段，段数优先于「多切一段」，
      不可行（塞不进上限 / 太碎）抛 ValueError 由路由转 400。
    """
    total = max(0.0, float(total or 0))
    max_sec = max(1.0, float(max_sec or DEFAULT_MAX_SEC))
    min_sec = float(min_sec) if min_sec else max(1.0, max_sec * MIN_SEG_RATIO)
    min_sec = min(min_sec, max_sec)

    # 首尾空白：不参与切点（切在 0 前面没有意义），但值得告诉用户——
    # 导出音频常带 1-3s 头尾静音，直接生成会让第一段开头有一截无声，
    # H3 会把它剪掉或做成"还没开口"的定格，看起来像卡了。
    edge_notes: list[str] = []
    head = next((s for s in silences if s["start"] <= 0.05), None)
    tail = next((s for s in silences if s["end"] >= total - 0.05), None)
    if head and head["span"] >= 0.5:
        edge_notes.append("开头有 %.2fs 空白，建议先在裁剪工坊从 %.2fs 开始。"
                          % (head["span"], head["end"]))
    if tail and tail["span"] >= 0.5:
        edge_notes.append("结尾有 %.2fs 空白，建议裁到 %.2fs 结束。"
                          % (tail["span"], tail["start"]))

    if count is not None:
        return _plan_count(total, silences, int(count), max_sec, min_sec, edge_notes)

    if total <= max_sec:
        return {"count": 1, "mode": "single", "max_sec": max_sec,
                "target_sec": round(total, 3),
                "segments": [_segment(1, 0.0, total, total, "edge", None)],
                "notes": ["全长 %.2fs 没超过单段上限 %.0fs，不用切。" % (total, max_sec)]
                         + edge_notes}

    base = max(1, int(math.ceil(total / max_sec - 1e-9)))
    # target_sec 是「我想每段多长」，它首先改变**段数**，其次才是段长偏差的基准。
    # 只把它当代价权重的话，传 6 秒和传 12 秒得到同样的段数（实测踩过）。
    if target_sec:
        want = _clamp(float(target_sec), min_sec, max_sec)
        base = max(base, int(math.ceil(total / want - 1e-9)))
    target = _clamp(total / base, min_sec, max_sec)

    # 阶段 A：所有切点都必须落在闭口里。从最少段数往上试，允许「为落在闭口上
    # 多切一段」——用户口径是「分段最好在闭口处」，段数比对齐次要。
    notes: list[str] = []
    for n in range(base, base + 1 + max(0, int(extra_count))):
        # 目标段长跟着段数走：多切一段时每段自然短一点，段长偏差的基准也要跟着改
        tgt = _clamp(total / n, min_sec, max_sec)
        cands = _candidates(total, n, silences, min_sec)
        sol = _solve(total, n, cands, max_sec, min_sec, tgt)
        if sol is None:
            continue
        cuts = sol[0]
        if n > base:
            notes.append("为落在闭口上多切了 %d 段（%d → %d 段），每段更短但不会切碎字。"
                         % (n - base, base, n))
        narrow = [c for c in cuts if 0 < c["span"] < 0.25]
        if narrow:
            notes.append("有 %d 个闭口偏窄（<0.25s），切点已尽量靠中间；"
                         "生成后听一下段头段尾。" % len(narrow))
        return {"count": n,
                "mode": "silence" if n == base else "relaxed",
                "max_sec": max_sec, "target_sec": round(tgt, 3),
                "segments": _build_segments(total, n, cuts), "notes": notes + edge_notes}

    # 阶段 B：闭口数量凑不出「每段都切在闭口上」。这里不再整体退回等分——
    # 真实素材常见「前 20s 有气口、后 15s 一口气念完」，全等分等于把前半段的
    # 好切点白扔了。改成允许硬切点参与，取总代价最低的一档：用上的闭口越多、
    # 段长越接近均分，代价越低。
    best = None
    for n in range(base, base + 1 + max(0, int(extra_count))):
        tgt = _clamp(total / n, min_sec, max_sec)
        cands = _candidates(total, n, silences, min_sec, with_hard=True)
        sol = _solve(total, n, cands, max_sec, min_sec, tgt)
        if sol is not None and (best is None or sol[1] < best[2]):
            best = (n, sol[0], sol[1])
    if best is not None:
        n, cuts, _ = best
        segments = _build_segments(total, n, cuts)
        hit = sum(1 for s in segments[:-1] if s["cut_kind"] == "silence")
        missing = max(0, n - 1 - hit)
        note = ("闭口只够 %d 刀，另外 %d 刀按等分硬切；建议试听后手动微调。"
                % (hit, missing) if hit
                else ("找到 %d 处闭口，但用上它们就得再多切一段（每段更短），"
                      "这里选了段数更少的等分方案；想严格对齐闭口可以把单段上限调小。"
                      % len(silences) if silences
                      else "整段音频里没有找到可用的闭口（可能是连续音乐或强底噪），"
                           "已按 %.2fs 等分硬切；建议在波形上手动微调切点。"
                           % (total / max(1, n))))
        return {"count": n, "mode": "hard", "max_sec": max_sec,
                "target_sec": round(total / max(1, n), 3),
                "segments": segments, "notes": [note] + edge_notes}

    # 兜底（理论到不了：全硬切在 total/max 段内必然有解）
    cuts = [{"t": round(total * k / base, 3), "span": 0.0, "level_db": None}
            for k in range(1, base)]
    return {"count": base, "mode": "hard", "max_sec": max_sec,
            "target_sec": round(total / base, 3),
            "segments": _build_segments(total, base, cuts),
            "notes": ["没有任何可用切点，已按 %.2fs 等分。" % (total / base)] + edge_notes}


def _segment(index: int, start: float, end: float, total: float,
             kind: str, cut_span: Optional[float]) -> dict:
    return {"index": index,
            "start": round(start, 3),
            "end": round(end, 3),
            "span": round(end - start, 3),
            "cut_kind": kind,
            "cut_span": round(cut_span, 3) if cut_span else None,
            "share": round((end - start) / total, 4) if total else 0.0}


# --------------------------------------------------------------------------- #
# 波形峰值（给前端画图，也是浏览器解不开格式时的兜底）
# --------------------------------------------------------------------------- #

def peaks(samples: array.array, buckets: int = 900) -> list[float]:
    """把采样压成 N 个桶的最大绝对值，归一化到 0-1。"""
    buckets = max(1, int(buckets))
    total = len(samples)
    if not total:
        return [0.0] * buckets
    step = max(1, total // buckets)
    out: list[float] = []
    for b in range(buckets):
        start = b * step
        end = min(total, start + step) if b < buckets - 1 else total
        peak = 0
        for i in range(start, end, 3):
            v = samples[i]
            if v < 0:
                v = -v
            if v > peak:
                peak = v
        out.append(peak / 32768.0)
    top = max(out) or 1.0
    return [round(v / top, 3) for v in out]


# --------------------------------------------------------------------------- #
# 一步到位：分析 + 规划
# --------------------------------------------------------------------------- #

def analyze(path: Path | str, *, max_sec: float = DEFAULT_MAX_SEC,
            target_sec: Optional[float] = None, noise_db: Optional[float] = None,
            min_silence: float = MIN_SILENCE, count: Optional[int] = None,
            with_peaks: bool = True) -> Optional[dict]:
    decoded = decode_pcm(path)
    if not decoded:
        return None
    samples, sr = decoded
    db = rms_db(samples)
    stats = noise_stats(db)
    manual = noise_db is not None
    threshold = float(noise_db) if manual else stats["threshold_db"]
    # 连续音（几乎没有动态范围）时硬找闭口会把整段判成静音、切点全落在噪声上；
    # 直接不给候选，让 plan 走等分兜底并明确告知。用户手动指定阈值则尊重用户。
    if stats["flat"] and not manual:
        silences: list[dict] = []
    else:
        silences = find_silences(db, threshold_db=threshold, min_silence=min_silence)
    total = len(samples) / float(sr)
    result = {
        "duration": round(total, 3),
        "sample_rate": sr,
        "frame_ms": FRAME_MS,
        "threshold_db": round(threshold, 2),
        "noise": stats,
        "silences": silences,
    }
    result.update(plan(total, silences, max_sec=max_sec, target_sec=target_sec,
                       count=count))
    # 段数下拉的选项由后端算：前端拿这段区间生成「自动 / 2 / 3 …」，
    # 与 _plan_count 的校验用同一个 feasible_counts，不会出现「选了却报不可行」。
    lo, hi = feasible_counts(total, max_sec=max_sec)
    result["count_range"] = [lo, hi]
    # 有动态范围却一处闭口都没找到 = 快节奏（音乐、连珠炮念白）。这时候
    # 干等没用，直接告诉用户「把最小闭口调小」比让他自己猜参数强。
    # 已经调到最小档还找不到就别再劝了——否则会出现「调到 0.15s」的循环提示。
    if not silences and not stats["flat"]:
        if min_silence > 0.16:
            result["notes"].insert(
                0, "没有找到 %.2fs 以上的闭口。如果是音乐或快节奏念白，"
                   "把「最小闭口」调到 0.15s 再推荐一次。" % min_silence)
        else:
            result["notes"].insert(
                0, "按 0.15s 找也没有闭口，这段基本是连续音乐或强底噪；"
                   "等分切即可，音乐没有口型要对，切在哪儿听感差别不大。")
    if with_peaks:
        result["peaks"] = peaks(samples)
    return result
