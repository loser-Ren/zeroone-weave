# -*- coding: utf-8 -*-
"""一个假的 ComfyUI（标准库 http.server），给测试用。

真机跑生成要装 ComfyUI + 模型，测试不可能依赖它；但「提交 → 轮询 → 下载 → 回填」
这段状态机是纯 HTTP 契约，用假服务能验到位。只实现真实流程会用到的六个端点，
行为固定、可预测：

  GET  /system_stats          → {}（在线探针）
  POST /upload/image          → {"name": <上传名>, "subfolder": ""}
  POST /prompt                → {"prompt_id": "fake-<n>"}
  GET  /history/<id>          → 一条成功记录 + 一个 out.png 产物
                                 （可用 state["history_outputs"] 覆盖成多类型产物，
                                   验图片/视频/音频/文本的分类落桶）
  GET  /view?filename=out.png → 1×1 PNG（state["view_names"] 可放行更多文件名）
  GET  /queue                 → 空队列
  POST /queue · /interrupt    → {"ok": True}

启动：`server = start()`；`server.url` 就是 SIMPLE_COMFY_URL；`server.stop()` 收尾。
"""
from __future__ import annotations

import io
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

PNG = (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06"
       b"\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01\x00\x00\x05\x00"
       b"\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82")


# 节点定义：导入器要按 object_info 的顺序对齐 UI 格式的 widgets_values，
# 所以这条 KSampler 的 input_order 与真实 ComfyUI 保持一致（seed 后面跟一个
# control_after_generate 值，转换时必须跳过它，否则后面的控件全部错位）。
OBJECT_INFO = {
    "UNETLoader": {"input": {"required": {"unet_name": [["fake.safetensors"]],
                                          "weight_dtype": [["default"]]}},
                   "input_order": {"required": ["unet_name", "weight_dtype"]}},
    "LoraLoader": {"input": {"required": {"lora_name": [["fake.safetensors"]],
                                          "strength_model": ["FLOAT", {"default": 1.0}],
                                          "strength_clip": ["FLOAT", {"default": 1.0}]}},
                   "input_order": {"required": ["lora_name", "strength_model", "strength_clip"]}},
    "PrimitiveStringMultiline": {"input": {"required": {"value": ["STRING", {"default": ""}]}},
                                 "input_order": {"required": ["value"]}},
    "SaveImage": {"input": {"required": {"images": ["IMAGE"],
                                         "filename_prefix": ["STRING", {"default": "ComfyUI"}]}},
                  "input_order": {"required": ["images", "filename_prefix"]},
                  "output_node": True},
    "KSampler": {"input": {"required": {
        "model": ["MODEL"],
        "seed": ["INT", {"default": 0, "min": 0, "max": 18446744073709551615,
                         "control_after_generate": True}],
        "steps": ["INT", {"default": 20, "min": 1, "max": 10000}],
        "cfg": ["FLOAT", {"default": 8.0, "min": 0.0, "max": 100.0}],
        "sampler_name": [["euler"]],
        "scheduler": [["normal"]],
        "positive": ["CONDITIONING"],
        "negative": ["CONDITIONING"],
        "latent_image": ["LATENT"],
        "denoise": ["FLOAT", {"default": 1.0, "min": 0.0, "max": 1.0}],
    }}, "input_order": {"required": ["model", "seed", "steps", "cfg", "sampler_name",
                                     "scheduler", "positive", "negative",
                                     "latent_image", "denoise"]}},
}


class _Handler(BaseHTTPRequestHandler):
    server_version = "FakeComfy/1.0"

    def log_message(self, *args):  # 静音
        return

    # ------------------------------ 工具 ------------------------------

    def _json(self, payload, status: int = 200):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self) -> bytes:
        length = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(length) if length else b""

    # ------------------------------ 路由 ------------------------------

    def do_GET(self) -> None:  # noqa: N802 - http.server 约定
        parsed = urlparse(self.path)
        state = self.server.state
        if parsed.path == "/system_stats":
            self._json({"system": {"os": "nt"}, "devices": []})
        elif parsed.path.startswith("/history/"):
            prompt_id = parsed.path.rsplit("/", 1)[-1]
            state["history_calls"] += 1
            if prompt_id not in state["prompts"]:
                self._json({})
                return
            outputs = state.get("history_outputs") or {"9": {"images": [
                {"filename": state["output_name"], "subfolder": "", "type": "output"}
            ]}}
            self._json({prompt_id: {
                "status": {"status_str": "success", "completed": True, "messages": []},
                "outputs": outputs,
            }})
        elif parsed.path == "/view":
            query = parse_qs(parsed.query)
            name = (query.get("filename") or [""])[0]
            if name not in (state.get("view_names") or [state["output_name"]]):
                self._json({"error": "not found"}, status=404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(PNG)))
            self.end_headers()
            self.wfile.write(PNG)
        elif parsed.path == "/queue":
            self._json({"queue_running": [], "queue_pending": []})
        elif parsed.path == "/object_info":
            self._json(OBJECT_INFO)
        else:
            self._json({"error": "not found"}, status=404)

    def do_HEAD(self) -> None:  # noqa: N802 - upload/ensure 用 HEAD /view 探测素材
        parsed = urlparse(self.path)
        state = self.server.state
        if parsed.path == "/view":
            name = (parse_qs(parsed.query).get("filename") or [""])[0]
            known = list(state.get("view_names") or [state["output_name"]]) + list(state.get("uploads") or [])
            self.send_response(200 if name in known else 404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(404)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_POST(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        state = self.server.state
        body = self._body()
        if parsed.path == "/upload/image":
            # multipart 里取 filename 就够了（假服务不解析内容）
            name = "upload.bin"
            marker = b'filename="'
            pos = body.find(marker)
            if pos >= 0:
                start = pos + len(marker)
                end = body.find(b'"', start)
                name = body[start:end].decode("utf-8", "ignore") or name
            state["uploads"].append(name)
            self._json({"name": name, "subfolder": "", "type": "input"})
        elif parsed.path == "/prompt":
            state["prompt_count"] += 1
            prompt_id = f"fake-{state['prompt_count']}"
            try:
                payload = json.loads(body.decode("utf-8") or "{}")
                state["prompts"][prompt_id] = payload.get("prompt") or {}
            except (ValueError, AttributeError):
                state["prompts"][prompt_id] = {}
            self._json({"prompt_id": prompt_id, "number": state["prompt_count"],
                        "node_errors": {}})
        elif parsed.path in ("/queue", "/interrupt"):
            self._json({"ok": True})
        else:
            self._json({"error": "not found"}, status=404)


class FakeComfy:
    def __init__(self) -> None:
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.httpd.state = {  # type: ignore[attr-defined]
            "prompts": {},
            "prompt_count": 0,
            "history_calls": 0,
            "uploads": [],
            "output_name": "fake_out.png",
            "history_outputs": None,
            "view_names": None,
        }
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    @property
    def port(self) -> int:
        return int(self.httpd.server_address[1])

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    @property
    def state(self) -> dict:
        return self.httpd.state  # type: ignore[attr-defined]

    def reset(self) -> None:
        state = self.state
        state["prompts"].clear()
        state["prompt_count"] = 0
        state["history_calls"] = 0
        state["uploads"].clear()
        state["history_outputs"] = None
        state["view_names"] = None

    def stop(self) -> None:
        try:
            self.httpd.shutdown()
            self.httpd.server_close()
        except OSError:
            pass


def start() -> FakeComfy:
    return FakeComfy()


def png_body() -> bytes:
    """假服务返回的 PNG（1×1），断言产物落地时可以用。"""
    return io.BytesIO(PNG).getvalue()
