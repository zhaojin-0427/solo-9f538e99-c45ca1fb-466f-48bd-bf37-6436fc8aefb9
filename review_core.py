"""课件明暗切换复核 —— 纯计算核心（不依赖 Flask）。

数据模型（均为普通 dict，便于 JSON 序列化与测试）
------------------------------------------------
segment（片段，对应原片里的一段素材）::

    {
      "id": "s1",
      "name": "开场讲解",
      "duration_ms": 12000,          # 片段原时长（毫秒，正整数）
      "initial": "dark",             # 片段起点（原片 0 ms）的明暗：bright | dark
      "switches_ms": [1000, 1300],   # 片段内明暗切换时刻（相对片段起点的毫秒偏移）
      "keep_start_ms": 200,          # 保留区间起点（含）
      "keep_end_ms": 1600            # 保留区间终点（不含）
    }

约定
----
1. 所有时刻为整数毫秒。切换事件在 ``t`` 这一毫秒生效：
   ``brightness_at(seg, x)`` = 初始明暗按 ``t <= x`` 的切换次数翻转。
2. 保留区间 ``[keep_start_ms, keep_end_ms)`` 含起点、不含终点。
3. 保留段开头沿用原片在 ``keep_start_ms`` 该刻的明暗（恰好在该刻的切换
   已体现在开头状态里）。
4. 计入成片的“原片切换”只有满足 ``keep_start < t < keep_end`` 的事件；
   ``t == keep_start`` 被吸收为保留段开头状态，``t == keep_end`` 落在
   保留区间之外。
5. 拼接处仅当左保留段末态与右保留段首态不同时，计一次切换。
6. 过密预警：成片切换序列中连续 4 次切换，首末时刻之差 < 1000 ms
   （“不足 1000”为严格小于；恰好 1000 ms 不预警）。
"""

from __future__ import annotations

from typing import Any, Iterable

DARK = "dark"
BRIGHT = "bright"
STATES = (DARK, BRIGHT)
STATE_LABEL = {DARK: "暗", BRIGHT: "亮"}

KIND_SOURCE = "source"      # 来自原片片段内部的切换
KIND_SPLICE = "splice"      # 拼接处因两侧明暗不同而产生的切换
KIND_LABEL = {KIND_SOURCE: "原片时刻", KIND_SPLICE: "拼接处"}

DENSE_COUNT = 4          # 连续切换次数
DENSE_SPAN_MS = 1000     # 首末相隔阈值（毫秒，严格小于）
QUERY_WINDOW_MS = 1000   # 点查“随后一秒”窗口


class SegmentError(ValueError):
    """片段数据不合法。"""


def opposite(state: str) -> str:
    return BRIGHT if state == DARK else DARK


def state_label(state: str) -> str:
    return STATE_LABEL.get(state, state)


def brightness_at(segment: dict[str, Any], offset_ms: int) -> str:
    """原片在片段偏移 ``offset_ms`` 处的明暗（含恰在该刻生效的切换）。"""
    toggles = sum(1 for t in segment.get("switches_ms", []) if t <= offset_ms)
    state = segment["initial"]
    return state if toggles % 2 == 0 else opposite(state)


def _as_int(value: Any, field: str, *, minimum: int | None = None) -> int:
    if isinstance(value, bool):
        raise SegmentError(f"字段「{field}」必须是整数毫秒，不能是布尔值")
    if isinstance(value, int):
        result = value
    elif isinstance(value, float) and value.is_integer():
        result = int(value)
    elif isinstance(value, str) and value.strip().lstrip("-").isdigit():
        result = int(value.strip())
    else:
        raise SegmentError(f"字段「{field}」必须是整数毫秒")
    if minimum is not None and result < minimum:
        raise SegmentError(f"字段「{field}」不能小于 {minimum}")
    return result


def parse_switch_ms(value: Any, duration_ms: int) -> list[int]:
    """把切换毫秒输入（列表、逗号/空格分隔字符串）清洗为排序去重后的列表。"""
    if value is None or value == "":
        return []
    if isinstance(value, str):
        tokens = [tok for tok in str(value).replace("，", ",").replace(";", ",")
                  .replace("；", ",").replace("\n", ",").split(",")]
        raw: list[Any] = []
        for tok in tokens:
            for part in tok.split():
                if part.strip():
                    raw.append(part.strip())
    elif isinstance(value, (list, tuple)):
        raw = list(value)
    else:
        raise SegmentError("切换毫秒必须是毫秒数列表，或用逗号分隔的文本")

    times: list[int] = []
    for item in raw:
        t = _as_int(item, "切换毫秒")
        if t <= 0 or t >= duration_ms:
            raise SegmentError(
                f"切换毫秒 {t} 必须在片段时长范围内（0 < t < {duration_ms}）"
            )
        times.append(t)
    return sorted(set(times))


