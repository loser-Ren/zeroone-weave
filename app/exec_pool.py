# -*- coding: utf-8 -*-
"""插件级执行池：多 URL / 多执行端进程并发、per-plugin 线程与闸门。

执行契约由 ``pool_enabled + servers[] + load_policy + 四档超时`` 组成，
并遵守「服务单进程」约束（AGENTS 6）：这里说的「多进程」指**多个独立的
ComfyUI 执行端进程**（每个 URL 一台），主服务本身只用一个线程集合驱动它们并行，
不在本地 fork worker、不复制内存任务表。

三层配置：
  - manifest.execution     包内默认执行契约（可选，安装时作初值）
  - data/channel_execution/<pid>.json  运行期可执行契约（改这里，升级包不丢）
  - settings.json          单 URL 老配置（execution.enabled=false 时回落到它）

一次任务的全链路（submit / history / cancel / view）必须打在**同一台**执行端上，
所以调度只在任务线程入口做一次，选中结果由 ``comfy.bind_target()`` 绑定到线程。
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

import httpx

from . import config, diag, node_secrets, plugin_spec

VERSION = 1
MAX_ENDPOINTS = 8
MAX_CONCURRENCY = 32
MAX_WORKERS = 64
POLICIES = ("least_queue", "round_robin", "weighted", "first_available")
MODES = ("thread", "serial")
DEFAULT_TIMEOUTS = {"request": 30, "poll": 3600, "interval": 1, "download": 300}
TIMEOUT_BOUNDS = {"request": (5, 600), "poll": (30, 86400),
                  "interval": (0.2, 60), "download": (10, 3600)}
DEFAULT_POLICY = "least_queue"
# 探测失败的端点记这个权重，保证 least_queue 永远排在健康端点之后。
# 记 0 会把「连不上」当成「队列最短」，实测会持续把任务派死再报 503/10061。
DEAD_PENALTY = 10 ** 6


class ExecPoolError(ValueError):
    """执行契约写错了：给能照着改的中文提示，绝不静默落盘。"""


class Lease:
    """一次执行位。持有者必须在 finally 里 ``release``，否则计数会漂。"""

    __slots__ = ("pid", "endpoint_id", "target", "started_at", "total", "pool")

    def __init__(self, pid: str, endpoint_id: str, target: dict,
                 total: bool = True, pool: Any = None):
        self.pid = pid
        self.endpoint_id = endpoint_id
        self.target = target
        self.started_at = time.time()
        self.total = total
        # 必须留住**签发它的那个池**：任务跑到一半用户改了配置，重建出来的新池
        # 信号量是另一套，拿旧 lease 去新池 release 会把新池的计数放歪。
        self.pool = pool

    def as_dict(self) -> dict:
        return {"pid": self.pid, "endpoint_id": self.endpoint_id,
                "base": self.target.get("base"), "started_at": self.started_at}


def path_of(pid: str) -> Path:
    safe = re.sub(r"[^a-z0-9._-]+", "-", str(pid or "").lower()).strip("-")[:64] or "default"
    return config.DATA_DIR / "channel_execution" / (safe + ".json")


def _int(value: Any, low: int, high: int, label: str, fallback: int) -> int:
    if value in (None, ""):
        return fallback
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise ExecPoolError(f"{label} 必须是整数") from exc
    if not low <= number <= high:
        raise ExecPoolError(f"{label} 必须在 {low}–{high} 之间")
    return number


def _float(value: Any, low: float, high: float, label: str, fallback: float) -> float:
    if value in (None, ""):
        return fallback
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ExecPoolError(f"{label} 必须是数字") from exc
    if not low <= number <= high:
        raise ExecPoolError(f"{label} 必须在 {low}–{high} 之间")
    return number


def normalize(raw: Any, pid: str = "") -> dict:
    """Fail-loud 清洗。地址只留 http(s)、不带账号密码（R14）。"""
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ExecPoolError("执行配置必须是对象")
    rows = raw.get("endpoints")
    if rows is None:
        rows = []
    if not isinstance(rows, list) or len(rows) > MAX_ENDPOINTS:
        raise ExecPoolError(f"endpoints 必须是数组，且最多 {MAX_ENDPOINTS} 个执行端")
    seen, endpoints = set(), []
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            raise ExecPoolError(f"endpoints[{index}] 必须是对象")
        url = str(row.get("url") or "").strip()
        if not url:
            continue                      # 空行直接丢，前端留白行不改配置也能保存
        try:
            url = plugin_spec.normalize_base(url)
        except plugin_spec.PluginError as exc:
            raise ExecPoolError(f"第 {index + 1} 个执行端地址不合法：{exc}") from exc
        if url in seen:
            raise ExecPoolError(f"执行端地址重复：{url}")
        seen.add(url)
        eid = str(row.get("id") or "").strip()
        if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,39}", eid):
            eid = "ep-" + uuid.uuid5(uuid.NAMESPACE_URL, url).hex[:10]
        env = str(row.get("token_env") or "").strip()
        if env and not plugin_spec.ENV_RE.match(env):
            raise ExecPoolError("执行端 token_env 只能是大写环境变量名")
        key_file = str(row.get("token_file") or "").strip()
        if key_file and not node_secrets.NAME_RE.fullmatch(key_file):
            raise ExecPoolError("执行端 token_file 只能是 node_secrets 里的密钥文件名")
        endpoints.append({
            "id": eid, "url": url,
            "label": str(row.get("label") or url)[:60],
            "enabled": row.get("enabled") is not False,
            "weight": _int(row.get("weight"), 1, 100, "weight", 1),
            "concurrency": _int(row.get("concurrency"), 1, MAX_CONCURRENCY, "concurrency", 1),
            "token_env": env,
            "token_file": key_file,
        })
    policy = str(raw.get("load_policy") or DEFAULT_POLICY).strip()
    if policy not in POLICIES:
        raise ExecPoolError("load_policy 只能是 " + " / ".join(POLICIES))
    mode = str(raw.get("mode") or "thread").strip()
    if mode not in MODES:
        raise ExecPoolError("mode 只能是 " + " / ".join(MODES))
    times = raw.get("timeouts") if isinstance(raw.get("timeouts"), dict) else {}
    timeouts = {}
    for key, (low, high) in TIMEOUT_BOUNDS.items():
        fallback = DEFAULT_TIMEOUTS[key]
        timeouts[key] = _float(times.get(key), low, high, "timeouts." + key, fallback)
    total = _int(raw.get("concurrency"), 1, MAX_CONCURRENCY, "concurrency", 1)
    workers = _int(raw.get("max_workers"), 1, MAX_WORKERS, "max_workers", total * 2)
    if workers < total:
        raise ExecPoolError("max_workers 不能小于 concurrency（线程不够用会永远排队）")
    return {
        "version": VERSION,
        "enabled": bool(raw.get("enabled")) and bool(endpoints),
        "mode": mode,
        "load_policy": policy,
        "concurrency": total,
        "per_endpoint": _int(raw.get("per_endpoint"), 0, MAX_CONCURRENCY,
                             "per_endpoint", 0),   # 0 = 用每个端点自己的值
        "max_workers": workers,
        "queue_timeout": _int(raw.get("queue_timeout"), 10, 86400, "queue_timeout",
                              config.COMFY_QUEUE_TIMEOUT),
        "probe_remote": bool(raw.get("probe_remote", True)),
        "poll_interval": _float(raw.get("poll_interval"), 0.2, 60, "poll_interval", 1.0),
        "timeouts": timeouts,
        "endpoints": endpoints,
        "updated_at": float(raw.get("updated_at") or 0),
    }


def defaults(pid: str = "") -> dict:
    """没配过就回落成「单 URL + 串行」，行为与改造前完全一致。"""
    base = config.COMFY_URL
    try:
        from . import channel_plugins
        base = channel_plugins.resolve(pid or "")["base"] or base
    except Exception as exc:  # noqa: BLE001 - 注册表坏不该挡住默认契约
        diag.note("exec_pool.defaults", exc)
    return normalize({
        "enabled": False, "mode": "thread", "load_policy": DEFAULT_POLICY,
        "concurrency": config.COMFY_CONCURRENCY,
        "max_workers": max(2, config.COMFY_CONCURRENCY * 2),
        "timeouts": DEFAULT_TIMEOUTS,
        "endpoints": [{"id": "ep-default", "url": base, "label": "本机 ComfyUI",
                       "enabled": True, "weight": 1,
                       "concurrency": config.COMFY_CONCURRENCY}],
    }, pid)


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


def load(pid: str) -> dict:
    path = path_of(pid)
    try:
        raw = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None
    except (OSError, ValueError, UnicodeDecodeError) as exc:
        diag.note("exec_pool.load", exc)
        raw = None
    if not isinstance(raw, dict):
        # 没配过必须走 defaults()：normalize({}) 不报错但会把 endpoints 洗成空数组，
        # 应用页就永远看不到「本机默认执行端」，默认自动勾选也就无从谈起。
        return defaults(pid)
    try:
        return normalize(raw, pid)
    except ExecPoolError as exc:
        diag.note("exec_pool.bad_config", exc)
        return defaults(pid)


def save(pid: str, raw: Any) -> dict:
    from . import channel_plugins
    if pid not in plugin_spec.BUILTIN_IDS and not channel_plugins.record(pid):
        raise ExecPoolError("插件不存在或已移除")
    clean = normalize(raw, pid)
    clean["updated_at"] = time.time()
    _atomic(path_of(pid), clean)
    with _POOL_LOCK:
        _POOLS.pop(pid, None)
    clear_status_cache()          # 地址/启停改了，弹层不能还显示旧机器的状态
    return public(pid, clean)


def reset(pid: str) -> dict:
    clean = defaults(pid)
    clean["updated_at"] = time.time()
    _atomic(path_of(pid), clean)
    with _POOL_LOCK:
        _POOLS.pop(pid, None)
    clear_status_cache()          # 地址/启停改了，弹层不能还显示旧机器的状态
    return public(pid, clean)


def public(pid: str, cfg: Optional[dict] = None) -> dict:
    cfg = cfg or load(pid)
    return {**cfg, "pid": pid, "policies": list(POLICIES), "modes": list(MODES),
            "limits": {"endpoints": MAX_ENDPOINTS, "concurrency": MAX_CONCURRENCY,
                       "workers": MAX_WORKERS},
            "defaults": DEFAULT_TIMEOUTS}


def target_of(endpoint: dict, cfg: dict, pid: str = "") -> dict:
    """把端点变成 comfy._client 能直接吃的路由对象（不回读注册表）。

    口令两种来源：``token_env``（环境变量名，老口径）优先，其次 ``token_file``
    （node_secrets 里的 0600 密钥文件，用户在渠道页直接粘贴的那种）。
    """
    key = node_secrets.resolve(endpoint)
    return {"pid": pid, "endpoint_id": endpoint.get("id") or "",
            "base": endpoint["url"],
            "headers": {"Authorization": "Bearer " + key} if key else {},
            "timeout": float(cfg["timeouts"]["request"]),
            # 四档超时跟着这一次选中结果走：提交 / 轮询 / 间隔 / 下载各用各的
            "timeouts": dict(cfg["timeouts"])}


class Pool:
    """一个插件的执行池：端点选择 + 两层闸门 + 计数。

    外层 ``concurrency`` 管这个插件总共能同时占多少执行位，
    内层每个端点一根信号量，管那台机器（那张卡）一次只跑几条。
    """

    def __init__(self, pid: str, cfg: dict):
        self.pid = pid
        self.cfg = cfg
        self.lock = threading.RLock()
        self.total_gate = threading.BoundedSemaphore(cfg["concurrency"])
        self.gates = {ep["id"]: threading.BoundedSemaphore(self._limit(ep))
                      for ep in cfg["endpoints"] if ep["enabled"]}
        self.state = {ep["id"]: {"running": 0, "waiting": 0, "done": 0,
                                 "failed": 0, "picked": 0, "remote_queue": 0}
                      for ep in cfg["endpoints"] if ep["enabled"]}
        self._rr = 0
        self._probe_at = 0.0
        self._probe_cache: dict[str, int] = {}
        self.running = 0
        self.waiting = 0

    def _limit(self, ep: dict) -> int:
        return int(self.cfg["per_endpoint"] or ep["concurrency"] or 1)

    def _active(self) -> list[dict]:
        return [ep for ep in self.cfg["endpoints"]
                if ep["enabled"] and ep["id"] in self.state]

    def _probe(self) -> dict[str, int]:
        """least_queue 的可选远端队列探测：2 秒缓存、0.4 秒超时，探测失败按 0 处理。"""
        if not self.cfg["probe_remote"]:
            return {}
        now = time.time()
        if now - self._probe_at < 2.0:
            return dict(self._probe_cache)
        out = {}
        for ep in self._active():
            try:
                with httpx.Client(base_url=ep["url"], timeout=0.4, trust_env=False) as client:
                    data = client.get("/queue").json()
                out[ep["id"]] = len(data.get("queue_running") or []) + \
                                len(data.get("queue_pending") or [])
            except Exception:  # noqa: BLE001 - 一台掉线不该拖住调度
                # 探不到 ≠ 空闲：记 0 会让掉线端点成为「最闲」，任务被反复派死。
                out[ep["id"]] = DEAD_PENALTY
        self._probe_at, self._probe_cache = now, out
        return dict(out)

    def select(self, allowed: Optional[set[str]] = None) -> Optional[dict]:
        """allowed 是应用侧勾选的端点 id 白名单；None = 这个插件的全部端点。"""
        rows = [ep for ep in self._active()
                if allowed is None or ep["id"] in allowed]
        if not rows:
            return None
        with self.lock:
            policy = self.cfg["load_policy"]
            if policy == "round_robin":
                hit = rows[self._rr % len(rows)]
                self._rr += 1
            elif policy == "weighted":
                wheel = [ep for ep in rows for _ in range(min(int(ep["weight"] or 1), 10))]
                hit = wheel[self._rr % len(wheel)]
                self._rr += 1
            elif policy == "first_available":
                hit = min(rows, key=lambda ep: self.state[ep["id"]]["running"]) or rows[0]
            else:  # least_queue：本地在跑 + 远端排队
                remote = self._probe()
                hit = min(rows, key=lambda ep: (
                    self.state[ep["id"]]["running"] + remote.get(ep["id"], 0),
                    self.state[ep["id"]]["picked"], ep["id"]))
            self.state[hit["id"]]["picked"] += 1
            return hit

    def acquire(self, cancel: Optional[Callable[[], bool]] = None,
                allowed: Optional[set[str]] = None) -> Optional[Lease]:
        """选端点并等一个执行位；等不到（或配置无效）返回 None 交给旧全局闸门。

        allowed 来自应用侧勾选，只在该应用允许的端点里调度。
        取消检查每秒一次，与 tasks._acquire_gate 同一套语义。
        """
        if not self.cfg["enabled"] or self.cfg["mode"] != "thread":
            return None
        ep = self.select(allowed)
        if ep is None:
            return None
        eid = ep["id"]
        gate = self.gates[eid]
        deadline = time.time() + float(self.cfg["queue_timeout"])
        with self.lock:
            self.waiting += 1
            self.state[eid]["waiting"] += 1
        got_total = got_ep = False
        try:
            while time.time() < deadline:
                if cancel and cancel():
                    return None
                if not got_total and self.total_gate.acquire(timeout=1.0):
                    got_total = True
                if got_total and not got_ep and gate.acquire(timeout=1.0):
                    got_ep = True
                if got_total and got_ep:
                    with self.lock:
                        self.running += 1
                        self.state[eid]["running"] += 1
                    return Lease(self.pid, eid, target_of(ep, self.cfg, self.pid),
                                 pool=self)
            raise RuntimeError(
                f"插件 {self.pid} 排队超时：{self.cfg['queue_timeout']}s 内没等到执行位"
                f"（并发上限 {self.cfg['concurrency']}，端点 {ep['label']} 上限 {self._limit(ep)}）")
        finally:
            with self.lock:
                self.waiting -= 1
                self.state[eid]["waiting"] -= 1
            if got_total and not got_ep:
                self.total_gate.release()   # 只拿到外层就超时：别把总闸门漏掉

    def release(self, lease: Lease, failed: bool = False) -> None:
        eid = lease.endpoint_id
        with self.lock:
            self.running = max(0, self.running - 1)
            row = self.state.get(eid)
            if row:
                row["running"] = max(0, row["running"] - 1)
                row["failed" if failed else "done"] += 1
        try:
            self.gates[eid].release()
        except (ValueError, KeyError):
            pass
        try:
            self.total_gate.release()
        except ValueError:
            pass

    def stats(self) -> dict:
        with self.lock:
            return {"pid": self.pid, "enabled": self.cfg["enabled"],
                    "mode": self.cfg["mode"], "policy": self.cfg["load_policy"],
                    "concurrency": self.cfg["concurrency"],
                    "max_workers": self.cfg["max_workers"],
                    "running": self.running, "waiting": self.waiting,
                    "timeouts": dict(self.cfg["timeouts"]),
                    "endpoints": [{"id": ep["id"], "url": ep["url"],
                                   "label": ep["label"], "enabled": ep["enabled"],
                                   "weight": ep["weight"], "limit": self._limit(ep),
                                   **self.state[ep["id"]]}
                                  for ep in self.cfg["endpoints"] if ep["id"] in self.state]}


_POOL_LOCK = threading.RLock()
_POOLS: dict[str, tuple[str, Pool]] = {}


def pool_for(pid: str) -> Optional[Pool]:
    """按配置内容缓存；改配置后自动重建，不用重启服务。"""
    if not pid:
        return None
    cfg = load(pid)
    if not cfg["enabled"]:
        return None
    key = json.dumps(cfg, sort_keys=True, ensure_ascii=False)
    with _POOL_LOCK:
        hit = _POOLS.get(pid)
        if hit and hit[0] == key:
            return hit[1]
        pool = Pool(pid, cfg)
        _POOLS[pid] = (key, pool)
        return pool


def acquire_for(request: dict, cancel: Optional[Callable[[], bool]] = None) -> Optional[Lease]:
    """任务入口：优先按应用勾选的 exec_targets 分流，其次按 root_plugin 找池。

    ``exec_targets`` 是 ``["<pid>:<endpoint_id>"]``；跨插件时选当前在跑最少的
    那个池，再在池内只调度这个应用勾过的端点。没配池就返回 None（旧全局闸门）。
    """
    req = request or {}
    targets = req.get("exec_targets")
    if isinstance(targets, list) and targets:
        groups: dict[str, set[str]] = {}
        for item in targets:
            if not isinstance(item, str) or ":" not in item:
                continue
            pid, _, eid = item.partition(":")
            if pid and eid:
                groups.setdefault(pid, set()).add(eid)
        candidates = []
        for pid, allowed in groups.items():
            pool = pool_for(pid)
            if pool:
                candidates.append((pool, allowed))
        if candidates:
            # 跨插件只做粗粒度选择：挑当前占用最轻的池；池内仍走完整调度策略。
            pool, allowed = min(
                candidates, key=lambda it: (it[0].stats()["running"], it[0].pid))
            lease = pool.acquire(cancel, allowed)
            if lease is not None:
                return lease
    pid = str(req.get("root_plugin") or "")
    pool = pool_for(pid)
    return pool.acquire(cancel) if pool else None


def release(lease: Lease, failed: bool = False) -> None:
    pool = lease.pool
    if pool:
        pool.release(lease, failed)


def all_stats() -> list[dict]:
    with _POOL_LOCK:
        pids = sorted(_POOLS)
    out = []
    for pid in pids:
        pool = pool_for(pid)
        if pool:
            out.append(pool.stats())
    return out


def check_endpoints(pid: str) -> dict:
    """连接检查：逐个端点打 /system_stats，给前端点「体检」用。"""
    cfg = load(pid)
    rows = []
    for ep in cfg["endpoints"]:
        if not ep["enabled"]:
            continue
        target = target_of(ep, cfg, pid)
        started = time.time()
        try:
            with httpx.Client(base_url=target["base"], timeout=3, trust_env=False,
                              headers=target["headers"] or None) as client:
                res = client.get("/system_stats")
            ok = res.status_code == 200
            detail = f"HTTP {res.status_code} · {int((time.time() - started) * 1000)}ms"
        except Exception as exc:  # noqa: BLE001
            ok, detail = False, str(exc)[:120]
        rows.append({"id": ep["id"], "url": ep["url"], "label": ep["label"],
                     "ok": ok, "detail": detail})
    return {"pid": pid, "ok": bool(rows) and all(r["ok"] for r in rows),
            "endpoints": rows}


# --------------------------------------------------------------------------
# 实时状态（渠道弹层「这台机器闲不闲」）
# --------------------------------------------------------------------------
# 为什么单独一套而不是复用 Pool._probe：那个是调度热路径（0.4 秒超时、无缓存、
# 失败记 DEAD_PENALTY 影响选机），口径是「别把任务派给死机器」。这里口径是
# 「给用户看」，要拿到 running/pending 分项和延迟，并且要能并发问多台 ——
# 串行问 3 台、每台等 1.2 秒，开一次弹层就是 3.6 秒，体感等于卡死。
STATUS_TTL = 5.0
STATUS_TIMEOUT = 1.2

_STATUS_LOCK = threading.Lock()
_STATUS_CACHE: dict[str, tuple[float, dict]] = {}


def status_of(key: str, timeout: float = STATUS_TIMEOUT,
              ttl: float = STATUS_TTL, fresh: bool = False) -> dict:
    """单个执行端（``"<pid>:<endpoint_id>"``）的在线状态与队列深度。

    ComfyUI 的 ``/queue`` 一次给全：``queue_running``（正在跑）+
    ``queue_pending``（排队中）。只探 ``/queue`` 不探 ``/system_stats``：
    多打一次接口就多一倍超时风险，而队列接口本身就能证明「在线」。

    结果缓存 ``ttl`` 秒（失败也缓存）：弹层开一次会问全部节点，云端离线时
    每台都要等到超时，不缓存会把「点开渠道」拖成秒级。
    """
    key = str(key or "")
    now = time.time()
    if not fresh:
        with _STATUS_LOCK:
            hit = _STATUS_CACHE.get(key)
            if hit and now - hit[0] < ttl:
                return dict(hit[1])

    pid, _, eid = key.partition(":")
    out = {"key": key, "online": False, "running": 0, "pending": 0, "queue": 0,
           "local": 0, "ms": 0, "detail": "", "at": now}
    cfg = load(pid) if pid else None
    ep = next((e for e in (cfg or {}).get("endpoints", []) if e.get("id") == eid), None)
    if not ep or not ep.get("enabled"):
        out["detail"] = "节点未启用"
    else:
        target = target_of(ep, cfg, pid)
        started = time.time()
        try:
            with httpx.Client(base_url=target["base"], timeout=timeout,
                              trust_env=False,
                              headers=target["headers"] or None) as client:
                res = client.get("/queue")
            if res.status_code == 200:
                data = res.json() or {}
                run = len(data.get("queue_running") or [])
                pend = len(data.get("queue_pending") or [])
                out.update(online=True, running=run, pending=pend, queue=run + pend,
                           detail="HTTP 200")
            else:
                out["detail"] = f"HTTP {res.status_code}"
        except Exception as exc:  # noqa: BLE001 - 探测失败只是一种状态，不是错误
            out["detail"] = str(exc)[:80] or exc.__class__.__name__
        out["ms"] = int((time.time() - started) * 1000)
        # 本进程内已经占着执行位的（网关侧计数）：云端刚提交、/queue 还没列出来的
        # 那一小段空档，只看远端会显示「闲置」。
        try:
            pool = pool_for(pid)
            state = (pool.state.get(eid) if pool else None) or {}
            out["local"] = int(state.get("running") or 0)
        except Exception:  # noqa: BLE001 - 计数拿不到不影响在线判定
            pass

    with _STATUS_LOCK:
        _STATUS_CACHE[key] = (now, dict(out))
    return out


def status_many(keys: Iterable[str], timeout: float = STATUS_TIMEOUT) -> dict[str, dict]:
    """并发探多个执行端，返回 ``{key: status}``。顺序与去重都在这里做。"""
    uniq = [k for k in dict.fromkeys(str(k) for k in (keys or []) if k)]
    if not uniq:
        return {}
    with ThreadPoolExecutor(max_workers=min(8, len(uniq))) as pool:
        rows = list(pool.map(lambda k: status_of(k, timeout=timeout), uniq))
    return {r["key"]: r for r in rows}


def clear_status_cache() -> None:
    """改完端点配置要清缓存——否则弹层还会拿旧地址的状态显示 5 秒。"""
    with _STATUS_LOCK:
        _STATUS_CACHE.clear()
