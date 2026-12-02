"""Stimme (Text -> Sprache) und Spracherkennung (Sprache -> Text) über ElevenLabs.

Nutzt nur die Python-Standardbibliothek. Zertifikate kommen über `truststore` aus dem
macOS-Schlüsselbund, damit es auch mit dem Python-Installer von python.org funktioniert.
"""

import json
import os
import ssl
import urllib.error
import urllib.request
import uuid
from typing import Iterator

from . import config  # noqa: F401  (lädt die .env)
from .audio import upsample_8k_to_16k

API = "https://api.elevenlabs.io"
API_KEY = os.getenv("ELEVENLABS_API_KEY", "")
VOICE_ID = os.getenv("ELEVENLABS_VOICE_ID", "")
TTS_MODEL = os.getenv("ELEVENLABS_TTS_MODEL", "eleven_flash_v2_5")   # schnellstes Modell, kann Deutsch
STT_MODEL = os.getenv("ELEVENLABS_STT_MODEL", "scribe_v2")


def _ssl_context() -> ssl.SSLContext:
    try:
        import truststore
        return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    except ImportError:
        return ssl.create_default_context()


_CTX = _ssl_context()


class SpeechError(Exception):
    pass


def _open(req: urllib.request.Request, timeout: float = 30):
    if not API_KEY:
        raise SpeechError("ELEVENLABS_API_KEY fehlt in der .env")
    req.add_header("xi-api-key", API_KEY)
    try:
        return urllib.request.urlopen(req, timeout=timeout, context=_CTX)
    except urllib.error.HTTPError as e:
        detail = e.read().decode(errors="replace")[:300]
        raise SpeechError(f"ElevenLabs meldet {e.code}: {detail}") from None


def synthesize(text: str, voice_id: str = "") -> Iterator[bytes]:
    """Liefert die gesprochene Antwort als PCM 8 kHz 16 bit, Stück für Stück (Streaming)."""
    voice = voice_id or VOICE_ID
    if not voice:
        raise SpeechError("ELEVENLABS_VOICE_ID fehlt in der .env (Stimme mit 'python -m voice_agent.voice' auswählen)")
    body = json.dumps({"text": text, "model_id": TTS_MODEL, "language_code": "de"}).encode()
    req = urllib.request.Request(
        f"{API}/v1/text-to-speech/{voice}/stream?output_format=pcm_8000",
        data=body, method="POST", headers={"Content-Type": "application/json"},
    )
    with _open(req) as resp:
        rest = b""
        while chunk := resp.read(1600):  # 100 ms
            chunk = rest + chunk
            cut = len(chunk) // 2 * 2
            rest = chunk[cut:]
            if cut:
                yield chunk[:cut]


def transcribe(pcm_8k: bytes) -> str:
    """Wandelt eine Äußerung (PCM 8 kHz 16 bit) in Text um."""
    pcm_16k = upsample_8k_to_16k(pcm_8k)
    boundary = uuid.uuid4().hex
    parts = []
    for name, value in (("model_id", STT_MODEL), ("language_code", "de"),
                        ("file_format", "pcm_s16le_16"), ("tag_audio_events", "false")):
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode())
    parts.append(
        f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="audio.pcm"\r\n'
        f"Content-Type: application/octet-stream\r\n\r\n".encode() + pcm_16k + b"\r\n"
    )
    parts.append(f"--{boundary}--\r\n".encode())
    req = urllib.request.Request(
        f"{API}/v1/speech-to-text", data=b"".join(parts), method="POST",
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
    )
    with _open(req) as resp:
        return json.loads(resp.read()).get("text", "").strip()


def list_voices() -> list[dict]:
    req = urllib.request.Request(f"{API}/v1/voices", method="GET")
    with _open(req) as resp:
        return json.loads(resp.read()).get("voices", [])


def list_models() -> list[dict]:
    req = urllib.request.Request(f"{API}/v1/models", method="GET")
    with _open(req) as resp:
        return json.loads(resp.read())
