# -*- coding: utf-8 -*-
"""最小 WebSocket 客户端（RFC 6455），只做本项目要用的那几件事。

为什么自己写：云端工作流的 `/task/create` 会返回**任务专属**的 `netWssUrl`，
产物地址就出现在这个通道的 `executed` 事件里。为了读一个 JSON 帧引第三方
依赖不划算，而且依赖装不上时整条链路会静默降级 —— 自己实现更可控。

支持：文本/二进制帧、分片拼接、ping/pong、优雅关闭、超时读。
不支持（也用不到）：扩展协商、压缩、客户端主动分片发送。
"""
from __future__ import annotations

import base64
import hashlib
import os
import socket
import ssl
import struct
import urllib.parse

_PING = 0x9
_PONG = 0xA
_TEXT = 0x1
_BINARY = 0x2
_CLOSE = 0x8


class WebSocketError(RuntimeError):
    """握手失败、连接断开等；调用方按「这条通道暂不可用」处理即可。"""


class WebSocketTimeout(WebSocketError):
    """读超时。不是故障：说明这一段时间没有事件，继续读就是。"""


class WebSocket:
    """阻塞式最小实现，够读大模型任务的事件流。"""

    def __init__(self, url: str, timeout: float = 10.0, headers: dict | None = None):
        self.url = url
        self.timeout = timeout
        self.headers = dict(headers or {})
        self.sock: socket.socket | None = None
        self._buf = b""
        self._closed = False
        self._connect()

    # ---------------------------------------------------------------- 握手
    def _connect(self) -> None:
        parsed = urllib.parse.urlsplit(self.url)
        scheme = (parsed.scheme or "wss").lower()
        if scheme not in ("ws", "wss"):
            raise WebSocketError(f"不支持的 WebSocket 协议：{scheme}")
        host = parsed.hostname or ""
        if not host:
            raise WebSocketError("WebSocket 地址缺少主机名")
        port = parsed.port or (443 if scheme == "wss" else 80)
        path = parsed.path or "/"
        if parsed.query:
            path += "?" + parsed.query

        raw = socket.create_connection((host, port), timeout=self.timeout)
        if scheme == "wss":
            ctx = ssl.create_default_context()
            raw = ctx.wrap_socket(raw, server_hostname=host)
        self.sock = raw

        key = base64.b64encode(os.urandom(16)).decode("ascii")
        host_header = host if parsed.port is None else f"{host}:{port}"
        lines = [
            f"GET {path} HTTP/1.1",
            f"Host: {host_header}",
            "Upgrade: websocket",
            "Connection: Upgrade",
            f"Sec-WebSocket-Key: {key}",
            "Sec-WebSocket-Version: 13",
            "User-Agent: Mozilla/5.0",
        ]
        for name, value in self.headers.items():
            lines.append(f"{name}: {value}")
        raw.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("latin-1"))

        head = b""
        while b"\r\n\r\n" not in head:
            chunk = raw.recv(4096)
            if not chunk:
                raise WebSocketError("握手期间连接被关闭")
            head += chunk
            if len(head) > 65536:
                raise WebSocketError("握手响应过大")
        header, _, rest = head.partition(b"\r\n\r\n")
        self._buf = rest
        status_line = header.split(b"\r\n", 1)[0].decode("latin-1", "ignore")
        if " 101" not in status_line:
            raise WebSocketError(f"握手被拒绝：{status_line[:120]}")
        expect = base64.b64encode(
            hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()
        ).decode("ascii")
        if expect.lower().encode() not in header.lower():
            raise WebSocketError("握手校验失败（Sec-WebSocket-Accept 不匹配）")

    # ------------------------------------------------------------ 帧收发
    def _send_frame(self, opcode: int, payload: bytes) -> None:
        if not self.sock:
            raise WebSocketError("连接已关闭")
        mask = os.urandom(4)
        length = len(payload)
        header = bytearray()
        header.append(0x80 | opcode)
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header += struct.pack(">H", length)
        else:
            header.append(0x80 | 127)
            header += struct.pack(">Q", length)
        header += mask
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(bytes(header) + masked)

    def _recv_exact(self, size: int) -> bytes:
        while len(self._buf) < size:
            try:
                chunk = self.sock.recv(max(4096, size - len(self._buf)))
            except socket.timeout as exc:
                raise WebSocketTimeout("读超时") from exc
            except OSError as exc:
                raise WebSocketError(f"连接中断：{type(exc).__name__}") from exc
            if not chunk:
                raise WebSocketError("连接被对端关闭")
            self._buf += chunk
        out, self._buf = self._buf[:size], self._buf[size:]
        return out

    def read(self) -> tuple[int, bytes] | None:
        """读一条完整消息。超时抛 WebSocketTimeout，关闭返回 None。"""
        chunks: list[bytes] = []
        first_opcode = None
        while True:
            head = self._recv_exact(2)
            fin = bool(head[0] & 0x80)
            opcode = head[0] & 0x0F
            masked = bool(head[1] & 0x80)
            length = head[1] & 0x7F
            if length == 126:
                length = struct.unpack(">H", self._recv_exact(2))[0]
            elif length == 127:
                length = struct.unpack(">Q", self._recv_exact(8))[0]
            mask = self._recv_exact(4) if masked else b""
            payload = self._recv_exact(length) if length else b""
            if mask:
                payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))

            if opcode == _PING:
                try:
                    self._send_frame(_PONG, payload)
                except OSError:
                    pass
                continue
            if opcode == _PONG:
                continue
            if opcode == _CLOSE:
                try:
                    self._send_frame(_CLOSE, payload[:2])
                except OSError:
                    pass
                self._closed = True
                return None
            if opcode in (_TEXT, _BINARY):
                first_opcode = opcode
            elif opcode == 0x0 and first_opcode is None:
                continue      # 孤立的续帧：丢掉
            chunks.append(payload)
            if fin:
                return first_opcode or _TEXT, b"".join(chunks)

    def send_text(self, text: str) -> None:
        self._send_frame(_TEXT, text.encode("utf-8"))

    def close(self) -> None:
        if self._closed or not self.sock:
            return
        self._closed = True
        try:
            self._send_frame(_CLOSE, b"\x03\xe8")
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False
