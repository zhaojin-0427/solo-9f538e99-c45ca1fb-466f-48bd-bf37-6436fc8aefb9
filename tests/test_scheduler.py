"""帧指令排表（scheduler）与排表/下载闸门的自测。

运行：
    python3 -m unittest discover -s tests -v
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import review_core as core  # noqa: E402
import scheduler as sched  # noqa: E402
from server import create_app  # noqa: E402


def seg(**overrides):
    base = {
        "id": "s",
        "name": "测试片段",
        "duration_ms": 10000,
        "initial": core.DARK,
        "switches_ms": [],
        "keep_start_ms": 0,
        "keep_end_ms": 10000,
    }
    base.update(overrides)
    return base


class FrameMathTests(unittest.TestCase):
    def test_total_frames_ceil(self):
        self.assertEqual(sched.total_frames(1000, 24), 24)
        self.assertEqual(sched.total_frames(1001, 24), 25)       # 24.024 → 25
        self.assertEqual(sched.total_frames(25400, 25), 635)
        self.assertEqual(sched.total_frames(1, 30), 1)
        self.assertEqual(sched.total_frames(0, 30), 1)          # 空成片也至少 1 帧

    def test_candidate_frames_floor_ceil(self):
        # 900ms @24fps = 21.6 → 21 / 22
        self.assertEqual(sched.candidate_frames(900, 24), (21, 22))
        # 1000ms @25fps = 25 恰好整帧
        self.assertEqual(sched.candidate_frames(1000, 25), (25, 25))
        # 10ms @24fps = 0.24 → 0 / 1
        self.assertEqual(sched.candidate_frames(10, 24), (0, 1))

    def test_invalid_fps_rejected(self):
        tl = core.build_timeline([seg()])
        for bad in (23, 24.0, True, None, "24"):
            with self.assertRaises(sched.ScheduleError):
                sched.schedule_timeline(tl, bad)


class BasicScheduleTests(unittest.TestCase):
    def test_frame_zero_writes_initial_state_and_total_ceil(self):
        s = seg(initial=core.BRIGHT, switches_ms=[1000], keep_end_ms=2000)
        result = sched.schedule_segments([s], 24)
        self.assertTrue(result["feasible"])
        self.assertEqual(result["total_frames"], 48)  # 2000ms → 48
        row0 = result["rows"][0]
        self.assertEqual(row0["frame"], 0)
        self.assertEqual(row0["target"], "bright")
        self.assertIn("初始明暗", row0["source"])
        # 切换 1000ms @24 = 24 帧，恰好整帧
        sw = result["frame_switches"][0]
        self.assertEqual(sw["frame"], 24)
        self.assertEqual(sw["rounding"], "exact")
        self.assertEqual(sw["target"], "dark")
        self.assertIn("原片时刻", sw["source"])
        self.assertEqual(sched.verify_schedule(result, result["timeline"]), [])

    def test_splice_switch_is_retained(self):
        a = seg(id="a", name="A", initial=core.DARK, switches_ms=[100],
                keep_start_ms=0, keep_end_ms=200)
        b = seg(id="b", name="B", initial=core.DARK, switches_ms=[],
                keep_start_ms=0, keep_end_ms=500)
        result = sched.schedule_segments([a, b], 25)
        self.assertTrue(result["feasible"])
        kinds = [r["kind"] for r in result["frame_switches"]]
        # 片内切换@100 + 拼接处@200（A 末亮 / B 首暗，不同）
        self.assertEqual(kinds, ["source", "splice"])
        splice_row = result["frame_switches"][1]
        self.assertIn("拼接处", splice_row["source"])
        self.assertEqual(splice_row["frame"], 5)  # 200ms @25 = 5
        self.assertEqual(sched.verify_schedule(result, result["timeline"]), [])

    def test_ceil_used_when_floor_collides_or_hits_zero(self):
        # 10ms → 0.24 帧（floor 0 非法，只能 ceil 1）；50ms → 1.2 帧（floor 1 撞车，ceil 2）
        s = seg(switches_ms=[10, 50], keep_end_ms=2000)
        result = sched.schedule_segments([s], 24)
        self.assertTrue(result["feasible"])
        frames = [r["frame"] for r in result["frame_switches"]]
        self.assertEqual(frames, [1, 2])
        self.assertEqual([r["rounding"] for r in result["frame_switches"]],
                         ["ceil", "ceil"])
        self.assertEqual(sched.verify_schedule(result, result["timeline"]), [])

    def test_strictly_increasing_and_bounds_hold_for_many_switches(self):
        # 干净剪法：每 500ms 一次切换（任意连续 4 次跨度 1500ms ≥ 1000），共 11 次
        s = seg(duration_ms=6000, switches_ms=list(range(500, 6000, 500)),
                keep_end_ms=6000)
        timeline = core.build_timeline([s])
        self.assertEqual(core.find_dense_windows(timeline["switches"]), [])
        for fps in sched.ALLOWED_FPS:
            result = sched.schedule_timeline(timeline, fps)
            self.assertTrue(result["feasible"], f"fps={fps} 应可排")
            self.assertEqual(
                sched.verify_schedule(result, timeline), [],
                f"fps={fps} 独立复核发现违规",
            )
            frames = [r["frame"] for r in result["frame_switches"]]
            self.assertEqual(len(frames), len(timeline["switches"]))
            self.assertTrue(all(0 < f < result["total_frames"] for f in frames))
            self.assertEqual(frames, sorted(set(frames)))  # 严格递增


class BlockedScheduleTests(unittest.TestCase):
    def test_adjacent_switches_fighting_same_frame_is_blocked(self):
        # 10ms=0.24帧、20ms=0.48帧 @24fps：候选帧都是 {0,1}；第一个取 1，
        # 第二个严格递增要求 ≥2 而候选只有 0/1 → 卡死
        s = seg(switches_ms=[10, 20], keep_end_ms=2000)
        result = sched.schedule_segments([s], 24)
        self.assertFalse(result["feasible"])
        blocked = result["blocked"]
        self.assertEqual(blocked["time_ms"], 20)
        self.assertEqual(blocked["allowed_frames"], [0, 1])
        self.assertEqual(blocked["required_min_frame"], 2)
        self.assertTrue(any("争同一帧" in r for r in blocked["reasons"]))
        # 卡住前已排好的行保留（第 0 帧 + 第一个切换）
        self.assertEqual([r["frame"] for r in result["rows"]], [0, 1])
        # 独立复核也确认该剪法在此帧率下无合规排法（唯一可行帧都被占）
        self.assertTrue(any("无法" in r or "争同一帧" in r for r in blocked["reasons"]))

    def test_switch_near_end_blocked_when_ceil_hits_total_frame(self):
        # 30fps、成片 100ms → 总帧 3（合法切换帧 1、2）。
        # 切换@80ms=2.4 帧 → 贪心取 floor 2；切换@90ms=2.7 帧 → 候选 2/3：
        # 2 被上一切换占用（严格递增下界 3），3 == 总帧数（须 < 3）→ 卡死。
        s = seg(duration_ms=100, switches_ms=[80, 90],
                keep_start_ms=0, keep_end_ms=100)
        result = sched.schedule_segments([s], 30)
        self.assertFalse(result["feasible"])
        blocked = result["blocked"]
        self.assertEqual(blocked["time_ms"], 90)
        self.assertEqual(blocked["allowed_frames"], [2, 3])
        self.assertEqual(blocked["required_min_frame"], 3)
        self.assertEqual(blocked["total_frames"], 3)
        joined = "；".join(blocked["reasons"])
        self.assertIn("争同一帧", joined)
        self.assertIn("总帧数", joined)

    def test_near_end_alone_is_saved_by_floor(self):
        # 单个贴近末尾的切换：ceil 越界但 floor=末帧合法，应正常排下
        s = seg(duration_ms=100, switches_ms=[90], keep_start_ms=0, keep_end_ms=100)
        result = sched.schedule_segments([s], 30)
        self.assertTrue(result["feasible"])
        self.assertEqual(result["frame_switches"][0]["frame"], 2)  # floor(2.7)
        self.assertEqual(result["frame_switches"][0]["rounding"], "floor")

    def test_dense_quad_after_rounding_blocked_in_core(self):
        # 帧级四连规则的独立验证（生产中带毫秒预警的剪法过不了通过闸门，到不了排表；
        # 但 scheduler 自身仍须强制该规则）：
        # 24fps 下 t=[1,335,669,1000]（毫秒跨度 999，本身也触发毫秒预警）：
        # 精确帧 .024/8.04/16.056/24 → 第 1 个只能 ceil 1；
        # 第四切要求 anchor(1)+24=25，而它只有 24 帧 → 卡死
        s = seg(switches_ms=[1, 335, 669, 1000], duration_ms=5000, keep_end_ms=5000)
        result = sched.schedule_segments([s], 24)
        self.assertFalse(result["feasible"])
        blocked = result["blocked"]
        self.assertEqual(blocked["time_ms"], 1000)
        self.assertEqual(blocked["allowed_frames"], [24])
        self.assertEqual(blocked["required_min_frame"], 25)

    def test_frame_level_dense_quad_caught_by_verify_on_forced_rows(self):
        # 在真实可行排表上把 4 个切换帧篡改成首末不足一秒，验证 verify 的独立防线
        s = seg(duration_ms=6000, switches_ms=list(range(500, 6000, 500)),
                keep_end_ms=6000)
        scheduled = sched.schedule_segments([s], 24)
        self.assertTrue(scheduled["feasible"])
        timeline = scheduled["timeline"]
        tampered = {
            **scheduled,
            "frame_switches": [
                {**r, "frame": f} for r, f in zip(
                    scheduled["frame_switches"], (1, 8, 16, 24, *range(60, 67))
                )
            ],
        }
        violations = sched.verify_schedule(tampered, timeline)
        self.assertTrue(any("不足一秒四连" in v for v in violations))
        # 原始结果复核必须干净
        self.assertEqual(sched.verify_schedule(scheduled, timeline), [])

    def test_empty_timeline_reports_blocked(self):
        result = sched.schedule_timeline({"total_ms": 0, "pieces": [], "switches": []}, 24)
        self.assertFalse(result["feasible"])
        self.assertIn("没有任何片段", result["blocked"]["reasons"][0])


class CsvRenderTests(unittest.TestCase):
    def test_csv_lines_header_and_rows(self):
        s = seg(initial=core.DARK, switches_ms=[1000], keep_end_ms=2000)
        result = sched.schedule_segments([s], 25)
        lines = sched.to_csv_lines(result)
        self.assertEqual(lines[0], ",".join(sched.CSV_HEADERS))
        self.assertEqual(lines[1].split(",")[0], "0")
        self.assertEqual(lines[1].split(",")[1], "dark")
        # 每行四列
        for line in lines:
            self.assertEqual(len(line.split(",")), 4)
        last = lines[-1].split(",")
        self.assertEqual(last[0], "25")      # 1000ms @25
        self.assertEqual(last[1], "bright")  # 暗 → 切换后亮


class ScheduleApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app = create_app(data_path=self.tmp.name)
        self.client = self.app.test_client()

    def tearDown(self):
        self.tmp.cleanup()

    def _make_passed_clean_edit(self, switches=None):
        state = self.client.get("/api/state").get_json()
        for s in state["segments"]:
            self.client.delete(f"/api/segments/{s['id']}")
        r = self.client.post("/api/segments", json={
            "name": "干净片段", "duration_ms": 5000, "initial": "dark",
            "switches_ms": switches or [1000, 3000],
            "keep_start_ms": 0, "keep_end_ms": 5000,
        })
        self.assertEqual(r.status_code, 201)
        self.client.post("/api/analyze")
        r = self.client.post("/api/pass")
        self.assertEqual(r.status_code, 200)

    def test_schedule_requires_pass_gate(self):
        r = self.client.post("/api/schedule", json={"fps": 25})
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.get_json()["code"], "gate")

    def test_invalid_fps_is_400(self):
        self._make_passed_clean_edit()
        r = self.client.post("/api/schedule", json={"fps": 23})
        self.assertEqual(r.status_code, 400)
        self.assertIn("帧率", r.get_json()["error"])

    def test_schedule_then_download_csv_happy_path(self):
        self._make_passed_clean_edit()
        r = self.client.post("/api/schedule", json={"fps": 25})
        self.assertEqual(r.status_code, 200)
        data = r.get_json()
        sch = data["schedule_result"]
        self.assertTrue(sch["feasible"])
        self.assertEqual(sch["total_frames"], 125)  # 5000ms @25
        self.assertTrue(data["schedule_fresh"])
        # 切换 1000/3000ms @25 → 25/75 帧
        self.assertEqual([r["frame"] for r in sch["frame_switches"]], [25, 75])

        r = self.client.get("/api/schedule.csv?fps=25")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.mimetype, "text/csv")
        body = r.get_data()
        self.assertTrue(body.startswith(b"\xef\xbb\xbf"))  # UTF-8 BOM
        text = body.decode("utf-8-sig")
        lines = text.strip().splitlines()
        self.assertEqual(lines[0], "frame,target,time_ms,source")
        self.assertEqual(lines[1].split(",")[:2], ["0", "dark"])
        self.assertIn("attachment", r.headers["Content-Disposition"])
        self.assertIn("25fps", r.headers["Content-Disposition"])

    def test_download_without_schedule_is_gated(self):
        self._make_passed_clean_edit()
        r = self.client.get("/api/schedule.csv?fps=25")
        self.assertEqual(r.status_code, 409)

    def test_download_fps_mismatch_requires_reschedule(self):
        self._make_passed_clean_edit()
        self.client.post("/api/schedule", json={"fps": 25})
        r = self.client.get("/api/schedule.csv?fps=30")
        self.assertEqual(r.status_code, 409)
        self.assertIn("重新排表", r.get_json()["error"])
        # 用 30fps 重排后即可下载
        self.assertEqual(self.client.post("/api/schedule", json={"fps": 30}).status_code, 200)
        self.assertEqual(self.client.get("/api/schedule.csv?fps=30").status_code, 200)

    def test_edit_after_schedule_invalidates_download(self):
        self._make_passed_clean_edit()
        self.client.post("/api/schedule", json={"fps": 25})
        sid = self.client.get("/api/state").get_json()["segments"][0]["id"]
        # 改剪法 → version+1、passed 失效、schedule 清空
        r = self.client.put(f"/api/segments/{sid}", json={"name": "改了剪法"})
        data = r.get_json()
        self.assertIsNone(data["schedule"])
        self.assertFalse(data["schedule_fresh"])
        r = self.client.get("/api/schedule.csv?fps=25")
        self.assertEqual(r.status_code, 409)
        self.assertIn("重新排表", r.get_json()["error"])

    def test_reset_clears_schedule(self):
        self._make_passed_clean_edit()
        self.client.post("/api/schedule", json={"fps": 24})
        r = self.client.post("/api/reset")
        self.assertIsNone(r.get_json()["schedule"])

    def test_infeasible_schedule_blocks_download_and_names_switch(self):
        # 两个切换 10ms/20ms @24fps 争同一帧 → 排不出
        self._make_passed_clean_edit(switches=[10, 20])
        r = self.client.post("/api/schedule", json={"fps": 24})
        self.assertEqual(r.status_code, 200)
        sch = r.get_json()["schedule_result"]
        self.assertFalse(sch["feasible"])
        self.assertEqual(sch["blocked"]["time_ms"], 20)
        r = self.client.get("/api/schedule.csv?fps=24")
        self.assertEqual(r.status_code, 409)
        self.assertIn("排不进帧表", r.get_json()["error"])

    def test_state_payload_carries_schedule_fields(self):
        data = self.client.get("/api/state").get_json()
        self.assertIn("schedule", data)
        self.assertIn("schedule_fresh", data)
        self.assertIn(24, data["constants"]["allowed_fps"])
        self.assertIn(30, data["constants"]["allowed_fps"])

    def test_seed_with_warning_cannot_reach_schedule(self):
        # 种子剪法有 800ms 四连预警：复核→不能通过→排表也被闸门挡住
        r = self.client.post("/api/analyze")
        self.assertEqual(r.get_json()["review_result"]["warning_count"], 1)
        self.assertEqual(self.client.post("/api/pass").status_code, 409)
        r = self.client.post("/api/schedule", json={"fps": 24})
        self.assertEqual(r.status_code, 409)


if __name__ == "__main__":
    unittest.main(verbosity=2)
