# PestAlert Hardware Configuration & Electrical Safety Guide

## 1. Bill of Materials

| Component | Purpose | Electrical Notes |
|---|---|---|
| ESP32 DevKit (ESP32-WROOM-32) | 4 kHz ADC acquisition, I2C polling, edge decision logic, USB Serial | Uses `GPIO34` (`ADC1_CH6`) and hardware I2C (`GPIO21`/`GPIO22`) |
| Piezoelectric Disc (27 mm / 35 mm) | Vibration transducer mounted to grain container | **Never connect directly to GPIO34**; requires conditioning circuit below |
| MPU6050 6-Axis IMU Module | Secondary accelerometer for shock detection & disturbance rejection | Powered at `3.3 V`, I2C `0x68` (`AD0=GND`) or `0x69` |
| Active Buzzer (3.3 V / 5 V) | Audible alert on sustained high activity | Driven via NPN transistor (`GPIO25`), never directly by GPIO |
| Status LED + `220 Ω` Resistor | Visual heartbeat, disturbance blink, alert indicator | Verify `GPIO2` compatibility on your board; use `GPIO26` if external |
| Conditioning Components | `1 MΩ`, `2×100 kΩ`, `1 kΩ`, `1 µF`, `100 nF`, `BAT54S` (or `2×1N5819`) | Protects `GPIO34` from negative swings & `>3.3 V` spikes |
| NPN Transistor (`2N2222` / `BC547`) + `1 kΩ` | Low-side driver for active buzzer | Keeps `GPIO25` current `< 3 mA` |

---

## 2. Final Pin Configuration

| Signal | ESP32 Pin | Mode | Verification Notes |
|---|---|---|---|
| Piezo Conditioned Output | `GPIO34` | `ADC1_CH6` (Input Only) | Biased around `1.65 V` (~2048 ADC counts), clamped to `0–3.3 V` |
| MPU6050 `SDA` | `GPIO21` | I2C Data | `3.3 V` logic |
| MPU6050 `SCL` | `GPIO22` | I2C Clock | `400 kHz` I2C |
| Buzzer Driver | `GPIO25` | Digital Output | To `1 kΩ` base resistor of NPN transistor |
| Status LED | `GPIO2` | Digital Output | Onboard LED on many DevKit v1 boards; strapping pin (`BOOT` sensitive). Change `LED_PIN` to `GPIO26` if wiring an external LED on incompatible boards. |
| Local Reset Button | `GPIO0` | `INPUT_PULLUP` | Built-in `BOOT` button resets alert & event counter |

---

## 3. Piezoelectric Signal Conditioning & Protection Circuit

1. **Why Direct Connection Is Unsafe:** Unconditioned piezo discs produce bipolar AC transients up to `±10 V – ±30 V` on physical taps. The ESP32 ADC absolute maximum input is `3.6 V` (measurement range `0–3.3 V`), and negative voltage damages ESD input diodes.
2. **Verified Conditioning Circuit:**

```text
  Piezo (+) ──┬──[ 1 MΩ ]──┐
              │            │
             ═╪═ 1 µF      │
              │  (AC coup.)│
              ├────────────┼────[ 1 kΩ ]────┬───────┬──────► ESP32 GPIO34 (ADC1_CH6)
              │            │                │       │
            [100 kΩ]       │               ─┴─     ─▲─   Schottky Clamps
            to 3.3V        │               /_\     /_\   (BAT54S or 2x 1N5819)
              │            │                │       │
            [100 kΩ]───────┴──[100 nF]      ▼       │
            to GND            to GND       GND     3.3V
              │
  Piezo (-) ──┴─────────────────────────────► GND (Common Ground)
```

- **`1 MΩ` Bleed Resistor:** Prevents DC charge accumulation across the piezo crystal.
- **`1 µF` + `100 kΩ / 100 kΩ` Midpoint Bias:** Centers the AC vibration signal at `1.65 V` (`~2048` ADC counts) so both positive and negative acoustic peaks are sampled without clipping.
- **`1 kΩ` Series Resistor + Schottky Clamps (`BAT54S`):** Limits current and clamps voltage strictly inside `[-0.3 V, 3.6 V]` during severe container impacts.
- **Common Ground:** ESP32 `GND`, Piezo `(-)`, MPU6050 `GND`, and transistor emitter `GND` must share one common ground rail.

---

## 4. Buzzer Driver & MPU6050 Power

```text
  3.3V or 5V (VIN) ────► Active Buzzer (+)
                         Active Buzzer (-) ──► Collector (C)  [2N2222 / BC547 NPN]
  ESP32 GPIO25 ────[ 1 kΩ ]──────────────────► Base (B)
                                               Emitter (E) ──► Common GND
```

- **MPU6050 Supply:** Connect `VCC` to ESP32 **`3.3 V`** (not `5 V` unless using a board with an onboard 3.3 V LDO regulator, and even then verify I2C pull-ups do not pull `SDA`/`SCL` above `3.3 V`).
