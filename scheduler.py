"""明暗控制台帧指令排表 —— 纯计算（不依赖 Flask）。

把复核页算出的成片时间线（毫秒模型，见 ``review_core.build_timeline``）
按给定帧率排成逐帧 CSV 指令。

规则（与任务口径一一对应）
--------------------------
1. 可选帧率 24 / 25 / 30 帧/秒（``ALLOWED_FPS``）。
2. 总帧数 = ``ceil(total_ms / 1000 * fps)``，向上取整；最后一帧为
   ``total_frames - 1``。
3. 第 0 帧写成片开头的初始明暗（第一个保留段沿用原片该刻的明暗）。
4. 成片中每个切换时刻 ``t``（毫秒，可能是**原片时刻**或**拼接处**，
   排表对两类一视同仁、全部保留）对应精确帧位 ``f = t * fps / 1000``；
   排到的实际帧只能是它向上或向下取整得到的两个整数帧：
   ``floor(f)`` 或 ``ceil(f)``（恰为整数时二者相同）。
5. 各切换实际帧号必须**严格递增**，且都在第 0 帧之后、总帧数之前
   （``0 < frame < total_frames``）。
6. 按实际帧时刻仍不得出现“连续四次切换首末不足一秒”的四连：
   即任意连续 4 个排好的切换，首末帧差对应的时间必须 ``>= 1000 ms``，
   等价于首末帧号差 ``>= fps``（恰好 1000 ms 不算违规，与
   ``review_core.DENSE_SPAN_MS`` 的严格阈值同口径）。
7. 多种合规排法时任选一种；本模块采用“贪心取最小可行帧”：按时间顺序，
   每个切换在 ``{floor(f), ceil(f)}`` 中选满足全部下界的最小帧。
   所有约束（严格递增、四连）都只对后续切换施加**下界**，因此取最小
   可行帧不会牺牲后续可行性——若贪心在某处无解，则不存在任何合规排法。
8. 排不出时返回 ``feasible=False``，并指出卡住的是哪一个切换（时刻、
   类型、原出处、允许落到的帧、被哪条约束卡住），不产出 CSV 下载。
"""

from __future__ import annotations

import math
from typing import Any, Iterable

from review_core import (
    BRIGHT,
    DARK,
    DENSE_COUNT,
    KIND_SPLICE,
    KIND_SOURCE,
    STATE_LABEL,
    build_timeline,
)

ALLOWED_FPS = (24, 25, 30)

CSV_HEADERS = ("frame", "target", "time_ms", "source")
TARGET_VALUE = {DARK: "dark", BRIGHT: "bright"}


class ScheduleError(ValueError):
    """排表请求不合法（帧率不支持等）。"""


def exact_frame(time_ms: int, fps: int) -> float:
    """切换毫秒时刻对应的精确帧位（可能非整数）。"""
    return int(time_ms) * fps / 1000.0


def candidate_frames(time_ms: int, fps: int) -> tuple[int, int]:
    """某切换允许落到的两个帧：精确帧位向下、向上取整（整数时相同）。"""
    f = exact_frame(time_ms, fps)
    lo = math.floor(f)
    hi = math.ceil(f)
    return lo, hi


def total_frames(total_ms: int, fps: int) -> int:
    """总帧数 = 成片毫秒换算帧位后向上取整（至少 1 帧）。"""
    return max(1, math.ceil(int(total_ms) * fps / 1000.0))


def _switch_origin(sw: dict[str, Any]) -> str:
    """网页/CSV 的“原出处”说明：原片时刻或拼接处，带完整位置信息。"""
    if sw["kind"] == KIND_SPLICE:
        return (
            f"拼接处｜{sw['segment_name']}（成片 {sw['time_ms']} ms；"
            f"{sw.get('change_text', '')}）"
        )
    return (
        f"原片时刻｜片段「{sw['segment_name']}」内 {sw['source_time_ms']} ms"
        f"（映射成片 {sw['time_ms']} ms；{sw.get('change_text', '')}）"
    )


