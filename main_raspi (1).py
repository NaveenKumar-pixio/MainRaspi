# main_raspi.py - MediBoT v3.0
# Wake word → Vosk STT → Ollama AI → Piper TTS
# Flask bridge: bidirectional ESP32 <-> Pi state sync

import pvporcupine
from pvrecorder import PvRecorder
import time
import subprocess
import struct
import json
import shlex
import serial
import threading
import ollama
from vosk import Model, KaldiRecognizer
from googlesearch import search
from flask import Flask, request, jsonify

def ts():
    return time.strftime('%H:%M:%S')

# ──────────────────────────────────────────────
# CONFIG
# ──────────────────────────────────────────────
ACCESS_KEY      = "PqPitP2Z6Qoa3NykU2ACTMzGFy+2bO3lPeS0iZr81443bdfuO35Kxw=="
KEYWORD_PATH    = "/home/admin/medibot/secrets/HeyRobo.ppn"
VOSK_MODEL_PATH = "/home/admin/vosk-model-small-en-us-0.15"
PIPER_MODEL     = "/home/admin/medibot/voices/en_US-lessac-medium.onnx"
OLLAMA_MODEL    = "medibot"
MIC_INDEX       = 0
SPEAKER_DEVICE  = "plughw:1,0"
SAMPLE_RATE     = 16000
LISTEN_SECS     = 15
SILENCE_FRAMES  = 100
FLASK_PORT      = 5000

# ──────────────────────────────────────────────
# SHARED STATE
# ──────────────────────────────────────────────
_flask_app       = Flask(__name__)
_bridge_lock     = threading.Lock()
_robot_state     = "idle"   # "idle" | "thinking" | "health"
_health_data     = {}
_esp32_emergency = False

def _set_robot_state(s):
    global _robot_state
    with _bridge_lock:
        _robot_state = s

def _get_robot_state():
    with _bridge_lock:
        return _robot_state

# ──────────────────────────────────────────────
# FLASK BRIDGE ROUTES
# ──────────────────────────────────────────────
@_flask_app.route("/api/status", methods=["GET"])
def _api_status():
    """ESP32 polls every 2s — tells it what state to show."""
    with _bridge_lock:
        return jsonify({"state": _robot_state})

@_flask_app.route("/api/health", methods=["POST"])
def _api_health():
    """
    ESP32 posts sensor data every 5s.
    Auto-switches Pi state: health when HR>0, idle when finger removed.
    Never overrides 'thinking' — voice interaction takes priority.
    """
    global _health_data, _esp32_emergency, _robot_state
    data = request.get_json(force=True, silent=True) or {}
    with _bridge_lock:
        _health_data     = data
        _esp32_emergency = data.get("emergency", False)
        if _robot_state not in ("thinking",):
            if data.get("heart_rate", 0) > 0:
                _robot_state = "health"
            elif _robot_state == "health":
                _robot_state = "idle"
    print(f"[{ts()}] [ESP32] "
          f"HR={data.get('heart_rate','?')}  "
          f"SpO2={data.get('spo2','?')}  "
          f"Temp={data.get('temperature','?')}  "
          f"EM={data.get('emergency', False)}")
    return jsonify({"ok": True})

@_flask_app.route("/api/alert", methods=["POST"])
def _api_alert():
    """ESP32 calls this immediately on touch sensor press."""
    global _esp32_emergency
    with _bridge_lock:
        _esp32_emergency = True
    threading.Thread(
        target=speak,
        args=("Emergency alert received! Please check the patient.",),
        daemon=True
    ).start()
    print(f"[{ts()}] [ALERT] Emergency touch triggered!")
    return jsonify({"ok": True})

@_flask_app.route("/api/emergency/clear", methods=["POST"])
def _api_emerg_clear():
    global _esp32_emergency
    with _bridge_lock:
        _esp32_emergency = False
    return jsonify({"ok": True})

def _start_flask():
    import logging
    logging.getLogger('werkzeug').setLevel(logging.ERROR)
    _flask_app.run(host="0.0.0.0", port=FLASK_PORT, threaded=True)

# ──────────────────────────────────────────────
# UART — legacy serial display (kept intact)
# ──────────────────────────────────────────────
try:
    ser = serial.Serial('/dev/serial0', 9600, timeout=1)
    time.sleep(1)
    print(f"[{ts()}] [UART] Display connected.")
