# -*- coding: utf-8 -*-
"""CDP 直连截图 / 布局体检：只用标准库，不需要 playwright。

为什么另写一份
--------------
`ui_shot.py` 依赖 playwright，而本仓库的 .venv 按约定不装 playwright，只靠
UI_SHOT_PY 指向别人的解释器。那条路要求「机器上恰好有个装好 playwright 的
python」，换台机器就断。

浏览器本身就已经会讲 CDP（`--remote-debugging-port`）。绕开 playwright，
用标准库起一个最小 WebSocket 客户端，就能拿到同样的东西：
  - 截图（视口 / 整页 / 单元素）
  - 布局体检（复用 probe_layout.js，只报「存在但没画出来」「越界」「裁字」）
  - 控制台报错与未捕获异常
  - 任意 JS 探针

代价（都实测过）
----------------
  - 没有 networkidle：只能 sleep + 轮询表达式，所以默认给 --wait-fn
  - 没有真实输入事件：--click/--fill 走 DOM，不触发 hover / 键盘序列
  - devicePixelRatio 要靠 Emulation.setDeviceMetricsOverride 自己设

用法
----
    python scripts/cdp_shot.py --url http://127.0.0.1:3200/model-providers ^
        --check --out "%LOCALAPPDATA%\\libtvs-shots\\mp.png"

    # 接管已经开着调试端口的浏览器（可复用登录态）
    python scripts/cdp_shot.py --cdp 9222 --url http://127.0.0.1:3200/tasks --check

退出码：0 通过，2 体检有问题，3 起不来浏览器 / 连不上。
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

HERE = Path(__file__).resolve().parent
PROBE_LAYOUT = (HERE.parent / ".codebuddy" / "skills" / "ui-visual-verify"
                / "scripts" / "probe_layout.js")


class CDPError(RuntimeError):
    pass


# --------------------------------------------------------------------------
# 最小 WebSocket 客户端（RFC 6455 里 CDP 用到的那一小块）
# --------------------------------------------------------------------------
class WS:
    """客户端侧：发出的每一帧必须加掩码，收到的帧不带掩码。

    只做文本帧 + 分片重组 + ping/pong。CDP 不会压缩帧（Chrome 侧默认不开
    permessage-deflate），所以不需要实现扩展协商。
    """

    def __init__(self, url: str, timeout: float = 20.0):
        u = urlparse(url)
        if u.scheme != "ws":
            raise CDPError("只支持 ws:// 端点：" + url)
        host, port = u.hostname or "127.0.0.1", u.port or 80
        self.sock = socket.create_connection((host, port), timeout=timeout)
        self.sock.settimeout(timeout)
        self._buf = b""
        key = base64.b64encode(os.urandom(16)).decode()
        req = (
            "GET %s HTTP/1.1\r\n"
            "Host: %s:%d\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            "Sec-WebSocket-Key: %s\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
            % (u.path or "/", host, port, key)
        )
        self.sock.sendall(req.encode())
        head = self._read_until(b"\r\n\r\n")
        status = head.split(b"\r\n", 1)[0].decode("latin-1")
        if "101" not in status:
            raise CDPError("WebSocket 握手失败：" + status)
        expect = base64.b64encode(hashlib.sha1(
            (key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
        if expect.lower() not in head.decode("latin-1").lower():
            raise CDPError("Sec-WebSocket-Accept 不匹配，端点可能不是 CDP")

    def _read_until(self, token: bytes) -> bytes:
        while token not in self._buf:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise CDPError("握手期间连接被关闭")
            self._buf += chunk
        head, _, self._buf = self._buf.partition(token)
        return head + token

    def _read_exact(self, n: int) -> bytes:
        while len(self._buf) < n:
            chunk = self.sock.recv(max(65536, n - len(self._buf)))
            if not chunk:
                raise CDPError("连接被关闭（期望 %d 字节）" % n)
            self._buf += chunk
        out, self._buf = self._buf[:n], self._buf[n:]
        return out

    def send_text(self, text: str) -> None:
        payload = text.encode("utf-8")
        n = len(payload)
        header = bytearray([0x81])
        if n < 126:
            header.append(0x80 | n)
        elif n <= 0xFFFF:
            header.append(0x80 | 126)
            header += struct.pack("!H", n)
        else:
            header.append(0x80 | 127)
            header += struct.pack("!Q", n)
        mask = os.urandom(4)
        header += mask
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(bytes(header) + masked)

    def _send_control(self, opcode: int, payload: bytes = b"") -> None:
        header = bytearray([0x80 | opcode])
        mask = os.urandom(4)
        header.append(0x80 | len(payload))
        header += mask
        self.sock.sendall(bytes(header) + bytes(b ^ mask[i % 4]
                                              for i, b in enumerate(payload)))

    def recv_text(self) -> str:
        chunks: list[bytes] = []
        while True:
            b0, b1 = self._read_exact(2)
            fin = b0 & 0x80
            opcode = b0 & 0x0F
            masked = b1 & 0x80
            length = b1 & 0x7F
            if length == 126:
                length = struct.unpack("!H", self._read_exact(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", self._read_exact(8))[0]
            mask = self._read_exact(4) if masked else b""
            data = self._read_exact(length) if length else b""
            if masked:
                data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
            if opcode == 0x8:  # close
                raise CDPError("对端关闭了 WebSocket")
            if opcode == 0x9:  # ping
                self._send_control(0xA, data)
                continue
            if opcode == 0xA:  # pong
                continue
            chunks.append(data)
            if fin:
                return b"".join(chunks).decode("utf-8", "replace")

    def close(self) -> None:
        try:
            self._send_control(0x8)
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass


# --------------------------------------------------------------------------
# CDP 调用层
# --------------------------------------------------------------------------
class CDP:
    def __init__(self, ws: WS):
        self.ws = ws
        self._id = 0
        self.events: list[dict] = []

    def call(self, method: str, params: dict | None = None,
             session: str = "", timeout: float = 30.0) -> dict:
        self._id += 1
        mid = self._id
        msg = {"id": mid, "method": method, "params": params or {}}
        if session:
            msg["sessionId"] = session
        self.ws.send_text(json.dumps(msg))
        deadline = time.time() + timeout
        while True:
            left = deadline - time.time()
            if left <= 0:
                raise CDPError("等 %s 超时（%.0fs）" % (method, timeout))
            self.ws.sock.settimeout(max(0.5, left))
            try:
                raw = self.ws.recv_text()
            except socket.timeout:
                continue
            data = json.loads(raw)
            if data.get("id") == mid:
                if "error" in data:
                    err = data["error"]
                    raise CDPError("%s 失败：%s" % (method, err.get("message", err)))
                return data.get("result") or {}
            self.events.append(data)
            if len(self.events) > 800:
                del self.events[:200]

    # ---- 便捷封装 ---------------------------------------------------------
    def evaluate(self, expr: str, session: str, await_promise: bool = False,
                 timeout: float = 30.0):
        r = self.call("Runtime.evaluate", {
            "expression": expr,
            "returnByValue": True,
            "awaitPromise": await_promise,
        }, session=session, timeout=timeout)
        if r.get("exceptionDetails"):
            det = r["exceptionDetails"]
            desc = (det.get("exception") or {}).get("description") or det.get("text")
            raise CDPError("JS 抛错：" + str(desc)[:400])
        return (r.get("result") or {}).get("value")

    def wait_until(self, expr: str, session: str, timeout: float = 15.0) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                if self.evaluate("Boolean(%s)" % expr, session):
                    return True
            except CDPError:
                pass
            time.sleep(0.15)
        return False


# --------------------------------------------------------------------------
# 浏览器进程
# --------------------------------------------------------------------------
def chromium_exe() -> str:
    """复用本机 ms-playwright 缓存里的 chromium；没有就用系统 Chrome/Edge。"""
    env = (os.environ.get("CDP_CHROME") or "").strip()
    if env and Path(env).is_file():
        return env
    local = Path(os.environ.get("LOCALAPPDATA") or "")
    for pat in ("ms-playwright/chromium-*/chrome-win64/chrome.exe",
                "ms-playwright/chromium-*/*/chrome.exe"):
        hits = sorted(local.glob(pat))
        if hits:
            return str(hits[-1])
    for p in (r"C:\Program Files\Google\Chrome\Application\chrome.exe",
              r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"):
        if Path(p).is_file():
            return p
    return ""


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def http_json(port: int, path: str, timeout: float = 3.0) -> dict:
    """读调试端点的 JSON。系统代理会截走 127.0.0.1，所以显式清空 ProxyHandler。"""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open("http://127.0.0.1:%d%s" % (port, path), timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except OSError as exc:
        # 端口没人听 / 被防火墙挡。交给上层当「连不上」处理，不要抛调用栈。
        raise CDPError("连不上调试端口 %d（%s）" % (port, exc)) from exc
    except ValueError as exc:
        raise CDPError("调试端口 %d 返回的不是 JSON" % port) from exc


def launch_browser(exe: str, width: int, height: int) -> tuple[subprocess.Popen, int, Path]:
    """起一个独立的 headless 实例，返回 (进程, 调试端口, 用户目录)。

    用户目录必须独立：复用默认 profile 会顶掉用户已经开着的浏览器。
    """
    port = free_port()
    profile = Path(tempfile.mkdtemp(prefix="cdp-profile-"))
    args = [
        exe,
        "--headless=new",
        "--remote-debugging-port=%d" % port,
        "--user-data-dir=%s" % profile,
        "--window-size=%d,%d" % (width, height),
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-extensions",
        "--disable-background-networking",
        "--hide-scrollbars",
        "--no-proxy-server",   # 系统代理会截走 127.0.0.1
        "--no-sandbox",
        "about:blank",
    ]
    log = open(profile / "browser.log", "wb")
    proc = subprocess.Popen(args, stdout=log, stderr=subprocess.STDOUT,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    deadline = time.time() + 25
    while time.time() < deadline:
        if proc.poll() is not None:
            raise CDPError("浏览器退出（code=%s），日志：%s"
                           % (proc.returncode, profile / "browser.log"))
        try:
            http_json(port, "/json/version", timeout=1.5)
            return proc, port, profile
        except (OSError, CDPError):
            time.sleep(0.25)
    raise CDPError("25s 内没等到调试端口 %d" % port)


def browser_ws(port: int) -> str:
    info = http_json(port, "/json/version")
    url = info.get("webSocketDebuggerUrl") or ""
    if not url:
        raise CDPError("调试端点没给 webSocketDebuggerUrl")
    return url


# --------------------------------------------------------------------------
def collect_console(events: list[dict]) -> dict:
    errors, warnings = [], []
    for ev in events:
        m = ev.get("method")
        p = ev.get("params") or {}
        if m == "Runtime.exceptionThrown":
            det = p.get("exceptionDetails") or {}
            text = ((det.get("exception") or {}).get("description")
                    or det.get("text") or "")
            errors.append(text.splitlines()[0][:300])
        elif m == "Runtime.consoleAPICalled":
            if p.get("type") not in ("error", "warning", "assert"):
                continue
            parts = []
            for a in p.get("args") or []:
                v = a.get("value")
                parts.append(str(v) if v is not None else str(a.get("description") or ""))
            line = " ".join(parts).strip()[:300]
            (errors if p.get("type") != "warning" else warnings).append(line)
        elif m == "Log.entryAdded":
            e = p.get("entry") or {}
            if e.get("level") == "error":
                errors.append("[" + str(e.get("source")) + "] " + str(e.get("text"))[:300])
    dedup = lambda seq: list(dict.fromkeys(x for x in seq if x))  # noqa: E731
    return {"errors": dedup(errors)[:40], "warnings": dedup(warnings)[:20]}


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="CDP 直连截图 + 布局体检（无 playwright）")
    ap.add_argument("--url", required=True)
    ap.add_argument("--out", default="")
    ap.add_argument("--width", type=int, default=1680)
    ap.add_argument("--height", type=int, default=1000)
    ap.add_argument("--scale", type=float, default=2.0)
    ap.add_argument("--wait", default="", help="等这个选择器出现")
    ap.add_argument("--wait-fn", default="", help="等这个 JS 表达式为真")
    ap.add_argument("--click", action="append", default=[])
    ap.add_argument("--fill", action="append", default=[], help='选择器=值')
    ap.add_argument("--js", default="", help="注入一段脚本文件")
    ap.add_argument("--probe", default="", help="跑 JS 文件并把返回值打成 JSON")
    ap.add_argument("--flow-timeout", type=float, default=40.0,
                    help="flow 脚本最长等多久（真实生成要几分钟时调大）")
    ap.add_argument("--flow", default="",
                    help="跑一段 async 交互脚本（可 await），返回值打成 JSON；"
                         "用来走「点开表单 → 填 → 提交 → 等列表刷新」这种多步流程")
    ap.add_argument("--full", action="store_true")
    ap.add_argument("--shot-el", default="", help="只截这个元素")
    ap.add_argument("--check", action="store_true", help="跑 probe_layout.js 体检")
    ap.add_argument("--strict", action="store_true", help="省略号截断也算问题")
    ap.add_argument("--overlap", default="")
    ap.add_argument("--ignore", action="append", default=[],
                    help="体检时放过这些选择器（画布平移面等本来就超出视口的容器），可重复")
    ap.add_argument("--sleep", type=int, default=500)
    ap.add_argument("--cdp", default="", help="接管已开调试端口的浏览器：端口/URL/ws")
    ap.add_argument("--chrome", default="")
    ap.add_argument("--json", default="")
    ap.add_argument("--keep", action="store_true", help="结束后不关浏览器（调试用）")
    args = ap.parse_args(argv)

    summary: dict = {"url": args.url, "mode": "attach" if args.cdp else "launch"}
    proc = None
    profile = None
    ws = None
    try:
        # 1. 拿到浏览器级 ws 地址
        if args.cdp:
            target = args.cdp
            if target.startswith(("ws://", "wss://")):
                ws_url = target
            else:
                if "//" not in target:
                    target = ("http://127.0.0.1:" + target) if target.isdigit() \
                        else ("http://" + target)
                u = urlparse(target)
                ws_url = browser_ws(u.port or 9222)
        else:
            exe = args.chrome or chromium_exe()
            if not exe:
                print("找不到 chromium / Chrome / Edge，设 CDP_CHROME 指向可执行文件",
                      file=sys.stderr)
                return 3
            summary["chrome"] = exe
            proc, port, profile = launch_browser(exe, args.width, args.height)
            summary["port"] = port
            ws_url = browser_ws(port)
        summary["endpoint"] = ws_url

        ws = WS(ws_url, timeout=30)
        cdp = CDP(ws)

        # 2. 新开一个页面并 attach（flatten 之后事件都带 sessionId）
        tid = cdp.call("Target.createTarget", {"url": "about:blank"})["targetId"]
        sess = cdp.call("Target.attachToTarget",
                        {"targetId": tid, "flatten": True})["sessionId"]
        for domain in ("Page.enable", "Runtime.enable", "Log.enable"):
            cdp.call(domain, {}, session=sess)

        # 3. 视口与 DPR（CDP 自己设，不依赖 playwright）
        cdp.call("Emulation.setDeviceMetricsOverride", {
            "width": args.width, "height": args.height,
            "deviceScaleFactor": args.scale, "mobile": False,
        }, session=sess)

        # 4. 导航
        nav = cdp.call("Page.navigate", {"url": args.url}, session=sess)
        if nav.get("errorText"):
            raise CDPError("导航失败：" + nav["errorText"])
        cdp.wait_until("document.readyState === 'complete'", sess, timeout=25)
        if args.wait:
            ok = cdp.wait_until(
                "document.querySelector(%s)" % json.dumps(args.wait), sess, timeout=20)
            summary["wait_selector"] = "ok" if ok else "timeout"
        if args.wait_fn:
            ok = cdp.wait_until(args.wait_fn, sess, timeout=20)
            summary["wait_fn"] = "ok" if ok else "timeout"
        if args.js:
            cdp.evaluate(Path(args.js).read_text(encoding="utf-8"), sess)
        for item in args.fill:
            sel, _, value = item.partition("=")
            cdp.evaluate(
                "(function(){const e=document.querySelector(%s);if(!e)return false;"
                "e.focus();e.value=%s;e.dispatchEvent(new Event('input',{bubbles:true}));"
                "e.dispatchEvent(new Event('change',{bubbles:true}));return true;})()"
                % (json.dumps(sel), json.dumps(value)), sess)
            time.sleep(0.12)
        for sel in args.click:
            hit = cdp.evaluate(
                "(function(){const e=document.querySelector(%s);if(!e)return 'missing';"
                "e.scrollIntoView({block:'center'});e.click();return 'ok';})()"
                % json.dumps(sel), sess)
            summary.setdefault("clicks", []).append({sel: hit})
            time.sleep(0.22)
        time.sleep(args.sleep / 1000.0)

        # 5. 探针
        if args.flow:
            result = cdp.evaluate(Path(args.flow).read_text(encoding="utf-8"), sess,
                                  await_promise=True, timeout=args.flow_timeout)
            summary["flow"] = result
            print(json.dumps(result, ensure_ascii=False, indent=1))

        if args.probe:
            result = cdp.evaluate(Path(args.probe).read_text(encoding="utf-8"), sess)
            print(json.dumps(result, ensure_ascii=False, indent=1))

        if args.check:
            if not PROBE_LAYOUT.is_file():
                raise CDPError("缺少探针：" + str(PROBE_LAYOUT))
            js = PROBE_LAYOUT.read_text(encoding="utf-8")
            report = cdp.evaluate("(%s)(%s)" % (js, json.dumps(
                {"overlap": args.overlap, "minSize": 2,
                 "ignore": args.ignore})), sess)
            summary["check"] = report
            problems = report.get("problems") or []
            soft = report.get("ellipsis") or []
            print("[check] %d 项问题（扫描 %s 个元素）"
                  % (len(problems), report.get("scanned")))
            for item in problems[:40]:
                print("  - %s %s %s" % (item.get("kind"), item.get("el"),
                                        item.get("detail")))
            if soft:
                print("[check] %d 处省略号截断（默认视为有意；--strict 才算问题）"
                      % len(soft))
                if args.strict:
                    problems = problems + [dict(x, kind="ellipsis") for x in soft]
                    summary["check"]["problems"] = problems

        # 6. 截图
        if args.out:
            out = Path(args.out)
            out.parent.mkdir(parents=True, exist_ok=True)
            params = {"format": "png"}
            if args.shot_el:
                box = cdp.evaluate(
                    "(function(){const e=document.querySelector(%s);if(!e)return null;"
                    "const r=e.getBoundingClientRect();return {x:r.x,y:r.y,w:r.width,h:r.height};})()"
                    % json.dumps(args.shot_el), sess)
                if not box:
                    raise CDPError("截不到元素（不存在）：" + args.shot_el)
                params["clip"] = {"x": box["x"], "y": box["y"],
                                  "width": box["w"], "height": box["h"], "scale": 1}
                params["captureBeyondViewport"] = True
                summary["shot_box"] = [round(box["x"], 1), round(box["y"], 1),
                                       round(box["w"], 1), round(box["h"], 1)]
            elif args.full:
                m = cdp.call("Page.getLayoutMetrics", {}, session=sess)
                cs = m.get("cssContentSize") or m.get("contentSize") or {}
                h = min(float(cs.get("height") or args.height), 12000)
                params["clip"] = {"x": 0, "y": 0,
                                  "width": float(cs.get("width") or args.width),
                                  "height": h, "scale": 1}
                params["captureBeyondViewport"] = True
                summary["full_height"] = h
            shot = cdp.call("Page.captureScreenshot", params, session=sess, timeout=60)
            out.write_bytes(base64.b64decode(shot["data"]))
            summary["shot"] = str(out)
            try:
                rel = out.resolve().relative_to(HERE.parent)
                print("[warn] 截图落在仓库内（%s），开源检查会记 P1，建议放 "
                      "%%LOCALAPPDATA%%\\libtvs-shots" % rel, file=sys.stderr)
            except ValueError:
                pass
            print("shot:", out, out.stat().st_size, "bytes")

        # 7. 控制台与异常
        con = collect_console(cdp.events)
        summary["console"] = con
        if con["errors"]:
            print("[console] %d 条报错" % len(con["errors"]))
            for line in con["errors"][:12]:
                print("  ! " + line)
        else:
            print("[console] 无报错")

        summary["title"] = cdp.evaluate("document.title", sess)
        summary["ready"] = cdp.evaluate("document.readyState", sess)
    except CDPError as exc:
        print("[fail] " + str(exc), file=sys.stderr)
        summary["error"] = str(exc)
        if args.json:
            Path(args.json).parent.mkdir(parents=True, exist_ok=True)
            Path(args.json).write_text(json.dumps(summary, ensure_ascii=False, indent=1),
                                       encoding="utf-8")
        return 3
    finally:
        if ws:
            ws.close()
        if proc and not args.keep:
            proc.terminate()
            try:
                proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                proc.kill()
        if profile and not args.keep:
            shutil.rmtree(profile, ignore_errors=True)

    if args.json:
        Path(args.json).parent.mkdir(parents=True, exist_ok=True)
        Path(args.json).write_text(json.dumps(summary, ensure_ascii=False, indent=1),
                                   encoding="utf-8")

    if args.check and (summary.get("check") or {}).get("problems"):
        return 2
    if (summary.get("console") or {}).get("errors"):
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