def validate_segment(data: dict[str, Any], existing: dict[str, Any] | None = None) -> dict[str, Any]:
    """校验并清洗一个片段的字段；``existing`` 用于部分更新时合并。

    返回可直接入库的干净 dict（不含 id；id 由 store 分配）。
    """
    if not isinstance(data, dict):
        raise SegmentError("请求体必须是片段字段对象")
    merged = dict(existing or {})
    merged.update({k: v for k, v in data.items() if k != "id"})

    name = str(merged.get("name", "")).strip()
    if not name:
        raise SegmentError("片段名称不能为空")
    if len(name) > 60:
        raise SegmentError("片段名称最长 60 个字符")

    duration = _as_int(merged.get("duration_ms"), "时长", minimum=1)
    initial = merged.get("initial")
    if initial not in STATES:
        raise SegmentError("初始明暗必须是 bright（亮）或 dark（暗）")

    switches = parse_switch_ms(merged.get("switches_ms", []), duration)

    keep_start = _as_int(merged.get("keep_start_ms", 0), "保留起点", minimum=0)
    keep_end = _as_int(merged.get("keep_end_ms", duration), "保留终点", minimum=1)
    if keep_start >= duration:
        raise SegmentError(f"保留起点 {keep_start} 必须小于片段时长 {duration}")
    if keep_end > duration:
        raise SegmentError(f"保留终点 {keep_end} 不能超过片段时长 {duration}")
    if keep_start >= keep_end:
        raise SegmentError(
            f"保留区间必须满足 起点 < 终点（当前 [{keep_start}, {keep_end})）"
        )

    return {
        "name": name,
        "duration_ms": duration,
        "initial": initial,
        "switches_ms": switches,
        "keep_start_ms": keep_start,
        "keep_end_ms": keep_end,
    }


def _change_text(before: str, after: str) -> str:
    return f"{state_label(before)} → {state_label(after)}"


