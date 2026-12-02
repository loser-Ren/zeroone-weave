# -*- coding: utf-8 -*-
"""服务监听（设置 → 常规 → 「服务监听」）：改监听地址与端口，重启后生效。

为什么单独存一份文件
--------------------
`SIMPLE_HOST` / `SIMPLE_PORT` 是启动期的环境变量，`config` 在 import 时就把它
读成常量了。设置面板要能改这两个值，就得有一份**运行期可写**的存储，并且让
`serve.py` 与桌面壳在启动时都先读它：`<数据目录>/network.json`。

优先级（两条入口都遵守，见 `effective()` 与 `desktop/src-tauri/src/backend.rs`）
--------------------------------------------------------------------------
    命令行 `--port`（本次进程） > network.json > 环境变量 / .env > 默认

**为什么文件比环境变量强**：桌面版每次启动都会注入它自己挑的端口
（`SIMPLE_PORT`，见 backend.rs 的 pick_port）。如果环境变量优先，用户在设置里
改的端口永远不生效——那这个开关就是假的。文件是「用户在界面上的显式选择」，
比启动脚本顺手带的环境变量更接近真实意图；临时想覆盖仍然有 `--port`。

外部监听的安全前提
------------------
host 一旦不是回环地址，等于把服务放到网络上。保存时**要求访问鉴权已经开启**
（`auth_guard.enabled()`），否则拒绝；`main.py` 的 Host 闸（421）也随之放行
（`external_listen()`），因为用户已经明确选择了对外监听。这是 AGENTS R6 的
「安全面不放宽」：放宽可以，但必须同时有门槛。
"""
from __future__ import annotations

import copy
import ipaddress
import json
import os
import socket
import tempfile
import threading
import time
from typing import Any

from . import config, diag

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 3200
MIN_PORT = 1
MAX_PORT = 65535

LOOPBACK = {"127.0.0.1", "localhost", "::1", "[::1]"}
WILDCARD = {"0.0.0.0", "::", "[::]"}

EMPTY: dict[str, Any] = {"host": "", "port": 0, "updated_at": 0}

_LOCK = threading.RLock()
# 缓存：Host 闸每个请求都要问一句「是不是对外监听」，不能每次都读盘。
# 只按 mtime + size 判断失效，够用且没有额外的 stat 成本压力。
_CACHE: dict[str, Any] = {"key": None, "data": None}
# 本次进程实际监听的地址，由 serve.py 启动时写进来；用来算「是否需要重启」。
_RUNNING: tuple[str, int] | None = None
# 命令行 --port 的进程内覆盖（run.py 里设置，优先于文件和环境变量）
_OVERRIDE_PORT: int | None = None


class ConfigError(ValueError):
    """设置不合法：message 直接给用户看。"""


def path():
    return config.DATA_DIR / "network.json"


def _now() -> int:
    return int(time.time() * 1000)


