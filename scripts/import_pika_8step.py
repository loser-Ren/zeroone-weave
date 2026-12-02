# -*- coding: utf-8 -*-
"""把 ComfyUI 的「音频驱动 Pika」工作流导入为画布/应用页可用的模型。

用法（在项目根目录）：
    python scripts/import_pika_8step.py [--preview] [--src <UI 工作流 json>]

行为：
  1. 读 ComfyUI 导出的 UI 格式工作流（`nodes` + `links`），交 `/api/gen/workflows/import`；
     服务端 `app/workflow_ui.py` 会穿透 SetNode/GetNode 转成 API 图，再反推契约。
  2. 导入后模型 id 固定为 `custom/pika-8`，参数开放面 = libtv（prompt / aspect_ratio /
     megapixels / seed / c_lora_strength），素材槽 = 参考图 2 + 参考视频 1 + 参考音频 3。
  3. `--preview` 只探测不落盘，用来确认契约反推结果或排查模型缺失。

前置：3200 服务在跑；ComfyUI 8188 在跑（`models.checked` 要能对上模型下拉）。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

BASE = "http://127.0.0.1:3200"
# Comfy-Desktop 的位置各机器不同：从 LOCALAPPDATA 拼，别写死用户名。
DEFAULT_SRC = Path(
    os.getenv("PIKA_WORKFLOW")
    or (Path(os.environ.get("LOCALAPPDATA") or Path.home())
        / "Comfy-Desktop" / "ComfyUI-Installs" / "ComfyUI" / "ComfyUI"
        / "user" / "default" / "workflows" / "妲己大撒哔-音频驱动Pika.json")
)
MODEL_ID = "custom/pika-8"
TITLE = "音频驱动口型 · Pika 8步加速"


def post(path: str, payload: dict) -> dict:
    req = urllib.request.Request(
        BASE + path,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=180) as r:
            return json.load(r)
    except urllib.error.HTTPError as exc:
        raise SystemExit(f"HTTP {exc.code}: {exc.read().decode('utf-8', 'replace')[:1500]}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", default=DEFAULT_SRC, help="ComfyUI 导出的 UI 工作流 JSON")
    ap.add_argument("--preview", action="store_true", help="只探测契约，不落盘")
    args = ap.parse_args()

    src = Path(args.src)
    if not src.is_file():
        raise SystemExit(f"找不到工作流文件：{src}")
    workflow = json.loads(src.read_text(encoding="utf-8"))

    if args.preview:
        out = post("/api/gen/workflows/preview",
                   {"workflow": workflow, "title": TITLE, "profile": "libtv"})
        print(out.get("report", json.dumps(out, ensure_ascii=False, indent=1)))
        models = out.get("models") or {}
        print(f"\n模型检查：missing={models.get('missing')} unmapped={models.get('unmapped')}")
        return

    out = post("/api/gen/workflows/import", {
        "workflow": workflow,
        "model_id": MODEL_ID,
        "title": TITLE,
        "name": "音频驱动口型 Pika",
        "profile": "libtv",
        "tags": ["视频", "口型", "音频驱动", "人像"],
        "description": ("MiniMax H3 + Pika 8步 turbo LoRA。上传参考图与驱动音频，"
                        "女主口型跟随音频、男主沉默；输出 24fps 影视级短片。"),
        "overwrite": True,
    })
    model = out.get("model") or {}
    models = out.get("models") or {}
    print(f"导入完成：{model.get('id')}  {model.get('label')}")
    print(f"工作流：{model.get('workflow')}")
    print(f"契约：{model.get('contract')}")
    print(f"模型检查：checked={models.get('checked')} missing={models.get('missing')} "
          f"unmapped={models.get('unmapped')}")
    if not models.get("checked"):
        print("警告：object_info 未校验，先确认 ComfyUI 8188 在跑。", file=sys.stderr)


if __name__ == "__main__":
    main()
