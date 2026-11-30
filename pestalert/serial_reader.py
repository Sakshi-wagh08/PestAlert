"""USB Serial communication manager for live ESP32 JSON telemetry."""

from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

import serial
import serial.tools.list_ports

VALID_MODES = {
    "NORMAL",
    "POSSIBLE PEST ACTIVITY",
    "EXTERNAL DISTURBANCE",
    "HIGH ACTIVITY",
}


def parse_telemetry_line(raw_line: str) -> Optional[Dict[str, Any]]:
    """Parse and normalize one newline-delimited JSON packet from ESP32.

    Returns None for diagnostic '#' lines, blank lines, or malformed JSON.
    """
    line = raw_line.strip()
    if not line or line.startswith("#"):
        return None
    if not (line.startswith("{") and line.endswith("}")):
        return None

    try:
        payload = json.loads(line)
    except json.JSONDecodeError:
        return None

    if not isinstance(payload, dict) or "piezo_rms" not in payload:
        return None

    try:
        piezo_rms = round(float(payload["piezo_rms"]), 2)
        piezo_peak = int(round(float(payload.get("piezo_peak", 0))))
        acceleration = round(float(payload.get("acceleration", 0.0)), 3)
        baseline = round(float(payload.get("baseline", 0.0)), 2)
        threshold = round(float(payload.get("threshold", 0.0)), 2)
        events_per_minute = int(payload.get("events_per_minute", 0))
    except (TypeError, ValueError):
        return None

    mode = str(payload.get("mode", "NORMAL")).upper().strip()
    if mode not in VALID_MODES:
        mode = "NORMAL"

    piezo_status = payload.get("piezo_status", payload.get("piezo_ok", True))
    mpu_status = payload.get("mpu_status", payload.get("mpu_ok", False))

    return {
        "piezo_rms": piezo_rms,
        "piezo_peak": piezo_peak,
        "window_energy": round(float(payload.get("window_energy", piezo_rms * piezo_rms)), 2),
        "acceleration": acceleration,
        "baseline": baseline,
        "threshold": threshold,
        "events_per_minute": max(0, events_per_minute),
        "disturbance": bool(payload.get("disturbance", False)),
        "alert": bool(payload.get("alert", False)),
        "mode": mode,
        "piezo_status": bool(piezo_status),
        "mpu_status": bool(mpu_status),
        "buzzer": bool(payload.get("buzzer", False)),
        "led": bool(payload.get("led", False)),
        "monitoring": bool(payload.get("monitoring", True)),
        "calibrated": bool(payload.get("calibrated", True)),
    }


@dataclass
class SerialStatus:
    connected: bool = False
    port: Optional[str] = None
    baudrate: int = 115200
    last_packet_ts: Optional[float] = None
    last_packet_time: Optional[str] = None
    last_error: Optional[str] = None
    packets_received: int = 0
    invalid_json_count: int = 0
    init_logs: List[str] = field(default_factory=list)


