"""Edge-equivalent signal processing, adaptive thresholding, and sensor fusion."""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass
from typing import Deque, Sequence


@dataclass
class ProcessorConfig:
    """Calibration and edge decision parameters matching PestAlert_ESP32.ino."""

    calibration_frames: int = 8
    baseline_ema_alpha: float = 0.03
    threshold_multiplier: float = 2.35
    threshold_offset_adc: float = 8.0
    min_threshold_adc: float = 14.0
    disturbance_accel_g: float = 0.35
    fusion_accel_confirm_g: float = 0.045
    disturbance_holdoff_s: float = 1.5
    event_cooldown_s: float = 0.45
    rolling_window_s: float = 60.0
    possible_event_min_count: int = 2
    alert_events_per_minute: int = 10
    buzzer_pulse_period_s: float = 2.0
    buzzer_pulse_on_s: float = 0.22


@dataclass
class FrameMetrics:
    """Computed metrics and classification for one analysis window."""

    piezo_rms: float
    piezo_peak: int
    window_energy: float
    acceleration: float
    baseline: float
    threshold: float
    events_per_minute: int
    disturbance: bool
    disturbance_rejected_now: bool
    alert: bool
    mode: str
    buzzer: bool
    led: bool
    confidence: int  # 0=none, 1=piezo-only, 2=piezo+accel confirmed
    event_detected: bool
    calibrated: bool


class SignalProcessor:
    """Processes windowed piezo samples and accelerometer magnitude."""

    def __init__(self, config: ProcessorConfig | None = None) -> None:
        self.config = config or ProcessorConfig()
        self.noise_baseline: float = 8.0
        self.dynamic_threshold: float = self.config.min_threshold_adc
        self.calibration_count: int = 0
        self.calibrated: bool = False

        self.event_timestamps: Deque[float] = deque()
        self.last_event_time: float = -999.0
        self.disturbance_holdoff_until: float = -999.0
        self.alert_active: bool = False
        self.disturbances_rejected: int = 0

    def reset(self, recalibrate: bool = False) -> None:
        """Reset rolling event history, alert state, and optionally baseline."""
        self.event_timestamps.clear()
        self.last_event_time = -999.0
        self.disturbance_holdoff_until = -999.0
        self.alert_active = False
        self.disturbances_rejected = 0
        if recalibrate:
            self.calibration_count = 0
            self.calibrated = False
            self.noise_baseline = 8.0
            self.dynamic_threshold = self.config.min_threshold_adc

    def _prune_events(self, now_s: float) -> None:
        cutoff = now_s - self.config.rolling_window_s
        while self.event_timestamps and self.event_timestamps[0] < cutoff:
            self.event_timestamps.popleft()

    def process_raw_window(
        self,
        adc_samples: Sequence[float],
        accel_dyn_g: float,
        now_s: float,
    ) -> FrameMetrics:
        """Remove DC offset, compute RMS/peak/energy, apply adaptive threshold & fusion."""
        if not adc_samples:
            raise ValueError("adc_samples must not be empty")

        n = len(adc_samples)
        dc_mean = sum(adc_samples) / n

        sum_sq = 0.0
        peak_val = 0.0
        for sample in adc_samples:
            ac = sample - dc_mean
            abs_ac = abs(ac)
            if abs_ac > peak_val:
                peak_val = abs_ac
            sum_sq += ac * ac

        window_energy = sum_sq / n
        piezo_rms = math.sqrt(window_energy)
        piezo_peak = int(round(peak_val))

        self._prune_events(now_s)

        is_disturbance_spike = accel_dyn_g >= self.config.disturbance_accel_g
        disturbance_rejected_now = False
        if is_disturbance_spike:
            if now_s >= self.disturbance_holdoff_until:
                self.disturbances_rejected += 1
                disturbance_rejected_now = True
            self.disturbance_holdoff_until = now_s + self.config.disturbance_holdoff_s

        disturbance_active = is_disturbance_spike or (now_s < self.disturbance_holdoff_until)

        if not self.calibrated:
            if not disturbance_active:
                if self.calibration_count == 0:
                    self.noise_baseline = piezo_rms
                else:
                    self.noise_baseline = 0.85 * self.noise_baseline + 0.15 * piezo_rms
                self.calibration_count += 1
                if self.calibration_count >= self.config.calibration_frames:
                    self.calibrated = True

        self.dynamic_threshold = max(
            self.config.min_threshold_adc,
            self.noise_baseline * self.config.threshold_multiplier + self.config.threshold_offset_adc,
        )

        event_detected = False
        confidence = 0
        mode = "NORMAL"

        if self.calibrated:
            if disturbance_active:
                mode = "EXTERNAL DISTURBANCE"
            else:
                piezo_triggered = (
                    piezo_rms > self.dynamic_threshold
                    or piezo_peak > self.dynamic_threshold * 2.4
                )
                if piezo_triggered:
                    accel_confirmed = accel_dyn_g >= self.config.fusion_accel_confirm_g
                    confidence = 2 if accel_confirmed else 1
                    if (now_s - self.last_event_time) >= self.config.event_cooldown_s:
                        self.event_timestamps.append(now_s)
                        self.last_event_time = now_s
                        event_detected = True
                else:
                    alpha = self.config.baseline_ema_alpha
                    self.noise_baseline = (1.0 - alpha) * self.noise_baseline + alpha * piezo_rms
                    self.dynamic_threshold = max(
                        self.config.min_threshold_adc,
                        self.noise_baseline * self.config.threshold_multiplier
                        + self.config.threshold_offset_adc,
                    )

                epm = len(self.event_timestamps)
                if epm >= self.config.alert_events_per_minute:
                    mode = "HIGH ACTIVITY"
                    self.alert_active = True
                elif epm >= self.config.possible_event_min_count or event_detected:
                    mode = "POSSIBLE PEST ACTIVITY"
                else:
                    mode = "NORMAL"

        epm = len(self.event_timestamps)
        if self.alert_active:
            phase = now_s % self.config.buzzer_pulse_period_s
            buzzer = phase < self.config.buzzer_pulse_on_s
            led = True
        else:
            buzzer = False
            if disturbance_active:
                led = int(now_s * 10) % 2 == 0
            elif event_detected:
                led = True
            else:
                led = (now_s % 2.0) < 0.15

        return FrameMetrics(
            piezo_rms=round(piezo_rms, 2),
            piezo_peak=piezo_peak,
            window_energy=round(window_energy, 2),
            acceleration=round(accel_dyn_g, 3),
            baseline=round(self.noise_baseline, 2),
            threshold=round(self.dynamic_threshold, 2),
            events_per_minute=epm,
            disturbance=disturbance_active,
            disturbance_rejected_now=disturbance_rejected_now,
            alert=self.alert_active,
            mode=mode,
            buzzer=buzzer,
            led=led,
            confidence=confidence,
            event_detected=event_detected,
            calibrated=self.calibrated,
        )
