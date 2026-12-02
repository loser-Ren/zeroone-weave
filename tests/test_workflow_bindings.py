# -*- coding: utf-8 -*-
"""导入前就该发现的两类「静默失效」：提示词接在孤立节点上、模型占位符没映射。

背景（真实事故）：mj-krea 模板把 `prompt` 变到节点 1064，而 1064 没有任何下游；
真正的正向提示词在 1073 且被写进 `locked`。结果无论用户输入什么，出来的都是模板里
那句「帽檐下的休憩 / 咖啡店女孩」，任务状态还是 succeeded —— 这类问题只能在导入
时把话说在前面，跑起来之后看不出来。

运行：python tests/test_workflow_bindings.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

TEMP_ROOT = Path(tempfile.mkdtemp(prefix="wf_bind_"))
os.environ["SIMPLE_HOME"] = ""
os.environ["SIMPLE_DATA_DIR"] = str(TEMP_ROOT / "data")
os.environ["SIMPLE_CANVAS_DIR"] = str(TEMP_ROOT / "data" / "canvases")
os.environ["SIMPLE_ASSET_DIR"] = str(TEMP_ROOT / "assets")
os.environ["SIMPLE_LOG_DIR"] = str(TEMP_ROOT / "logs")

from app import workflow_import  # noqa: E402


def _graph() -> dict:
    """最小 API 图：采样器 ← 正向文本(1073)；1064 是没人引用的孤立提示词节点。"""
    return {
        "1": {"class_type": "LoadImage", "inputs": {"image": "a.png"}},
        "1064": {"class_type": "CR Prompt Text", "inputs": {"prompt": "孤立的那句"}},
        "1073": {"class_type": "CR Prompt Text", "inputs": {"prompt": "真正的提示词"}},
        "1067": {"class_type": "CLIPTextEncode", "inputs": {"text": ["1073", 0]}},
        "5": {"class_type": "KSampler", "inputs": {"positive": ["1067", 0],
                                                    "latent_image": ["1", 0]}},
    }


class OrphanPromptTest(unittest.TestCase):
    def test_prompt_on_orphan_node_is_reported(self):
        contract = {"standard": [{"var": "prompt", "node": "1064", "input": "prompt"}]}
        orphans = workflow_import._model_warnings(_graph(), contract)["orphans"]
        self.assertEqual(len(orphans), 1)
        self.assertIn("1064", orphans[0])

    def test_prompt_on_wired_node_is_quiet(self):
        contract = {"standard": [{"var": "prompt", "node": "1073", "input": "prompt"}]}
        self.assertEqual(workflow_import._model_warnings(_graph(), contract)["orphans"], [])

    def test_reference_prompt_is_not_confused_with_prompt(self):
        """`ref_prompt` 这类变量不该被当成主提示词：否则每条工作流都报警，报警就没人看了。"""
        contract = {"custom": [{"id": "ref_prompt", "node": "1064", "input": "prompt"}]}
        self.assertEqual(workflow_import._model_warnings(_graph(), contract)["orphans"], [])

    def test_preview_carries_orphan_warning(self):
        data = _graph()
        # preview 会反推契约：真实模板里 1073 才是正向，所以不该出现孤立告警
        report = workflow_import.preview(data, title="origin")
        self.assertIn("orphans", report["models"])
        self.assertEqual(report["models"]["orphans"], [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
