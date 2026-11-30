"""Hardware-only PestAlert monitoring engine managing ESP32 USB serial telemetry."""

from __future__ import annotations

import threading
import time
from collections import deque
from datetime import datetime
from typing import Any, Deque, Dict, Optional

from pestalert.serial_reader import SerialManager


def _now_hms() -> str:
    return datetime.now().strftime("%H:%M:%S")


class PestAlertEngine:
    """Orchestrates real ESP32 serial data, reconnection, history, and operator controls."""

    POLL_INTERVAL_S = 0.12
    RECONNECT_INTERVAL_S = 2.0
    HISTORY_MAXLEN = 180

    def __init__(self, auto_connect: bool = True) -> None:
        self._lock = threading.Lock()
        self._serial = SerialManager(baudrate=115200)
        self._auto_reconnect: bool = auto_connect
        self._preferred_port: Optional[str] = None
        self._monitoring_enabled: bool = True

        self._history: Deque[Dict[str, Any]] = deque(maxlen=self.HISTORY_MAXLEN)
        self._event_history: Deque[Dict[str, Any]] = deque(maxlen=50)

        self._last_seq: int = 0
        self._prev_mode: Optional[str] = None
        self._prev_alert: bool = False
        self._prev_epm: int = 0
        self._last_reconnect_attempt: float = 0.0
        self._latest_packet: Optional[Dict[str, Any]] = None

        if auto_connect:
            self._attempt_connect()

        self._stop_event = threading.Event()
        self._worker = threading.Thread(
            target=self._run_loop,
            daemon=True,
            name="pestalert-hardware-loop",
        )
        self._worker.start()

    def _attempt_connect(self) -> None:
        port = self._preferred_port
        usb_ports = SerialManager.list_usb_ports()
        if port is None and not usb_ports:
            return
        self._serial.connect(port=port)

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            now_mono = time.monotonic()
            ser_stat = self._serial.get_status()

            if not ser_stat["connected"] and self._auto_reconnect:
                if (now_mono - self._last_reconnect_attempt) >= self.RECONNECT_INTERVAL_S:
                    self._last_reconnect_attempt = now_mono
                    self._attempt_connect()

            pkt, seq = self._serial.get_latest_packet()
            with self._lock:
                if pkt is None:
                    self._latest_packet = None
                elif seq != self._last_seq:
                    self._last_seq = seq
                    self._latest_packet = pkt
                    ts = ser_stat.get("last_packet_time") or _now_hms()
                    if self._monitoring_enabled and pkt.get("monitoring", True):
                        self._history.append(
                            {
                                "timestamp": ts,
                                "piezo_rms": pkt["piezo_rms"],
                                "piezo_peak": pkt["piezo_peak"],
                                "threshold": pkt["threshold"],
                                "baseline": pkt["baseline"],
                                "acceleration": pkt["acceleration"],
                                "events_per_minute": pkt["events_per_minute"],
                                "mode": pkt["mode"],
                            }
                        )
                        self._record_event_if_needed(pkt, ts)

            self._stop_event.wait(self.POLL_INTERVAL_S)

    def _record_event_if_needed(self, pkt: Dict[str, Any], ts: str) -> None:
        mode = pkt["mode"]
        alert = bool(pkt["alert"])
        epm = int(pkt["events_per_minute"])

        should_log = False
        if self._prev_mode is not None and mode != self._prev_mode:
            should_log = True
        elif alert and not self._prev_alert:
            should_log = True
        elif epm > self._prev_epm:
            should_log = True

        if should_log:
            self._event_history.appendleft(
                {
                    "timestamp": ts,
                    "mode": mode,
                    "piezo_rms": pkt["piezo_rms"],
                    "acceleration": pkt["acceleration"],
                    "events_per_minute": epm,
                    "alert": alert,
                }
            )

        self._prev_mode = mode
        self._prev_alert = alert
        self._prev_epm = epm

    def ingest_hardware_line(self, raw_line: str) -> bool:
        """Allow direct packet ingestion for unit/integration testing without COM hardware."""
        accepted = self._serial.ingest_raw_line(raw_line)
        if accepted:
            pkt, seq = self._serial.get_latest_packet()
            # Bypass connected check when called directly in unit tests
            if pkt is None:
                from pestalert.serial_reader import parse_telemetry_line

                pkt = parse_telemetry_line(raw_line)
            if pkt is not None:
                ts = _now_hms()
                with self._lock:
                    self._latest_packet = pkt
                    self._last_seq = seq
                    if self._monitoring_enabled:
                        self._history.append(
                            {
                                "timestamp": ts,
                                "piezo_rms": pkt["piezo_rms"],
                                "piezo_peak": pkt["piezo_peak"],
                                "threshold": pkt["threshold"],
                                "baseline": pkt["baseline"],
                                "acceleration": pkt["acceleration"],
                                "events_per_minute": pkt["events_per_minute"],
                                "mode": pkt["mode"],
                            }
                        )
                        self._record_event_if_needed(pkt, ts)
        return accepted

    # =========================================================================
    # CONTROLS
    # =========================================================================
    def start(self) -> Dict[str, Any]:
        with self._lock:
            self._monitoring_enabled = True
        ser_stat = self._serial.get_status()
        if not ser_stat["connected"]:
            self._attempt_connect()
        self._serial.send_command("START")
        return self.get_status()

    def stop(self) -> Dict[str, Any]:
        with self._lock:
            self._monitoring_enabled = False
        self._serial.send_command("STOP")
        return self.get_status()

    def reset(self, recalibrate: bool = False) -> Dict[str, Any]:
        with self._lock:
            self._history.clear()
            self._event_history.clear()
            self._prev_mode = None
            self._prev_alert = False
            self._prev_epm = 0
        self._serial.send_command("CALIBRATE" if recalibrate else "RESET")
        return self.get_status()

    def connect_port(self, port: Optional[str] = None) -> Dict[str, Any]:
        with self._lock:
            self._preferred_port = port or None
            self._auto_reconnect = True
        ok, msg = self._serial.connect(port=port or None)
        status = self.get_status()
        status["connection_message"] = msg
        status["connect_ok"] = ok
        return status

    def disconnect_port(self) -> Dict[str, Any]:
        with self._lock:
            self._auto_reconnect = False
            self._latest_packet = None
        self._serial.disconnect(preserve_last_timestamp=True)
        return self.get_status()

    # =========================================================================
    # API PAYLOADS
    # =========================================================================
    def get_sensor_data(self) -> Dict[str, Any]:
        ser_stat = self._serial.get_status()
        with self._lock:
            pkt = dict(self._latest_packet) if (ser_stat["streaming"] and self._latest_packet) else None
            monitoring_enabled = self._monitoring_enabled

        if pkt is None:
            return {
                "connected": False,
                "streaming": False,
                "hardware_status": "HARDWARE DISCONNECTED",
                "monitoring_enabled": monitoring_enabled,
                "last_received_time": ser_stat["last_packet_time"],
                "piezo_rms": None,
                "piezo_peak": None,
                "acceleration": None,
                "baseline": None,
                "threshold": None,
                "events_per_minute": None,
                "disturbance": None,
                "alert": None,
                "mode": None,
                "piezo_status": None,
                "mpu_status": None,
                "buzzer": None,
                "led": None,
            }

        return {
            "connected": True,
            "streaming": True,
            "hardware_status": "HARDWARE CONNECTED",
            "monitoring_enabled": monitoring_enabled and pkt.get("monitoring", True),
            "last_received_time": ser_stat["last_packet_time"],
            **pkt,
        }

    def get_history(self, limit: int = 120) -> Dict[str, Any]:
        with self._lock:
            items = list(self._history)[-max(1, min(limit, self.HISTORY_MAXLEN)) :]
            events = list(self._event_history)
        return {
            "history": items,
            "event_history": events,
            "count": len(items),
        }

    def get_status(self) -> Dict[str, Any]:
        ser_stat = self._serial.get_status()
        sensor = self.get_sensor_data()
        usb_ports = SerialManager.list_usb_ports()
        all_ports = SerialManager.list_ports()

        if ser_stat["streaming"]:
            conn_state = "CONNECTED"
            reconnect_msg = f"Streaming live data from {ser_stat['port']} at {ser_stat['baudrate']} baud."
        elif ser_stat["connected"]:
            conn_state = "WAITING_FOR_DATA"
            reconnect_msg = f"Port {ser_stat['port']} open; waiting for ESP32 JSON telemetry..."
        else:
            conn_state = "HARDWARE DISCONNECTED"
            reconnect_msg = (
                ser_stat["last_error"]
                or "No ESP32 USB serial connection detected. Connect ESP32 via USB (115200 baud) to begin."
            )

        with self._lock:
            monitoring_enabled = self._monitoring_enabled
            event_history = list(self._event_history)

        return {
            "hardware_connected": ser_stat["streaming"],
            "serial_open": ser_stat["connected"],
            "connection_state": conn_state,
            "hardware_status": "HARDWARE CONNECTED" if ser_stat["streaming"] else "HARDWARE DISCONNECTED",
            "reconnect_message": reconnect_msg,
            "monitoring_enabled": monitoring_enabled,
            "last_received_time": ser_stat["last_packet_time"],
            "serial": ser_stat,
            "usb_ports": usb_ports,
            "available_ports": all_ports,
            "sensor": sensor,
            "event_history": event_history,
        }

    def shutdown(self) -> None:
        self._stop_event.set()
        self._serial.disconnect(preserve_last_timestamp=True)
        if self._worker.is_alive():
            self._worker.join(timeout=1.5)
