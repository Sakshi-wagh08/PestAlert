"""PestAlert Flask web server and hardware REST API."""

from __future__ import annotations

import atexit
import os
from typing import Any, Dict

from flask import Flask, jsonify, render_template, request

from pestalert.engine import PestAlertEngine
from pestalert.serial_reader import SerialManager


def create_app(auto_connect: bool = True) -> Flask:
    """Create and configure the hardware-based PestAlert Flask application."""
    app = Flask(__name__, template_folder="templates", static_folder="static")
    engine = PestAlertEngine(auto_connect=auto_connect)
    app.extensions["pestalert_engine"] = engine
    atexit.register(engine.shutdown)

    @app.get("/")
    def index() -> str:
        return render_template("index.html")

    @app.get("/api/status")
    def api_status() -> Any:
        return jsonify(engine.get_status())

    @app.get("/api/sensor-data")
    def api_sensor_data() -> Any:
        return jsonify(engine.get_sensor_data())

    @app.get("/api/history")
    def api_history() -> Any:
        limit = request.args.get("limit", default=120, type=int)
        return jsonify(engine.get_history(limit=limit))

    @app.get("/api/ports")
    def api_ports() -> Any:
        return jsonify(
            {
                "usb_ports": SerialManager.list_usb_ports(),
                "ports": SerialManager.list_ports(),
            }
        )

    @app.post("/api/start")
    def api_start() -> Any:
        return jsonify(engine.start())

    @app.post("/api/stop")
    def api_stop() -> Any:
        return jsonify(engine.stop())

    @app.post("/api/reset")
    def api_reset() -> Any:
        payload: Dict[str, Any] = request.get_json(silent=True) or {}
        recalibrate = bool(payload.get("recalibrate", False))
        return jsonify(engine.reset(recalibrate=recalibrate))

    @app.post("/api/connect")
    def api_connect() -> Any:
        payload: Dict[str, Any] = request.get_json(silent=True) or {}
        port = payload.get("port") or None
        return jsonify(engine.connect_port(port=port))

    @app.post("/api/disconnect")
    def api_disconnect() -> Any:
        return jsonify(engine.disconnect_port())

    return app


app = create_app(auto_connect=True)


if __name__ == "__main__":
    host = os.environ.get("PESTALERT_HOST", "127.0.0.1")
    port = int(os.environ.get("PESTALERT_PORT", "5000"))
    print(f"PestAlert Vibration Analysis Instrument running at http://{host}:{port}")
    app.run(host=host, port=port, debug=False, use_reloader=False, threaded=True)
