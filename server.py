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

from flask import Flask, jsonify, render_template, request

import review_core as core
from store import ProjectStore, ReviewGateError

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
            "timeline": timeline,
            "constants": {
                "dense_count": core.DENSE_COUNT,
                "dense_span_ms": core.DENSE_SPAN_MS,
                "query_window_ms": core.QUERY_WINDOW_MS,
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

    return app


app = create_app()


if __name__ == "__main__":
    host = os.environ.get("HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "8000"))
    app.run(host=host, port=port, threaded=True)
