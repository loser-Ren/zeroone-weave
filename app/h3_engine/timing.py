# -*- coding: utf-8 -*-
"""时长 ↔ 帧网格换算（17k+5）。

H3 的时长不是自由值：模型按 24fps、每段 `17k+5` 帧出片，前端只给秒，
换算与校验放在引擎里，避免每个入口各写一遍、算出不同的 k。

单段上限 12 秒是模板/显存的现实约束（not 产品限制的随手数）：
超过就报错让人分段，而不是悄悄截断——截断意味着用户拿到的片长短于预期。
"""
from __future__ import annotations

FPS = 24
GRID = 17
TAIL = 5
MAX_SECONDS = 12
MIN_SECONDS = 1

FRAME_BASE = 5


def validate(seconds) -> float:
    try:
        value = float(seconds)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"时长必须是数字：{seconds!r}") from exc
    if not (MIN_SECONDS <= value <= MAX_SECONDS):
        raise ValueError(f"单段时长要在 {MIN_SECONDS}-{MAX_SECONDS} 秒之间，收到 {value:g}")
    return value


def frames_for(seconds) -> int:
    """秒 → 帧：向上对齐到最近的 `17k+5`。

    必须与模板里的 ComfyMathExpression 用同一条公式：

        max(5, round(a*24)) + (5 - (max(5, round(a*24)) % 17)) % 17

    以前这里写的是「取最接近的 17k+5」（`round((want-5)/17)`）。8 秒这种刚好落格
    的值两条算法一致，但 1 秒会分叉：模板向上对齐到 39 帧（1.63s），这里算 22 帧
    （0.92s）——回报给用户的帧数比实际出片少一格（2026-11-22 实跑发现）。
    """
    value = validate(seconds)
    want = max(FRAME_BASE, int(round(value * FPS)))
    return want + (TAIL - (want % GRID)) % GRID


def seconds_for(frames: int) -> float:
    frames = max(FRAME_BASE + GRID, int(frames or 0))
    return round(frames / FPS, 2)


def segments_for(total_seconds: float) -> int:
    """长片按 ≤12s 分段，返回段数（引擎只做规划，不负责拼接）。"""
    total = max(0.0, float(total_seconds or 0))
    return max(1, int(-(-total // MAX_SECONDS)))


def describe(seconds) -> dict:
    frames = frames_for(seconds)
    return {"seconds": round(frames / FPS, 3), "frames": frames,
            "grid": f"{GRID}k+{FRAME_BASE}", "max_seconds": MAX_SECONDS}