def schedule_timeline(
    timeline: dict[str, Any],
    fps: int,
    dense_count: int = DENSE_COUNT,
) -> dict[str, Any]:
    """对一条已构建的时间线排帧指令。

    返回 dict：
      feasible=True 时含 ``rows``（第 0 帧 + 每个切换一行，按帧号升序）、
      ``total_frames``、``frame_switches``（切换行，不含第 0 帧）等；
      feasible=False 时含 ``blocked``（卡住的切换）与 ``partial_rows``
      （卡住前已排好的行，便于页面展示）。
    """
    if not isinstance(fps, int) or isinstance(fps, bool) or fps not in ALLOWED_FPS:
        raise ScheduleError(f"帧率只支持 {ALLOWED_FPS[0]}、{ALLOWED_FPS[1]}、{ALLOWED_FPS[2]} 帧/秒")

    total_ms = int(timeline["total_ms"])
    pieces = timeline["pieces"]
    switches = sorted(timeline["switches"], key=lambda s: (s["time_ms"], s.get("order", 0)))
    total = total_frames(total_ms, fps)

    if not pieces:
        return {
            "fps": fps,
            "feasible": False,
            "total_ms": total_ms,
            "total_frames": total,
            "blocked": {
                "switch_id": None,
                "reasons": ["当前剪法没有任何片段，无法排表"],
                "allowed_frames": [],
                "required_min_frame": 1,
            },
            "rows": [],
            "frame_switches": [],
        }

    initial_state = pieces[0]["head_state"]
    rows: list[dict[str, Any]] = [{
        "frame": 0,
        "target": TARGET_VALUE[initial_state],
        "target_label": STATE_LABEL[initial_state],
        "time_ms": 0,
        "source": "第 0 帧｜成片开头初始明暗（保留段开头沿用原片该刻明暗）",
        "kind": "initial",
    }]

    chosen: list[dict[str, Any]] = []   # 已排切换的行（按帧升序）
    current_state = initial_state

    for sw in switches:
        lo, hi = candidate_frames(sw["time_ms"], fps)
        last_frame = chosen[-1]["frame"] if chosen else None

        # 约束 1：严格递增，且在 (0, total) 之内
        lower_bound = max(1, (last_frame + 1) if last_frame is not None else 1)

        # 约束 2：连续 dense_count 次切换首末帧差 >= fps（不足一秒四连）
        if len(chosen) >= dense_count - 1:
            anchor = chosen[-(dense_count - 1)]["frame"]
            lower_bound = max(lower_bound, anchor + fps)

        # 在 {floor, ceil} 中取满足下界的最小帧
        if lo >= lower_bound and 0 < lo < total:
            frame = lo
        elif hi >= lower_bound and 0 < hi < total:
            frame = hi
        else:
            blocked = {
                "switch_id": sw.get("id"),
                "order": sw.get("order"),
                "time_ms": sw["time_ms"],
                "kind": sw["kind"],
                "kind_label": sw["kind_label"],
                "position_label": sw.get("position_label", ""),
                "location_detail": sw.get("location_detail", ""),
                "change_text": sw.get("change_text", ""),
                "exact_frame": exact_frame(sw["time_ms"], fps),
                "allowed_frames": [lo, hi] if lo != hi else [lo],
                "required_min_frame": lower_bound,
                "total_frames": total,
                "fps": fps,
                "reasons": _block_reasons(sw, lo, hi, lower_bound, last_frame, fps, total),
            }
            return {
                "fps": fps,
                "feasible": False,
                "total_ms": total_ms,
                "total_frames": total,
                "blocked": blocked,
                "rows": rows + chosen,
                "frame_switches": chosen,
                "switch_count": len(switches),
            }

        current_state = sw["to_state"]
        chosen.append({
            "frame": frame,
            "target": TARGET_VALUE[current_state],
            "target_label": STATE_LABEL[current_state],
            "time_ms": round(frame * 1000 / fps, 3),
            "source": _switch_origin(sw),
            "kind": sw["kind"],
            "source_time_ms": sw.get("source_time_ms"),
            "original_time_ms": sw["time_ms"],
            "exact_frame": exact_frame(sw["time_ms"], fps),
            "rounding": "exact" if frame == lo == hi else ("floor" if frame == lo else "ceil"),
            "switch_id": sw.get("id"),
            "change_text": sw.get("change_text", ""),
        })

    rows.extend(chosen)
    return {
        "fps": fps,
        "feasible": True,
        "total_ms": total_ms,
        "total_frames": total,
        "rows": rows,
        "frame_switches": chosen,
        "switch_count": len(switches),
        "blocked": None,
    }


