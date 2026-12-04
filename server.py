"""Flask 复核页服务。

启动（本地自测）：
    python3 server.py
环境变量：
    HOST（默认 0.0.0.0）、PORT（默认 8000）、DATA_DIR（默认 ./data）

Docker Compose 见 docker-compose.yml。
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from flask import Flask, Response, jsonify, render_template, request

import review_core as core
import scheduler as sched
from store import ProjectStore, ReviewGateError, ScheduleGateError

BASE_DIR = Path(__file__).resolve().parent


def create_app(data_path: str | os.PathLike[str] | None = None) -> Flask:
    app = Flask(
        __name__,
        template_folder=str(BASE_DIR / "templates"),
        static_folder=str(BASE_DIR / "static"),
    )
    app.config["JSON_AS_ASCII"] = False

    data_dir = data_path or os.environ.get("DATA_DIR", str(BASE_DIR / "data"))
    store = ProjectStore(Path(data_dir) / "state.json")
    app.config["PROJECT_STORE"] = store

    # ---------------- 页面 ----------------
    @app.get("/")
    def index() -> Any:
        return render_template("index.html")

    @app.get("/api/health")
    def health() -> Any:
        return jsonify({"ok": True, "service": "courseware-light-review"})

    # ---------------- 状态快照 ----------------
    def payload() -> dict[str, Any]:
        state = store.snapshot()
        timeline = core.build_timeline(state["segments"])
        review = state.get("review")
        fresh = store.review_fresh(state)
        if state.get("passed"):
            status = "passed"
        elif fresh and review:
            status = "warnings" if review.get("warning_count") else "clean"
        else:
            status = "dirty"
        return {
            **state,
            "status": status,
            "review_fresh": fresh,
            "schedule_fresh": store.schedule_fresh(state),
            "timeline": timeline,
            "constants": {
                "dense_count": core.DENSE_COUNT,
                "dense_span_ms": core.DENSE_SPAN_MS,
                "query_window_ms": core.QUERY_WINDOW_MS,
                "allowed_fps": list(sched.ALLOWED_FPS),
            },
        }

    @app.get("/api/state")
    def get_state() -> Any:
        return jsonify(payload())

    @app.get("/api/timeline")
    def get_timeline() -> Any:
        state = store.snapshot()
        return jsonify({"timeline": core.build_timeline(state["segments"])})

    # ---------------- 片段增删改 / 排序 ----------------
    @app.post("/api/segments")
    def add_segment() -> Any:
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify({"error": "请求体必须是 JSON 对象"}), 400
        try:
            clean = core.validate_segment(data)
        except core.SegmentError as exc:
            return jsonify({"error": str(exc)}), 400
        store.add_segment(clean)
        return jsonify(payload()), 201

    @app.put("/api/segments/<sid>")
    def update_segment(sid: str) -> Any:
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify({"error": "请求体必须是 JSON 对象"}), 400
        try:
            store.update_segment(sid, data)
        except core.SegmentError as exc:
            return jsonify({"error": str(exc)}), 400
        except KeyError:
            return jsonify({"error": f"片段不存在：{sid}"}), 404
        return jsonify(payload())

    @app.delete("/api/segments/<sid>")
    def delete_segment(sid: str) -> Any:
        try:
            store.delete_segment(sid)
        except KeyError:
            return jsonify({"error": f"片段不存在：{sid}"}), 404
        return jsonify(payload())

    @app.post("/api/reorder")
    def reorder() -> Any:
        data = request.get_json(silent=True)
        order = data.get("order") if isinstance(data, dict) else None
        if not isinstance(order, list) or not all(isinstance(x, str) for x in order):
            return jsonify({"error": "请求体需要 {\"order\": [片段id...]}"}), 400
        try:
            store.reorder(order)
        except core.SegmentError as exc:
            return jsonify({"error": str(exc)}), 400
        return jsonify(payload())

    @app.post("/api/reset")
    def reset() -> Any:
        store.reset()
        return jsonify(payload())

    # ---------------- 全片复核 ----------------
    @app.post("/api/analyze")
    def analyze() -> Any:
        review = store.run_review()
        return jsonify(payload() | {"review_result": review})

    # ---------------- 点击时刻查随后一秒（实时，不等全片） ----------------
    @app.post("/api/query")
    def query_next_second() -> Any:
        data = request.get_json(silent=True) or {}
        raw_time = data.get("time_ms", request.args.get("time_ms"))
        try:
            click_ms = core._as_int(raw_time, "成片时刻", minimum=0)
        except core.SegmentError as exc:
            return jsonify({"error": str(exc)}), 400
        state = store.snapshot()
        timeline = core.build_timeline(state["segments"])
        result = core.query_next_second(timeline["switches"], click_ms)
        result["total_ms"] = timeline["total_ms"]
        return jsonify(result)

    @app.get("/api/query")
    def query_next_second_get() -> Any:
        return query_next_second()

    # ---------------- 通过闸门 ----------------
    @app.post("/api/pass")
    def mark_passed() -> Any:
        try:
            store.mark_passed()
        except ReviewGateError as exc:
            return jsonify({"error": str(exc), "code": "gate"}), 409
        return jsonify(payload())

    # ---------------- 帧指令排表（仅已通过剪法） ----------------
    def _parse_fps(data: Any) -> int:
        raw = None
        if isinstance(data, dict):
            raw = data.get("fps", request.args.get("fps"))
        else:
            raw = request.args.get("fps")
        try:
            fps = core._as_int(raw, "帧率")
        except core.SegmentError:
            raise sched.ScheduleError("帧率必须是整数，且只支持 24、25、30 帧/秒")
        if fps not in sched.ALLOWED_FPS:
            raise sched.ScheduleError(
                f"帧率只支持 {sched.ALLOWED_FPS[0]}、{sched.ALLOWED_FPS[1]}、"
                f"{sched.ALLOWED_FPS[2]} 帧/秒"
            )
        return fps

    @app.post("/api/schedule")
    def run_schedule() -> Any:
        try:
            fps = _parse_fps(request.get_json(silent=True))
            schedule = store.run_schedule(fps)
        except sched.ScheduleError as exc:
            return jsonify({"error": str(exc)}), 400
        except ScheduleGateError as exc:
            return jsonify({"error": str(exc), "code": "gate"}), 409
        return jsonify(payload() | {"schedule_result": schedule})

    @app.get("/api/schedule.csv")
    def download_schedule() -> Any:
        try:
            fps = _parse_fps(None)
            schedule = store.get_downloadable_schedule(fps)
        except sched.ScheduleError as exc:
            return jsonify({"error": str(exc)}), 400
        except ScheduleGateError as exc:
            return jsonify({"error": str(exc), "code": "gate"}), 409

        # 下载前再独立复核一遍硬约束，双保险
        state = store.snapshot()
        timeline = core.build_timeline(state["segments"])
        violations = sched.verify_schedule(schedule, timeline)
        if violations:
            return jsonify({"error": "排表复核未通过：" + "；".join(violations),
                            "code": "gate"}), 409

        csv_text = "\n".join(sched.to_csv_lines(schedule)) + "\n"
        filename = f"light-commands-{schedule['fps']}fps-v{schedule['version']}.csv"
        # UTF-8 BOM，方便老师直接用 Excel 打开中文列不乱码
        resp = Response("\ufeff" + csv_text, mimetype="text/csv")
        resp.headers["Content-Type"] = "text/csv; charset=utf-8"
        resp.headers["Content-Disposition"] = f'attachment; filename="{filename}"'
        return resp

    return app


app = create_app()


if __name__ == "__main__":
    host = os.environ.get("HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "8000"))
    app.run(host=host, port=port, threaded=True)
