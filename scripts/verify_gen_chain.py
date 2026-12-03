"""生成链路自检：本机 ComfyUI 契约 + 外部 REST 模型两条链路都真跑一遍。

不依赖 ComfyUI / 模型 / 云账号：
- 本机链路复用 tests/fake_comfy.py（标准库假服务）；
- 外部链路起一个本地 HTTP 服务，按 protocol-v2 返回一张 PNG 的 URL。

它验证的是「提交 → 排队 → 执行 → 产物落盘 → 任务可查」这条状态机，
不验证模型出图质量。真机出图仍需 ComfyUI + 模型或用户自己的 API Key。

用法：.venv/Scripts/python.exe scripts/verify_gen_chain.py
"""
from __future__ import annotations

import http.server
import json
import os
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT))

import fake_comfy  # noqa: E402
import test_e2e as e2e  # noqa: E402


def start_mock_api() -> tuple[http.server.ThreadingHTTPServer, int]:
    class Handler(http.server.BaseHTTPRequestHandler):
        server_version = "ChainCheck/1.0"

        def log_message(self, *args):  # 静音
            return

        def _json(self, payload: dict, status: int = 200) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self) -> None:  # noqa: N802
            size = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(size) or b"{}")
            assert isinstance(body.get("prompt"), str), "请求模板没把 prompt 发出去"
            port = self.server.server_address[1]
            self._json({"data": {"images": [
                {"url": f"http://127.0.0.1:{port}/out.png"}
            ]}, "usage": {"coins": 1}})

        def do_GET(self) -> None:  # noqa: N802
            if self.path.startswith("/out.png"):
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.send_header("Content-Length", str(len(fake_comfy.PNG)))
                self.end_headers()
                self.wfile.write(fake_comfy.PNG)
            else:
                self._json({"ok": True})

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, server.server_address[1]


def wait(task_id: str, timeout: float = 30.0) -> dict:
    end = time.time() + timeout
    last: dict = {}
    while time.time() < end:
        status, last = e2e.api("GET", f"/api/gen/tasks/{task_id}")
        assert status == 200, (status, last)
        if last.get("status") in ("succeeded", "failed", "cancelled"):
            return last
        time.sleep(0.2)
    raise AssertionError(f"任务超时：{last}")


def main() -> int:
    # 本地 mock 不需要真密钥，但注册接口要求 auth_env 指向的变量存在；
    # 必须在 start_server() 之前设置，后端才能继承到。
    os.environ.setdefault("ZOW_CHAINCHECK_KEY", "chaincheck-local-test")
    mock, port = start_mock_api()
    e2e.start_server()
    try:
        # 1) 本机 ComfyUI 契约链路（假服务）
        e2e.FAKE_COMFY.reset()
        status, out = e2e.api("POST", "/api/gen/tasks", {
            "model_id": e2e.FX_IMAGE,
            "prompt": "链路自检：海边逆光",
            "params": {"seed": 7},
        })
        assert status == 200, (status, out)
        task = wait(out["task_id"])
        assert task["status"] == "succeeded", task.get("error")
        images = (task.get("result") or {}).get("images") or []
        assert images and images[0].startswith("/assets/output/"), task["result"]
        assert e2e.request("GET", images[0])[0] == 200
        print(f"[ok] 本机 ComfyUI 链路：{e2e.FX_IMAGE} → {images[0]}")

        # 1b) 视频模板：prompt / duration / 参考图按契约落进 workflow
        e2e.FAKE_COMFY.reset()
        status, out = e2e.api("POST", "/api/gen/tasks", {
            "model_id": e2e.FX_VIDEO,
            "prompt": "链路自检：镜头缓缓推近",
            "params": {"duration_seconds": 5, "seed": 11},
            "refs": {"images": [{"name": "ref_a.png"}]},
        })
        assert status == 200, (status, out)
        task = wait(out["task_id"])
        assert task["status"] == "succeeded", task.get("error")
        workflow = list(e2e.FAKE_COMFY.state["prompts"].values())[-1]
        assert workflow["2"]["inputs"]["value"] == "链路自检：镜头缓缓推近"
        assert float(workflow["3"]["inputs"]["length"]) == 5.0
        assert any(n.get("class_type") == "LoadImage"
                   and n.get("inputs", {}).get("image") == "ref_a.png"
                   for n in workflow.values()), "参考图没进 workflow"
        print("[ok] 视频模板链路：prompt / 时长 / 参考图按契约落槽")

        # 2) 外部 REST 模型链路（本地 mock 云接口）
        provider = {"provider": {
            "id": "chaincheck", "label": "链路自检云",
            "base": f"http://127.0.0.1:{port}",
            "auth_env": "ZOW_CHAINCHECK_KEY",
            "auth_header": "Authorization", "auth_prefix": "Bearer ",
        }}
        status, out = e2e.api("POST", "/api/external-models", provider)
        assert status == 200 and out.get("ok"), (status, out)
        model = {"model": {
            "id": "chaincheck/mock-image", "provider": "chaincheck",
            "label": "链路自检 生图", "capability": "image", "billing": "credits",
            "endpoint": "/v1/images", "method": "POST",
            "request": {"prompt": "{{prompt}}"},
            "response": {"mode": "sync", "urls": "data.images[].url",
                         "usage_path": "usage.coins"},
        }}
        status, out = e2e.api("POST", "/api/external-models", model)
        assert status == 200 and out.get("ok"), (status, out)

        status, out = e2e.api("POST", "/api/gen/tasks", {
            "model_id": "chaincheck/mock-image", "prompt": "链路自检：云端返回图片"})
        assert status == 200, (status, out)
        task = wait(out["task_id"])
        assert task["status"] == "succeeded", task.get("error")
        result = task.get("result") or {}
        images = result.get("images") or []
        assert images and images[0].startswith("/assets/output/"), result
        assert e2e.request("GET", images[0])[0] == 200
        print(f"[ok] 外部 REST 链路：chaincheck/mock-image → {images[0]}")
        print(f"[ok] 运行时消耗回显：{result.get('usage')}")
        return 0
    finally:
        e2e.stop_server()
        mock.shutdown()
        mock.server_close()
        e2e.FAKE_COMFY.stop()


if __name__ == "__main__":
    raise SystemExit(main())
