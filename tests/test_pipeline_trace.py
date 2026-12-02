# -*- coding: utf-8 -*-
"""流水线过程流（trace）：执行期间「看得见」这件事的契约。

黑盒执行不是小毛病：一步模型调用几十秒，中间什么都不显示，用户分不清
是在正常写、在复读要求、还是已经死了。过程流就是那股「还在动」的证据。

这里钉四件事，都是不加测试就会在真实运行里翻车的：

* 增量读只给新行 —— 不然跑几分钟后面板每次轮询都重拉几 MB；
* 半行不能吞 —— UTF-8 中文一个字三字节，按字符切会在块边界切出乱码；
* `{text}` 写法要合并而不是覆盖 —— 否则改一句正文就把 provider/model 抹了；
* 删 run 要连过程一起删 —— 否则 `data/` 里躺一地几十 MB 的孤儿文件。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

if not os.environ.get("SIMPLE_HOME"):
    os.environ["SIMPLE_HOME"] = tempfile.mkdtemp(prefix="libtvs-trace-")

from app import pipeline_runs as pr  # noqa: E402

RID = "run_abc123def456"


def _step(sid: str, **kw) -> dict:
    row = {
        "id": sid, "name": f"步骤{sid}", "kind": "text", "skill": "",
        "provider": "", "model": "", "gate_before": False, "gate_after": False,
        "gate": {"note": "", "groups": []}, "params": {}, "status": "pending",
        "waiting": "", "params_confirmed": False, "result_confirmed": False,
        "artifacts": None, "attempt": 0, "error": "", "started_at": 0, "ended_at": 0,
    }
    row.update(kw)
    return row


def _run(steps: list[dict] | None = None) -> dict:
    now = time.time()
    return {
        "version": 1, "id": RID, "pipeline_id": "p1", "pipeline_name": "测试链",
        "canvas_id": "cv1", "source": "", "status": "pending", "cursor": 0,
        "stop_after": None, "steps": steps or [_step("s1")], "log": [], "error": "",
        "created_at": now, "updated_at": now,
    }


class Base(unittest.TestCase):
    def setUp(self):
        pr.root().mkdir(parents=True, exist_ok=True)
        for path in (pr.path_of(RID), pr.trace_path(RID)):
            if path.is_file():
                path.unlink()
        pr._TRACE_FULL.discard(RID)

    def tearDown(self):
        for path in (pr.path_of(RID), pr.trace_path(RID)):
            if path.is_file():
                path.unlink()
        pr._TRACE_FULL.discard(RID)

    def emit(self, kind: str, text: str, **kw) -> None:
        pr.emit(RID, kind, text, **kw)


class IncrementalReadTests(Base):
    def test_only_new_rows_after_offset(self):
        pr.save(_run())
        self.emit("start", "开始执行")
        first = pr.trace_read(RID, 0)
        self.assertEqual(len(first["rows"]), 1)
        self.assertEqual(first["rows"][0]["text"], "开始执行")
        self.assertGreater(first["offset"], 0)

        again = pr.trace_read(RID, first["offset"])
        self.assertEqual(again["rows"], [], "没有新内容却又读了一遍旧行")
        self.assertEqual(again["offset"], first["offset"])

        self.emit("delta", "第二段正文")
        third = pr.trace_read(RID, first["offset"])
        self.assertEqual([r["text"] for r in third["rows"]], ["第二段正文"])

    def test_rows_keep_kind_step_and_data(self):
        pr.save(_run())
        pr.emit(RID, "delta", "一段字", "s1", {"chars": 3, "elapsed": 0.4})
        row = pr.trace_read(RID, 0)["rows"][0]
        self.assertEqual(row["kind"], "delta")
        self.assertEqual(row["step"], "s1")
        self.assertEqual(row["data"]["chars"], 3)
        self.assertGreater(row["at"], 0)

    def test_half_line_is_not_swallowed(self):
        pr.save(_run())
        path = pr.trace_path(RID)
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "ab") as fh:                     # 故意写半行（无换行）
            fh.write(b'{"at":1,"kind":"delta","text":"abc"')
        got = pr.trace_read(RID, 0)
        self.assertEqual(got["rows"], [], "半行被当成完整行解析了")
        self.assertEqual(got["offset"], 0, "半行的字节被吃掉了，后面永远读不到")
        with open(path, "ab") as fh:
            fh.write(b'}\n')
        self.assertEqual(pr.trace_read(RID, 0)["rows"][0]["text"], "abc")

    def test_chinese_is_cut_on_byte_boundary(self):
        pr.save(_run())
        self.emit("delta", "中文内容不能碎")
        self.emit("delta", "第二行")
        rows = pr.trace_read(RID, 0)["rows"]
        self.assertEqual([r["text"] for r in rows], ["中文内容不能碎", "第二行"])

    def test_broken_line_is_skipped_not_fatal(self):
        pr.save(_run())
        path = pr.trace_path(RID)
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "ab") as fh:
            fh.write(b'not json\n')
        self.emit("delta", "好行")
        rows = pr.trace_read(RID, 0)["rows"]
        self.assertEqual([r["text"] for r in rows], ["好行"], "一行坏了拖死了整段过程")


class LogBridgeTests(Base):
    def test_state_changes_enter_trace(self):
        run = _run()
        pr.save(run)
        pr._log(run, "wait", "「步骤s1」等你确认参数")
        rows = pr.trace_read(RID, 0)["rows"]
        self.assertEqual(len(rows), 1, "状态变化没进过程流，面板就只剩正文片段有时序感")
        self.assertEqual(rows[0]["kind"], "wait")


class TruncateTests(Base):
    def test_oversize_turns_into_single_notice(self):
        pr.save(_run())
        with mock.patch.object(pr, "TRACE_MAX_BYTES", 200):
            for i in range(8):
                self.emit("delta", "x" * 60)
            rows = pr.trace_read(RID, 0)["rows"]
            kinds = [r["kind"] for r in rows]
        self.assertIn("trace_full", kinds, "超限没有提示，用户以为过程卡住了")
        self.assertEqual(kinds[-1], "trace_full")
        self.assertLessEqual(len(kinds), 6, "超限后还在继续写，上限形同虚设")


class PanelViewTests(Base):
    def test_only_waiting_step_carries_preview(self):
        steps = [
            _step("s1", status="done", artifacts={"text": "一份很长的资产清单" * 100, "chars": 900}),
            _step("s2", status="done", waiting="result",
                  artifacts={"text": "分镜正文" * 100, "chars": 400}, gate_after=True),
            _step("s3"),
        ]
        run = _run(steps)
        pr.save(run)
        view = pr.panel(run)
        self.assertEqual(view["total"], 3)
        self.assertNotIn("preview", view["steps"][0], "每步都带预览，一次轮询就是几万字")
        self.assertIn("preview", view["steps"][1], "正在等确认的那步必须能看见产物")
        self.assertLessEqual(len(view["steps"][1]["preview"]), pr.PREVIEW_CHARS)
        self.assertEqual(view["waiting_step"]["id"], "s2")
        self.assertEqual(view["steps"][0]["chars"], 900)

    def test_product_returns_full_text(self):
        full = "全文" * 5000
        pr.save(_run([_step("s1", status="done", artifacts={"text": full})]))
        got = pr.product(RID, "s1")
        self.assertEqual(len(got["text"]), len(full), "面板点开某步拿不到全文")
        self.assertEqual(pr.product(RID, "s1")["artifacts"]["text"], full)

    def test_unknown_step_is_404(self):
        pr.save(_run())
        with self.assertRaises(pr.PipelineError) as ctx:
            pr.product(RID, "nope")
        self.assertEqual(ctx.exception.status, 404)


class EditMergeTests(Base):
    def test_text_only_edit_keeps_metadata(self):
        step = _step("s1", artifacts={"text": "旧正文", "provider": "a1",
                                      "model": "m", "chars": 3})
        pr._apply_edits(step, {"artifacts": {"text": "新正文更长"}})
        self.assertEqual(step["artifacts"]["text"], "新正文更长")
        self.assertEqual(step["artifacts"]["provider"], "a1",
                         "改一句正文把 provider 抹了，事后就查不出这步是谁跑的")
        self.assertEqual(step["artifacts"]["chars"], len("新正文更长"))

    def test_full_shape_replaces(self):
        step = _step("s1", artifacts={"text": "旧", "provider": "a1"})
        pr._apply_edits(step, {"artifacts": {"shots": [1, 2]}})
        self.assertEqual(step["artifacts"], {"shots": [1, 2]},
                         "非 text 结构应当整体替换（删镜头是合法操作）")


class DeleteTests(Base):
    def test_delete_removes_trace_too(self):
        pr.save(_run())
        self.emit("start", "开始")
        self.assertTrue(pr.trace_path(RID).is_file())
        pr.delete(RID)
        self.assertFalse(pr.path_of(RID).is_file())
        self.assertFalse(pr.trace_path(RID).is_file(), "删了 run 却留下几十 MB 的孤儿过程文件")


class GuardTests(Base):
    def test_bad_run_id_is_ignored_silently(self):
        pr.emit("run_x", "start", "不该落盘")     # id 不合法 → 直接返回，不抛
        pr.emit("", "start", "空 id")
        self.assertFalse(pr.trace_path(RID).is_file())

    def test_long_text_is_clipped(self):
        pr.save(_run())
        self.emit("delta", "字" * (pr.TRACE_LINE + 500))
        row = pr.trace_read(RID, 0)["rows"][0]
        self.assertEqual(len(row["text"]), pr.TRACE_LINE)


if __name__ == "__main__":
    unittest.main()