def _atomic(data: dict[str, Any]) -> None:
    file = path()
    file.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, ensure_ascii=False, indent=2)
    fd, tmp = tempfile.mkstemp(dir=str(file.parent), prefix=".network-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, file)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _load() -> dict[str, Any]:
    """读文件（带缓存）。坏文件按「没配过」处理，不让它把服务挡在门外。"""
    file = path()
    out = copy.deepcopy(EMPTY)
    try:
        stat = file.stat()
        key = (str(file), stat.st_mtime_ns, stat.st_size)
    except OSError:
        _CACHE["key"], _CACHE["data"] = None, None
        return out
    if _CACHE["key"] == key and isinstance(_CACHE["data"], dict):
        return copy.deepcopy(_CACHE["data"])
    try:
        data = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        diag.note("net_config._load", detail="network.json 不是合法 JSON，按默认值处理")
        data = {}
    if isinstance(data, dict):
        out["host"] = str(data.get("host") or "").strip()
        try:
            out["port"] = int(data.get("port") or 0)
        except (TypeError, ValueError):
            out["port"] = 0
        out["updated_at"] = int(data.get("updated_at") or 0)
    _CACHE["key"], _CACHE["data"] = key, copy.deepcopy(out)
    return out


def _is_loopback(host: str) -> bool:
    text = str(host or "").strip().lower()
    if text in LOOPBACK:
        return True
    try:
        return ipaddress.ip_address(text.strip("[]")).is_loopback
    except ValueError:
        return False


def is_wildcard(host: str) -> bool:
    return str(host or "").strip().lower() in WILDCARD


def _valid_host(host: str) -> str:
    """只接受 IP 地址、`localhost` 与本机主机名——不接受域名。

    为什么不管域名：这里的 host 是**监听地址**（bind），域名要靠 DNS 解析，
    解析失败服务就起不来，而且解析结果随时会变。要按域名访问，让 DNS 指到
    对应 IP，监听地址仍写 IP。
    """
    text = str(host or "").strip()
    if not text:
        raise ConfigError("监听地址不能为空")
    if text.lower() == "localhost":
        return "127.0.0.1"
    try:
        ip = ipaddress.ip_address(text.strip("[]"))
    except ValueError as exc:
        raise ConfigError(
            f"监听地址要写 IP（如 127.0.0.1 / 0.0.0.0 / 192.168.1.10），不是域名：{text}"
        ) from exc
    return str(ip)


def _valid_port(value: Any) -> int:
    try:
        port = int(value)
    except (TypeError, ValueError) as exc:
        raise ConfigError("端口要是数字") from exc
    if not (MIN_PORT <= port <= MAX_PORT):
        raise ConfigError(f"端口范围 {MIN_PORT}–{MAX_PORT}，收到 {port}")
    return port


def _env_host() -> str:
    return (os.getenv("SIMPLE_HOST") or "").strip()


def _env_port() -> int:
    raw = (os.getenv("SIMPLE_PORT") or "").strip()
    try:
        return int(raw) if raw else 0
    except ValueError:
        return 0


def effective() -> tuple[str, int]:
    """本次进程该监听的 (host, port)。`serve.py` 与 `run.py` 用这一份。"""
    saved = _load()
    host = saved["host"] or _env_host() or DEFAULT_HOST
    if _OVERRIDE_PORT:
        port = int(_OVERRIDE_PORT)
    else:
        port = saved["port"] or _env_port() or DEFAULT_PORT
    return host, port


def effective_port() -> int:
    return effective()[1]


def set_override_port(port: int | None) -> None:
    """run.py 的 `--port`：只影响本次进程，不落盘。"""
    global _OVERRIDE_PORT
    _OVERRIDE_PORT = int(port) if port else None


def mark_running(host: str, port: int) -> None:
    global _RUNNING
    _RUNNING = (str(host), int(port))


def running() -> tuple[str, int]:
    """本次进程实际在听的地址。

    优先用 `serve.py` 启动时写进来的快照；没经过 serve.py（测试里直接
    `uvicorn.run('app.main:app')`）就退回 `config` 的导入期值——那正是
    「进程启动那一刻」的环境变量，同样能区分「已保存」与「正在生效」。
    """
    if _RUNNING:
        return _RUNNING
    return (config.HOST, int(config.PORT or DEFAULT_PORT))


def external_listen() -> bool:
    """设置里明确选了非回环地址 → Host 闸随之放行（仅限配置文件，不含环境变量）。

    只认文件：用 `SIMPLE_HOST=0.0.0.0` 起服务仍然要 `SIMPLE_ALLOW_REMOTE=1`，
    保持既有语义不变；界面上的选择才享受「自动放行」，因为保存时已经强制
    要求先开鉴权。
    """
    host = _load()["host"]
    return bool(host) and not _is_loopback(host)


def _port_busy(host: str, port: int) -> bool:
    """真 bind 一次：`connect` 对 0.0.0.0 不可靠，bind 才是「能不能监听」的答案。"""
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as sock:
        try:
            sock.bind((host, port))
        except OSError:
            return True
    return False


def view() -> dict[str, Any]:
    """给设置面板：保存值、当前生效值、环境变量现值、是否需要重启。"""
    saved = _load()
    host, port = effective()
    run_host, run_port = running()
    has_file = bool(saved["host"] or saved["port"])
    return {
        "host": saved["host"] or host,
        "port": saved["port"] or port,
        "saved": has_file,
        "running_host": run_host,
        "running_port": run_port,
        "pending": (str(saved["host"] or host), int(saved["port"] or port))
        != (run_host, int(run_port)),
        "env_host": _env_host(),
        "env_port": _env_port(),
        "default_host": DEFAULT_HOST,
        "default_port": DEFAULT_PORT,
        "external": bool(saved["host"]) and not _is_loopback(saved["host"]),
        "wildcard": is_wildcard(saved["host"] or ""),
        "config_path": str(path()),
        "updated_at": saved["updated_at"],
    }


def update(payload: dict[str, Any]) -> dict[str, Any]:
    """保存监听地址与端口。校验顺序：格式 → 安全前提 → 端口占用。"""
    if not isinstance(payload, dict):
        raise ConfigError("请求体要是 JSON 对象")
    from . import auth_guard          # 延迟导入：避免与 main 的导入顺序相互牵扯

    with _LOCK:
        saved = _load()
        host = _valid_host(payload.get("host") if payload.get("host") is not None
                           else (saved["host"] or effective()[0]))
        port = _valid_port(payload.get("port") if payload.get("port") is not None
                           else (saved["port"] or effective()[1]))

        if not _is_loopback(host) and not auth_guard.enabled():
            raise ConfigError(
                "监听外部地址前先开启「访问鉴权」并设好账号密码："
                "否则同网段任何人都能打开你的画布、素材与模型额度"
            )

        # 端口被别的程序占着：先说清楚，别等用户重启完才发现起不来。
        # 目标就是当前端口时不查——那当然被自己占着。
        cur_host, cur_port = running()
        if port != cur_port and _port_busy(host, port):
            raise ConfigError(f"端口 {port} 已被占用，换一个")

        data = {
            "host": host,
            "port": port,
            "updated_at": _now(),
        }
        try:
            _atomic(data)
        except OSError as exc:
            raise ConfigError(f"写不进 {path()}：{exc}") from exc
        _CACHE["key"], _CACHE["data"] = None, None
        return view()


def reset() -> None:
    """删掉文件 = 回到环境变量/默认值。"""
    file = path()
    with _LOCK:
        try:
            file.unlink()
        except (OSError, SystemExit):
            pass
        _CACHE["key"], _CACHE["data"] = None, None
