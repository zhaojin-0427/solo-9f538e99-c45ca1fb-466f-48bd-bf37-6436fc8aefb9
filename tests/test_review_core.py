"""核心算法与 Flask 接口自测。

运行：
    python3 -m unittest discover -s tests -v
或：
    python3 tests/test_review_core.py
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import review_core as core  # noqa: E402
from server import create_app  # noqa: E402
from store import ProjectStore, seed_state  # noqa: E402


def seg(**overrides):
    base = {
        "id": "s",
        "name": "测试片段",
        "duration_ms": 1000,
        "initial": core.DARK,
        "switches_ms": [],
        "keep_start_ms": 0,
        "keep_end_ms": 1000,
    }
    base.update(overrides)
    return base


class CoreSemanticsTests(unittest.TestCase):
    def test_brightness_at_switch_takes_effect_at_that_ms(self):
        s = seg(switches_ms=[100])
        self.assertEqual(core.brightness_at(s, 0), core.DARK)
        self.assertEqual(core.brightness_at(s, 99), core.DARK)
        self.assertEqual(core.brightness_at(s, 100), core.BRIGHT)  # 该刻生效
        self.assertEqual(core.brightness_at(s, 101), core.BRIGHT)

    def test_keep_head_uses_source_state_at_start_including_switch_at_start(self):
        # 初始暗，仅在 100ms 有一次切换；保留起点恰为 100：
        # 开头沿用“该刻”明暗 = 切换后亮；末态（<800）同为亮。
        s = seg(switches_ms=[100], keep_start_ms=100, keep_end_ms=800)
        tl = core.build_timeline([s])
        p = tl["pieces"][0]
        self.assertEqual(p["head_state"], core.BRIGHT)
        self.assertEqual(p["tail_state"], core.BRIGHT)
        # t == keep_start 的事件不另计为片内切换（已吸收进开头）
        self.assertEqual(tl["switches"], [])

        # 起点取 99（切换前一刻）→ 开头为暗，且 @100 成为片内切换
        s2 = seg(switches_ms=[100], keep_start_ms=0, keep_end_ms=800)
        tl2 = core.build_timeline([s2])
        self.assertEqual(tl2["pieces"][0]["head_state"], core.DARK)
        self.assertEqual(len(tl2["switches"]), 1)
        self.assertEqual(tl2["switches"][0]["time_ms"], 100)

    def test_internal_switch_filter_and_mapping(self):
        s = seg(duration_ms=1000, switches_ms=[50, 100, 200, 800, 900],
                keep_start_ms=100, keep_end_ms=800)
        tl = core.build_timeline([s])
        # 只有严格落在 (100,800) 的 200 计入成片；t=100 吸收进开头，t=800 排除
        self.assertEqual(len(tl["switches"]), 1)
        sw = tl["switches"][0]
        self.assertEqual(sw["kind"], core.KIND_SOURCE)
        self.assertEqual(sw["source_time_ms"], 200)
        self.assertEqual(sw["time_ms"], 100)  # 0 + (200-100)
        self.assertEqual(tl["total_ms"], 700)

    def test_splice_counts_only_when_sides_differ(self):
        a = seg(id="a", name="A", initial=core.DARK, switches_ms=[100],
                keep_start_ms=0, keep_end_ms=200)
        # A 保留 [0,200)：末态（<200 含切换@100）= 亮
        b_same = seg(id="b", name="B", initial=core.BRIGHT, switches_ms=[],
                     keep_start_ms=0, keep_end_ms=500)
        tl_same = core.build_timeline([a, b_same])
        self.assertEqual(len([s for s in tl_same["switches"] if s["kind"] == "splice"]), 0)

        b_diff = seg(id="b", name="B", initial=core.DARK, switches_ms=[],
                      keep_start_ms=0, keep_end_ms=500)
        tl_diff = core.build_timeline([a, b_diff])
        splices = [s for s in tl_diff["switches"] if s["kind"] == core.KIND_SPLICE]
        self.assertEqual(len(splices), 1)
        self.assertEqual(splices[0]["time_ms"], 200)  # A 的成片结束处
        self.assertEqual(splices[0]["from_state"], core.BRIGHT)
        self.assertEqual(splices[0]["to_state"], core.DARK)
        self.assertIn("拼接处", splices[0]["kind_label"])

    def test_keep_start_absorbs_switch_into_head_and_splice_compares(self):
        # A 末态暗；B 保留起点 100 处恰有切换，开头沿用该刻之后的亮 → 拼接计一次
        a = seg(id="a", name="A", initial=core.DARK, switches_ms=[],
                keep_start_ms=0, keep_end_ms=300)
        b = seg(id="b", name="B", initial=core.DARK, switches_ms=[100],
                keep_start_ms=100, keep_end_ms=600)
        tl = core.build_timeline([a, b])
        splices = [s for s in tl["switches"] if s["kind"] == core.KIND_SPLICE]
        self.assertEqual(len(splices), 1)
        self.assertEqual(splices[0]["time_ms"], 300)
        self.assertEqual(splices[0]["from_state"], core.DARK)
        self.assertEqual(splices[0]["to_state"], core.BRIGHT)


class DenseWindowTests(unittest.TestCase):
    def _switches(self, times):
        return [{"id": f"x{i}", "time_ms": t, "order": i + 1} for i, t in enumerate(times)]

    def test_threshold_is_strictly_less_than_1000(self):
        self.assertEqual(core.find_dense_windows(self._switches([0, 300, 700, 1000])), [])
        wins = core.find_dense_windows(self._switches([0, 300, 699, 999]))
        self.assertEqual(len(wins), 1)
        self.assertEqual(wins[0]["span_ms"], 999)
        self.assertEqual(len(wins[0]["switches"]), 4)

    def test_overlapping_windows_are_listed_separately(self):
        wins = core.find_dense_windows(self._switches([0, 100, 200, 300, 400]))
        self.assertEqual(len(wins), 2)
        self.assertEqual([w["first_time_ms"] for w in wins], [0, 100])
        self.assertEqual([w["last_time_ms"] for w in wins], [300, 400])

    def test_seed_demo_cluster_mixes_source_and_splice(self):
        state = seed_state()
        result = core.analyze(state["segments"])
        self.assertEqual(result["warning_count"], 1)
        w = result["warnings"][0]
        self.assertEqual([s["time_ms"] for s in w["switches"]], [900, 1200, 1400, 1700])
        self.assertEqual(w["span_ms"], 800)
        kinds = [s["kind"] for s in w["switches"]]
        self.assertEqual(kinds, ["source", "source", "splice", "source"])
        for sw in w["switches"]:
            self.assertIn(sw["kind_label"], ("原片时刻", "拼接处"))
        splice = w["switches"][2]
        self.assertIn("开场概念", splice["position_label"])
        self.assertIn("公式推导", splice["position_label"])
        source_first = w["switches"][0]
        self.assertEqual(source_first["source_time_ms"], 1100)
        self.assertIn("1100", source_first["position_label"])

    def test_query_next_second_boundaries(self):
        sw = self._switches([0, 500, 999, 1000, 1001])
        q = core.query_next_second(sw, 0)
        self.assertEqual([s["time_ms"] for s in q["switches"]], [0, 500, 999])
        q2 = core.query_next_second(sw, 1000)
        self.assertEqual([s["time_ms"] for s in q2["switches"]], [1000, 1001])
        q3 = core.query_next_second(sw, 1)
        # 窗口 [1, 1001)：含 1000（左端点侧），不含 1001（右端点）
        self.assertEqual([s["time_ms"] for s in q3["switches"]], [500, 999, 1000])


class ValidationTests(unittest.TestCase):
    def test_invalid_intervals_rejected(self):
        with self.assertRaises(core.SegmentError):
            core.validate_segment(seg(duration_ms=1000, keep_start_ms=800, keep_end_ms=800))
        with self.assertRaises(core.SegmentError):
            core.validate_segment(seg(duration_ms=1000, keep_end_ms=1200))
        with self.assertRaises(core.SegmentError):
            core.validate_segment(seg(switches_ms=[1500]))
        with self.assertRaises(core.SegmentError):
            core.validate_segment(seg(initial="maybe"))

    def test_switch_string_parsing(self):
        clean = core.validate_segment(seg(switches_ms=" 100, 200，300; 100"))
        self.assertEqual(clean["switches_ms"], [100, 200, 300])


class FlaskApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app = create_app(data_path=self.tmp.name)
        self.client = self.app.test_client()

    def tearDown(self):
        self.tmp.cleanup()

    def test_health_and_index(self):
        r = self.client.get("/api/health")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.get_json()["ok"])
        r = self.client.get("/")
        self.assertEqual(r.status_code, 200)
        self.assertIn("课件明暗切换复核台", r.get_data(as_text=True))

    def test_seed_state_and_live_query(self):
        r = self.client.get("/api/state")
        self.assertEqual(r.status_code, 200)
        data = r.get_json()
        self.assertEqual(len(data["segments"]), 4)
        self.assertEqual(data["status"], "dirty")
        # 点击成片 800ms：随后一秒覆盖 900/1200/1400/1700 四次密集切换
        r = self.client.post("/api/query", json={"time_ms": 800})
        q = r.get_json()
        self.assertEqual(q["count"], 4)
        self.assertEqual([s["time_ms"] for s in q["switches"]], [900, 1200, 1400, 1700])
        # GET 形式也可用
        r = self.client.get("/api/query?time_ms=1500")
        self.assertEqual(r.get_json()["count"], 1)  # 1700

    def test_analyze_then_pass_gate_and_edit_invalidates(self):
        # 种子剪法有预警 → 复核后不能通过
        r = self.client.post("/api/analyze")
        self.assertEqual(r.status_code, 200)
        data = r.get_json()
        self.assertEqual(data["review_result"]["warning_count"], 1)
        self.assertEqual(data["status"], "warnings")
        r = self.client.post("/api/pass")
        self.assertEqual(r.status_code, 409)

        # 清空种子片段，建立一个干净剪法
        state = self.client.get("/api/state").get_json()
        for s in state["segments"]:
            self.assertEqual(self.client.delete(f"/api/segments/{s['id']}").status_code, 200)
        r = self.client.post("/api/segments", json={
            "name": "干净片段", "duration_ms": 5000, "initial": "dark",
            "switches_ms": [1000, 3000], "keep_start_ms": 0, "keep_end_ms": 5000,
        })
        self.assertEqual(r.status_code, 201)
        r = self.client.post("/api/analyze")
        self.assertEqual(r.get_json()["review_result"]["warning_count"], 0)
        r = self.client.post("/api/pass")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.get_json()["passed"])

        # 修改剪口 → 版本前进、通过失效、复核变旧
        sid = self.client.get("/api/state").get_json()["segments"][0]["id"]
        r = self.client.put(f"/api/segments/{sid}", json={"name": "干净片段改"})
        data = r.get_json()
        self.assertFalse(data["passed"])
        self.assertFalse(data["review_fresh"])
        r = self.client.post("/api/pass")
        self.assertEqual(r.status_code, 409)
        # 重新查完且无预警 → 再通过
        self.client.post("/api/analyze")
        r = self.client.post("/api/pass")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.get_json()["passed"])

    def test_reorder_and_validation_and_persistence(self):
        state = self.client.get("/api/state").get_json()
        ids = [s["id"] for s in state["segments"]]
        rev = list(reversed(ids))
        r = self.client.post("/api/reorder", json={"order": rev})
        self.assertEqual(r.status_code, 200)
        self.assertEqual([s["id"] for s in r.get_json()["segments"]], rev)

        r = self.client.post("/api/segments", json={
            "name": "坏片段", "duration_ms": 1000, "initial": "dark",
            "keep_start_ms": 900, "keep_end_ms": 500,
        })
        self.assertEqual(r.status_code, 400)
        self.assertIn("起点", r.get_json()["error"])

        # 状态落盘：新 store 实例能读到
        store2 = ProjectStore(Path(self.tmp.name) / "state.json")
        self.assertEqual([s["id"] for s in store2.snapshot()["segments"]], rev)

    def test_reset_restores_seed(self):
        self.client.post("/api/reset")
        data = self.client.get("/api/state").get_json()
        self.assertEqual(len(data["segments"]), 4)
        self.assertEqual(data["version"], 1)
        self.assertIsNone(data["review"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
