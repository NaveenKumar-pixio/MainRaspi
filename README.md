# 🚀 MediBoT v3.0 \u2014 AI Medical Assistant (Raspberry Pi Core)

## 📝 Overview
✨ **AI Generated** ✨

The **MediBoT Raspberry Pi Core** is the central intelligence unit of a highly advanced, fully offline AI medical assistant. Designed to operate completely at the edge (without relying on cloud APIs for its core functions), it ensures maximum privacy and low latency for patient interactions.

The system is constantly listening for its custom wake word ("Hey Robo") using the highly efficient **Picovoice Porcupine** engine. Upon activation, it records the user's query and transcribes it locally using **Vosk Speech-to-Text**. The text is then fed into a specialized, locally-hosted **Ollama** Large Language Model (`medibot`) tuned for concise medical assistance. The AI's response is finally synthesized into natural, human-like audio using **Piper Text-to-Speech**.

Beyond conversational AI, this script runs a multi-threaded **Flask REST API bridge**. This bridge acts as the nervous system connecting the Pi to an ESP32 sensor node, ingesting real-time patient telemetry (Heart Rate, SpO2, Temperature) and instantly processing emergency touch alerts. It even features UART integration to drive an external facial-expression display based on the robot's current emotional state.

## 🛠️ Tech Stack
- **Type:** Offline Edge AI / Healthcare Robotics
- **Language:** Python 3
- **Audio Pipeline:**
  - **Wake Word:** `pvporcupine` & `pvrecorder` (Picovoice)
  - **STT (Speech-to-Text):** `vosk` (Kaldi Recognizer)
  - **TTS (Text-to-Speech):** `piper` (via CLI to ALSA `aplay`)
- **AI/Logic:** `ollama` (Local LLM), `googlesearch` (Fallback knowledge)
- **Communications:** `Flask` (HTTP Bridge to ESP32), `pyserial` (UART to display module)

## ⚙️ Setup & Usage
- **Prerequisites:**
  - A Raspberry Pi 4 (or equivalent) running a 64-bit OS.
  - USB Microphone and Speaker connected and configured via ALSA.
  - **Ollama** installed locally with the `medibot` model pulled.
  - Downloaded models for Vosk and Piper stored in the `/home/admin/` directory (update paths in the script if different).
- **Configuration:**
  - Open `main_raspi.py` and ensure the `ACCESS_KEY` for Picovoice is valid.
  - Verify the ALSA audio device paths (`MIC_INDEX = 0` and `SPEAKER_DEVICE = "plughw:1,0"`). You can run `python main_raspi.py --test` to verify your audio setup.
- **Running the Core:**
  ```bash
  python main_raspi.py
  ```
- **Operation:**
  1. Once booted, the terminal will display `Waiting for wake word...`.
  2. Say **"Hey Robo"**. The system will acknowledge and begin recording your query.
  3. Ask a health-related question (e.g., "What are my vitals?"). If the ESP32 is connected and sending data to the Flask bridge on port `5000`, the AI will read out the live sensor data.
  4. If an abnormal vital is detected (e.g., HR > 100), the system will automatically append a warning to consult a doctor.

---
<div align="center">
  <h3>Developed by <b>Pixio Innovation</b></h3>
  <p><i>Coded By Navii</i></p>
</div>
