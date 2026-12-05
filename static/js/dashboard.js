(() => {
  "use strict";

  const POLL_INTERVAL_MS = 250;
  let waveformChart = null;
  let voiceAlertsEnabled = false;
  let lastAnnouncedState = null;

  const els = {
    esp32ConnPill: document.getElementById("esp32-conn-pill"),
    monitoringPill: document.getElementById("monitoring-pill"),
    lastReceivedTime: document.getElementById("last-received-time"),
    btnVoiceToggle: document.getElementById("btn-voice-toggle"),

    disconnectBanner: document.getElementById("disconnect-banner"),
    reconnectMessage: document.getElementById("reconnect-message"),

    pestAlertBanner: document.getElementById("pest-alert-banner"),
    pestAlertTag: document.getElementById("pest-alert-tag"),
    pestAlertMessage: document.getElementById("pest-alert-message"),
    pestAlertDetail: document.getElementById("pest-alert-detail"),

    acqBadge: document.getElementById("acquisition-badge"),
    waveformOverlay: document.getElementById("waveform-overlay"),

    valRms: document.getElementById("val-rms"),
    valPeak: document.getElementById("val-peak"),
    valEpm: document.getElementById("val-epm"),
    valAccel: document.getElementById("val-accel"),

    hwPiezo: document.getElementById("hw-piezo"),
    hwMpu: document.getElementById("hw-mpu"),
    hwEsp32: document.getElementById("hw-esp32"),
    hwBuzzer: document.getElementById("hw-buzzer"),
    hwLed: document.getElementById("hw-led"),

    btnStart: document.getElementById("btn-start"),
    btnStop: document.getElementById("btn-stop"),
    btnReset: document.getElementById("btn-reset"),
    controlFeedback: document.getElementById("control-feedback"),

    historyBody: document.getElementById("event-history-body"),
    historyCount: document.getElementById("history-count"),
  };

  const classRows = Array.from(document.querySelectorAll(".class-row"));

  function initWaveformChart() {
    const canvas = document.getElementById("waveformChart");
    if (!canvas || typeof Chart === "undefined") return;

    waveformChart = new Chart(canvas.getContext("2d"), {
      type: "line",
      data: {
        labels: [],
        datasets: [
          {
            label: "Piezo RMS (ADC)",
            data: [],
            borderColor: "#EA762C",
            backgroundColor: "rgba(234, 118, 44, 0.08)",
            borderWidth: 2,
            fill: true,
            tension: 0.15,
            pointRadius: 0,
          },
          {
            label: "Peak Amplitude (ADC)",
            data: [],
            borderColor: "#9CA3AF",
            borderWidth: 1.2,
            fill: false,
            tension: 0.1,
            pointRadius: 0,
          },
          {
            label: "Adaptive Threshold (ADC)",
            data: [],
            borderColor: "#262D37",
            borderDash: [6, 4],
            borderWidth: 1.6,
            fill: false,
            tension: 0.1,
            pointRadius: 0,
          },
        ],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        animation: false,
        interaction: { mode: "index", intersect: false },
        plugins: {
          legend: {
            position: "top",
            align: "end",
            labels: {
              color: "#262D37",
              boxWidth: 16,
              font: { size: 11, weight: "600" },
            },
          },
        },
        scales: {
          x: {
            title: {
              display: true,
              text: "Time",
              color: "#747B86",
              font: { size: 11, weight: "600" },
            },
            ticks: { color: "#747B86", maxTicksLimit: 10, font: { size: 10 } },
            grid: { color: "#ECEFF3" },
          },
          y: {
            beginAtZero: true,
            suggestedMax: 60,
            title: {
              display: true,
              text: "Amplitude (ADC Counts)",
              color: "#747B86",
              font: { size: 11, weight: "600" },
            },
            ticks: { color: "#747B86", font: { size: 10 } },
            grid: { color: "#E5E8ED" },
          },
        },
      },
    });
  }

  function formatReadout(value, decimals) {
    if (value === null || value === undefined || Number.isNaN(Number(value))) {
      return "--";
    }
    return decimals === 0 ? String(Math.round(Number(value))) : Number(value).toFixed(decimals);
  }

  function setChannelText(el, text, cls) {
    el.textContent = text;
    el.className = cls;
  }

  const PEST_ALERT_STATES = {
    "POSSIBLE PEST ACTIVITY": {
      tag: "WARNING",
      bannerText: "\u26A0\uFE0F POSSIBLE PEST ACTIVITY DETECTED!",
      speechText: "Warning! Possible pest activity detected.",
      highSeverity: false,
    },
    "HIGH ACTIVITY": {
      tag: "CRITICAL ALERT",
      bannerText: "\uD83D\uDEA8 HIGH PEST ACTIVITY DETECTED!",
      speechText: "Alert! High pest activity detected!",
      highSeverity: true,
    },
  };

  function isSpeechSupported() {
    return (
      typeof window !== "undefined" &&
      "speechSynthesis" in window &&
      typeof SpeechSynthesisUtterance !== "undefined"
    );
  }

  function speakAlert(text) {
    if (!isSpeechSupported() || !text) {
      return;
    }
    window.speechSynthesis.cancel();
    const utterance = new SpeechSynthesisUtterance(text);
    utterance.lang = "en-US";
    utterance.rate = 1.0;
    utterance.pitch = 1.0;
    utterance.volume = 1.0;
    window.speechSynthesis.speak(utterance);
  }

  function updatePestAlert(sensor, connected) {
    const activeMode = connected && sensor && sensor.mode ? sensor.mode : null;
    const alertCfg = activeMode ? PEST_ALERT_STATES[activeMode] || null : null;

    if (els.pestAlertBanner) {
      if (alertCfg) {
        els.pestAlertBanner.classList.remove("hidden");
        els.pestAlertBanner.classList.toggle("alert-high", alertCfg.highSeverity);
        if (els.pestAlertTag) els.pestAlertTag.textContent = alertCfg.tag;
        if (els.pestAlertMessage) els.pestAlertMessage.textContent = alertCfg.bannerText;
        if (els.pestAlertDetail) {
          els.pestAlertDetail.textContent =
            `Events/min: ${formatReadout(sensor.events_per_minute, 0)} | ` +
            `Piezo RMS: ${formatReadout(sensor.piezo_rms, 2)} ADC`;
        }
      } else {
        els.pestAlertBanner.classList.add("hidden");
        els.pestAlertBanner.classList.remove("alert-high");
        if (els.pestAlertMessage) els.pestAlertMessage.textContent = "";
        if (els.pestAlertDetail) els.pestAlertDetail.textContent = "";
      }
    }

    const nextState = connected ? activeMode || "UNKNOWN" : "DISCONNECTED";
    if (nextState !== lastAnnouncedState) {
      lastAnnouncedState = nextState;
      if (voiceAlertsEnabled && alertCfg) {
        speakAlert(alertCfg.speechText);
      }
    }
  }

  function updateClassification(mode, connected) {
    classRows.forEach((row) => {
      row.classList.remove(
        "is-active",
        "active-normal",
        "active-possible",
        "active-disturbance",
        "active-high"
      );
      if (!connected || !mode) return;
      if (row.dataset.mode === mode) {
        row.classList.add("is-active");
        if (mode === "NORMAL") row.classList.add("active-normal");
        else if (mode === "POSSIBLE PEST ACTIVITY") row.classList.add("active-possible");
        else if (mode === "EXTERNAL DISTURBANCE") row.classList.add("active-disturbance");
        else if (mode === "HIGH ACTIVITY") row.classList.add("active-high");
      }
    });
  }

  function updateEventHistory(events) {
    els.historyCount.textContent = `${events.length} EVENTS`;
    if (!events.length) {
      els.historyBody.innerHTML =
        '<tr><td colspan="4" class="empty-cell">No hardware events recorded.</td></tr>';
      return;
    }

    els.historyBody.innerHTML = events
      .slice(0, 25)
      .map(
        (ev) => `
          <tr>
            <td>${ev.timestamp || "--"}</td>
            <td class="mode-cell">${ev.mode || "--"}</td>
            <td>${formatReadout(ev.piezo_rms, 2)}</td>
            <td>${formatReadout(ev.acceleration, 3)}</td>
          </tr>
        `
      )
      .join("");
  }

  function updateChart(history, connected) {
    if (!waveformChart || !connected) {
      return;
    }
    const recent = (history || []).slice(-100);
    waveformChart.data.labels = recent.map((p) => p.timestamp);
    waveformChart.data.datasets[0].data = recent.map((p) => p.piezo_rms);
    waveformChart.data.datasets[1].data = recent.map((p) => p.piezo_peak);
    waveformChart.data.datasets[2].data = recent.map((p) => p.threshold);
    waveformChart.update("none");
  }

  function renderDashboard(status, sensor, historyPayload) {
    const connected = Boolean(status.hardware_connected && sensor.connected);
    const monitoringEnabled = Boolean(status.monitoring_enabled);
    const serialInfo = status.serial || {};

    if (connected) {
      els.esp32ConnPill.textContent = `CONNECTED (${serialInfo.port || "USB"})`;
      els.esp32ConnPill.className = "status-pill pill-connected";
    } else {
      els.esp32ConnPill.textContent = "HARDWARE DISCONNECTED";
      els.esp32ConnPill.className = "status-pill pill-disconnected";
    }

    if (!connected) {
      els.monitoringPill.textContent = "OFFLINE";
      els.monitoringPill.className = "status-pill pill-neutral";
    } else if (monitoringEnabled && sensor.monitoring_enabled) {
      els.monitoringPill.textContent = "ACQUIRING";
      els.monitoringPill.className = "status-pill pill-acquiring";
    } else {
      els.monitoringPill.textContent = "STOPPED";
      els.monitoringPill.className = "status-pill pill-neutral";
    }

    els.lastReceivedTime.textContent = status.last_received_time || "--";

    els.disconnectBanner.classList.toggle("hidden", connected);
    if (!connected) {
      els.reconnectMessage.textContent =
        status.reconnect_message ||
        "Connect ESP32 via USB (115200 baud). Waiting for hardware telemetry...";
    }

    els.waveformOverlay.classList.toggle("hidden", connected);
    if (connected && monitoringEnabled && sensor.monitoring_enabled) {
      els.acqBadge.textContent = "LIVE ACQUISITION";
      els.acqBadge.className = "acq-badge acq-live";
    } else if (connected) {
      els.acqBadge.textContent = "ACQUISITION STOPPED";
      els.acqBadge.className = "acq-badge acq-offline";
    } else {
      els.acqBadge.textContent = "NO SIGNAL";
      els.acqBadge.className = "acq-badge acq-offline";
    }

    if (connected) {
      els.valRms.textContent = formatReadout(sensor.piezo_rms, 2);
      els.valPeak.textContent = formatReadout(sensor.piezo_peak, 0);
      els.valEpm.textContent = formatReadout(sensor.events_per_minute, 0);
      els.valAccel.textContent = formatReadout(sensor.acceleration, 3);
    } else {
      els.valRms.textContent = "--";
      els.valPeak.textContent = "--";
      els.valEpm.textContent = "--";
      els.valAccel.textContent = "--";
    }

    updateClassification(sensor.mode, connected);
    updatePestAlert(sensor, connected);

    if (connected) {
      setChannelText(
        els.hwPiezo,
        sensor.piezo_status ? "ONLINE" : "CHECK CIRCUIT",
        sensor.piezo_status ? "state-ok" : "state-warn"
      );
      setChannelText(
        els.hwMpu,
        sensor.mpu_status ? "ONLINE (I2C)" : "NOT DETECTED",
        sensor.mpu_status ? "state-ok" : "state-warn"
      );
      setChannelText(
        els.hwEsp32,
        `CONNECTED (${serialInfo.port || "USB"})`,
        "state-ok"
      );
      setChannelText(
        els.hwBuzzer,
        sensor.buzzer ? "ACTIVE" : "OFF",
        sensor.buzzer ? "state-err" : "state-muted"
      );
      setChannelText(
        els.hwLed,
        sensor.led ? "ON" : "OFF",
        sensor.led ? "state-warn" : "state-muted"
      );
    } else {
      setChannelText(els.hwPiezo, "--", "state-muted");
      setChannelText(els.hwMpu, "--", "state-muted");
      setChannelText(els.hwEsp32, "HARDWARE DISCONNECTED", "state-err");
      setChannelText(els.hwBuzzer, "--", "state-muted");
      setChannelText(els.hwLed, "--", "state-muted");
    }

    els.btnStart.disabled = connected && monitoringEnabled;
    els.btnStop.disabled = !monitoringEnabled;

    if (historyPayload) {
      updateChart(historyPayload.history, connected);
      updateEventHistory(historyPayload.event_history || []);
    }
  }

  async function apiJson(url, method = "GET", body = null) {
    const opts = { method, headers: {} };
    if (body !== null) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    const res = await fetch(url, opts);
    if (!res.ok) {
      throw new Error(`HTTP ${res.status}`);
    }
    return res.json();
  }

  async function pollOnce() {
    try {
      const [status, sensor, history] = await Promise.all([
        apiJson("/api/status"),
        apiJson("/api/sensor-data"),
        apiJson("/api/history?limit=100"),
      ]);
      renderDashboard(status, sensor, history);
    } catch (_) {
      els.esp32ConnPill.textContent = "SERVER UNREACHABLE";
      els.esp32ConnPill.className = "status-pill pill-disconnected";
      updatePestAlert(null, false);
    }
  }

  function bindControls() {
    if (els.btnVoiceToggle) {
      if (!isSpeechSupported()) {
        els.btnVoiceToggle.disabled = true;
        els.btnVoiceToggle.textContent = "VOICE UNSUPPORTED";
      } else {
        els.btnVoiceToggle.addEventListener("click", () => {
          voiceAlertsEnabled = !voiceAlertsEnabled;
          els.btnVoiceToggle.classList.toggle("is-enabled", voiceAlertsEnabled);
          els.btnVoiceToggle.setAttribute("aria-pressed", String(voiceAlertsEnabled));
          els.btnVoiceToggle.textContent = voiceAlertsEnabled
            ? "VOICE ALERTS: ON"
            : "ENABLE VOICE ALERTS";

          if (voiceAlertsEnabled) {
            const activeCfg = PEST_ALERT_STATES[lastAnnouncedState];
            speakAlert(activeCfg ? activeCfg.speechText : "Voice alerts enabled.");
            els.controlFeedback.textContent = "Voice alerts enabled.";
          } else {
            window.speechSynthesis.cancel();
            els.controlFeedback.textContent = "Voice alerts muted.";
          }
        });
      }
    }

    els.btnStart.addEventListener("click", async () => {
      await apiJson("/api/start", "POST");
      els.controlFeedback.textContent = "Start command sent.";
      pollOnce();
    });

    els.btnStop.addEventListener("click", async () => {
      await apiJson("/api/stop", "POST");
      els.controlFeedback.textContent = "Monitoring stopped.";
      pollOnce();
    });

    els.btnReset.addEventListener("click", async () => {
      await apiJson("/api/reset", "POST", { recalibrate: false });
      if (waveformChart) {
        waveformChart.data.labels = [];
        waveformChart.data.datasets.forEach((ds) => {
          ds.data = [];
        });
        waveformChart.update("none");
      }
      els.controlFeedback.textContent = "Counter and log reset.";
      pollOnce();
    });
  }

  document.addEventListener("DOMContentLoaded", () => {
    initWaveformChart();
    bindControls();
    pollOnce();
    setInterval(pollOnce, POLL_INTERVAL_MS);
  });
})();
