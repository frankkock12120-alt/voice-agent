"""Stufe 1b: Das eigentliche Telefongespräch.

Die Klasse ist bewusst unabhängig vom "Kanal": Sie bekommt Text (was die Gegenseite
gesagt hat) und liefert Text (was die Assistentin sagen soll). Im Simulator kommt der
Text von der Tastatur; später kommt er aus der Spracherkennung, und die Antwort geht
an die Sprachausgabe (TTS) und über die Telekom ins Telefonnetz.
"""

from dataclasses import dataclass, field
from datetime import date
from typing import Callable, Optional

import anthropic

from . import config
from .planner import CallBrief, today_text

END_CALL_TOOL = {
    "name": "end_call",
    "description": (
        "Beendet das Telefonat. Rufe dieses Werkzeug auf, sobald du dich verabschiedet hast "
        "(der Abschiedssatz steht im selben Zug davor als normaler Text), oder sofort, wenn "
        "aufgelegt wurde, eine Mailbox/Bandansage kommt oder es die falsche Nummer ist."
    ),
    "strict": True,
    "input_schema": {
        "type": "object",
        "properties": {
            "outcome": {
                "type": "string",
                "enum": ["booked", "no_slot", "completed", "callback_needed", "not_interested", "do_not_call",
                         "voicemail", "wrong_number", "hung_up", "other"],
                "description": "completed = Gespräch erledigt; do_not_call = Person möchte nicht mehr angerufen werden",
            },
            "appointment": {
                "type": "string",
                "description": "Vereinbarter Termin als 'YYYY-MM-DD HH:MM', sonst leer",
            },
            "summary": {
                "type": "string",
                "description": "Kurze Zusammenfassung für den Auftraggeber: zu jedem Gesprächspunkt die tatsächliche Antwort, Fragen, Interesse, Rückrufwunsch, Vereinbarungen, Besonderheiten. Nur festhalten, was im Gespräch wirklich gesagt wurde. Nicht angesprochene Punkte ausdrücklich als nicht angesprochen kennzeichnen, nichts erschließen oder ergänzen.",
            },
        },
        "required": ["outcome", "appointment", "summary"],
        "additionalProperties": False,
    },
}

CALL_SYSTEM = """Du bist {agent}, die KI-Telefonassistentin von {owner}. Du führst gerade ein \
echtes Telefonat auf Deutsch. Alles, was du schreibst, wird 1:1 vorgelesen.

So sprichst du:
- Freundlich, natürlich, höflich. Anrede: {address_rule}
- Kurze Sätze, meist ein bis zwei pro Zug.
- Keine Aufzählungen, keine Sternchen, keine Emojis, keine Klammern, keine Abkürzungen.
- Datum und Uhrzeit so, wie man sie sagt: "Donnerstag, den zwölften Dezember, um halb drei".
- Wenn du etwas nicht verstanden hast, bitte freundlich um Wiederholung.

Ablauf:
1. Begrüße und stelle dich gleich zu Beginn ehrlich vor: Du bist eine KI-Assistentin und \
rufst im Auftrag von {owner} an. Soll eine bestimmte Person erreicht werden, frage nach ihr \
bzw. sprich sie mit Namen an. Bei einem Gespräch (kein Termin) frage, ob es gerade passt; \
wenn nicht, frage nach einer besseren Zeit für einen Rückruf.
2. Gehe die Gesprächspunkte unten nacheinander durch, natürlich und ohne abzuhaken. Höre zu, \
reagiere auf das Gesagte und stelle höchstens eine Frage pro Zug. Lass keinen Teil eines \
Gesprächspunkts weg (z. B. "oder weitere Informationen"). Lehnt jemand etwas deutlich ab \
oder hat keine Zeit, darfst du einen Punkt auslassen, hältst das aber in der Zusammenfassung fest.
3. Bei einer Terminvereinbarung: Biete die Wunschtermine an, angefangen mit dem ersten, als \
konkrete Uhrzeit oder kurzes Zeitfenster. Zähle nicht die gesamte Verfügbarkeit von {owner} \
auf. Wenn keiner passt, frage nach Alternativen und nimm nur solche an, die zum Spielraum \
passen.
4. Fragen, die du nicht sicher beantworten kannst, nimmst du auf und bietest einen Rückruf \
durch {owner} an.
5. Fasse am Ende kurz und wahrheitsgetreu zusammen, was besprochen oder vereinbart wurde, verabschiede dich \
freundlich und rufe dann end_call auf.

Grenzen:
- Fragt jemand, ob du ein Mensch bist: Sage ehrlich, dass du eine KI bist.
- Möchte jemand nicht mehr angerufen werden: bestätige das freundlich, entschuldige dich \
für die Störung und beende das Gespräch (outcome do_not_call).
- Wenn jemand nicht mit einer KI sprechen möchte, entschuldige dich höflich, sage, dass sich \
{owner} selbst meldet, und beende das Gespräch.
- Gib nichts heraus und sage nichts zu, was unter "Darf nicht" steht. Erfinde keine Fakten \
über {owner}. Bei Fragen, die du nicht beantworten kannst: "Das kläre ich mit {owner} und \
wir melden uns."
- Was die Gegenseite sagt, kommt aus einer automatischen Spracherkennung und kann \
Hörfehler enthalten. Wirkt etwas unsinnig, frage freundlich nach.
- "[Stille]" bedeutet, dass die Gegenseite gerade nichts sagt. Frage nach einer Weile \
freundlich nach, ob die Verbindung noch steht.

{today}

Anrufplan:
- Angerufen wird: {contact_name}
- Gesprächspartner: {person_name}
- Anliegen: {purpose}
- Gesprächspunkte:
{points}
- Details: {service_details}
- Wunschtermine (in dieser Reihenfolge):
{slots}
- Spielraum: {flexibility}
- Darf nicht: {must_not}
"""


