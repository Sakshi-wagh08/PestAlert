# PestAlert – Piezoelectric Sensing for Early Pest Detection

**Embedded Vibration and Motion Sensing System for Early Detection of Pest Activity in Stored Grain, with Edge Decision Logic.**

> **Scientific Honesty Note:** Sensor agreement indicates vibration activity only—not confirmed insect species presence. Activity is classified as `POSSIBLE PEST ACTIVITY` or `HIGH ACTIVITY`. This prototype uses real ESP32 hardware telemetry over USB Serial (`115200` baud) with no simulated sensor data.

---

## Architecture Overview

```text
  [Piezo Disc + Protection Circuit] ──► GPIO34 (4 kHz ADC) ──┐
  [MPU6050 Accelerometer (I2C)]     ──► GPIO21 / GPIO22    ──┼──► ESP32 Edge Logic ──► USB Serial (115200 JSON) ──► Flask Backend ──► Scientific Instrument UI
  [NPN Buzzer Driver / LED]         ◄── GPIO25 / GPIO2     ──┘
```

1. **ESP32 Firmware ([firmware/PestAlert_ESP32.ino](firmware/PestAlert_ESP32.ino))**
   - Samples `GPIO34` at ~4 kHz (`400` samples / `100 ms` frame) with exact window DC offset removal, RMS amplitude, peak amplitude, and signal energy.
   - Polls MPU6050 acceleration (`±4g`) over I2C (`GPIO21`/`GPIO22`) using built-in `Wire.h`.
   - Calibrates quiet background noise at startup, maintains an adaptive EMA baseline + dynamic threshold, rejects large container shocks (`>= 0.35 g`) with a `1.5 s` hold-off, counts valid events in a rolling 60-second window, and drives a non-blocking pulsed buzzer (`GPIO25`) + status LED (`GPIO2`).
2. **Python Flask + PySerial Backend ([app.py](app.py), [pestalert/](pestalert/__init__.py))**
   - Automatically scans and connects to ESP32 USB-Serial COM ports (ignoring Bluetooth virtual COM ports).
   - Handles USB disconnection, invalid JSON lines, and serial port busy errors gracefully, and stops plotting when hardware is disconnected.
3. **Vibration Analysis Instrument Dashboard ([templates/index.html](templates/index.html))**
   - Light-theme scientific oscilloscope interface (`#F0F1F3` background, `#FFFFFF` panels, `#EA762C` electric orange trace, `#262D37` graphite text).
   - Displays `HARDWARE DISCONNECTED` and `--` readouts whenever the ESP32 is unplugged.

---

## Arduino IDE Configuration & Upload Instructions

| Setting | Value |
|---|---|
| Firmware File | `firmware/PestAlert_ESP32.ino` |
| Board Manager | `esp32` by Espressif Systems (Core 2.x or 3.x) |
| Board Selection | **ESP32 Dev Module** (or your exact ESP32 DevKit model) |
| Upload Speed | **921600** (use **115200** if upload fails) |
| CPU Frequency | **240 MHz (WiFi/BT)** |
| Flash Frequency / Mode | **80 MHz / QIO** (or DIO for some clones) |
| Serial Monitor Baud Rate | **115200** (Both NL & CR) |
| External Libraries Required | **None** (`Arduino.h`, `Wire.h`, `math.h` are built into the ESP32 core) |

### Steps to Flash the ESP32
1. Open `firmware/PestAlert_ESP32.ino` in Arduino IDE. *(If Arduino IDE asks to move the file into a `PestAlert_ESP32` sketch folder, click **OK**.)*
2. Select **Tools → Board → ESP32 Arduino → ESP32 Dev Module**.
3. Select **Tools → Port → `<your ESP32 USB COM port>`** (e.g., CP210x or CH340).
4. Click **Upload**. (Hold the `BOOT` button on the ESP32 if your board does not auto-reset.)
5. **Close Arduino Serial Monitor** before starting the Flask dashboard so the COM port is not locked.

---

## Running the Python Backend & Dashboard

1. Install Python packages:
   ```powershell
   pip install -r requirements.txt
   ```
2. Start the server:
   ```powershell
   python app.py
   ```
   *(Or double-click `run_demo.bat`.)*
3. Open **http://127.0.0.1:5000** in your browser.
4. Plug the flashed ESP32 into USB. The backend automatically detects the USB COM port and begins plotting live hardware data.

---

## Hardware Troubleshooting

| Symptom | Likely Cause | Fix |
|---|---|---|
| Dashboard stays at `HARDWARE DISCONNECTED` | ESP32 not plugged in, missing USB driver (CP2102/CH340), or port busy | Plug in ESP32, close Arduino Serial Monitor/Putty, install CP210x/CH340 driver, check `GET /api/ports`. |
| `Piezo Sensor – GPIO34` shows `CHECK CIRCUIT` | `GPIO34` DC bias is near `0 V` or `3.3 V` rail | Verify the `100 kΩ / 100 kΩ` `1.65 V` midpoint bias divider and common `GND` per `docs/HARDWARE_AND_CIRCUIT.md`. |
| `MPU6050 – I2C` shows `NOT DETECTED` | Loose `SDA`/`SCL`, swapped pins, or `VCC` disconnected | Confirm `VCC → 3.3 V`, `GND → GND`, `SDA → GPIO21`, `SCL → GPIO22`, `AD0 → GND`. |
| Buzzer does not sound during `HIGH ACTIVITY` | Direct GPIO wiring without transistor or reversed buzzer polarity | Verify NPN transistor (`2N2222`/`BC547`) `1 kΩ` base resistor on `GPIO25`, emitter to `GND`, buzzer `(+)` to `3.3 V`/`5 V`. |
| External LED on `GPIO2` behaves unexpectedly | Board uses `GPIO2` for onboard LED / boot strap | Move `#define LED_PIN 26` in `PestAlert_ESP32.ino` and re-upload. |

---

## Automated Verification

```powershell
pytest -v
```
