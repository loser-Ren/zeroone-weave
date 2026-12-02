# -*- coding: utf-8 -*-
"""流水线执行状态机（app/pipeline_runs.py）。

这一层最容易出的错，都是「界面上说在跑，其实没在动」：

* 单步执行跑着跑着把后面的步骤也带上了——用户点「只跑这一步」，结果花了五步的钱；
* 确认点被跳过——闸开了但 worker 没停，一口气把二十个镜头全提交了；
* 重跑上游后下游仍显示「已完成」——用户以为成片还对，其实资产早换了；
* 服务重启后 run 永远卡在 running——没有任何线程在跑，但没人知道。

所以这里的断言全部围绕「停在哪儿」和「谁被它带着走」。
"""
from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

if not os.environ.get("SIMPLE_HOME"):
    os.environ["SIMPLE_HOME"] = tempfile.mkdtemp(prefix="libtvs-runs-")

from app import agent_pipelines as ap  # noqa: E402
from app import pipeline_runs as pr  # noqa: E402

PIPELINE_ID = "test-chain"
CANVAS = "cv_test"


def _steps(count: int = 3, gates: dict | None = None) -> list[dict]:
    rows = []
    for i in range(1, count + 1):
        sid = f"s{i}"
        row = {"id": sid, "name": f"第{i}步", "capability": "text"}
        if gates and sid in gates:
            row["gate"] = gates[sid]
        rows.append(row)
    return rows


