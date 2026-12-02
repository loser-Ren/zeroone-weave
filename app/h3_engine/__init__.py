# -*- coding: utf-8 -*-
"""H3 专用引擎：把「参考槽 / 接续帧 / 口型 / 种子 / 帧网格」这些专属语义收进后端。

对外只有一个窄接口（其余细节画布不需要知道）：

    POST /api/gen/tasks
    { "model_id": "h3/wf13-lossless", "prompt": "...",
      "params": {"duration_seconds": 5, "aspect_ratio": "16:9 (Widescreen)"},
      "refs": {"images": [{"url": "/assets/input/a.png"}],
               "audios": [{"name": "voice.wav"}],
               "context_video": {"url": "/assets/output/prev.mp4"}},
      "snapshot": {"canvas_id": "...", "node_id": "..."} }

引擎产出仍是「一份最终 workflow + 节点补丁」，交给同一条任务队列执行；
旧前端（h3-canvas.js）继续走 `/api/canvas-comfy-tasks` 的 inline params，两条通道共用
`workflows.build_workflow` 与契约编译，出图结果一致。

边界：契约校验（locked/standard/custom）在 `workflow_spec` 里，不在这里重写；
这里只做三件事——参数归一化、参考素材变 ComfyUI 文件名、能力位校验。
"""
from __future__ import annotations

from .build import EngineError, build, describe

__all__ = ["EngineError", "build", "describe"]