except Exception as e:
    ser = None
    print(f"[{ts()}] [UART] Not connected: {e}")

def send_display(cmd):
    if ser:
        try:
            ser.write((cmd + '\n').encode())
        except Exception as e:
            print(f"[{ts()}] [UART] Error: {e}")

# ──────────────────────────────────────────────
# TTS — Piper
# ──────────────────────────────────────────────
def speak(text):
    if not text or not text.strip():
        return
    print(f"[{ts()}] [TTS] {text}")
    send_display("HAPPY")
    safe = shlex.quote(text)
    cmd  = (
        f"echo {safe} | "
        f"piper --model {PIPER_MODEL} --output-raw | "
        f"aplay -D {SPEAKER_DEVICE} -r 22050 -f S16_LE -c 1 -t raw -"
    )
    subprocess.run(cmd, shell=True)
    # After speaking — go idle, let sensor re-detect if finger still on
    _set_robot_state("idle")

# ──────────────────────────────────────────────
# VOSK — load once at startup
# ──────────────────────────────────────────────
print(f"[{ts()}] [STT] Loading Vosk model...")
vosk_model = Model(VOSK_MODEL_PATH)
print(f"[{ts()}] [STT] Vosk ready.")

# ──────────────────────────────────────────────
# PORCUPINE wake word
# ──────────────────────────────────────────────
porcupine = pvporcupine.create(
    access_key=ACCESS_KEY,
    keyword_paths=[KEYWORD_PATH],
    sensitivities=[0.6]
)
FRAME_LEN = porcupine.frame_length  # 512 samples

# ──────────────────────────────────────────────
# LISTEN — Vosk STT
# ──────────────────────────────────────────────
def listen_command() -> str:
    rec = KaldiRecognizer(vosk_model, SAMPLE_RATE)
    rec.SetMaxAlternatives(5)
    rec.SetWords(True)
    rec.Reset()

    _set_robot_state("thinking")
    send_display("THINKING")
    print(f"[{ts()}] [MIC] Listening...")

    listen_rec = PvRecorder(device_index=MIC_INDEX, frame_length=512)
    listen_rec.start()

    deadline       = time.time() + LISTEN_SECS
    result_text    = ""
    silence_count  = 0
    speech_started = False

    try:
        while time.time() < deadline:
            pcm = listen_rec.read()
            raw = struct.pack(f"{len(pcm)}h", *pcm)

            if rec.AcceptWaveform(raw):
                res  = json.loads(rec.Result())
                alts = res.get("alternatives", [])
                text = (
                    max(alts, key=lambda a: a.get("confidence",0)).get("text","").strip()
                    if alts else res.get("text","").strip()
                )
                if text:
                    result_text    = text
                    speech_started = True
                    silence_count  = 0
                    print(f"[{ts()}] [MIC] Heard: '{text}'")
            else:
                partial = json.loads(rec.PartialResult()).get("partial","")
                if partial:
                    speech_started = True
                    silence_count  = 0
                    print(f"[{ts()}] [MIC] ...'{partial}'")
                elif speech_started:
                    silence_count += 1
                    if silence_count > SILENCE_FRAMES:
                        print(f"[{ts()}] [MIC] Silence — done.")
                        break
    finally:
        listen_rec.stop()
        listen_rec.delete()

    final = json.loads(rec.FinalResult()).get("text","").strip()
    if final and final not in result_text:
        result_text = (result_text + " " + final).strip()

    print(f"[{ts()}] [MIC] Final: '{result_text}'")
    return result_text.lower()

# ──────────────────────────────────────────────
# HEALTH QUERY
# ──────────────────────────────────────────────
_HEALTH_KEYWORDS = (
    "health","vitals","heart","oxygen","temperature",
    "blood","pulse","check","sensor","reading","stats","fever","bpm"
)

def _is_health_query(text: str) -> bool:
    return any(k in text for k in _HEALTH_KEYWORDS)

