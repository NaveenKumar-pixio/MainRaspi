# main_raspi.py - MediBoT
# Audio : PvRecorder (ALSA direct — PCM2902)
# STT   : Vosk
# AI    : Ollama medibot model
# TTS   : Piper
# Bridge: Flask (background thread) — ESP32 <-> Pi state sync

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
from flask import Flask, request, jsonify
from vosk import Model, KaldiRecognizer
from googlesearch import search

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
MIC_INDEX       = 0               # USB PnP Sound Device (card 0) — mic
SPEAKER_DEVICE  = "plughw:1,0"   # USB Audio Device (card 1) — speaker
SAMPLE_RATE     = 16000
LISTEN_SECS     = 15
SILENCE_FRAMES  = 100
FLASK_PORT      = 5000

# ──────────────────────────────────────────────
# BRIDGE STATE (thread-safe)
# ──────────────────────────────────────────────
_bridge_lock     = threading.Lock()
_robot_state     = "idle"    # "idle" | "thinking" | "health"
_health_data     = {}
_esp32_emergency = False

def _set_state(s):
    global _robot_state
    with _bridge_lock:
        _robot_state = s

def _get_health():
    with _bridge_lock:
        return dict(_health_data)

def _is_emergency():
    with _bridge_lock:
        return _esp32_emergency

def _clear_emergency():
    global _esp32_emergency
    with _bridge_lock:
        _esp32_emergency = False

# ──────────────────────────────────────────────
# FLASK BRIDGE
# ──────────────────────────────────────────────
_app = Flask(__name__)

@_app.route("/api/status")
def _api_status():
    with _bridge_lock:
        return jsonify({"state": _robot_state})

@_app.route("/api/health", methods=["POST"])
def _api_health():
    global _health_data, _esp32_emergency, _robot_state
    data = request.get_json(force=True, silent=True) or {}
    with _bridge_lock:
        _health_data     = data
        _esp32_emergency = data.get("emergency", False)
        # auto state: health when finger on, idle when removed
        # never override "thinking" — voice takes priority
        if _robot_state not in ("thinking",):
            if data.get("heart_rate", 0) > 0:
                _robot_state = "health"
            elif _robot_state == "health":
                _robot_state = "idle"
    print(f"[{ts()}] [ESP32] HR={data.get('heart_rate','?')}  "
          f"SpO2={data.get('spo2','?')}  "
          f"Temp={data.get('temperature','?')}  "
          f"EM={data.get('emergency', False)}")
    return jsonify({"ok": True})

@_app.route("/api/alert", methods=["POST"])
def _api_alert():
    global _esp32_emergency
    with _bridge_lock:
        _esp32_emergency = True
    # speak on a daemon thread — don't block Flask response
    threading.Thread(
        target=speak,
        args=("Emergency alert received! Are you okay? I am here to help.",),
        daemon=True
    ).start()
    print(f"[{ts()}] [ALERT] Emergency touch triggered!")
    return jsonify({"ok": True})

@_app.route("/api/emergency/clear", methods=["POST"])
def _api_emerg_clear():
    _clear_emergency()
    _set_state("idle")
    return jsonify({"ok": True})

def _start_flask():
    import logging
    logging.getLogger('werkzeug').setLevel(logging.ERROR)
    _app.run(host="0.0.0.0", port=FLASK_PORT, debug=False, use_reloader=False)

# ──────────────────────────────────────────────
# UART — legacy serial to ESP32 (kept intact)
# ──────────────────────────────────────────────
try:
    ser = serial.Serial('/dev/serial0', 9600, timeout=1)
    time.sleep(1)
    print(f"[{ts()}] [UART] Display connected.")
except Exception as e:
    ser = None
    print(f"[{ts()}] [UART] Display not connected: {e}")

def send_display(cmd):
    if ser:
        try:
            ser.write((cmd + '\n').encode())
            print(f"[{ts()}] SERIAL SENT: {cmd}")
        except Exception as e:
            print(f"[{ts()}] SERIAL ERROR: {e}")

# ──────────────────────────────────────────────
# TTS — Piper  (same as original working code)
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

# ──────────────────────────────────────────────
# VOSK — load once  (same as original)
# ──────────────────────────────────────────────
print(f"[{ts()}] [STT] Loading Vosk model...")
vosk_model = Model(VOSK_MODEL_PATH)
print(f"[{ts()}] [STT] Vosk ready.")

# ──────────────────────────────────────────────
# PORCUPINE  (same as original)
# ──────────────────────────────────────────────
porcupine = pvporcupine.create(
    access_key=ACCESS_KEY,
    keyword_paths=[KEYWORD_PATH],
    sensitivities=[0.6]
)
FRAME_LEN = porcupine.frame_length   # 512 samples