def _block_reasons(
    sw: dict[str, Any],
    lo: int,
    hi: int,
    lower_bound: int,
    last_frame: int | None,
    fps: int,
    total: int,
) -> list[str]:
    """卡住原因的中文明细（每条约束单独判断，可能多条同时命中）。"""
    reasons: list[str] = []
    if lo <= 0:
        reasons.append(
            f"切换在成片 {sw['time_ms']} ms，精确帧位 {exact_frame(sw['time_ms'], fps)}，"
            "向下取整落到第 0 帧；切换帧号必须在第 0 帧之后"
        )
    if hi >= total:
        reasons.append(
            f"切换在成片 {sw['time_ms']} ms，向上取整为第 {hi} 帧，"
            f"但总帧数只有 {total}（末帧 {total - 1}），切换帧号必须在总帧数之前"
        )
    if last_frame is not None and lo <= last_frame:
        reasons.append(
            f"与上一个切换争同一帧：上一切换已占第 {last_frame} 帧，"
            f"本切换允许的 {lo}/{hi} 帧无法保证帧号严格递增"
        )
    if lower_bound > hi and (last_frame is None or lo > last_frame):
        reasons.append(
            f"为避免连续四次切换首末不足一秒，本切换最早只能排第 {lower_bound} 帧"
            f"（四连首末帧差须 ≥ {fps} 帧），但允许的帧只有 {lo}/{hi}"
        )
    if not reasons:
        reasons.append(
            f"允许的帧 {lo}/{hi} 均早于约束要求的最早帧 {lower_bound}，无帧可排"
        )
    return reasons


def schedule_segments(segments: Iterable[dict[str, Any]], fps: int) -> dict[str, Any]:
    """便捷入口：从片段直接构建时间线并排表。"""
    timeline = build_timeline(segments)
    result = schedule_timeline(timeline, fps)
    result["timeline"] = timeline
    return result


def verify_schedule(result: dict[str, Any], timeline: dict[str, Any]) -> list[str]:
    """对排表结果做独立复核，返回违规说明列表（空列表表示全部合规）。

    用于测试与下载前的最后防线：重算一遍所有硬约束，而不是相信贪心过程。
    """
    violations: list[str] = []
    if not result.get("feasible"):
        violations.append("排表本身标记为不可行")
        return violations
    fps = result["fps"]
    frames = [r["frame"] for r in result["frame_switches"]]

    if result["total_frames"] != total_frames(timeline["total_ms"], fps):
        violations.append("总帧数与向上取整口径不符")
    if any(f <= 0 or f >= result["total_frames"] for f in frames):
        violations.append("存在切换帧落在 (0, total_frames) 之外")
    if any(frames[i] >= frames[i + 1] for i in range(len(frames) - 1)):
        violations.append("切换帧号未严格递增")

    # 每个切换确实只落在 floor/ceil 两个允许帧上
    for row, sw in zip(result["frame_switches"],
                       sorted(timeline["switches"], key=lambda s: s["time_ms"])):
        lo, hi = candidate_frames(sw["time_ms"], fps)
        if row["frame"] not in (lo, hi):
            violations.append(
                f"切换 {sw['time_ms']} ms 排到第 {row['frame']} 帧，"
                f"超出允许的取整帧 {lo}/{hi}"
            )

    # 不足一秒四连：首末帧差 >= fps
    for i in range(0, len(frames) - DENSE_COUNT + 1):
        span_frames = frames[i + DENSE_COUNT - 1] - frames[i]
        if span_frames < fps:
            violations.append(
                f"第 {i + 1}–{i + DENSE_COUNT} 次切换首末仅 {span_frames} 帧"
                f"（{span_frames * 1000 / fps:g} ms < 1000 ms），构成不足一秒四连"
            )

    # 第 0 帧与初始明暗
    if not result["rows"] or result["rows"][0]["frame"] != 0:
        violations.append("缺少第 0 帧指令")
    elif timeline["pieces"]:
        expect = TARGET_VALUE[timeline["pieces"][0]["head_state"]]
        if result["rows"][0]["target"] != expect:
            violations.append("第 0 帧初始明暗与保留段开头明暗不一致")
    return violations


def to_csv_lines(result: dict[str, Any]) -> list[str]:
    """把可行排表渲染成 CSV 文本行（含表头，UTF-8；下载时另加 BOM 供 Excel）。"""
    import csv
    import io

    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(CSV_HEADERS)
    for row in result["rows"]:
        if row["frame"] == 0:
            time_value = ""
        else:
            t = row["time_ms"]
            time_value = str(int(t)) if float(t).is_integer() else str(t)
        writer.writerow([
            row["frame"],
            row["target"],
            time_value,
            row["source"],
        ])
    return buf.getvalue().splitlines()