def _wait(run_id: str, timeout: float = 8.0) -> dict:
    """等 run 停下来。worker 是线程，断言前必须先等它落定。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        run = pr.load(run_id)
        if run["status"] != "running":
            return run
        time.sleep(0.02)
    raise AssertionError(f"run 在 {timeout}s 内没有停下，仍在跑")


class Base(unittest.TestCase):
    def setUp(self):
        self.home = Path(os.environ["SIMPLE_HOME"])
        self.home.mkdir(parents=True, exist_ok=True)
        folder = pr.root()
        if folder.is_dir():
            for file in folder.glob("run_*.json"):
                file.unlink()
        self._saved_runners = dict(pr.RUNNERS)
        self.calls: list[str] = []

        def fake(step, run):
            self.calls.append(step["id"])
            return {"by": step["id"], "params": step.get("params") or {}}

        pr.register("text", fake)
        ap.reset()
        self._write_pipeline([])

    def tearDown(self):
        pr.RUNNERS.clear()
        pr.RUNNERS.update(self._saved_runners)
        pr._CANCEL.clear()

    def _write_pipeline(self, steps: list[dict]) -> None:
        if ap.path().is_file():
            ap.path().unlink()
        ap.reset()
        ap.upsert_pipeline({"id": PIPELINE_ID, "name": "测试链路",
                            "steps": steps or _steps()})

    def _create(self, count: int = 3, gates: dict | None = None) -> dict:
        self._write_pipeline(_steps(count, gates))
        return pr.create(PIPELINE_ID, CANVAS)


class CreateTests(Base):
    def test_requires_canvas(self):
        self._write_pipeline(_steps())
        with self.assertRaises(pr.PipelineError) as ctx:
            pr.create(PIPELINE_ID, "")
        self.assertEqual(ctx.exception.status, 400)
        self.assertIn("canvas_id", str(ctx.exception))

    def test_unknown_pipeline_is_404(self):
        with self.assertRaises(pr.PipelineError) as ctx:
            pr.create("nope", CANVAS)
        self.assertEqual(ctx.exception.status, 404)

    def test_snapshot_is_frozen(self):
        """建完之后改配置，不该影响这次执行的定义。"""
        run = self._create(3)
        self._write_pipeline(_steps(5))
        reloaded = pr.load(run["id"])
        self.assertEqual(len(reloaded["steps"]), 3)

    def test_disabled_steps_are_dropped(self):
        steps = _steps(3)
        steps[1]["enabled"] = False
        self._write_pipeline(steps)
        run = pr.create(PIPELINE_ID, CANVAS)
        self.assertEqual([s["id"] for s in run["steps"]], ["s1", "s3"])

    def test_all_disabled_rejected(self):
        steps = _steps(2)
        for row in steps:
            row["enabled"] = False
        self._write_pipeline(steps)
        with self.assertRaises(pr.PipelineError):
            pr.create(PIPELINE_ID, CANVAS)


class RunModeTests(Base):
    def test_full_run_reaches_done(self):
        run = pr.create(PIPELINE_ID, CANVAS)
        pr.start(run["id"])
        final = _wait(run["id"])
        self.assertEqual(final["status"], "done")
        self.assertEqual(self.calls, ["s1", "s2", "s3"])
        self.assertEqual([s["status"] for s in final["steps"]], ["done"] * 3)

    def test_only_step_runs_exactly_one(self):
        run = pr.create(PIPELINE_ID, CANVAS)
        pr.start(run["id"], only_step="s2")
        final = _wait(run["id"])
        self.assertEqual(self.calls, ["s2"], "只跑一步却动了别的步")
        self.assertEqual(final["status"], "paused")
        self.assertEqual(final["cursor"], 2, "游标应指向跑完那一步的下一步")
        self.assertEqual([s["status"] for s in final["steps"]],
                         ["pending", "done", "pending"])

    def test_stop_after_stops_at_boundary(self):
        self._write_pipeline(_steps(4))
        run = pr.create(PIPELINE_ID, CANVAS)
        pr.start(run["id"], stop_after="s2")
        final = _wait(run["id"])
        self.assertEqual(self.calls, ["s1", "s2"])
        self.assertEqual(final["status"], "paused")
        self.assertEqual([s["status"] for s in final["steps"]],
                         ["done", "done", "pending", "pending"])

    def test_resume_after_pause_continues(self):
        run = pr.create(PIPELINE_ID, CANVAS)
        pr.start(run["id"], only_step="s1")
        _wait(run["id"])
        pr.resume(run["id"])
        final = _wait(run["id"])
        self.assertEqual(self.calls, ["s1", "s2", "s3"], "继续时重复跑了已完成的步")
        self.assertEqual(final["status"], "done")

    def test_resume_on_pending_starts(self):
        """面板的「开跑」按钮打的就是 resume。

        一个还没开始过的 run，「继续」和「开始」是同一件事。这里原来只认
        awaiting/paused，于是用户建完 run 点「开跑」只会得到一句 409，
        看着像按钮坏了 —— 而那颗按钮是面板自己渲染的。
        """
        run = pr.create(PIPELINE_ID, CANVAS)
        self.assertEqual(pr.load(run["id"])["status"], "pending")
        pr.resume(run["id"])
        final = _wait(run["id"])
        self.assertEqual(final["status"], "done")
        self.assertEqual(self.calls, ["s1", "s2", "s3"])

    def test_double_start_rejected_while_running(self):
        run = pr.create(PIPELINE_ID, CANVAS)
        pr.start(run["id"])
        _wait(run["id"])
        with self.assertRaises(pr.PipelineError) as ctx:
            pr.start(run["id"])
        self.assertEqual(ctx.exception.status, 409, "跑完的 run 不该能被再次 start")

    def test_unknown_step_is_404(self):
        run = pr.create(PIPELINE_ID, CANVAS)
        with self.assertRaises(pr.PipelineError) as ctx:
            pr.start(run["id"], only_step="s9")
        self.assertEqual(ctx.exception.status, 404)


class GateTests(Base):
    def test_gate_before_waits_then_runs(self):
        run = self._create(3, {"s1": {"when": "before"}})
        pr.start(run["id"])
        waiting = _wait(run["id"])
        self.assertEqual(waiting["status"], "awaiting")
        self.assertEqual(waiting["steps"][0]["waiting"], "params")
        self.assertEqual(self.calls, [], "闸还没确认就跑起来了")

        pr.confirm(run["id"], "s1", {"params": {"风格": "水墨"}})
        final = _wait(run["id"])
        self.assertEqual(final["status"], "done")
        self.assertEqual(final["steps"][0]["params"]["风格"], "水墨")

    def test_gate_after_waits_for_result(self):
        run = self._create(2, {"s1": {"when": "after"}})
        pr.start(run["id"])
        waiting = _wait(run["id"])
        self.assertEqual(waiting["status"], "awaiting")
        self.assertEqual(waiting["steps"][0]["waiting"], "result")
        self.assertEqual(waiting["steps"][0]["status"], "done", "产物已出，只是等人看")
        self.assertEqual(self.calls, ["s1"], "确认点之后不该继续跑下一步")

        pr.confirm(run["id"], "s1")
        final = _wait(run["id"])
        self.assertEqual(self.calls, ["s1", "s2"])
        self.assertEqual(final["status"], "done")

    def test_confirm_edits_artifacts(self):
        run = self._create(2, {"s1": {"when": "after"}})
        pr.start(run["id"])
        _wait(run["id"])
        pr.confirm(run["id"], "s1", {"artifacts": {"kept": ["甲", "乙"]}})
        final = _wait(run["id"])
        self.assertEqual(final["steps"][0]["artifacts"], {"kept": ["甲", "乙"]})

    def test_confirm_without_gate_is_409(self):
        run = self._create(2, {"s1": {"when": "after"}})
        pr.start(run["id"])
        _wait(run["id"])
        with self.assertRaises(pr.PipelineError) as ctx:
            pr.confirm(run["id"], "s2")
        self.assertEqual(ctx.exception.status, 409)

    def test_bad_action_rejected(self):
        run = self._create(2, {"s1": {"when": "after"}})
        pr.start(run["id"])
        _wait(run["id"])
        with self.assertRaises(pr.PipelineError):
            pr.confirm(run["id"], "s1", action="whatever")

    def test_auto_resume_false_leaves_paused(self):
        run = self._create(2, {"s1": {"when": "after"}})
        pr.start(run["id"])
        _wait(run["id"])
        pr.confirm(run["id"], "s1", auto_resume=False)
        state = pr.load(run["id"])
        self.assertEqual(state["steps"][0]["waiting"], "")
        self.assertEqual(state["status"], "paused",
                         "不继续时必须是 paused；留成 running 会转圈转到底")
        pr.resume(run["id"])
        final = _wait(run["id"])
        self.assertEqual(final["status"], "done")


class FailureTests(Base):
    def test_runner_exception_marks_failed(self):
        def boom(step, run):
            raise RuntimeError("显存不够")

        pr.register("text", boom)
        run = pr.create(PIPELINE_ID, CANVAS)
        pr.start(run["id"])
        final = _wait(run["id"])
        self.assertEqual(final["status"], "failed")
        self.assertIn("显存不够", final["error"])
        self.assertEqual(final["steps"][0]["status"], "failed")

    def test_missing_runner_says_so(self):
        pr.RUNNERS.clear()
        run = pr.create(PIPELINE_ID, CANVAS)
        pr.start(run["id"])
        final = _wait(run["id"])
        self.assertEqual(final["status"], "failed")
        self.assertIn("未接执行器", final["steps"][0]["error"],
                      "要指出是「还没接」而不是「跑错了」")

    def test_failed_step_can_be_retried(self):
        bad = {"n": 0}

        def flaky(step, run):
            bad["n"] += 1
            if bad["n"] == 1:
                raise RuntimeError("第一次失败")
            return {"ok": True}

        pr.register("text", flaky)
        run = pr.create(PIPELINE_ID, CANVAS)
        pr.start(run["id"])
        _wait(run["id"])
        pr.start(run["id"], from_step="s1")
        final = _wait(run["id"])
        self.assertEqual(final["status"], "done")

    def test_cancel_stops_run(self):
        run = pr.create(PIPELINE_ID, CANVAS)
        pr.cancel(run["id"])
        self.assertEqual(pr.load(run["id"])["status"], "cancelled")
        with self.assertRaises(pr.PipelineError):
            pr.resume(run["id"])


class StaleTests(Base):
    def test_rerun_marks_downstream_stale(self):
        run = self._create(3)
        pr.start(run["id"])
        _wait(run["id"])
        state = pr.load(run["id"])
        pr.confirm(run["id"], "s1", action="rerun", auto_resume=False)
        after = pr.load(run["id"])
        self.assertEqual(after["steps"][0]["status"], "pending")
        self.assertEqual([s["status"] for s in after["steps"][1:]], ["stale", "stale"],
                         "上游重跑却没把下游标过期")
        self.assertIsNone(after["steps"][0]["artifacts"])
        self.assertIsNotNone(state["steps"][0]["artifacts"])

    def test_keep_stale_accepts_old_artifacts(self):
        """上游重跑后，下游可以选「沿用旧产物」——不花第二次钱。"""
        run = self._create(3)
        pr.start(run["id"])
        _wait(run["id"])

        pr.confirm(run["id"], "s1", action="rerun")
        mid = _wait(run["id"])
        self.assertEqual(mid["status"], "awaiting")
        self.assertEqual(mid["steps"][1]["status"], "stale")
        self.assertEqual(mid["steps"][1]["waiting"], "result")

        pr.confirm(run["id"], "s2", action="keep")
        mid2 = _wait(run["id"])
        self.assertEqual(mid2["steps"][1]["status"], "done")

        pr.confirm(run["id"], "s3", action="keep")
        final = _wait(run["id"])
        self.assertEqual(final["status"], "done")
        self.assertEqual(self.calls, ["s1", "s2", "s3", "s1"],
                         "选了沿用的步骤不该再跑一遍")

    def test_stale_blocks_until_decided(self):
        """过期只在「下游已经跑出东西」时才成立——没跑过的步谈不上过期。"""
        run = self._create(2, {"s1": {"when": "after"}})
        pr.start(run["id"])
        _wait(run["id"])
        pr.confirm(run["id"], "s1")
        done = _wait(run["id"])
        self.assertEqual(done["status"], "done")

        pr.confirm(run["id"], "s1", action="rerun", auto_resume=False)
        state = pr.load(run["id"])
        self.assertEqual(state["status"], "paused")
        self.assertEqual(state["steps"][0]["status"], "pending")
        self.assertEqual(state["steps"][1]["status"], "stale")

        pr.start(run["id"])
        again = _wait(run["id"])
        self.assertEqual(again["steps"][0]["waiting"], "result",
                         "重跑的那步自己也过产物闸")
        pr.confirm(run["id"], "s1")
        final = _wait(run["id"])
        self.assertEqual(final["status"], "awaiting")
        self.assertEqual(final["steps"][1]["status"], "stale",
                         "过期步必须等人表态，不能自动重跑花钱")


class RecoverTests(Base):
    def test_running_is_rewritten_on_boot(self):
        run = self._create(3)
        raw = pr.load(run["id"])
        raw["status"] = "running"
        raw["steps"][0]["status"] = "running"
        pr.save(raw)
        fixed = pr.recover_interrupted()
        self.assertGreaterEqual(fixed, 1)
        after = pr.load(run["id"])
        self.assertEqual(after["status"], "failed")
        self.assertIn("服务重启", after["error"])
        self.assertEqual(after["steps"][0]["status"], "failed")

    def test_list_filters_by_canvas(self):
        run = self._create(2)
        pr.start(run["id"], only_step="s1")
        _wait(run["id"])
        self.assertEqual(len(pr.list_runs(CANVAS)), 1)
        self.assertEqual(len(pr.list_runs("other")), 0)
        digest = pr.list_runs(CANVAS)[0]
        self.assertNotIn("steps", digest, "列表不该带整份步骤")
        self.assertEqual(digest["total"], 2)

    def test_log_is_capped(self):
        run = self._create(2)
        raw = pr.load(run["id"])
        for i in range(pr.MAX_LOG + 50):
            pr._log(raw, "x", f"事件 {i}")
        self.assertEqual(len(raw["log"]), pr.MAX_LOG)
        self.assertEqual(raw["log"][-1]["text"], f"事件 {pr.MAX_LOG + 49}")

    def test_bad_run_id_rejected(self):
        with self.assertRaises(pr.PipelineError):
            pr.path_of("../../etc/passwd")


if __name__ == "__main__":
    unittest.main()