# ──────────────────────────────────────────────
# LISTEN  (same as original working code)
# ──────────────────────────────────────────────
def listen_command() -> str:
    rec = KaldiRecognizer(vosk_model, SAMPLE_RATE)
    rec.SetMaxAlternatives(5)
    rec.SetWords(True)
    rec.Reset()

    send_display("THINKING")
    _set_state("thinking")
    print(f"[{ts()}] [MIC] Listening... speak now.")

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
                if alts:
                    text = max(alts, key=lambda a: a.get("confidence", 0)).get("text", "").strip()
                else:
                    text = res.get("text", "").strip()
                if text:
                    result_text    = text
                    speech_started = True
                    silence_count  = 0
                    print(f"[{ts()}] [MIC] Heard: '{text}'")
            else:
                partial = json.loads(rec.PartialResult()).get("partial", "")
                if partial:
                    speech_started = True
                    silence_count  = 0
                    print(f"[{ts()}] [MIC] ...'{partial}'")
                elif speech_started:
                    silence_count += 1
                    if silence_count > SILENCE_FRAMES:
                        print(f"[{ts()}] [MIC] Silence — done listening.")
                        break
    finally:
        listen_rec.stop()
        listen_rec.delete()

    final = json.loads(rec.FinalResult()).get("text", "").strip()
    if final and final not in result_text:
        result_text = (result_text + " " + final).strip()

    print(f"[{ts()}] [MIC] Final: '{result_text}'")
    return result_text.lower()

# ──────────────────────────────────────────────
# HEALTH ANNOUNCE
# ──────────────────────────────────────────────
HEALTH_KEYWORDS = [
    "health", "vitals", "heart", "oxygen", "temperature",
    "blood", "pulse", "check", "sensor", "reading", "stats", "fever", "bpm"
]

def _is_health_query(text: str) -> bool:
    return any(kw in text.lower() for kw in HEALTH_KEYWORDS)

def check_and_announce_health():
    data = _get_health()
    hr   = data.get("heart_rate", 0)
    sp   = data.get("spo2", 0)
    temp = data.get("temperature", 0)

    if hr <= 0:
        speak("I don't have a reading yet. Please place your finger on the sensor.")
        return

    _set_state("health")

    warnings = []
    if hr > 100:          warnings.append(f"heart rate is high at {int(hr)} BPM")
    elif 0 < hr < 50:     warnings.append(f"heart rate is low at {int(hr)} BPM")
    if 0 < sp < 94:       warnings.append(f"blood oxygen is low at {int(sp)} percent")
    if temp > 37.5:       warnings.append(f"temperature is elevated at {temp:.1f} degrees")
    elif 0 < temp < 35.5: warnings.append(f"temperature is low at {temp:.1f} degrees")

    if warnings:
        msg = "Warning: " + ", and ".join(warnings) + ". Please consult a doctor."
    else:
        msg = (f"All vitals normal. Heart rate {int(hr)} BPM, "
               f"oxygen {int(sp)} percent, temperature {temp:.1f} degrees.")

    speak(msg)
    time.sleep(1)
    _set_state("idle")

# ──────────────────────────────────────────────
# OLLAMA  (same as original)
# ──────────────────────────────────────────────
def get_answer(query: str) -> str:
    print(f"[{ts()}] [AI] Query: {query}")
    send_display("THINKING")
    _set_state("thinking")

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
# START FLASK BRIDGE
# ──────────────────────────────────────────────
threading.Thread(target=_start_flask, daemon=True).start()
print(f"[{ts()}] [BRIDGE] Flask started on port {FLASK_PORT}")

# ──────────────────────────────────────────────
# MAIN LOOP  (same structure as original working code)
# ──────────────────────────────────────────────
print("=" * 45)
print(f"[{ts()}]   MediBoT Ready — Say 'Hey Robo'!")
print("=" * 45)

send_display("IDLE")
_set_state("idle")

wake_rec = PvRecorder(device_index=MIC_INDEX, frame_length=FRAME_LEN)
wake_rec.start()

try:
    while True:
        pcm = wake_rec.read()

        if porcupine.process(pcm) >= 0:
            print(f"[{ts()}] [WAKE] Hey Robo detected!")

            # Stop wake recorder — release mic before opening listen recorder
            wake_rec.stop()

            speak("Yes, how can I help?")

            # Small pause to let ALSA fully release the device
            time.sleep(0.3)

            question = listen_command()

            time.sleep(0.3)

            # Restart wake recorder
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
            send_display("IDLE")
            _set_state("idle")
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


# ── Quick device test (python main_raspi.py --test) ──
import sys
if '--test' in sys.argv:
    print("Testing mic (speak for 3 seconds)...")
    subprocess.run("arecord -D plughw:0,0 -f S16_LE -r 16000 -c 1 -d 3 /tmp/mic_test.wav", shell=True)
    print("Playing back through speaker...")
    subprocess.run("aplay -D plughw:1,0 /tmp/mic_test.wav", shell=True)
    print("Test done. Did you hear yourself?")
    sys.exit(0)

# ── List PvRecorder devices (python main_raspi.py --devices) ──
if '--devices' in sys.argv:
    print("PvRecorder devices:")
    for i, d in enumerate(PvRecorder.get_available_devices()):
        print(f"  {i}: {d}")
    sys.exit(0)
