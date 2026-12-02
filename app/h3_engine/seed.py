# -*- coding: utf-8 -*-
"""种子归一化。

H3 模板里有两套 seed 语义（261 普通采样器 / 129 接收器 shim / 136 包装层），
前端以前各写各的，偶尔把 0 当成「固定种子」提交上去，等于每次出同一张图。
这里的约定简单一致：**0 或空 = 随机**，正数 = 固定。
"""
from __future__ import annotations

import random

MAX_SEED = 4294967295


def resolve(value, *, maximum: int = MAX_SEED) -> int:
    try:
        seed = int(value)
    except (TypeError, ValueError):
        seed = 0
    if seed <= 0:
        return random.randint(1, max(1, int(maximum)))
    return min(seed, int(maximum))


def fixed(value) -> bool:
    try:
        return int(value) > 0
    except (TypeError, ValueError):
        return False
