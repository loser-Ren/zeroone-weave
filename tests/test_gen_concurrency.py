# -*- coding: utf-8 -*-
"""生成并发契约（app/gen_concurrency.py）。

这一层的错都很安静：配置看起来存进去了，任务却还是一条条跑；或者把上限从 4
调到 1，正在吃显存的 4 条被强行掐掉，换来四个更难查的半成品。所以这里重点
盯三件事：

* 模式与数量能对上（serial 就是 1 条，切回并发能恢复上次的数字）；
* 缩容只挡新任务，不动在跑的；
* 闸门的计数在多线程下不漂。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

if not os.environ.get("SIMPLE_HOME"):
    os.environ["SIMPLE_HOME"] = tempfile.mkdtemp(prefix="libtvs-concurrency-")

from app import gen_concurrency as gc  # noqa: E402


class NormalizeTests(unittest.TestCase):
    def test_serial_collapses_to_one(self):
        cfg = gc.normalize({"mode": "serial", "limit": 6})
        self.assertEqual(cfg["limit"], 1, "串行就是一次一条，不能嘴上串行实际放 6 条")
        self.assertEqual(cfg["last_parallel_limit"], 6, "切串行不该忘掉并发时用的数字")

    def test_parallel_without_limit_restores_remembered(self):
        cfg = gc.normalize({"mode": "parallel", "last_parallel_limit": 5})
        self.assertEqual(cfg["limit"], 5, "只发 mode 时应该恢复到上次的并发数")

    def test_mode_defaults_to_serial(self):
        self.assertEqual(gc.normalize({})["mode"], "serial")

    def test_rejects_unknown_mode(self):
        with self.assertRaises(gc.ConcurrencyError):
            gc.normalize({"mode": "turbo"})

    def test_rejects_out_of_range(self):
        for bad in (0, -1, gc.MAX_LIMIT + 1):
            with self.assertRaises(gc.ConcurrencyError):
                gc.normalize({"mode": "parallel", "limit": bad})

    def test_rejects_non_integer(self):
        with self.assertRaises(gc.ConcurrencyError):
            gc.normalize({"mode": "parallel", "limit": "三条"})


class PersistTests(unittest.TestCase):
    def setUp(self):
        self.path = gc.path_of()
        if self.path.is_file():
            self.path.unlink()
        gc.reset()

    def tearDown(self):
        if self.path.is_file():
            self.path.unlink()
        gc.reset()

    def test_save_takes_effect_without_restart(self):
        gc.save({"mode": "parallel", "limit": 3})
        self.assertEqual(gc.load()["limit"], 3)
        # 闸门必须当场变容量：旧的 BoundedSemaphore 就是死在这里
        self.assertEqual(gc.gate().limit, 3)

    def test_mode_flip_keeps_number(self):
        gc.save({"mode": "parallel", "limit": 4})
        gc.save({"mode": "serial"})
        self.assertEqual(gc.load()["limit"], 1)
        self.assertEqual(gc.load()["last_parallel_limit"], 4)
        gc.save({"mode": "parallel"})
        self.assertEqual(gc.load()["limit"], 4, "切回并发要接着上次的 4，不该退回 1")

    def test_stats_shape(self):
        gc.save({"mode": "parallel", "limit": 2})
        data = gc.stats()
        for key in ("mode", "mode_label", "limit", "running", "waiting",
                    "last_parallel_limit", "modes", "max_limit", "retry"):
            self.assertIn(key, data)
        self.assertEqual(data["limit"], 2)

    def test_corrupt_file_falls_back(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text("{ 这不是 json", encoding="utf-8")
        cfg = gc.load()          # 不该抛：一个坏文件不能把生成链路带下去
        self.assertIn(cfg["mode"], gc.MODES)

    def test_unknown_field_is_dropped(self):
        gc.save({"mode": "parallel", "limit": 2, "evil": "x"})
        stored = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertNotIn("evil", stored, "配置只认契约里的字段，别把请求体原样落盘")


class GateTests(unittest.TestCase):
    def test_parallel_reaches_limit_and_no_further(self):
        gate = gc.Gate(2)
        active, peak = [0], [0]
        lock = threading.Lock()

        def worker():
            gate.acquire(timeout=5)
            with lock:
                active[0] += 1
                peak[0] = max(peak[0], active[0])
            time.sleep(0.06)
            with lock:
                active[0] -= 1
            gate.release()

        threads = [threading.Thread(target=worker) for _ in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(10)
        self.assertEqual(peak[0], 2, "并发上限 2，最多只能有 2 条同时在跑")
        self.assertEqual(gate.stats()["running"], 0, "跑完必须归零，否则容量会越来越小")

    def test_shrink_does_not_kill_running(self):
        gate = gc.Gate(3)
        for _ in range(3):
            self.assertTrue(gate.acquire(timeout=1))
        gate.set_limit(1)
        self.assertEqual(gate.stats()["running"], 3, "缩容不能把在跑的任务算没")
        with self.assertRaises(gc.GateTimeout):
            gate.acquire(timeout=0.2)      # 3 条还在跑，上限 1：新任务必须等
        gate.release()
        with self.assertRaises(gc.GateTimeout):
            gate.acquire(timeout=0.2)      # 放回一条后仍超出上限
        gate.release()
        gate.release()
        self.assertTrue(gate.acquire(timeout=1))

    def test_grow_lets_more_in(self):
        gate = gc.Gate(1)
        self.assertTrue(gate.acquire(timeout=1))
        with self.assertRaises(gc.GateTimeout):
            gate.acquire(timeout=0.2)
        gate.set_limit(3)
        self.assertTrue(gate.acquire(timeout=1))
        self.assertTrue(gate.acquire(timeout=1))

    def test_cancel_returns_false(self):
        gate = gc.Gate(1)
        self.assertTrue(gate.acquire(timeout=1))
        self.assertFalse(gate.acquire(cancel=lambda: True, timeout=1))

    def test_release_is_idempotent_below_zero(self):
        gate = gc.Gate(1)
        gate.release()
        gate.release()
        self.assertEqual(gate.stats()["running"], 0, "多释放不能把计数压成负数")

    def test_waiting_is_counted(self):
        gate = gc.Gate(1)
        self.assertTrue(gate.acquire(timeout=1))
        t = threading.Thread(target=lambda: gate.acquire(timeout=2))
        t.start()
        time.sleep(0.15)
        self.assertEqual(gate.stats()["waiting"], 1, "在等的人要能被看到，否则像是卡死")
        gate.release()
        t.join(3)
        self.assertEqual(gate.stats()["running"], 1)


class TaskGateTests(unittest.TestCase):
    def setUp(self):
        gc.reset()
        self.path = gc.path_of()
        self.peak = 0
        self.active = 0
        self.lock = threading.Lock()

    def tearDown(self):
        from app import tasks
        original = getattr(self, "_original", None)
        if original is not None:
            tasks._run_local = original
        if self.path.is_file():
            self.path.unlink()
        gc.reset()

    def test_tasks_gate_stats_carries_mode(self):
        from app import tasks
        data = tasks.gate_stats()
        self.assertIn("mode", data)
        self.assertIn("limit", data)
        self.assertIn("pools", data, "插件执行池的明细还要照旧带出来")

    def _run_batch(self, count: int) -> None:
        """提交 count 条任务，用假的执行体记录「同时在跑几条」。"""
        from app import tasks

        self._original = tasks._run_local

        def fake(task_id, request):
            with self.lock:
                self.active += 1
                self.peak = max(self.peak, self.active)
            time.sleep(0.12)
            with self.lock:
                self.active -= 1
            tasks._update(task_id, status="succeeded", finished_at=time.time())

        tasks._run_local = fake
        ids = [tasks.submit({"type": "comfy", "provider": ""})["task_id"]
               for _ in range(count)]
        deadline = time.time() + 10
        while time.time() < deadline:
            if all((tasks.get(i) or {}).get("status") == "succeeded" for i in ids):
                break
            time.sleep(0.03)

    def test_serial_runs_one_at_a_time(self):
        gc.save({"mode": "serial"})
        self._run_batch(4)
        self.assertEqual(self.peak, 1, "串行模式下不允许两条任务同时在跑")

    def test_parallel_runs_up_to_limit(self):
        gc.save({"mode": "parallel", "limit": 2})
        self._run_batch(5)
        self.assertEqual(self.peak, 2, "并发 2 条：峰值既不能超过 2，也不该退化成 1")

    def test_limit_change_applies_to_next_batch(self):
        gc.save({"mode": "parallel", "limit": 3})
        self._run_batch(3)
        self.assertEqual(self.peak, 3)
        self.peak = 0
        gc.save({"mode": "parallel", "limit": 1})   # 运行期改小，不用重启
        self._run_batch(3)
        self.assertEqual(self.peak, 1, "改小并发后下一批就该一条条跑")


if __name__ == "__main__":
    unittest.main(verbosity=2)