def check_and_announce_health():
    with _bridge_lock:
        data = dict(_health_data)

    hr_v  = data.get("heart_rate", 0)
    spo2  = data.get("spo2", 0)
    temp  = data.get("temperature", 0)

    if hr_v <= 0:
        speak("I don't have a reading yet. Please place your finger on the sensor.")
        return

    _set_robot_state("health")

    parts = []
    if hr_v > 0: parts.append(f"Heart rate is {int(hr_v)} B P M.")
    if spo2 > 0: parts.append(f"Blood oxygen is {int(spo2)} percent.")
    if temp > 0: parts.append(f"Body temperature is {temp:.1f} degrees Celsius.")

    # Flag abnormals
    if hr_v > 100:   parts.append("Heart rate is elevated.")
    if hr_v < 60:    parts.append("Heart rate is low.")
    if spo2 < 95:    parts.append("Oxygen level is below normal. See a doctor.")
    if temp > 37.5:  parts.append("Temperature indicates a fever.")

    speak(" ".join(parts))

# ──────────────────────────────────────────────
# OLLAMA AI
# ──────────────────────────────────────────────
def get_answer(query: str) -> str:
    print(f"[{ts()}] [AI] Query: {query}")
    _set_robot_state("thinking")
    send_display("THINKING")

    try:
        resp = ollama.chat(
            model=OLLAMA_MODEL,
            messages=[
                {
                    "role": "system",
                    "content": (
                        "You are MediBoT, a medical robot assistant. "
                        "Always reply in ONE sentence only — maximum 20 words. "
                        "Be direct and robotic. No extra explanation. "
                        "If serious, say: See a doctor immediately."
                    )
                },
                {"role": "user", "content": query}
            ]
        )
        answer = resp['message']['content'].strip()
        if '.' in answer:
            answer = answer.split('.')[0].strip() + '.'
        if answer and len(answer) >= 5:
            print(f"[{ts()}] [AI] Answer: {answer}")
            return answer
        raise Exception("Too short")

    except Exception as e:
        print(f"[{ts()}] [AI] Ollama failed: {e} — trying Google...")

    try:
        results = list(search(query, num_results=2))
        if results:
            return f"I found this: {results[0]}"
        return "No answer found. See a doctor."
    except Exception as e:
        print(f"[{ts()}] [AI] Google failed: {e}")
        return "I could not find an answer right now."

# ──────────────────────────────────────────────
# MAIN
# ──────────────────────────────────────────────
print("=" * 45)
print(f"[{ts()}]   MediBoT v3.0 — Say 'Hey Robo'!")
print("=" * 45)

# Start Flask bridge in background daemon thread
threading.Thread(target=_start_flask, daemon=True).start()
print(f"[{ts()}] [FLASK] Bridge on port {FLASK_PORT}")
time.sleep(0.5)  # let Flask bind before loop starts

send_display("IDLE")
_set_robot_state("idle")

wake_rec = PvRecorder(device_index=MIC_INDEX, frame_length=FRAME_LEN)
wake_rec.start()

try:
    while True:
        pcm = wake_rec.read()

        if porcupine.process(pcm) >= 0:
            print(f"[{ts()}] [WAKE] Hey Robo detected!")
            wake_rec.stop()

            speak("Yes, how can I help?")
            time.sleep(0.3)

            question = listen_command()
            time.sleep(0.3)

            wake_rec.start()

            if question:
                if _is_health_query(question):
                    check_and_announce_health()
                else:
                    answer = get_answer(question)
                    speak(answer)
            else:
                speak("I did not hear you. Try again.")
                send_display("SURPRISED")

            time.sleep(0.3)
            _set_robot_state("idle")
            send_display("IDLE")
            print(f"[{ts()}] [WAKE] Waiting for wake word...")

        time.sleep(0.01)

except KeyboardInterrupt:
    print(f"[{ts()}] [MAIN] Stopped.")
finally:
    wake_rec.stop()
    wake_rec.delete()
    porcupine.delete()
    if ser:
        ser.close()
    print(f"[{ts()}] [MAIN] Cleaned up.")


# ── Quick device test ──
import sys
if '--test' in sys.argv:
    print("Testing mic (3 seconds)...")
    subprocess.run("arecord -D plughw:0,0 -f S16_LE -r 16000 -c 1 -d 3 /tmp/mic_test.wav", shell=True)
    subprocess.run("aplay -D plughw:1,0 /tmp/mic_test.wav", shell=True)
    print("Test done.")
    sys.exit(0)

if '--devices' in sys.argv:
    print("PvRecorder devices:")
    for i, d in enumerate(PvRecorder.get_available_devices()):
        print(f"  {i}: {d}")
    sys.exit(0)
