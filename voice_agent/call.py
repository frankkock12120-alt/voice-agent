"""Echter Anruf: Lena telefoniert über deinen Telekom-Anschluss.

    python -m voice_agent.call "Vereinbare einen Termin bei meinem Friseur für nächste Woche Donnerstag"
    python -m voice_agent.call --an +4917012345678 "Teste den Anruf: frag nach einem Termin am Freitag"

Mit --an rufst du eine bestimmte Nummer an, z. B. zum Testen dein eigenes Handy.
"""

import argparse
import json
import logging
import os
import queue
import re
import sys
import threading
import time
from datetime import datetime

import anthropic

from . import config
from .audio import UtteranceDetector
from .call_agent import CallAgent, CallResult
from .contacts import load_contacts
from .planner import plan_call
from .speech import SpeechError, synthesize, transcribe
from .telephony.sip import SILENCE, SipError, SipPhone

MAX_CALL_SECONDS = 6 * 60
FIRST_GREETING_WAIT = 6.0    # so lange warten wir, ob sich die Gegenseite zuerst meldet
SILENCE_TURN = 10.0          # danach gilt Schweigen als "[Stille]"
ECHO_GUARD = 0.4             # nach Lenas Satz kurz nicht zuhören (Nachhall/Echo)


class Mouth:
    """Spricht Sätze nacheinander: Text -> ElevenLabs -> Telefonleitung."""

    def __init__(self, rtp):
        self.rtp = rtp
        self.sentences: "queue.Queue[str | None]" = queue.Queue()
        self.busy = threading.Event()
        self.last_spoke = 0.0
        self.error = ""
        threading.Thread(target=self._loop, daemon=True).start()

    def say(self, sentence: str) -> None:
        if sentence.strip():
            self.busy.set()
            self.sentences.put(sentence.strip())

    def _loop(self) -> None:
        while True:
            sentence = self.sentences.get()
            try:
                for pcm in synthesize(sentence):
                    self.rtp.play(pcm)
                self.rtp.flush()
            except SpeechError as e:
                self.error = str(e)
            while self.rtp.playing:
                time.sleep(0.02)
            self.last_spoke = time.monotonic()
            if self.sentences.empty():
                self.busy.clear()

    @property
    def speaking(self) -> bool:
        return self.busy.is_set() or time.monotonic() - self.last_spoke < ECHO_GUARD

    def wait_done(self, timeout: float = 30) -> None:
        end = time.monotonic() + timeout
        while self.speaking and time.monotonic() < end:
            time.sleep(0.05)


class SentenceSplitter:
    """Gibt Text satzweise an die Stimme weiter, sobald ein Satz fertig ist."""

    def __init__(self, mouth: Mouth, emit=None):
        self.mouth = mouth
        self.emit = emit
        self.buf = ""

    def __call__(self, chunk: str) -> None:
        if self.emit:
            self.emit("lena_chunk", chunk)
        self.buf += chunk
        while m := re.search(r"[.!?](\s|$)", self.buf):
            if m.end() == len(self.buf) and not m.group(1):
                break  # Satzende noch unsicher (z. B. "10." mitten im Datum)
            self.mouth.say(self.buf[: m.end()])
            self.buf = self.buf[m.end():]

    def flush(self) -> None:
        self.mouth.say(self.buf)
        self.buf = ""


def listen(call, mouth: Mouth, detector: UtteranceDetector, timeout: float,
           stop: threading.Event | None = None) -> bytes | None:
    """Wartet auf die nächste Äußerung der Gegenseite. None = Stille bis Timeout."""
    end = time.monotonic() + timeout
    while not call.ended.is_set() and not (stop and stop.is_set()):
        try:
            frames = [call.rtp.incoming.get(timeout=0.1)]
        except queue.Empty:
            # Manche Gegenstellen senden in Sprechpausen gar kein Audio: Lücke = Stille
            frames = [SILENCE] * 5
        if mouth.speaking:
            detector.reset()
            end = time.monotonic() + timeout
            continue
        for frame in frames:
            utterance = detector.feed(frame)
            if utterance:
                return utterance
        if time.monotonic() > end and not detector.in_speech:
            return None
    return None


def print_events(kind: str, text: str = "") -> None:
    """Standard-Ausgabe im Terminal."""
    if kind == "heard":
        print(f"Gegenseite: {text}")
        print(f"{config.AGENT_NAME}: ", end="", flush=True)
    elif kind == "lena_chunk":
        print(text, end="", flush=True)
    elif kind == "lena_end":
        print()
    else:
        print(text)