class SerialManager:
    """Thread-safe single-reader USB serial manager for ESP32 hardware."""

    STALE_TIMEOUT_S = 4.0

    def __init__(self, baudrate: int = 115200) -> None:
        self._baudrate = baudrate
        self._lock = threading.Lock()
        self._connect_lock = threading.Lock()
        self._serial: Optional[serial.Serial] = None
        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._status = SerialStatus(baudrate=baudrate)
        self._latest_packet: Optional[Dict[str, Any]] = None
        self._packet_seq: int = 0

    @staticmethod
    def list_ports() -> List[Dict[str, Any]]:
        """List available serial ports, distinguishing real USB-UART hardware from Bluetooth links."""
        ports: List[Dict[str, Any]] = []
        for p in serial.tools.list_ports.comports():
            desc = p.description or "Serial Port"
            hwid = p.hwid or ""
            upper_desc = desc.upper()
            upper_hwid = hwid.upper()

            is_bluetooth = "BTHENUM" in upper_hwid or "BLUETOOTH" in upper_desc
            is_usb_esp = (not is_bluetooth) and (
                "USB" in upper_hwid
                or any(
                    tag in upper_desc
                    for tag in ("CP210", "CH340", "CH910", "FTDI", "USB", "ESP32", "SILABS", "UART")
                )
            )
            ports.append(
                {
                    "device": p.device,
                    "description": desc,
                    "hwid": hwid,
                    "is_usb_serial": is_usb_esp,
                    "is_bluetooth": is_bluetooth,
                }
            )
        ports.sort(key=lambda item: (not item["is_usb_serial"], item["device"]))
        return ports

    @classmethod
    def list_usb_ports(cls) -> List[Dict[str, Any]]:
        """Return only physical USB-Serial ports suitable for auto-detecting ESP32."""
        return [p for p in cls.list_ports() if p["is_usb_serial"]]

    def connect(self, port: Optional[str] = None) -> Tuple[bool, str]:
        """Connect to the given COM port or auto-select an ESP32 USB-Serial port."""
        with self._connect_lock:
            self.disconnect(preserve_last_timestamp=True)

            target_port = port
            if not target_port:
                usb_ports = self.list_usb_ports()
                if not usb_ports:
                    msg = "No ESP32 USB serial port detected. Plug in ESP32 via USB."
                    with self._lock:
                        self._status.connected = False
                        self._status.port = None
                        self._status.last_error = msg
                    return False, msg
                target_port = usb_ports[0]["device"]

            try:
                ser = serial.Serial(target_port, self._baudrate, timeout=0.4, write_timeout=0.5)
            except (serial.SerialException, PermissionError, OSError) as exc:
                err_str = str(exc)
                if "PermissionError" in err_str or "Access is denied" in err_str:
                    msg = f"Port {target_port} is busy (close Arduino Serial Monitor and retry)."
                else:
                    msg = f"Cannot open {target_port}: {err_str}"
                with self._lock:
                    self._status.connected = False
                    self._status.port = target_port
                    self._status.last_error = msg
                return False, msg

            self._stop_event.clear()
            with self._lock:
                self._serial = ser
                self._status.connected = True
                self._status.port = target_port
                self._status.last_error = None
                self._status.init_logs.clear()
                self._latest_packet = None

            self._thread = threading.Thread(
                target=self._read_loop,
                daemon=True,
                name="esp32-serial-reader",
            )
            self._thread.start()
            self.send_command("PING")
            return True, f"Serial port {target_port} opened at {self._baudrate} baud."

    def disconnect(self, preserve_last_timestamp: bool = True) -> None:
        """Close the active serial port and ensure the reader thread terminates."""
        self._stop_event.set()
        with self._lock:
            ser = self._serial
            self._serial = None
        if ser is not None:
            try:
                ser.close()
            except Exception:
                pass
        thread = self._thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=1.5)
        self._thread = None

        with self._lock:
            self._status.connected = False
            self._latest_packet = None
            if not preserve_last_timestamp:
                self._status.last_packet_ts = None
                self._status.last_packet_time = None

    def send_command(self, cmd: str) -> bool:
        """Send an ASCII command line (START, STOP, RESET, CALIBRATE, PING) to ESP32."""
        with self._lock:
            ser = self._serial
            if ser is None or not ser.is_open:
                return False
            try:
                ser.write((cmd.strip().upper() + "\n").encode("utf-8"))
                ser.flush()
                return True
            except (serial.SerialException, OSError) as exc:
                self._status.last_error = f"Serial write failed: {exc}"
                self._status.connected = False
                return False

    def ingest_raw_line(self, raw_line: str) -> bool:
        """Process one incoming serial line (used by reader loop and unit tests)."""
        stripped = raw_line.strip()
        if not stripped:
            return False
        if stripped.startswith("#"):
            with self._lock:
                self._status.init_logs.append(stripped)
                if len(self._status.init_logs) > 25:
                    self._status.init_logs.pop(0)
            return False

        parsed = parse_telemetry_line(stripped)
        if parsed is None:
            with self._lock:
                self._status.invalid_json_count += 1
            return False

        now = time.time()
        ts_str = datetime.now().strftime("%H:%M:%S")
        with self._lock:
            self._latest_packet = parsed
            self._packet_seq += 1
            self._status.last_packet_ts = now
            self._status.last_packet_time = ts_str
            self._status.packets_received += 1
            self._status.last_error = None
        return True

    def get_latest_packet(self) -> Tuple[Optional[Dict[str, Any]], int]:
        """Return (latest_packet_dict_or_None, monotonic_sequence_id)."""
        with self._lock:
            if not self._status.connected or self._latest_packet is None:
                return None, self._packet_seq
            if (
                self._status.last_packet_ts is not None
                and (time.time() - self._status.last_packet_ts) > self.STALE_TIMEOUT_S
            ):
                return None, self._packet_seq
            return dict(self._latest_packet), self._packet_seq

    def has_active_thread(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def get_status(self) -> Dict[str, Any]:
        with self._lock:
            now = time.time()
            stale = (
                self._status.connected
                and self._status.last_packet_ts is not None
                and (now - self._status.last_packet_ts) > self.STALE_TIMEOUT_S
            )
            streaming = self._status.connected and (self._latest_packet is not None) and (not stale)
            return {
                "connected": self._status.connected,
                "streaming": streaming,
                "stale": stale,
                "port": self._status.port,
                "baudrate": self._status.baudrate,
                "last_packet_ts": self._status.last_packet_ts,
                "last_packet_time": self._status.last_packet_time,
                "last_error": self._status.last_error,
                "packets_received": self._status.packets_received,
                "invalid_json_count": self._status.invalid_json_count,
                "init_logs": list(self._status.init_logs[-8:]),
            }

    def _read_loop(self) -> None:
        while not self._stop_event.is_set():
            with self._lock:
                ser = self._serial
            if ser is None or not ser.is_open:
                break
            try:
                raw_bytes = ser.readline()
                if not raw_bytes:
                    continue
                line = raw_bytes.decode("utf-8", errors="ignore")
                self.ingest_raw_line(line)
            except (serial.SerialException, OSError) as exc:
                with self._lock:
                    self._status.last_error = f"USB Serial disconnected: {exc}"
                    self._status.connected = False
                    self._latest_packet = None
                try:
                    ser.close()
                except Exception:
                    pass
                with self._lock:
                    if self._serial is ser:
                        self._serial = None
                break