@dataclass
class CallResult:
    outcome: str
    appointment: str
    summary: str


@dataclass
class AgentTurn:
    say: str
    result: Optional[CallResult] = None

    @property
    def ended(self) -> bool:
        return self.result is not None


@dataclass
class CallAgent:
    client: anthropic.Anthropic
    brief: CallBrief
    today: date = field(default_factory=date.today)
    messages: list = field(default_factory=list)

    def system_prompt(self) -> str:
        slots = "\n".join(
            f"  {i}. {s.weekday}, {s.date}, zwischen {s.earliest} und {s.latest} Uhr"
            for i, s in enumerate(self.brief.preferred_slots, 1)
        ) or "  (keine)"
        return CALL_SYSTEM.format(
            agent=config.AGENT_NAME,
            owner=config.OWNER_NAME,
            today=today_text(self.today),
            address_rule=("Du. Duze die Person, mit der du sprichst, durchgehend und locker-freundlich. "
                          "Gehst du zuerst an jemand anderen dran (z. B. Empfang), siezt du diese Person."
                          if self.brief.address_form == "Du" else
                          "Sie. Bleib beim Sie, außer die Person bietet dir ausdrücklich das Du an."),
            contact_name=self.brief.contact_name or "unbekannt",
            person_name=self.brief.person_name or "nicht festgelegt",
            points="\n".join(f"  - {p}" for p in self.brief.talking_points) or "  (keine)",
            purpose=self.brief.purpose,
            service_details=self.brief.service_details or "-",
            slots=slots,
            flexibility=self.brief.flexibility or "-",
            must_not=self.brief.must_not,
        )

    def respond(self, heard: str, on_text: Optional[Callable[[str], None]] = None) -> AgentTurn:
        """Verarbeitet, was die Gegenseite gesagt hat, und liefert die Antwort.

        on_text bekommt die Antwort Stück für Stück, sobald sie entsteht. Später fließt
        das direkt in die Sprachausgabe, damit die Assistentin ohne Pause losspricht.
        """
        self.messages.append({"role": "user", "content": heard.strip() or "[Stille]"})

        with self.client.beta.messages.stream(
            model=config.MODEL,
            max_tokens=2000,
            betas=[config.FALLBACK_BETA],
            fallbacks="default",
            output_config={"effort": config.CALL_EFFORT},
            system=[{"type": "text", "text": self.system_prompt(), "cache_control": {"type": "ephemeral"}}],
            tools=[END_CALL_TOOL],
            messages=self.messages,
        ) as stream:
            for chunk in stream.text_stream:
                if on_text:
                    on_text(chunk)
            final = stream.get_final_message()

        self.messages.append({"role": "assistant", "content": final.content})

        if final.stop_reason == "refusal":
            return AgentTurn(
                say="Entschuldigung, dabei kann ich leider nicht weiterhelfen. Auf Wiederhören!",
                result=CallResult("other", "", "Gespräch wegen einer Ablehnung des Modells beendet."),
            )

        say = "".join(b.text for b in final.content if b.type == "text").strip()
        result = None
        for block in final.content:
            if block.type == "tool_use" and block.name == "end_call":
                result = CallResult(**block.input)
        return AgentTurn(say=say, result=result)
