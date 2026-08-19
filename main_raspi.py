# main.py - MediBoT (wake → mic → Ollama → TTS → display)
# Audio: PvRecorder only (ALSA direct — works with PCM2902)
# STT: Vosk
# AI: Ollama medibot model
# TTS: Piper

import pvporcupine
from pvrecorder import PvRecorder
import time
import subprocess
import struct
import json
import shlex
import serial
import ollama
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
MIC_INDEX       = 0       # USB PnP Sound Device (card 0) — mic
SPEAKER_DEVICE  = "plughw:1,0"   # USB Audio Device (card 1) — speaker
SAMPLE_RATE     = 16000
LISTEN_SECS     = 15      # max seconds to listen
SILENCE_FRAMES  = 100     # silence frames before stopping (~3.2s)

# ──────────────────────────────────────────────
# UART — ESP32 Display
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

# ──────────────────────────────────────────────
# VOSK — load once
# ──────────────────────────────────────────────
print(f"[{ts()}] [STT] Loading Vosk model...")
vosk_model = Model(VOSK_MODEL_PATH)
print(f"[{ts()}] [STT] Vosk ready.")

# ──────────────────────────────────────────────
# PORCUPINE
# ──────────────────────────────────────────────
porcupine = pvporcupine.create(
    access_key=ACCESS_KEY,
    keyword_paths=[KEYWORD_PATH],
    sensitivities=[0.6]
)
FRAME_LEN = porcupine.frame_length  # 512 samples

# ──────────────────────────────────────────────
# LISTEN — single PvRecorder, fed to Vosk
# Key insight: we reuse the SAME recorder object
# but create a brand new one for listening so
# Porcupine's internal state doesn't interfere
# ──────────────────────────────────────────────
def listen_command() -> str:
    """
    Open a fresh PvRecorder and feed frames into Vosk.
    Returns recognized text or empty string.
    """
    rec = KaldiRecognizer(vosk_model, SAMPLE_RATE)
    rec.SetMaxAlternatives(5)
    rec.SetWords(True)
    rec.Reset()

    send_display("THINKING")
    print(f"[{ts()}] [MIC] Listening... speak now.")

    # Fresh recorder — completely new ALSA stream
    listen_rec = PvRecorder(device_index=MIC_INDEX, frame_length=512)
    listen_rec.start()

    deadline       = time.time() + LISTEN_SECS
    result_text    = ""
    silence_count  = 0
    speech_started = False

    try:
        while time.time() < deadline:
            pcm = listen_rec.read()  # list of 512 int16 samples

            # Pack 512 samples into raw bytes — feed multiple frames at once
            # Accumulate 8 frames (4096 samples = 256ms) for better accuracy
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

    # Flush final buffer
    final = json.loads(rec.FinalResult()).get("text", "").strip()
    if final and final not in result_text:
        result_text = (result_text + " " + final).strip()

    print(f"[{ts()}] [MIC] Final: '{result_text}'")
    return result_text.lower()

# ──────────────────────────────────────────────
# OLLAMA — one sentence robot answers
# ──────────────────────────────────────────────
def get_answer(query: str) -> str:
    print(f"[{ts()}] [AI] Query: {query}")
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
# MAIN LOOP
# ──────────────────────────────────────────────
print("=" * 45)
print(f"[{ts()}]   MediBoT Ready — Say 'Hey Robo'!")
print("=" * 45)

send_display("IDLE")

# Wake word recorder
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

            # Listen with a fresh recorder
            question = listen_command()

            # Small pause before reopening for wake word
            time.sleep(0.3)

            # Restart wake recorder
            wake_rec.start()

            if question:
                answer = get_answer(question)
                speak(answer)
            else:
                speak("I did not hear you. Try again.")
                send_display("SURPRISED")

            time.sleep(0.3)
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


# ── Quick device test (run with: python main.py --test) ──
import sys
if '--test' in sys.argv:
    print("Testing mic (speak for 3 seconds)...")
    subprocess.run("arecord -D plughw:0,0 -f S16_LE -r 16000 -c 1 -d 3 /tmp/mic_test.wav", shell=True)
    print("Playing back through speaker...")
    subprocess.run("aplay -D plughw:1,0 /tmp/mic_test.wav", shell=True)
    print("Test done. Did you hear yourself?")
    sys.exit(0)


# ── Print PvRecorder devices (run with: python main.py --devices) ──
if '--devices' in sys.argv:
    from pvrecorder import PvRecorder
    print("PvRecorder devices:")
    for i, d in enumerate(PvRecorder.get_available_devices()):
        print(f"  {i}: {d}")
    sys.exit(0)
