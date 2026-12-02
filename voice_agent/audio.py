"""Audio-Hilfen fürs Telefon: G.711 (A-law/µ-law), Abtastraten, Sprach-Erkennung (VAD).

Telefonie-Audio ist 8 kHz, 16 bit mono, in 20-ms-Blöcken (160 Samples = 320 Bytes PCM).
Alles hier ist reines Python, damit auf dem Mac nichts kompiliert werden muss.
"""

import array
import math
import sys
from collections import deque
from typing import Optional

SAMPLE_RATE = 8000
FRAME_SAMPLES = 160          # 20 ms bei 8 kHz
FRAME_BYTES = FRAME_SAMPLES * 2


def _pcm(samples: array.array) -> bytes:
    if sys.byteorder != "little":
        samples = array.array("h", samples)
        samples.byteswap()
    return samples.tobytes()


def _samples(pcm: bytes) -> array.array:
    a = array.array("h")
    a.frombytes(pcm[: len(pcm) // 2 * 2])
    if sys.byteorder != "little":
        a.byteswap()
    return a


# --- G.711 -----------------------------------------------------------------

def _ulaw_to_linear(u: int) -> int:
    u = ~u & 0xFF
    t = ((u & 0x0F) << 3) + 0x84
    t <<= (u & 0x70) >> 4
    return (0x84 - t) if (u & 0x80) else (t - 0x84)


def _alaw_to_linear(a: int) -> int:
    a ^= 0x55
    t = (a & 0x0F) << 4
    seg = (a & 0x70) >> 4
    if seg == 0:
        t += 8
    elif seg == 1:
        t += 0x108
    else:
        t += 0x108
        t <<= seg - 1
    return t if (a & 0x80) else -t


def _linear_to_ulaw(s: int) -> int:
    BIAS, CLIP = 0x84, 32635
    sign = 0x80 if s < 0 else 0
    s = min(abs(s), CLIP) + BIAS
    exp = 7
    mask = 0x4000
    while exp > 0 and not (s & mask):
        exp -= 1
        mask >>= 1
    mant = (s >> (exp + 3)) & 0x0F
    return ~(sign | (exp << 4) | mant) & 0xFF


def _linear_to_alaw(s: int) -> int:
    sign = 0x80 if s >= 0 else 0
    s = min(abs(s) if s >= 0 else -s - 1, 32767) >> 3
    if s < 32:
        val = s >> 1
    else:
        seg = 1
        v = s >> 5
        while v > 1 and seg < 7:
            v >>= 1
            seg += 1
        val = (seg << 4) | ((s >> seg) & 0x0F)
    return (val | sign) ^ 0x55


_ULAW_DEC = array.array("h", (_ulaw_to_linear(i) for i in range(256)))
_ALAW_DEC = array.array("h", (_alaw_to_linear(i) for i in range(256)))
_ULAW_ENC = bytes(_linear_to_ulaw(s - 32768) for s in range(65536))
_ALAW_ENC = bytes(_linear_to_alaw(s - 32768) for s in range(65536))

PT_PCMU = 0
PT_PCMA = 8


def decode_g711(payload: bytes, pt: int) -> bytes:
    table = _ALAW_DEC if pt == PT_PCMA else _ULAW_DEC
    return _pcm(array.array("h", (table[b] for b in payload)))


def encode_g711(pcm: bytes, pt: int) -> bytes:
    table = _ALAW_ENC if pt == PT_PCMA else _ULAW_ENC
    return bytes(table[s + 32768] for s in _samples(pcm))


# --- Abtastraten -----------------------------------------------------------

def upsample_8k_to_16k(pcm: bytes) -> bytes:
    s = _samples(pcm)
    out = array.array("h")
    for i, v in enumerate(s):
        nxt = s[i + 1] if i + 1 < len(s) else v
        out.append(v)
        out.append((v + nxt) // 2)
    return _pcm(out)


# --- Sprach-Erkennung (wann spricht die Gegenseite?) ----------------------

def rms(frame: bytes) -> float:
    s = _samples(frame)
    if not s:
        return 0.0
    return math.sqrt(sum(v * v for v in s) / len(s))


class UtteranceDetector:
    """Schneidet aus dem Audiostrom einzelne Äußerungen heraus.

    Eine Äußerung beginnt, wenn es deutlich lauter als das Grundrauschen wird, und endet
    nach `end_silence_ms` Stille. Einfache Energie-Methode; reicht fürs Telefon.
    """

    def __init__(self, end_silence_ms: int = 700, min_speech_ms: int = 200,
                 max_utterance_ms: int = 15000, preroll_ms: int = 200):
        self.end_frames = end_silence_ms // 20
        self.min_frames = min_speech_ms // 20
        self.max_frames = max_utterance_ms // 20
        self.preroll: deque = deque(maxlen=preroll_ms // 20)
        self.noise = 150.0
        self.frames: list[bytes] = []
        self.loud_run = 0
        self.speech_frames = 0
        self.silence_run = 0
        self.active = False

    def reset(self) -> None:
        self.preroll.clear()
        self.frames = []
        self.loud_run = self.speech_frames = self.silence_run = 0
        self.active = False

    @property
    def threshold(self) -> float:
        return max(self.noise * 3.0, 400.0)

    def feed(self, frame: bytes) -> Optional[bytes]:
        """Gibt eine fertige Äußerung (PCM 8 kHz) zurück, sonst None."""
        level = rms(frame)
        loud = level > self.threshold
        if not self.active:
            if not loud:
                self.noise = 0.95 * self.noise + 0.05 * level
            self.preroll.append(frame)
            self.loud_run = self.loud_run + 1 if loud else 0
            if self.loud_run >= 3:
                self.active = True
                self.frames = list(self.preroll)
                self.speech_frames = self.loud_run
                self.silence_run = 0
            return None
        self.frames.append(frame)
        if loud:
            self.speech_frames += 1
            self.silence_run = 0
        else:
            self.silence_run += 1
        if self.silence_run >= self.end_frames or len(self.frames) >= self.max_frames:
            done = b"".join(self.frames)
            enough = self.speech_frames >= self.min_frames
            self.reset()
            return done if enough else None
        return None

    @property
    def in_speech(self) -> bool:
        return self.active
