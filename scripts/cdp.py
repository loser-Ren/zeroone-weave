# -*- coding: utf-8 -*-
"""极简 CDP 客户端：起一个无头 Chromium，连上去发命令、收事件、截图。

为什么不用 playwright
--------------------
playwright 的 Python 包不在这个项目的依赖里。为了一次探针往运行环境里塞一个
浏览器自动化框架，代价比收益大：它自带浏览器下载、自带事件循环管理，装完还得
保证 CI 与开发机版本一致。而机器上已经有现成的 chromium（playwright 的浏览器
缓存目录里就有一份），CDP 本身只是「WebSocket + JSON-RPC」——`websockets`
已经是项目依赖，够用了。

为什么让浏览器自己挑端口
------------------------
`--remote-debugging-port=0` 会让它把实际端口写进 profile 目录下的
`DevToolsActivePort`。写死 9222 会和用户自己开着的调试实例撞车，而这类撞车的
表现是「命令发出去了、返回的是另一个标签页」，比连不上更难查。

用法：
    with Browser.launch() as browser:
        page = browser.new_page()
        page.goto("http://127.0.0.1:3200/h3")
        page.wait_for("!!window.__runPanel")
        print(page.eval("document.title"))
        page.shot("data/tmp/x.png")
        print(browser.console_errors)
"""
from __future__ import annotations

import base64
import json
import os
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path

from websockets.sync.client import connect

# 调试口只在本机回环上：探针没有「连别的机器」这种用法。
LOOPBACK = "127.0.0.1"      # hardcode-ok: 探针只连本机调试端口，不存在第二个地址

# 找浏览器的顺序：环境变量 → playwright 缓存（项目机器上一定有）→ 系统安装的。
# 不用 `which`：Windows 上浏览器基本不在 PATH 里，找它只会白等。
ENV_VAR = "CDP_BROWSER"
CACHE_PATTERNS = (
    "chromium_headless_shell-*/chrome-*/chrome-headless-shell.exe",
    "chromium-*/chrome-*/chrome.exe",
)
SYSTEM_PATTERNS = (
    "Google/Chrome/Application/chrome.exe",
    "Microsoft/Edge/Application/msedge.exe",
    "Microsoft/Edge/Application/Microsoft Edge.exe",
)


class CDPError(RuntimeError):
    """协议层报错：浏览器明确回了一个 error，原文带出去，别自己翻译。"""


def find_browser(exe: str = "") -> str:
    """返回一个可用的 Chromium 可执行文件路径；找不到就抛，不猜。"""
    if exe:
        if not Path(exe).is_file():
            raise FileNotFoundError(f"指定的浏览器不存在：{exe}")
        return str(exe)
    env = str(os.environ.get(ENV_VAR) or "").strip()
    if env:
        return find_browser(env)

    roots = []
    local = os.environ.get("LOCALAPPDATA")
    if local:
        roots.append(Path(local) / "ms-playwright")
        roots.append(Path(local))
    for base_var in ("PROGRAMFILES", "PROGRAMFILES(X86)"):
        base = os.environ.get(base_var)
        if base:
            roots.append(Path(base))

    for pattern in CACHE_PATTERNS:
        for root in roots:
            hits = sorted(root.glob(pattern), reverse=True) if root.is_dir() else []
            if hits:
                return str(hits[0])
    for root in roots:
        for pattern in SYSTEM_PATTERNS:
            hit = root / pattern
            if hit.is_file():
                return str(hit)
    raise FileNotFoundError(
        "没找到可用的 Chromium。设 CDP_BROWSER=<chrome.exe 路径>，"
        "或装一份 playwright 的 chromium 缓存。")


