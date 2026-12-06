# 🌱 AIoT Smart Irrigation — Soil-Humidity-Based Automated Watering

[![Platform](https://img.shields.io/badge/Platform-ESP32-blue?logo=espressif&logoColor=white)](https://www.espressif.com/)
[![RTOS](https://img.shields.io/badge/RTOS-FreeRTOS-00979D?logo=freertos&logoColor=white)](https://www.freertos.org/)
[![Protocol](https://img.shields.io/badge/Protocol-MQTT-660066?logo=eclipse-mosquitto&logoColor=white)](https://mqtt.org/)
[![Simulator](https://img.shields.io/badge/Simulate-Wokwi-orange)](https://wokwi.com/projects/482688819708706817)

An **ESP32 + FreeRTOS** edge IoT node for automated irrigation based on soil humidity, ambient temperature/humidity, and light intensity. Built with a multi-task real-time pipeline, median spike filtering, hysteresis valve control, adaptive sampling frequency, and bidirectional MQTT telemetry/command handling.

> [!TIP]
> **Run it immediately in your browser:** [Open the live Wokwi simulation](https://wokwi.com/projects/482688819708706817)

---

## ✨ Key Features

- **Multi-Task FreeRTOS Architecture** — Decouples sensor acquisition (`TaskAcq`), edge signal processing & actuation (`TaskTrait`), and Wi-Fi/MQTT communication (`TaskCom`) across dedicated priorities and queues.
- **5-Sample Median Filter** — Smooths raw 12-bit soil ADC readings (`0–4095` → `0–100%`) to reject transient sensor noise before making irrigation decisions.
- **Hysteresis Valve Control** — Prevents rapid on/off oscillation around the moisture threshold:
  - Opens valve (`HIGH`) when `soil <= threshold` (default `30.0%`).
  - Closes valve (`LOW`) only when `soil > threshold + 5.0%` (`HYSTERESIS`).
- **Adaptive Sampling Period** — Dynamically adjusts the FreeRTOS software timer (`SamplingTimer`) based on plant water stress:
  - `critique` (`soil <= threshold`): **2,000 ms**
  - `proche_seuil` (`threshold < soil <= threshold + 10%`): **3,000 ms**
  - `normal` (`soil > threshold + 10%`): **6,000 ms**
- **Resilient MQTT Telemetry & Remote Control** — Publishes JSON sensor payloads, retained valve state (`ON`/`OFF`), and Last Will & Testament (`online`/`offline`) status while accepting remote threshold updates (`5%–80%`).

---

## 🏗️ System Architecture

```mermaid
flowchart LR
    Timer["SamplingTimer\n(2s / 3s / 6s)"] -->|gives| Sem(["samplingSemaphore"])
    Sem --> Acq["TaskAcq (Prio 3)\nSoil, LDR, DHT22"]
    Acq -->|xQueueSend| QRaw[["qRaw (depth: 8)"]]
    QRaw --> Trait["TaskTrait (Prio 2)\nMedian Filter + Hysteresis"]
    Mutex(["thresholdMutex"]) <--> Trait
    Trait -->|GPIO 26| Valve["Irrigation Valve / LED"]
    Trait -->|xTimerChangePeriod| Timer
    Trait -->|xQueueOverwrite| QMsg[["qMsg (depth: 1)"]]
    QMsg --> Com["TaskCom (Prio 1)\nWiFi + PubSubClient"]
    Com <-->|MQTT| Broker(("broker.emqx.io:1883"))
    Broker -->|JSON command| Mutex
```

### FreeRTOS Task Summary

| Task | Priority | Stack | Role |
| :--- | :---: | :---: | :--- |
| `TaskAcq` | `3` (Highest) | `4096` | Reads ADC soil/light channels and DHT22 (enforcing ≥ 2 s interval), timestamps & sequences raw frames into `qRaw`. |
| `TaskTrait` | `2` (Medium) | `4096` | Normalizes readings, applies 5-point median filter, classifies state, drives `VALVE_PIN` with hysteresis, updates timer period, and overwrites `qMsg`. |
| `TaskCom` | `1` (Lowest) | `6144` | Manages Wi-Fi reconnection (`Wokwi-GUEST`), MQTT LWT & subscriptions, and publishes JSON payloads + valve state. |

---

## 🔌 Hardware & Pinout

Configured for **ESP32 DevKitC v4** (`board-esp32-devkit-c-v4` in [`diagram.json`](diagram.json)):

| Component | Wokwi Part | ESP32 Pin | Purpose |
| :--- | :--- | :--- | :--- |
| Soil Moisture Sensor | `wokwi-potentiometer` (`pot1`) | `GPIO 34` (`SOIL_PIN`) | Simulates analog soil humidity (`0–100%`) |
| Temp & Air Humidity | `wokwi-dht22` (`dht1`) | `GPIO 4` (`DHT_PIN`) | Ambient temperature (°C) & air humidity (%) |
| Light Sensor | `wokwi-photoresistor-sensor` (`ldr1`) | `GPIO 35` (`LDR_PIN`) | Ambient light intensity (`0–100%`) |
| Irrigation Valve Indicator | `wokwi-led` (`led1`, red) + `220 Ω` (`r1`) | `GPIO 26` (`VALVE_PIN`) | Indicates active irrigation (`HIGH` = ON) |

---

## 📡 MQTT API Reference

- **Broker:** `broker.emqx.io` (Port `1883`)
- **Client ID:** `equipe28-edge-mahdi`
- **Node ID:** `edge28`

### Topics

| Direction | Topic | Retained | Description |
| :--- | :--- | :---: | :--- |
| **Publish** | `m2i2a/equipe28/edge/capteurs` | No | Full JSON telemetry frame |
| **Publish** | `m2i2a/equipe28/edge/etat` | Yes | Current valve state (`"ON"` or `"OFF"`) |
| **Publish / LWT** | `m2i2a/equipe28/edge/statut` | Yes | Device availability (`{"status":"online"}` / `{"status":"offline"}`) |
| **Subscribe** | `m2i2a/equipe28/edge/commande/seuil` | — | Remote threshold update (`5` to `80` %) |

### Telemetry Payload Example (`m2i2a/equipe28/edge/capteurs`)

```json
{
  "node": "edge28",
  "ts": 12450,
  "seq": 3,
  "sol": 27.5,
  "ta": 24.2,
  "ha": 58.6,
  "light_pct": 72.1,
  "vanne": 1,
  "per_ms": 2000,
  "mode": "critique",
  "dht_ok": true
}
```

### Testing with Mosquitto CLI

**Listen to live sensor telemetry:**
```bash
mosquitto_sub -h broker.emqx.io -t "m2i2a/equipe28/edge/#" -v
```

**Update the irrigation threshold remotely (accepted range: `5`–`80`):**
```bash
mosquitto_pub -h broker.emqx.io -t "m2i2a/equipe28/edge/commande/seuil" -m '{"seuil": 40}'
```

---

## 📦 Libraries & Dependencies

Listed in [`libraries.txt`](libraries.txt):
- `DHT sensor library`
- `Adafruit Unified Sensor`
- `PubSubClient`
- `ArduinoJson`

---

## 🚀 Getting Started

### Option 1: Simulate on Wokwi (Recommended)
1. Open the [Wokwi project](https://wokwi.com/projects/482688819708706817) or upload [`sketch.ino`](sketch.ino), [`diagram.json`](diagram.json), and [`libraries.txt`](libraries.txt) into a new Wokwi ESP32 project.
2. Start the simulation and open the **Serial Monitor** (`115200` baud).
3. Turn the potentiometer (`pot1`) below `30%` to trigger irrigation (`Valve: ON`, `2000 ms` sampling) and above `35%` (`threshold + HYSTERESIS`) to stop it.

### Option 2: Flash to a Physical ESP32
1. Update `WIFI_SSID` and `WIFI_PASSWORD` in [`sketch.ino`](sketch.ino) (lines 25–26) with your network credentials, and adjust `WiFi.begin(...)` if needed (currently passes channel `6` for Wokwi).
2. Install the 4 libraries from [`libraries.txt`](libraries.txt) via the Arduino IDE Library Manager or PlatformIO.
3. Select **ESP32 Dev Module** and upload [`sketch.ino`](sketch.ino).

---

## 📁 Repository Structure

```text
.
├── diagram.json       # Wokwi circuit schematic & pin wiring
├── libraries.txt      # Required Arduino libraries
├── sketch.ino         # ESP32 FreeRTOS firmware & MQTT client
├── wokwi-project.txt  # Original Wokwi project reference link
└── README.md          # Project documentation
```
