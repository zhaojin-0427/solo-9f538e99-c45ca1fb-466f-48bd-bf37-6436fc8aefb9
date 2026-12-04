"""项目状态：片段数据、复核结果、通过标记与 JSON 持久化。"""

from __future__ import annotations

import copy
import json
import os
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import review_core as core
import scheduler as sched


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def seed_state() -> dict[str, Any]:
    """内置示例剪法。

    刻意构造一组“连续四次切换、首末相隔 800 ms”的密集窗口，且四次中
    第 2、3 次之间是拼接处，用于直接演示预警与位置标注：

      成片  900 ms  原片「开场概念」@1100
      成片 1200 ms  原片「开场概念」@1400
      成片 1400 ms  拼接处「开场概念」→「公式推导」（末亮 / 首暗，不同）
      成片 1700 ms  原片「公式推导」@300
    首末 1700 - 900 = 800 < 1000 → 预警。
    """
    segments = [
        {
            "id": "seg-opener",
            "name": "开场概念",
            "duration_ms": 12000,
            "initial": core.DARK,
            # 100ms 的切换落在保留起点 200 之前：仍决定保留段开头为“亮”
            "switches_ms": [100, 1100, 1400, 7200, 9800],
            "keep_start_ms": 200,
            "keep_end_ms": 1600,
        },
        {
            "id": "seg-formula",
            "name": "公式推导",
            "duration_ms": 8000,
            "initial": core.DARK,
            # 保留 [0,3000)：300 映射到成片 1400+300=1700
            "switches_ms": [300, 2100, 4500],
            "keep_start_ms": 0,
            "keep_end_ms": 3000,
        },
        {
            "id": "seg-case",
            "name": "案例演示",
            "duration_ms": 15000,
            "initial": core.DARK,
            "switches_ms": [1500, 4000, 8000, 12000],
            "keep_start_ms": 0,
            "keep_end_ms": 15000,
        },
        {
            "id": "seg-summary",
            "name": "课堂小结",
            "duration_ms": 6000,
            "initial": core.DARK,
            "switches_ms": [900, 2600, 4200],
            "keep_start_ms": 0,
            "keep_end_ms": 6000,
        },
    ]
    return {
        "version": 1,
        "segments": segments,
        "review": None,   # 最近一次全片复核 {version, ran_at, ...warnings}
        "passed": False, # 是否基于“当前 version”被显式标记通过
        # 最近一次帧指令排表 {version, fps, ran_at, feasible, ...行与卡住诊断}；
        # 改剪法/恢复示例/换帧率重排都会替换或失效它
        "schedule": None,
        "created_at": _now_iso(),
        "updated_at": _now_iso(),
    }


class ReviewGateError(RuntimeError):
    """不满足标记通过的条件。"""


class ScheduleGateError(RuntimeError):
    """不满足帧指令排表/下载的前置条件。"""