class Browser:
    """一个浏览器进程 + 一条到它的浏览器级 WebSocket。"""

    def __init__(self, proc: subprocess.Popen, ws, profile: str):
        self.proc = proc
        self.ws = ws
        self.profile = profile
        self._next_id = 0
        self.events: list[dict] = []
        self.console_errors: list[str] = []
        self.exceptions: list[str] = []

    # ------------------------------------------------------------ 生命周期

    @classmethod
    def launch(cls, exe: str = "", headless: bool = True,
               profile: str = "", viewport: tuple[int, int] = (1480, 940)) -> "Browser":
        path = find_browser(exe)
        folder = Path(profile or tempfile.mkdtemp(prefix="cdp-profile-"))
        folder.mkdir(parents=True, exist_ok=True)
        args = [
            path,
            "--remote-debugging-port=0",
            f"--user-data-dir={folder}",
            # 免掉 Origin 校验：CDP 的 WebSocket 不是页面发起的，
            # 不带这个参数时新版浏览器会直接断开连接，报错还只说「握手失败」。
            "--remote-allow-origins=*",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-extensions",
            "--disable-gpu",
            "--hide-scrollbars",
            f"--window-size={viewport[0]},{viewport[1]}",
            "about:blank",
        ]
        if headless and "headless" not in path.lower():
            args.insert(1, "--headless=new")
        proc = subprocess.Popen(args, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL,
                                stdin=subprocess.DEVNULL)
        port, ws_path = cls._await_debugger(folder, proc)
        ws = connect(f"ws://{LOOPBACK}:{port}{ws_path}", max_size=None,
                     open_timeout=15, close_timeout=5)
        return cls(proc, ws, str(folder))

    @staticmethod
    def _await_debugger(folder: Path, proc: subprocess.Popen, timeout: float = 25.0):
        """等 DevToolsActivePort 落盘。浏览器起来要一两秒，写死 sleep 不可靠。"""
        marker = folder / "DevToolsActivePort"
        deadline = time.time() + timeout
        while time.time() < deadline:
            if marker.is_file():
                lines = marker.read_text(encoding="utf-8").splitlines()
                if len(lines) >= 2 and lines[0].strip().isdigit():
                    return int(lines[0].strip()), lines[1].strip()
            if proc.poll() is not None:
                raise CDPError(f"浏览器启动即退出（code={proc.returncode}），"
                               f"可能这个 exe 不支持无头模式")
            time.sleep(0.1)
        raise CDPError(f"等了 {timeout:.0f} 秒没等到调试端口，profile={folder}")

    def close(self) -> None:
        try:
            self.call("Browser.close", timeout=3)
        except Exception:                       # noqa: BLE001 - 关不掉就杀
            pass
        try:
            self.ws.close()
        except Exception:                       # noqa: BLE001
            pass
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()

    def __enter__(self) -> "Browser":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # ------------------------------------------------------------ 协议

    def call(self, method: str, session: str = "", timeout: float = 30.0, **params):
        self._next_id += 1
        ident = self._next_id
        payload = {"id": ident, "method": method, "params": params}
        if session:
            payload["sessionId"] = session
        self.ws.send(json.dumps(payload, ensure_ascii=False))
        deadline = time.time() + timeout
        while True:
            left = deadline - time.time()
            if left <= 0:
                raise CDPError(f"{method} 超时（{timeout:.0f}s）")
            raw = self.ws.recv(timeout=left)
            msg = json.loads(raw)
            if msg.get("id") == ident:
                if "error" in msg:
                    raise CDPError(f"{method}: {msg['error'].get('message')}")
                return msg.get("result") or {}
            self._track(msg)

    def _track(self, msg: dict) -> None:
        """把事件攒着：出问题时要能从时间线上回溯，而不是只看最后一句报错。"""
        method = str(msg.get("method") or "")
        if not method:
            return
        params = msg.get("params") or {}
        entry = {"method": method, "at": time.time(), "params": params}
        self.events.append(entry)
        if len(self.events) > 4000:
            del self.events[:2000]
        if method == "Runtime.exceptionThrown":
            detail = params.get("exceptionDetails") or {}
            text = (detail.get("exception") or {}).get("description") \
                or detail.get("text") or "未捕获异常"
            self.exceptions.append(f"{detail.get('url') or ''} {text}".strip())
        elif method == "Runtime.consoleAPICalled" and params.get("type") == "error":
            parts = [str((a or {}).get("value") or (a or {}).get("description") or "")
                     for a in params.get("args") or []]
            self.console_errors.append(" ".join(p for p in parts if p))
        elif method == "Log.entryAdded":
            row = params.get("entry") or {}
            if str(row.get("level")) == "error":
                self.console_errors.append(f"{row.get('text')} {row.get('url') or ''}".strip())

    # ------------------------------------------------------------ 页面

    def new_page(self, viewport: tuple[int, int] = (1480, 940)) -> "Page":
        target = self.call("Target.createTarget", url="about:blank")["targetId"]
        sid = self.call("Target.attachToTarget", targetId=target,
                        flatten=True)["sessionId"]
        page = Page(self, sid, target)
        page.send("Page.enable")
        page.send("Runtime.enable")
        page.send("Log.enable")
        page.send("Emulation.setDeviceMetricsOverride", width=viewport[0],
                  height=viewport[1], deviceScaleFactor=1, mobile=False)
        return page