def build_timeline(segments: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """按给定顺序把片段保留区间拼成成片，产出片段块与全部切换点。"""
    seg_list = list(segments)
    pieces: list[dict[str, Any]] = []
    switches: list[dict[str, Any]] = []
    cursor = 0  # 成片时间游标（毫秒）

    for order_index, seg in enumerate(seg_list):
        a = int(seg["keep_start_ms"])
        b = int(seg["keep_end_ms"])
        length = b - a
        head_state = brightness_at(seg, a)                 # 原片该刻的明暗
        tail_state = brightness_at(seg, b - 1)              # 保留段最后一个毫秒的明暗

        piece = {
            "id": seg.get("id", f"seg-{order_index}"),
            "name": seg["name"],
            "order": order_index,
            "source_duration_ms": int(seg["duration_ms"]),
            "keep_start_ms": a,
            "keep_end_ms": b,
            "kept_ms": length,
            "film_start_ms": cursor,
            "film_end_ms": cursor + length,
            "head_state": head_state,
            "tail_state": tail_state,
            "head_label": state_label(head_state),
            "tail_label": state_label(tail_state),
            "initial": seg["initial"],
            "initial_label": state_label(seg["initial"]),
        }
        pieces.append(piece)

        # 原片内部切换：严格落在保留区间内部
        for t in seg.get("switches_ms", []):
            t = int(t)
            if a < t < b:
                film_time = cursor + (t - a)
                before = brightness_at(seg, t - 1)
                after = brightness_at(seg, t)
                switches.append({
                    "id": f"{piece['id']}:src:{t}",
                    "time_ms": film_time,
                    "kind": KIND_SOURCE,
                    "kind_label": KIND_LABEL[KIND_SOURCE],
                    "segment_id": piece["id"],
                    "segment_name": seg["name"],
                    "source_time_ms": t,
                    "position_label": f"原片时刻｜片段「{seg['name']}」内 {t} ms",
                    "location_detail": (
                        f"原片片段「{seg['name']}」在其起点后 {t} ms 发生切换；"
                        f"该片段保留 [{a}, {b})，映射到成片 {film_time} ms。"
                    ),
                    "from_state": before,
                    "to_state": after,
                    "change_text": _change_text(before, after),
                })

        cursor += length

    total_ms = cursor

    # 拼接处：相邻保留段末态/首态不同才计一次
    for left, right in zip(pieces, pieces[1:]):
        if left["tail_state"] != right["head_state"]:
            film_time = left["film_end_ms"]
            switches.append({
                "id": f"splice:{left['id']}>{right['id']}",
                "time_ms": film_time,
                "kind": KIND_SPLICE,
                "kind_label": KIND_LABEL[KIND_SPLICE],
                "segment_id": None,
                "segment_name": f"{left['name']} → {right['name']}",
                "source_time_ms": None,
                "position_label": (
                    f"拼接处｜「{left['name']}」→「{right['name']}」"
                    f"（成片 {film_time} ms）"
                ),
                "location_detail": (
                    f"拼接处位于成片 {film_time} ms：左段「{left['name']}」保留 "
                    f"[{left['keep_start_ms']}, {left['keep_end_ms']})，末态为"
                    f"「{left['tail_label']}」；右段「{right['name']}」保留 "
                    f"[{right['keep_start_ms']}, {right['keep_end_ms']})，开头沿用"
                    f"原片该刻明暗为「{right['head_label']}」；两侧不同，计 1 次切换。"
                ),
                "from_state": left["tail_state"],
                "to_state": right["head_state"],
                "change_text": _change_text(left["tail_state"], right["head_state"]),
                "left_piece_id": left["id"],
                "right_piece_id": right["id"],
            })

    switches.sort(key=lambda s: (s["time_ms"], 0 if s["kind"] == KIND_SOURCE else 1, s["id"]))
    for idx, sw in enumerate(switches, start=1):
        sw["order"] = idx

    return {"total_ms": total_ms, "pieces": pieces, "switches": switches}


def find_dense_windows(
    switches: list[dict[str, Any]],
    count: int = DENSE_COUNT,
    span_ms: int = DENSE_SPAN_MS,
) -> list[dict[str, Any]]:
    """找出所有“连续 ``count`` 次切换首末相隔 < ``span_ms``”的窗口。

    每个返回窗口包含这 ``count`` 个切换的完整位置信息（原片时刻或拼接处）。
    重叠窗口会分别列出（例如连续 5 次都很密时返回两个四元组）。
    """
    ordered = sorted(switches, key=lambda s: s["time_ms"])
    windows: list[dict[str, Any]] = []
    for i in range(0, len(ordered) - count + 1):
        group = ordered[i:i + count]
        span = group[-1]["time_ms"] - group[0]["time_ms"]
        if span < span_ms:
            windows.append({
                "id": f"dense-{len(windows) + 1}",
                "seq_start": group[0].get("order", i + 1),
                "seq_end": group[-1].get("order", i + count),
                "first_time_ms": group[0]["time_ms"],
                "last_time_ms": group[-1]["time_ms"],
                "span_ms": span,
                "threshold_ms": span_ms,
                "switches": group,
            })
    return windows


def query_next_second(
    switches: list[dict[str, Any]],
    click_ms: int,
    window_ms: int = QUERY_WINDOW_MS,
) -> dict[str, Any]:
    """查询成片 ``click_ms`` 起随后一秒 ``[click, click+window)`` 内的切换。

    含点击时刻本身（若该刻恰为切换点也列出），不含右端点。
    """
    start = int(click_ms)
    end = start + int(window_ms)
    hits = [s for s in sorted(switches, key=lambda s: s["time_ms"])
            if start <= s["time_ms"] < end]
    return {
        "click_ms": start,
        "range_start_ms": start,
        "range_end_ms": end,
        "window_ms": window_ms,
        "count": len(hits),
        "switches": hits,
    }


def analyze(segments: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """全片复核：构建时间线 + 密集窗口，返回完整结果。"""
    timeline = build_timeline(segments)
    warnings = find_dense_windows(timeline["switches"])
    return {
        "total_ms": timeline["total_ms"],
        "switch_count": len(timeline["switches"]),
        "warning_count": len(warnings),
        "warnings": warnings,
        "timeline": timeline,
    }
