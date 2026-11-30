# PestAlert Faculty Demonstration & Manual Hardware Test Procedure

## 1. Pre-Demo Checklist
1. Wire the conditioned piezo circuit (`GPIO34`), MPU6050 (`GPIO21`/`GPIO22`), buzzer NPN driver (`GPIO25`), and LED (`GPIO2` or `GPIO26`) per `docs/HARDWARE_AND_CIRCUIT.md`.
2. Flash `firmware/PestAlert_ESP32.ino` using Arduino IDE (`115200` baud) and **close Arduino Serial Monitor**.
3. Run `python app.py` and open **http://127.0.0.1:5000**.

## 2. Manual Hardware Verification Steps (For Physical Board)
1. **COM Port & Connection:** Plug ESP32 into USB. Verify header changes from `HARDWARE DISCONNECTED` to `CONNECTED (COMx)` and `LIVE ACQUISITION`.
2. **Sensor Diagnostics:** In the Hardware Panel, confirm `Piezo Sensor – GPIO34` reads `ONLINE` and `MPU6050 – I2C` reads `ONLINE (I2C)`.
3. **Baseline Quiet State:** Leave container untouched for 2 seconds (`calibration`). Verify `NORMAL`, low `RMS Amplitude`, `Acceleration Magnitude` near `~1.000 g`, and `Events per Minute = 0`.
4. **Subtle Grain-Tap Test (`POSSIBLE PEST ACTIVITY`):** Gently scratch or drop single grains near the piezo disc without shaking the container. Verify RMS crosses the dashed Adaptive Threshold line on the waveform and `Events per Minute` increases (`POSSIBLE PEST ACTIVITY`).
5. **External Disturbance Rejection (`EXTERNAL DISTURBANCE`):** Firmly knock/bump the container so MPU6050 registers a shock (`>= 0.35 g` deviation from `1.0 g`). Verify classification switches to `EXTERNAL DISTURBANCE` and `Events per Minute` does **not** increment.
6. **High Activity Alert & Buzzer/LED Test (`HIGH ACTIVITY`):** Generate `>= 10` gentle isolated piezo taps within 60 seconds. Verify classification becomes `HIGH ACTIVITY`, `Buzzer – GPIO25` pulses (`ACTIVE`), and `Status LED` turns `ON`.
7. **Reset & Disconnection Verification:** Click `RESET COUNTER` (or press ESP32 `BOOT` button on `GPIO0`) to clear alert/events. Unplug USB and verify dashboard immediately switches to `HARDWARE DISCONNECTED`, shows `--` for sensor readouts, preserves `LAST RECEIVED` timestamp, and stops updating the waveform.
