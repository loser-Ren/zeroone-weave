# -*- coding: utf-8 -*-
"""跨平台进程与外部命令工具：找端口占用、结束进程、后台拉起、回环自检。

不引入 psutil / pywin32，只用标准库：
  - 监听端口：Windows ``netstat -ano``；POSIX ``lsof`` → ``ss``
  - 结束进程：Windows ``taskkill /F``；POSIX ``SIGTERM`` → ``SIGKILL``
  - 后台启动：Windows ``DETACHED_PROCESS(+breakaway)``；POSIX ``start_new_session``
"""
from __future__ import annotations

import os
import shutil
import signal
import socket
import subprocess
import time
from pathlib import Path

from . import diag
from .sysenv import IS_WINDOWS


# ---------------------------------------------------------------------------
# 外部命令
# ---------------------------------------------------------------------------
def curl_command() -> list[str]:
    """跨平台 curl 前缀。Windows 自带 curl.exe，Unix 自带 curl。

    历史问题是写死 ``curl.exe``，在 Linux/macOS 上直接 FileNotFoundError。
    """
    explicit = os.getenv("SIMPLE_CURL", "").strip()
    exe = explicit or shutil.which("curl") or shutil.which("curl.exe")
    if not exe:
        raise RuntimeError("未找到 curl。装 curl，或用 SIMPLE_CURL 指定可执行文件路径。")
    return [exe, "--noproxy", "*"]


def ffmpeg_available() -> bool:
    return bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


def run_text(cmd: list[str], timeout: float = 15.0) -> str:
    """跑命令拿文本：Windows 输出可能是本地代码页（GBK），按 UTF-8 宽松解码。

    端口号、PID、路径都是 ASCII 或 UTF-8 子集，宽松解码足够，不会因一个
    非 ASCII 字符把整块结果丢掉。
    """
    try:
        out = subprocess.run(cmd, capture_output=True, timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        diag.note("procutil.run_text", exc, cmd[0] if cmd else "")
        return ""
    return (out.stdout or b"").decode("utf-8", errors="replace")


# ---------------------------------------------------------------------------
# 端口与进程
# ---------------------------------------------------------------------------
def listening_pids(port: int) -> list[int]:
    """找出监听指定端口的 PID；都拿不到时返回空列表。"""
    if IS_WINDOWS:
        return _pids_from_netstat(port)
    pids = _pids_from_lsof(port)
    return pids if pids else _pids_from_ss(port)


def _pids_from_netstat(port: int) -> list[int]:
    exe = shutil.which("netstat")
    if not exe:
        return []
    text = run_text([exe, "-ano", "-p", "TCP"])
    needle = f":{port}"
    pids: list[int] = []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 5 or parts[0].upper() != "TCP":
            continue
        if not parts[1].endswith(needle) or parts[3].upper() != "LISTENING":
            continue
        if parts[4].isdigit():
            pids.append(int(parts[4]))
    return pids


def _pids_from_lsof(port: int) -> list[int]:
    exe = shutil.which("lsof")
    if not exe:
        return []
    text = run_text([exe, "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-t"], timeout=10)
    return [int(line) for line in text.split() if line.isdigit()]


def _pids_from_ss(port: int) -> list[int]:
    exe = shutil.which("ss")
    if not exe:
        return []
    text = run_text([exe, "-lptn", f"sport = :{port}"], timeout=10)
    pids: list[int] = []
    for chunk in text.split("pid=")[1:]:
        digits = "".join(ch for ch in chunk.split(",")[0] if ch.isdigit())
        if digits:
            pids.append(int(digits))
    return pids


def kill_pid(pid: int, timeout: float = 20.0) -> bool:
    """结束进程（Windows ``taskkill /F``；POSIX SIGTERM 后再 SIGKILL）。"""
    if pid <= 0:
        return False
    if IS_WINDOWS:
        exe = shutil.which("taskkill")
        if not exe:
            return False
        try:
            subprocess.run([exe, "/PID", str(pid), "/F"], capture_output=True,
                           timeout=timeout, check=False)
            return True
        except (OSError, subprocess.SubprocessError) as exc:
            diag.note("procutil.kill_pid", exc, f"taskkill {pid}")
            return False
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.kill(pid, sig)
        except ProcessLookupError as exc:
            # 进程已退出：对「结束进程」来说就是成功
            diag.note("procutil.kill_pid.gone", exc, str(pid))
            return True
        except OSError as exc:
            diag.note("procutil.kill_pid", exc, f"signal {sig} {pid}")
            return False
        time.sleep(0.8)
        try:
            os.kill(pid, 0)
        except OSError as exc:
            # 进程已不存在（ESRCH）或无权探测（EPERM），都按「已结束」处理
            diag.note("procutil.kill_pid.probe", exc, str(pid))
            return True
    return False


def spawn_detached(cmd: list[str], cwd: Path, log_path: Path,
                   env: dict[str, str] | None = None) -> subprocess.Popen:
    """后台拉起一个进程，父进程退出后它继续活着。

    Windows 需要 ``DETACHED_PROCESS``（不共享控制台）+ breakaway（脱离 Job）；
    POSIX 用 ``start_new_session=True`` 成为新会话首进程。
    """
    log_path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(log_path, "ab", buffering=0)
    kwargs: dict = {
        "cwd": str(cwd),
        "env": env,
        "stdin": subprocess.DEVNULL,
        "stdout": handle,
        "stderr": handle,
        "close_fds": True,
    }
    if IS_WINDOWS:
        flags = (getattr(subprocess, "DETACHED_PROCESS", 0)
                 | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
        try:
            return subprocess.Popen(
                cmd, creationflags=flags | getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0), **kwargs)
        except OSError as exc:
            # 当前 Job 不允许 breakaway：退一步只做「不共享控制台」。
            diag.note("procutil.spawn_detached.breakaway", exc)
            return subprocess.Popen(cmd, creationflags=flags, **kwargs)
    kwargs["start_new_session"] = True
    return subprocess.Popen(cmd, **kwargs)


# ---------------------------------------------------------------------------
# 网络
# ---------------------------------------------------------------------------
def loopback_state(timeout: float = 1.5) -> str:
    """本机回环自检：ok / blocked / refused / error。"""
    state = "error"
    server = client = None
    try:
        server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        client = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        client.settimeout(timeout)
        client.connect(server.getsockname())
        state = "ok"
    except TimeoutError:
        state = "blocked"
    except ConnectionRefusedError:
        state = "refused"
    except OSError:
        state = "error"
    finally:
        for item in (client, server):
            try:
                if item is not None:
                    item.close()
            except OSError as exc:
                diag.note("procutil.loopback_state.close", exc)
    return state


def port_free(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        return sock.connect_ex((host, port)) != 0
