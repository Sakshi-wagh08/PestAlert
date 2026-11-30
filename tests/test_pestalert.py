"""Comprehensive software verification suite for hardware-based PestAlert."""

from __future__ import annotations

import json
import math
from unittest.mock import MagicMock, patch

import pytest
import serial

from app import create_app
from pestalert.engine import PestAlertEngine
from pestalert.serial_reader import SerialManager, parse_telemetry_line
from pestalert.signal_processor import ProcessorConfig, SignalProcessor


def _make_sine_frame(dc: float, amp: float, samples: int = 400) -> list[float]:
    return [
        dc + amp * math.sin(2.0 * math.pi * 10.0 * i / samples)
        for i in range(samples)
    ]


def test_signal_processor_dc_removal_disturbance_and_alert():
    proc = SignalProcessor(
        ProcessorConfig(
            calibration_frames=2,
            possible_event_min_count=2,
            alert_events_per_minute=4,
            event_cooldown_s=0.4,
        )
    )
    quiet = _make_sine_frame(2048.0, 5.0)
    m0 = proc.process_raw_window(quiet, accel_dyn_g=0.01, now_s=0.0)
    assert m0.piezo_rms == pytest.approx(3.54, abs=0.1)
    proc.process_raw_window(quiet, accel_dyn_g=0.01, now_s=0.5)

    # Large external disturbance rejected
    shock = _make_sine_frame(2048.0, 700.0)
    ms = proc.process_raw_window(shock, accel_dyn_g=0.95, now_s=1.0)
    assert ms.disturbance is True
    assert ms.mode == "EXTERNAL DISTURBANCE"
    assert ms.events_per_minute == 0

    # Valid bursts after holdoff
    burst = _make_sine_frame(2048.0, 110.0)
    last = None
    for t in (3.0, 4.0, 5.0, 6.0):
        last = proc.process_raw_window(burst, accel_dyn_g=0.06, now_s=t)
    assert last is not None
    assert last.events_per_minute == 4
    assert last.mode == "HIGH ACTIVITY"
    assert last.alert is True


def test_json_parser_valid_invalid_and_diagnostic():
    assert parse_telemetry_line("") is None
    assert parse_telemetry_line("# [INIT] Piezo OK") is None
    assert parse_telemetry_line("{not valid json") is None
    assert parse_telemetry_line('{"other": 123}') is None

    valid = json.dumps(
        {
            "piezo_rms": 18.42,
            "piezo_peak": 52,
            "acceleration": 1.012,
            "baseline": 8.1,
            "threshold": 27.0,
            "events_per_minute": 3,
            "disturbance": False,
            "alert": False,
            "mode": "POSSIBLE PEST ACTIVITY",
            "piezo_status": True,
            "mpu_status": True,
        }
    )
    parsed = parse_telemetry_line(valid)
    assert parsed is not None
    assert parsed["piezo_rms"] == 18.42
    assert parsed["piezo_peak"] == 52
    assert parsed["acceleration"] == 1.012
    assert parsed["mode"] == "POSSIBLE PEST ACTIVITY"
    assert parsed["piezo_status"] is True
    assert parsed["mpu_status"] is True


def test_serial_disconnection_busy_port_and_single_thread():
    mgr = SerialManager(baudrate=115200)

    # 1. Busy port error handling
    with patch("pestalert.serial_reader.serial.Serial", side_effect=PermissionError("Access is denied")):
        ok, msg = mgr.connect(port="COM9")
        assert ok is False
        assert "busy" in msg.lower()
        assert mgr.get_status()["connected"] is False

    # 2. Successful open + single thread + clean disconnect
    fake_ser = MagicMock()
    fake_ser.is_open = True
    fake_ser.readline.side_effect = [
        b'{"piezo_rms":12.5,"piezo_peak":30,"acceleration":1.00,"baseline":8.0,"threshold":26.8,"events_per_minute":0,"disturbance":false,"alert":false,"mode":"NORMAL","piezo_status":true,"mpu_status":true}\n',
        serial.SerialException("Device unplugged"),
    ]

    with patch("pestalert.serial_reader.serial.Serial", return_value=fake_ser):
        ok, _ = mgr.connect(port="COM9")
        assert ok is True
        # Wait briefly for reader loop to process packet then hit SerialException
        import time

        time.sleep(0.25)
        status = mgr.get_status()
        assert status["packets_received"] == 1
        assert status["last_packet_time"] is not None
        assert status["connected"] is False
        assert "disconnected" in (status["last_error"] or "").lower()
        assert mgr.has_active_thread() is False


def test_engine_disconnected_never_fakes_data_and_graph_updates_only_on_real_packets():
    engine = PestAlertEngine(auto_connect=False)
    try:
        # Disconnected state: all sensor values must be None ("--" on UI), history empty
        sensor = engine.get_sensor_data()
        assert sensor["connected"] is False
        assert sensor["hardware_status"] == "HARDWARE DISCONNECTED"
        assert sensor["piezo_rms"] is None
        assert sensor["piezo_peak"] is None
        assert sensor["acceleration"] is None
        assert sensor["events_per_minute"] is None
        assert engine.get_history()["count"] == 0

        # Invalid JSON increments nothing in history
        assert engine.ingest_hardware_line("{bad json") is False
        assert engine.get_history()["count"] == 0

        # Valid hardware line updates history
        line = json.dumps(
            {
                "piezo_rms": 24.5,
                "piezo_peak": 78,
                "acceleration": 1.03,
                "baseline": 8.0,
                "threshold": 26.8,
                "events_per_minute": 2,
                "disturbance": False,
                "alert": False,
                "mode": "POSSIBLE PEST ACTIVITY",
                "piezo_status": True,
                "mpu_status": True,
            }
        )
        assert engine.ingest_hardware_line(line) is True
        hist = engine.get_history()
        assert hist["count"] == 1
        assert hist["history"][0]["piezo_rms"] == 24.5
        assert len(hist["event_history"]) == 1
    finally:
        engine.shutdown()


def test_flask_endpoints_and_start_stop_reset():
    flask_app = create_app(auto_connect=False)
    engine = flask_app.extensions["pestalert_engine"]
    client = flask_app.test_client()

    try:
        res_home = client.get("/")
        assert res_home.status_code == 200
        html = res_home.data.decode("utf-8")
        assert "PESTALERT" in html
        assert "VIBRATION ANALYSIS INSTRUMENT" in html
        assert "SIMULATED DATA" not in html
        assert "simulation" not in html.lower()

        # Simulation endpoint removed
        assert client.post("/api/simulation", json={}).status_code == 404

        res_status = client.get("/api/status")
        assert res_status.status_code == 200
        st = res_status.get_json()
        assert st["hardware_connected"] is False
        assert st["hardware_status"] == "HARDWARE DISCONNECTED"

        res_sensor = client.get("/api/sensor-data")
        assert res_sensor.status_code == 200
        sd = res_sensor.get_json()
        assert sd["piezo_rms"] is None
        assert sd["connected"] is False

        # Start / Stop / Reset controls work and forward commands when serial is mocked
        with patch.object(engine._serial, "send_command", return_value=True) as mock_cmd:
            assert client.post("/api/stop").get_json()["monitoring_enabled"] is False
            mock_cmd.assert_called_with("STOP")

            assert client.post("/api/start").get_json()["monitoring_enabled"] is True
            mock_cmd.assert_called_with("START")

            assert client.post("/api/reset", json={"recalibrate": False}).status_code == 200
            mock_cmd.assert_called_with("RESET")
    finally:
        engine.shutdown()