class Page:
    def __init__(self, browser: Browser, sid: str, target_id: str):
        self.browser = browser
        self.sid = sid
        self.target_id = target_id

    def send(self, method: str, timeout: float = 30.0, **params):
        return self.browser.call(method, self.sid, timeout=timeout, **params)

    def goto(self, url: str, wait: bool = True, timeout: float = 45.0) -> None:
        self.send("Page.navigate", url=url)
        if wait:
            self.wait_for("document.readyState === 'complete'", timeout=timeout)

    def eval(self, expression: str, await_promise: bool = True, timeout: float = 40.0):
        """在页面里求值并取回结果。异常一律抛出来，别让断言在 None 上空转。"""
        out = self.send("Runtime.evaluate", expression=expression,
                        returnByValue=True, awaitPromise=await_promise,
                        userGesture=True, timeout=timeout)
        detail = out.get("exceptionDetails")
        if detail:
            text = (detail.get("exception") or {}).get("description") or detail.get("text")
            raise CDPError(f"页面求值失败：{text}\n表达式：{expression[:200]}")
        return (out.get("result") or {}).get("value")

    def wait_for(self, expression: str, timeout: float = 30.0,
                 interval: float = 0.12, what: str = "") -> float:
        """轮询一个布尔表达式直到为真，返回等了多久。"""
        start = time.time()
        deadline = start + timeout
        while time.time() < deadline:
            try:
                if self.eval(expression, await_promise=False, timeout=10):
                    return time.time() - start
            except CDPError:
                pass                            # 页面可能还在换导航，下一轮再看
            time.sleep(interval)
        raise CDPError(f"等超时（{timeout:.0f}s）：{what or expression[:120]}")

    def shot(self, path: str, full: bool = False) -> str:
        """截图落盘。返回路径，方便调用方直接打印。"""
        out = self.send("Page.captureScreenshot", format="png",
                        captureBeyondViewport=full)
        data = base64.b64decode(out.get("data") or "")
        if not data:
            raise CDPError("截图返回空数据")
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        return str(target)

    def close(self) -> None:
        try:
            self.browser.call("Target.closeTarget", targetId=self.target_id, timeout=5)
        except Exception:                       # noqa: BLE001
            pass


def probe(url: str, exe: str = "", headless: bool = True) -> dict:
    """最小自检：能不能打开、有没有报错、标题是什么。给「环境坏了」留一条快路。"""
    with Browser.launch(exe=exe, headless=headless) as browser:
        page = browser.new_page()
        page.goto(url)
        return {
            "title": page.eval("document.title"),
            "url": page.eval("location.href"),
            "errors": list(browser.console_errors),
            "exceptions": list(browser.exceptions),
        }


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="CDP 自检：打开一个地址，报标题与报错")
    parser.add_argument("url")
    parser.add_argument("--exe", default="")
    parser.add_argument("--headed", action="store_true")
    args = parser.parse_args()
    print(json.dumps(probe(args.url, args.exe, headless=not args.headed),
                     ensure_ascii=False, indent=2))
