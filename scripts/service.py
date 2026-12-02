# -*- coding: utf-8 -*-
"""画布服务的常驻管理 —— 解决「服务跟着终端 / 会话一起死」。

为什么不用计划任务：`schtasks` 在受限环境会被安全策略直接拦掉，而且部分参数
需要管理员权限。用户登录启动文件夹是同一个效果（由系统在登录时拉起，不受启动
它的终端影响），只涉及文件读写，不需要任何提权。

用法：
    python scripts/service.py status      # 端口 / 进程 / 自启项，一眼看清
    python scripts/service.py run         # 现在起一个，脱离当前终端
    python scripts/service.py stop        # 停掉占用端口的那个 python
    python scripts/service.py install     # 登录时自动启动
    python scripts/service.py uninstall   # 取消自动启动
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY = ROOT / ".venv" / "Scripts" / "python.exe"
PYW = ROOT / ".venv" / "Scripts" / "pythonw.exe"
LOGS = ROOT / "logs"
STARTUP = (Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
           / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup")
AUTOSTART = STARTUP / "ListeningCanvas.bat"
PORT = int(os.environ.get("SIMPLE_PORT") or 3200)
# 脱离当前终端的进程树：终端一关不该跟着死
DETACHED = 0x00000008 | 0x00000200 | 0x08000000

BAT_TEMPLATE = """@echo off
rem Auto-started by {note}. Remove that file to stop auto-start.
cd /d "{root}"
if not exist "logs" mkdir "logs"
start "" "{exe}" run.py --no-browser >> "logs\\service.out.log" 2>&1
"""


def probe() -> dict:
    """端口是否在服务，以及它报的版本信息。"""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/status", timeout=3) as res:
            body = json.loads(res.read().decode("utf-8", "ignore") or "{}")
        return {"up": True, "body": body}
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return {"up": False, "error": str(exc)}


def pid_of_port() -> int:
    """从 netstat 里捞监听该端口的进程号（不引入 psutil）。"""
    try:
        out = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True,
                             text=True, encoding="gbk", errors="ignore", timeout=15).stdout
    except Exception:                                     # noqa: BLE001  查不到就算了
        return 0
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[3] == "LISTENING" and parts[1].endswith(f":{PORT}"):
            try:
                return int(parts[4])
            except ValueError:
                continue
    return 0


def is_ours(pid: int) -> bool:
    """只认本项目起的服务，避免误杀别人的 3200。

    不用 wmic：新版本 Windows 已经把它移除了。改用 tasklist 确认是 python，
    再让服务自己报一次身份 —— 别人的服务答不出我们这个 /api/status。
    """
    try:
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                             capture_output=True, text=True, encoding="gbk",
                             errors="ignore", timeout=15).stdout
    except Exception:                                     # noqa: BLE001  查不到就保守认定不是
        return False
    if "python" not in out.lower():
        return False
    return bool((probe().get("body") or {}).get("version"))


def _exe() -> Path:
    return PYW if PYW.exists() else PY


def status() -> int:
    info = probe()
    pid = pid_of_port()
    print(f"端口 {PORT}：{'在服务' if info['up'] else '没有服务'}")
    if info["up"]:
        body = info["body"]
        print(f"  服务版本 {body.get('version', '?')}（{body.get('edition', '?')}）")
    if pid:
        print(f"  进程 {pid}（{'本项目' if is_ours(pid) else '⚠ 不是本项目的进程'}）")
    print(f"自启项：{'已装  ' + str(AUTOSTART) if AUTOSTART.exists() else '未装'}")
    print(f"数据目录：{ROOT}")
    return 0


def run() -> int:
    if probe()["up"]:
        print(f"{PORT} 已经在跑，不重复启动。")
        return 0
    if not PY.exists():
        print(f"找不到虚拟环境解释器：{PY}\n先建环境：python -m venv .venv && .venv\\Scripts\\pip install -r requirements.txt")
        return 1
    LOGS.mkdir(parents=True, exist_ok=True)
    exe = _exe()
    with open(LOGS / "service.out.log", "ab") as out, open(LOGS / "service.err.log", "ab") as err:
        subprocess.Popen([str(exe), "run.py", "--no-browser"], cwd=str(ROOT),
                         stdin=subprocess.DEVNULL, stdout=out, stderr=err,
                         env=dict(os.environ, SIMPLE_OPEN_BROWSER="0"),
                         close_fds=True, creationflags=DETACHED)
    for i in range(20):
        time.sleep(1)
        if probe()["up"]:
            print(f"已启动，{PORT} 就绪（{i + 1} 秒）。日志：logs\\service.out.log")
            return 0
    print("20 秒内没起来，看 logs\\service.err.log。")
    return 1


def stop() -> int:
    pid = pid_of_port()
    if not pid:
        print(f"{PORT} 上没有在跑的服务。")
        return 0
    if not is_ours(pid):
        print(f"{PORT} 被进程 {pid} 占用，但它不是本项目的 run.py/serve.py —— 不动它。")
        return 1
    subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True)
    time.sleep(1.5)
    print(f"已停止进程 {pid}。" if not probe()["up"] else f"进程 {pid} 仍在，手动检查一下。")
    return 0


def install() -> int:
    STARTUP.mkdir(parents=True, exist_ok=True)
    AUTOSTART.write_text(
        BAT_TEMPLATE.format(note="this file", root=str(ROOT), exe=str(_exe())),
        encoding="utf-8")
    print(f"已装自启：{AUTOSTART}")
    print("下次登录 Windows 会自动起服务；现在想起就用 python scripts\\service.py run")
    return 0


def uninstall() -> int:
    if AUTOSTART.exists():
        AUTOSTART.unlink()
        print(f"已删除自启项：{AUTOSTART}")
    else:
        print("没有装自启项。")
    return 0


ACTIONS = {"status": status, "run": run, "stop": stop,
           "install": install, "uninstall": uninstall}


def main(argv: list[str]) -> int:
    action = (argv[1] if len(argv) > 1 else "status").strip().lower()
    handler = ACTIONS.get(action)
    if not handler:
        print(f"不认识的命令：{action}；可用：{', '.join(ACTIONS)}")
        return 2
    return handler()


if __name__ == "__main__":
    sys.exit(main(sys.argv))
