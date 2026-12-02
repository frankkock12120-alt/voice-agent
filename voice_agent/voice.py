"""Stimme für Lena auswählen und probehören.

    python -m voice_agent.voice                 # verfügbare Stimmen anzeigen
    python -m voice_agent.voice hoeren <ID>     # Probesatz über die Mac-Lautsprecher (in Telefonqualität)
    python -m voice_agent.voice nehmen <ID>     # Stimme für Lena festlegen (.env)
    python -m voice_agent.voice modelle         # verfügbare Sprachmodelle anzeigen
"""

import re
import subprocess
import sys
import tempfile
import wave

from . import config
from .speech import TTS_MODEL, list_models, list_voices, synthesize

SAMPLE = ("Guten Tag, hier ist Lena, die KI-Assistentin von {owner}. "
          "Ich würde gerne einen Termin vereinbaren. Hätten Sie am Donnerstag um halb drei noch etwas frei?")


def show() -> None:
    voices = list_voices()
    print(f"{'Name':28} {'Geschlecht':10} {'Akzent/Sprache':22} ID")
    for v in voices:
        labels = v.get("labels") or {}
        lang = labels.get("language") or labels.get("accent") or ""
        print(f"{v.get('name', '')[:28]:28} {labels.get('gender', ''):10} {lang[:22]:22} {v.get('voice_id')}")
    print("\nTipp: Deutsche Stimmen findest du in ElevenLabs unter 'Voices' -> 'Voice Library' "
          "(Filter: Sprache Deutsch, weiblich). 'Add to my voices' klicken, dann erscheint sie hier.")


def listen(voice_id: str) -> None:
    pcm = b"".join(synthesize(SAMPLE.format(owner=config.OWNER_NAME), voice_id))
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
        path = f.name
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(pcm)
    print("Spiele Probesatz ab …")
    subprocess.run(["afplay", path], check=False)


def choose(voice_id: str) -> None:
    env = config.PROJECT_DIR / ".env"
    text = env.read_text(encoding="utf-8") if env.exists() else ""
    if re.search(r"(?m)^ELEVENLABS_VOICE_ID=", text):
        text = re.sub(r"(?m)^ELEVENLABS_VOICE_ID=.*$", f"ELEVENLABS_VOICE_ID={voice_id}", text)
    else:
        text = text.rstrip("\n") + f"\nELEVENLABS_VOICE_ID={voice_id}\n"
    env.write_text(text, encoding="utf-8")
    print(f"Lena spricht jetzt mit der Stimme {voice_id}.")


def models() -> None:
    print(f"Aktuell eingestellt: {TTS_MODEL}\n")
    for m in list_models():
        if not m.get("can_do_text_to_speech"):
            continue
        langs = {lang.get("language_id") for lang in m.get("languages") or []}
        print(f"{m.get('model_id', ''):28} {'Deutsch' if 'de' in langs else '       '}  {m.get('name', '')}")
    print("\nModell wechseln: in der .env ELEVENLABS_TTS_MODEL=<model_id> eintragen.")


def main() -> int:
    args = sys.argv[1:]
    if not args:
        show()
    elif args[0] == "modelle":
        models()
    elif args[0] == "hoeren" and len(args) == 2:
        listen(args[1])
    elif args[0] == "nehmen" and len(args) == 2:
        choose(args[1])
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