class ProjectStore:
    def __init__(self, data_path: str | os.PathLike[str]):
        self.path = Path(data_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.state: dict[str, Any] = self._load()

    # ---------- 持久化 ----------
    def _load(self) -> dict[str, Any]:
        if self.path.exists():
            try:
                with self.path.open("r", encoding="utf-8") as fh:
                    data = json.load(fh)
                if isinstance(data, dict) and isinstance(data.get("segments"), list):
                    data.setdefault("version", 1)
                    data.setdefault("review", None)
                    data.setdefault("passed", False)
                    data.setdefault("schedule", None)
                    return data
            except (json.JSONDecodeError, OSError):
                backup = self.path.with_suffix(".corrupt.json")
                try:
                    self.path.rename(backup)
                except OSError:
                    pass
        state = seed_state()
        self._write_locked(state)
        return state

    def _write_locked(self, state: dict[str, Any]) -> None:
        tmp = self.path.with_name(self.path.name + ".tmp")
        with tmp.open("w", encoding="utf-8") as fh:
            json.dump(state, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, self.path)

    def _persist(self) -> None:
        self.state["updated_at"] = _now_iso()
        self._write_locked(self.state)

    # ---------- 读取 ----------
    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return copy.deepcopy(self.state)

    def ordered_segments(self) -> list[dict[str, Any]]:
        with self._lock:
            return copy.deepcopy(self.state["segments"])

    def review_fresh(self, state: dict[str, Any] | None = None) -> bool:
        st = state or self.state
        review = st.get("review")
        return bool(review and review.get("version") == st.get("version"))

    def schedule_fresh(self, state: dict[str, Any] | None = None) -> bool:
        st = state or self.state
        schedule = st.get("schedule")
        return bool(schedule and schedule.get("version") == st.get("version"))

    # ---------- 变更 ----------
    def _bump(self) -> None:
        self.state["version"] = int(self.state.get("version", 1)) + 1
        # 剪法一变，通过标记立即失效；旧复核结果保留用于显示“已过期”
        self.state["passed"] = False
        # 排表同样基于旧剪法：立即失效，需重新排表才能下载
        self.state["schedule"] = None

    def add_segment(self, clean: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            seg = {"id": "seg-" + uuid.uuid4().hex[:8], **clean}
            self.state["segments"].append(seg)
            self._bump()
            self._persist()
            return copy.deepcopy(seg)

    def update_segment(self, sid: str, patch: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            for seg in self.state["segments"]:
                if seg["id"] == sid:
                    clean = core.validate_segment(patch, existing=seg)
                    seg.update(clean)
                    self._bump()
                    self._persist()
                    return copy.deepcopy(seg)
            raise KeyError(sid)

    def delete_segment(self, sid: str) -> None:
        with self._lock:
            before = len(self.state["segments"])
            self.state["segments"] = [s for s in self.state["segments"] if s["id"] != sid]
            if len(self.state["segments"]) == before:
                raise KeyError(sid)
            self._bump()
            self._persist()

    def reorder(self, order: list[str]) -> list[dict[str, Any]]:
        with self._lock:
            ids = [s["id"] for s in self.state["segments"]]
            if set(order) != set(ids) or len(order) != len(ids):
                raise core.SegmentError(
                    "排序名单与现有片段不一致，请刷新后重试（需要包含全部片段且不重复）"
                )
            by_id = {s["id"]: s for s in self.state["segments"]}
            self.state["segments"] = [by_id[sid] for sid in order]
            self._bump()
            self._persist()
            return copy.deepcopy(self.state["segments"])

    def reset(self) -> dict[str, Any]:
        with self._lock:
            self.state = seed_state()
            self._persist()
            return copy.deepcopy(self.state)

    # ---------- 复核与通过闸门 ----------
    def run_review(self) -> dict[str, Any]:
        with self._lock:
            result = core.analyze(self.state["segments"])
            review = {
                "version": self.state["version"],
                "ran_at": _now_iso(),
                "total_ms": result["total_ms"],
                "switch_count": result["switch_count"],
                "warning_count": result["warning_count"],
                "warnings": result["warnings"],
            }
            self.state["review"] = review
            # 重新查完后，若仍有预警则通过标记保持 False；无预警也需用户显式标记
            self.state["passed"] = False
            self._persist()
            return copy.deepcopy(review)

    def mark_passed(self) -> dict[str, Any]:
        """只有“当前剪法已查完且零预警”才允许标为通过。"""
        with self._lock:
            review = self.state.get("review")
            if not review or review.get("version") != self.state["version"]:
                raise ReviewGateError("当前剪法尚未完成全片复核（或剪口在复核后被修改），不能标记通过")
            if int(review.get("warning_count", 0)) != 0:
                raise ReviewGateError(
                    f"当前剪法仍有 {review['warning_count']} 组明暗切换过密预警，不能标记通过"
                )
            self.state["passed"] = True
            self._persist()
            return copy.deepcopy(self.state)

    # ---------- 帧指令排表与下载闸门 ----------
    def run_schedule(self, fps: int) -> dict[str, Any]:
        """对当前**已通过**的剪法按帧率排表，结果落盘并返回。

        - 只有当前剪法已标记通过（passed=True，隐含“已复核且零预警”）才允许排表；
        - 排不出（feasible=False）也保存诊断结果，前端展示卡住的切换，
          但下载接口会拒绝；
        - 每次调用都以当前 version 重新排表，天然覆盖旧帧率的结果。
        """
        with self._lock:
            if not self.state.get("passed"):
                raise ScheduleGateError(
                    "只有当前剪法已「全片复核、零预警并标记通过」后才能排帧指令表；"
                    "请先完成复核并标记通过"
                )
            if not isinstance(fps, int) or isinstance(fps, bool) or fps not in sched.ALLOWED_FPS:
                raise sched.ScheduleError(
                    f"帧率只支持 {sched.ALLOWED_FPS[0]}、{sched.ALLOWED_FPS[1]}、"
                    f"{sched.ALLOWED_FPS[2]} 帧/秒"
                )
            timeline = core.build_timeline(self.state["segments"])
            result = sched.schedule_timeline(timeline, fps)
            schedule = {
                "version": self.state["version"],
                "fps": fps,
                "ran_at": _now_iso(),
                "feasible": result["feasible"],
                "total_ms": result["total_ms"],
                "total_frames": result["total_frames"],
                "switch_count": result["switch_count"],
                "rows": result["rows"],
                "frame_switches": result["frame_switches"],
                "blocked": result["blocked"],
            }
            self.state["schedule"] = schedule
            self._persist()
            return copy.deepcopy(schedule)

    def get_downloadable_schedule(self, fps: int | None = None) -> dict[str, Any]:
        """下载闸门：返回可下载的排表，否则抛 ScheduleGateError。

        - 无排表 / 排表基于旧剪法（改剪法、恢复示例后）→ 拒绝；
        - 指定了帧率但与排表帧率不符（换过帧率没重排）→ 拒绝；
        - 排表不可行（卡住）→ 拒绝。
        """
        with self._lock:
            schedule = self.state.get("schedule")
            if not schedule:
                raise ScheduleGateError("还没有排表，请先在复核页选择帧率并重新排表")
            if schedule.get("version") != self.state.get("version"):
                raise ScheduleGateError("剪法已修改或示例已恢复，旧排表已失效，请重新排表后再下载")
            if fps is not None and int(fps) != int(schedule.get("fps")):
                raise ScheduleGateError(
                    f"帧率已改为 {fps} 帧/秒，但当前排表基于 "
                    f"{schedule.get('fps')} 帧/秒，请重新排表后再下载"
                )
            if not schedule.get("feasible"):
                blocked = schedule.get("blocked") or {}
                where = blocked.get("position_label") or f"成片 {blocked.get('time_ms')} ms 处"
                raise ScheduleGateError(
                    f"当前剪法在 {where} 的切换排不进帧表（无合规帧位），"
                    "请调整剪法后重新复核、通过并重新排表"
                )
            return copy.deepcopy(schedule)
