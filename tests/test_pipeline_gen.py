# -*- coding: utf-8 -*-
"""生成类执行器（`pipeline_runners.run_generate`）。

图像 / 视频步骤是整条流水线唯一花钱的地方，也是最容易「看起来在跑、其实没跑」的地方。
这里用假的任务队列逐条钉住：

* 没选模型要在**提交之前**拦住 —— 提交了才发现没模型，用户看到的是排队失败；
* 进度要**节流**：一条视频十分钟，每 0.7 秒记一行「执行中」就是几千行噪音；
* 取消要**真的撤单**：只置内存标记，钱还在烧；
* 产物为空要报错，不能当成功返回一个空列表 —— 下游拿到空上游会开始自己编。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

if not os.environ.get("SIMPLE_HOME"):
    os.environ["SIMPLE_HOME"] = tempfile.mkdtemp(prefix="libtvs-gen-")

from app import pipeline_runners as pru  # noqa: E402
from app import pipeline_runs as pr  # noqa: E402

RID = "run_gen000111222333"


def _step(**kw) -> dict:
    row = {"id": "s2", "name": "出图", "kind": "image", "skill": "", "provider": "",
           "model": "", "params": {}, "artifacts": None}
    row.update(kw)
    return row


def _run(steps: list[dict]) -> dict:
    return {"id": RID, "source": "", "steps": steps}


def _trace() -> list[dict]:
    path = pr.trace_path(RID)
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


class GenBase(unittest.TestCase):
    def setUp(self):
        pr.root().mkdir(parents=True, exist_ok=True)
        for p in (pr.trace_path(RID), pr.path_of(RID)):
            if p.is_file():
                p.unlink()
        pr._CANCEL.discard(RID)
        pr._TRACE_FULL.discard(RID)
        # 让等待循环快到毫秒级：真实节奏是 0.7 秒一次，测试不必陪着等。
        self._patch = mock.patch.multiple(pru, GEN_POLL=0.001, GEN_TIMEOUT=5)
        self._patch.start()

    def tearDown(self):
        self._patch.stop()
        pr._CANCEL.discard(RID)
        for p in (pr.trace_path(RID), pr.path_of(RID)):
            if p.is_file():
                p.unlink()

    def fake_tasks(self, seq: list[dict]):
        """按顺序返回状态快照，最后一个一直返回（模拟「还没跑完」）。"""
        box = {"i": 0}

        def get(_tid):
            row = seq[min(box["i"], len(seq) - 1)]
            box["i"] += 1
            return dict(row, id="task_1")
        return get

    def lines(self) -> list[str]:
        return [r["text"] for r in _trace() if r.get("kind") == "stage"]


class GuardTests(GenBase):
    def test_missing_model_is_blocked_before_submit(self):
        called = []
        with mock.patch.object(pru.gen_api, "submit", side_effect=lambda p: called.append(p) or {}):
            with self.assertRaises(pr.PipelineError) as ctx:
                pru.run_generate(_step(), _run([_step()]))
        self.assertIn("模型", str(ctx.exception))
        self.assertEqual(called, [], "没模型还提交了：用户会看到排队失败而不是「去选一个」")

    def test_missing_prompt_is_a_clear_error(self):
        with mock.patch.object(pru.gen_api, "submit") as submit:
            with self.assertRaises(pr.PipelineError) as ctx:
                pru.run_generate(_step(params={"model_id": "m1"}), _run([_step()]))
        self.assertIn("提示词", str(ctx.exception))
        submit.assert_not_called()

    def test_prompt_comes_from_nearest_upstream(self):
        up = _step(id="s1", kind="text", artifacts={"text": "雨夜，站台上只有她一个人。"})
        run = _run([up, _step(id="s2", params={"model_id": "m1"})])
        seen = {}

        def submit(payload):
            seen.update(payload)
            raise RuntimeError("停在这里就够了")
        with mock.patch.object(pru.gen_api, "submit", side_effect=submit):
            with self.assertRaises(pr.PipelineError):
                pru.run_generate(run["steps"][1], run)
        self.assertIn("站台上只有她", seen.get("prompt", ""),
                      "上游正文没进提示词，这一步出的是空景")


class HappyPathTests(GenBase):
    def test_succeeded_returns_urls_and_logs_progress(self):
        seq = [
            {"status": "queued", "progress": {"queue_position": 3}},
            {"status": "running", "progress": {"percent": 0.4, "step": 4, "total": 10}},
            {"status": "succeeded", "result": {"items": [
                {"url": "/media/a.png", "kind": "image", "name": "a.png"},
                {"url": "/media/b.png", "kind": "image", "name": "b.png"},
            ]}},
        ]
        step = _step(params={"model_id": "m1", "prompt": "一个雨夜"})
        with mock.patch.object(pru.gen_api, "submit", return_value={"id": "task_1"}), \
                mock.patch.object(pru.tasks, "get", side_effect=self.fake_tasks(seq)):
            out = pru.run_generate(step, _run([step]))

        self.assertEqual(out["count"], 2)
        self.assertEqual(out["urls"], ["/media/a.png", "/media/b.png"])
        self.assertEqual(out["task_id"], "task_1")
        self.assertEqual(out["model_id"], "m1")
        self.assertEqual(out["items"][0]["kind"], "image")
        lines = self.lines()
        self.assertTrue(any("队列" in x or "排队" in x for x in lines), lines)
        self.assertTrue(any("出片" in x for x in lines), lines)

    def test_empty_result_is_an_error(self):
        seq = [{"status": "succeeded", "result": {"items": []}}]
        step = _step(params={"model_id": "m1", "prompt": "p"})
        with mock.patch.object(pru.gen_api, "submit", return_value={"id": "task_1"}), \
                mock.patch.object(pru.tasks, "get", side_effect=self.fake_tasks(seq)):
            with self.assertRaises(pr.PipelineError) as ctx:
                pru.run_generate(step, _run([step]))
        self.assertIn("没有拿到产物", str(ctx.exception))

    def test_failed_task_reports_reason(self):
        seq = [{"status": "failed", "error": "显存不足"}]
        step = _step(params={"model_id": "m1", "prompt": "p"})
        with mock.patch.object(pru.gen_api, "submit", return_value={"id": "task_1"}), \
                mock.patch.object(pru.tasks, "get", side_effect=self.fake_tasks(seq)):
            with self.assertRaises(pr.PipelineError) as ctx:
                pru.run_generate(step, _run([step]))
        self.assertIn("显存不足", str(ctx.exception))
        self.assertTrue(any("显存不足" == r["text"] for r in _trace() if r["kind"] == "error"))


class ThrottleTests(GenBase):
    def test_repeated_progress_is_not_flooded(self):
        """同样的「执行中」刷十遍，过程流里只能留一条。

        不节流的话，一条十分钟的视频会往 trace 里灌几千行，
        面板滚动条一直在动、用户反而看不清到底跑到哪了。
        """
        seq = [{"status": "running", "progress": {"percent": 0.1}}] * 12
        seq.append({"status": "succeeded", "result": {"items": [{"url": "/m/x.png"}]}})
        step = _step(params={"model_id": "m1", "prompt": "p"})
        with mock.patch.object(pru.gen_api, "submit", return_value={"id": "task_1"}), \
                mock.patch.object(pru.tasks, "get", side_effect=self.fake_tasks(seq)):
            pru.run_generate(step, _run([step]))
        same = [x for x in self.lines() if x == "执行中"]
        self.assertLessEqual(len(same), 2, f"进度刷屏了：{len(same)} 行「执行中」")


class CancelTests(GenBase):
    def test_cancel_really_cancels_the_generation(self):
        """面板上点取消 -> 必须把下游生成任务一起撤掉。"""
        pr._CANCEL.add(RID)
        cancelled = []
        step = _step(params={"model_id": "m1", "prompt": "p"})
        with mock.patch.object(pru.gen_api, "submit", return_value={"id": "task_1"}), \
                mock.patch.object(pru.tasks, "get", return_value={"status": "running"}), \
                mock.patch.object(pru.tasks, "cancel", side_effect=lambda t: cancelled.append(t)):
            with self.assertRaises(pr.PipelineError) as ctx:
                pru.run_generate(step, _run([step]))
        self.assertIn("取消", str(ctx.exception))
        self.assertEqual(cancelled, ["task_1"], "只记了个标记，钱还在烧")


class TimeoutTests(GenBase):
    def test_timeout_cancels_and_says_why(self):
        with mock.patch.multiple(pru, GEN_POLL=0.001, GEN_TIMEOUT=0.02):
            step = _step(params={"model_id": "m1", "prompt": "p"})
            cancelled = []
            with mock.patch.object(pru.gen_api, "submit", return_value={"id": "task_1"}), \
                    mock.patch.object(pru.tasks, "get", return_value={"status": "running"}), \
                    mock.patch.object(pru.tasks, "cancel", side_effect=lambda t: cancelled.append(t)):
                with self.assertRaises(pr.PipelineError) as ctx:
                    pru.run_generate(step, _run([step]))
        self.assertIn("超时", str(ctx.exception))
        self.assertEqual(cancelled, ["task_1"], "超时把下游任务留在了队列里")


class RegisterTests(unittest.TestCase):
    def test_generate_kinds_registered(self):
        saved = dict(pr.RUNNERS)
        try:
            pr.RUNNERS.clear()
            pru.install()
            self.assertEqual(pr.registered_kinds(), ["image", "text", "video"])
        finally:
            pr.RUNNERS.clear()
            pr.RUNNERS.update(saved)


if __name__ == "__main__":
    unittest.main()