def run_call(agent: CallAgent, call, emit=print_events, stop: threading.Event | None = None) -> CallResult:
    mouth = Mouth(call.rtp)
    detector = UtteranceDetector()
    started = time.monotonic()
    silent_turns = 0
    wait = FIRST_GREETING_WAIT
    while not call.ended.is_set():
        if stop and stop.is_set():
            return CallResult("other", "", "Vom Auftraggeber beendet.")
        if time.monotonic() - started > MAX_CALL_SECONDS:
            heard = "[Das Gespräch dauert schon sehr lange. Fasse zusammen und verabschiede dich jetzt.]"
        else:
            utterance = listen(call, mouth, detector, wait, stop)
            wait = SILENCE_TURN
            if call.ended.is_set() or (stop and stop.is_set()):
                continue
            if utterance is None:
                silent_turns += 1
                if silent_turns >= 4:
                    return CallResult("other", "", "Die Gegenseite hat nicht mehr geantwortet.")
                heard = "[Stille]"
            else:
                heard = transcribe(utterance)
                if not heard:
                    continue
                silent_turns = 0
        emit("heard", heard)
        splitter = SentenceSplitter(mouth, emit)
        turn = agent.respond(heard, on_text=splitter)
        splitter.flush()
        emit("lena_end", "")
        if mouth.error:
            emit("info", f"Fehler bei der Stimme: {mouth.error}")
            return CallResult("other", "", f"Abgebrochen: {mouth.error}")
        if turn.ended:
            mouth.wait_done()
            return turn.result
    return CallResult("hung_up", "", f"Gespräch beendet: {call.end_reason}")


def make_phone() -> SipPhone:
    return SipPhone(
        os.getenv("SIP_REGISTRAR", "tel.t-online.de"), os.getenv("SIP_USER", ""),
        os.getenv("SIP_AUTH_USER", ""), os.getenv("SIP_PASSWORD", ""), int(os.getenv("SIP_PORT", "5060")),
    )


def save_result(instruction: str, number: str, brief, result: CallResult) -> dict:
    record = {"time": datetime.now().isoformat(timespec="seconds"), "instruction": instruction,
              "number": number, "brief": brief.model_dump(), "result": result.__dict__}
    config.CALLS_DIR.mkdir(exist_ok=True)
    log = config.CALLS_DIR / f"{datetime.now():%Y%m%d-%H%M%S}-anruf.json"
    log.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    return record


def execute_call(client, brief, number: str, emit=print_events,
                 stop: threading.Event | None = None) -> CallResult:
    """Kompletter Anruf: Stimme prüfen, anmelden, wählen, sprechen, auflegen, abmelden."""
    try:
        next(synthesize("Hallo."))  # Stimme vor dem Wählen prüfen
    except SpeechError as e:
        return CallResult("other", "", f"Die Stimme funktioniert nicht, deshalb wurde nicht angerufen: {e}")
    phone = make_phone()
    try:
        phone.register()
        emit("status", f"Wähle {number} …")
        call = phone.call(number)
        emit("status", "Verbunden.")
        agent = CallAgent(client, brief)
        try:
            return run_call(agent, call, emit, stop)
        finally:
            call.hangup()
    except SipError as e:
        return CallResult("other", "", f"Telefonie: {e}")
    finally:
        for c in list(phone.calls.values()):
            if not c.ended.is_set():
                c.hangup()
        phone.unregister()
        phone.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Lena führt einen echten Anruf.")
    parser.add_argument("auftrag", nargs="*", help="Was soll Lena erledigen?")
    parser.add_argument("--an", help="Diese Nummer anrufen (statt der aus dem Telefonbuch)")
    parser.add_argument("--debug", action="store_true", help="SIP-Nachrichten anzeigen")
    args = parser.parse_args()
    logging.basicConfig(level=logging.DEBUG if args.debug else logging.WARNING, format="%(message)s")

    instruction = " ".join(args.auftrag).strip() or input("Was soll ich erledigen? > ")
    client = anthropic.Anthropic()
    contacts = load_contacts(config.CONTACTS_FILE)

    print("Plane den Anruf …")
    brief = plan_call(client, instruction, contacts)
    while brief.status == "needs_clarification" and not args.an:
        answer = input(f"Rückfrage: {brief.clarification_question}\n> ")
        instruction = f"{instruction}\nErgänzung: {answer}"
        brief = plan_call(client, instruction, contacts)
    number = args.an or brief.phone
    if not number:
        print("Keine Telefonnummer gefunden. Bitte mit --an angeben.")
        return 1

    print("\nAnrufplan:")
    print(brief.model_dump_json(indent=2))
    if input(f"\nJetzt {number} anrufen? [j/N] ").strip().lower() not in ("j", "ja", "y"):
        return 0

    print("(Abbrechen mit ctrl+C)\n")
    result = None
    try:
        result = execute_call(client, brief, number)
    except KeyboardInterrupt:
        print("\nAbgebrochen.")

    if result:
        print("\n--- Gespräch beendet ---")
        print(f"Ergebnis: {result.outcome}")
        if result.appointment:
            print(f"Termin:   {result.appointment}")
        print(f"Notiz:    {result.summary}")
        save_result(instruction, number, brief, result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
