# -*- coding: utf-8 -*-
"""生成并发契约：串行 / 并发，以及并发几条。

**为什么需要这个模块**：改造前并发上限是 ``config.COMFY_CONCURRENCY``，一个
.env 常量，且在 ``tasks`` 模块导入时被塞进 ``threading.BoundedSemaphore``。
这意味着「加一台机器想同时跑两条」必须改 .env 再重启服务——而这恰恰是最该
当场试出来的一件事（多一台 8G 卡够不够、两条会不会互相 OOM）。同时 ``Gate``
一建出来容量就固定，运行期改不动。

这里的契约只有两件事：

  - ``mode``  = ``serial``（一次一条）/ ``parallel``（按 ``limit`` 放行）
  - ``limit`` = 并发条数，1–32

三条与直觉对齐的约定：

1. **``serial`` 就是 limit=1**，不让两套表达同时存在。磁盘上仍保留
   ``last_parallel_limit``，切回并发时恢复上次的数字，不必每次重填。
2. **降上限不砍在跑的**：从 4 调到 1，已经跑着的 4 条跑完为止，之后只放 1 条。
   强行中断正在吃显存的任务，只会换来一次更难排查的半成品。
3. **它是总闸，不是每台机器分闸**。「每台机器一次跑几条」属于执行端自己的
   ``concurrency``（``exec_pool``），两层叠加：总闸决定这台服务同时压几条出去，
   分闸决定每台 ComfyUI 接几条。只有一台机器却把总闸开到 4，是同一个坑里
   埋四条任务——所以前端在 mode=parallel 且只有一个执行端时会明确提醒。
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

from . import config, diag

MODES = ("serial", "parallel")
MODE_LABEL = {"serial": "串行（一次一条）", "parallel": "并发（按数量同时跑）"}
MAX_LIMIT = 32
DEFAULT_MODE = "serial"


class ConcurrencyError(ValueError):
    """配置写错了：给能照着改的中文原因，绝不静默落盘。"""


class GateTimeout(RuntimeError):
    """等到超时还没拿到执行位。"""


def path_of() -> Path:
    return config.DATA_DIR / "gen_concurrency.json"


def _int(value: Any, label: str) -> int:
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise ConcurrencyError(f"{label} 必须是整数") from exc


def _limit_of(value: Any, label: str) -> int:
    number = _int(value, label)
    if not 1 <= number <= MAX_LIMIT:
        raise ConcurrencyError(f"{label}必须在 1–{MAX_LIMIT} 之间")
    return number


def normalize(raw: Any) -> dict:
    """Fail-loud 清洗。``serial`` 下把 limit 收敛成 1，不报错。

    「并发想用几条」和「现在跑几条」分开存：切串行时 limit 落 1，但
    ``last_parallel_limit`` 留住用户心里那个数字（4），切回并发的请求只发
    ``{mode:'parallel'}`` 也能恢复成 4，不必每次重填。
    """
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ConcurrencyError("并发配置必须是对象")
    mode = str(raw.get("mode") or DEFAULT_MODE).strip()
    if mode not in MODES:
        raise ConcurrencyError("模式只能是 " + " / ".join(MODES))

    raw_limit = raw.get("limit")
    wanted = _limit_of(raw_limit, "并发数量") if raw_limit not in (None, "") else None
    raw_last = raw.get("last_parallel_limit")
    remembered = _limit_of(raw_last, "上次并发数量") if raw_last not in (None, "") else None

    if mode == "parallel":
        limit = wanted or remembered or 1
        last_parallel = limit
    else:
        limit = 1
        # 串行时把「刚才并发用了几条」记进 last：优先用请求带来的，
        # 其次沿用磁盘上的，最后才拿本次 limit 兜底。
        last_parallel = remembered or wanted or 1

    return {
        "version": 1,
        "mode": mode,
        "limit": limit,
        "last_parallel_limit": last_parallel,
        "updated_at": float(raw.get("updated_at") or 0),
    }


def _defaults() -> dict:
    # 老部署的 .env 里可能已经写了 2：升级后第一次读盘沿用这个数字，
    # 不把用户原先调过的值悄悄改回 1。
    base = max(1, min(MAX_LIMIT, int(config.COMFY_CONCURRENCY or 1)))
    return normalize({"mode": "parallel" if base > 1 else "serial", "limit": base})


_CACHE_LOCK = threading.RLock()
_CACHE: dict[str, Any] = {"mtime": None, "cfg": None}


def load() -> dict:
    path = path_of()
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return _defaults()
    with _CACHE_LOCK:
        if _CACHE["mtime"] == mtime and _CACHE["cfg"]:
            return dict(_CACHE["cfg"])
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError) as exc:
        diag.note("gen_concurrency.load", exc)
        return _defaults()
    try:
        cfg = normalize(raw)
    except ConcurrencyError as exc:
        diag.note("gen_concurrency.bad_config", exc)
        return _defaults()
    with _CACHE_LOCK:
        _CACHE["mtime"], _CACHE["cfg"] = mtime, cfg
    return dict(cfg)


def _atomic(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


class Gate:
    """可缩容的执行位闸门。

    用 ``Condition`` 而不是 ``Semaphore``：``BoundedSemaphore`` 的容量一建就固定，
    想改只能新建一个——而新建会丢掉「现在有几条在跑」，计数立刻漂。这里把
    ``limit`` 做成普通字段，``set_limit`` 之后 ``notify_all`` 让等在条件变量上的
    线程按新上限自行判断，正在跑的计数原样保留。
    """

    def __init__(self, limit: int = 1):
        self._cond = threading.Condition()
        self._limit = max(1, int(limit))
        self._running = 0
        self._waiting = 0

    def set_limit(self, limit: int) -> None:
        limit = max(1, int(limit))
        with self._cond:
            self._limit = limit
            self._cond.notify_all()

    @property
    def limit(self) -> int:
        with self._cond:
            return self._limit

    def acquire(self, cancel: Optional[Callable[[], bool]] = None,
                timeout: Optional[float] = None) -> bool:
        """等到一个执行位返回 True；被取消返回 False；超时抛 GateTimeout。

        取消检查用 ``wait(1.0)`` 的粒度轮询，与 ``tasks._acquire_gate`` 原语义一致：
        排队中的任务每秒看一眼取消标记，被取消就不会再占显存。
        """
        deadline = None if timeout is None else time.time() + float(timeout)
        with self._cond:
            self._waiting += 1
            try:
                while True:
                    if cancel and cancel():
                        return False
                    if self._running < self._limit:
                        self._running += 1
                        return True
                    if deadline is not None:
                        remaining = deadline - time.time()
                        if remaining <= 0:
                            raise GateTimeout(
                                f"排队超时：{int(timeout)}s 内没等到执行位"
                                f"（当前并发上限 {self._limit}）")
                        self._cond.wait(min(1.0, remaining))
                    else:
                        self._cond.wait(1.0)
            finally:
                self._waiting -= 1

    def release(self) -> None:
        with self._cond:
            self._running = max(0, self._running - 1)
            self._cond.notify()

    def stats(self) -> dict:
        with self._cond:
            return {"limit": self._limit, "running": self._running,
                    "waiting": self._waiting}


_GATE_LOCK = threading.RLock()
_GATE: Optional[Gate] = None


def gate() -> Gate:
    """按当前配置取闸门；``limit`` 变了就地缩容，不重建。"""
    global _GATE
    cfg = load()
    with _GATE_LOCK:
        if _GATE is None:
            _GATE = Gate(cfg["limit"])
        elif _GATE.limit != cfg["limit"]:
            _GATE.set_limit(cfg["limit"])
        return _GATE


def acquire(cancel: Optional[Callable[[], bool]] = None) -> bool:
    """任务入口：等一个全局执行位。超时沿用 ``COMFY_QUEUE_TIMEOUT``。"""
    return gate().acquire(cancel, timeout=float(config.COMFY_QUEUE_TIMEOUT))


def release() -> None:
    gate().release()


def stats() -> dict:
    cfg = load()
    out = gate().stats()
    return {"mode": cfg["mode"], "mode_label": MODE_LABEL[cfg["mode"]],
            "limit": out["limit"], "running": out["running"], "waiting": out["waiting"],
            "last_parallel_limit": cfg["last_parallel_limit"],
            "modes": list(MODES), "max_limit": MAX_LIMIT,
            "retry": config.COMFY_RETRY}


def save(raw: Any) -> dict:
    # 「并发想用几条」不能因为切到串行就丢：前端只发 {mode:'serial'} 时，
    # 从磁盘上的现值把数字接过来，切回并发才有默认值可恢复。
    if isinstance(raw, dict) and "last_parallel_limit" not in raw:
        previous = load()
        keep = previous["limit"] if previous["mode"] == "parallel" \
            else previous["last_parallel_limit"]
        raw = {**raw, "last_parallel_limit": keep}
    clean = normalize(raw)
    clean["updated_at"] = time.time()
    _atomic(path_of(), clean)
    with _CACHE_LOCK:
        _CACHE["mtime"], _CACHE["cfg"] = None, None
    gate().set_limit(clean["limit"])      # 立刻生效，不用重启服务
    return public()


def public() -> dict:
    return stats()


def reset() -> dict:
    return save(_defaults())
