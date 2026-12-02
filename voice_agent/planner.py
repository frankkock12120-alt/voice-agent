"""Stufe 1a: Aus deinem Auftrag ("Termin beim Friseur nächsten Donnerstag")
wird ein strukturierter Anrufplan (CallBrief)."""

from datetime import date
from typing import Literal, Optional

import anthropic
from pydantic import BaseModel, Field

from . import config
from .contacts import contacts_as_text

WEEKDAYS_DE = ["Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag"]


class Slot(BaseModel):
    date: str = Field(description="Datum im Format YYYY-MM-DD")
    weekday: str = Field(description="Wochentag auf Deutsch")
    earliest: str = Field(description="Früheste Uhrzeit HH:MM")
    latest: str = Field(description="Späteste Uhrzeit HH:MM für den Terminbeginn")


class CallBrief(BaseModel):
    status: Literal["ready", "needs_clarification"]
    clarification_question: Optional[str] = Field(
        description="Rückfrage an den Auftraggeber, falls etwas Wichtiges fehlt (z. B. unbekannter Kontakt)"
    )
    contact_key: Optional[str]
    contact_name: Optional[str]
    phone: Optional[str]
    purpose: str = Field(description="Worum es geht, in einem Satz, z. B. 'Haarschnitt-Termin vereinbaren'")
    service_details: str = Field(description="Details zur Leistung, Dauer, Wunsch-Mitarbeiter usw.")
    preferred_slots: list[Slot] = Field(description="Wunschtermine in Reihenfolge der Priorität")
    flexibility: str = Field(description="Was gilt, wenn keiner der Wunschtermine frei ist")
    must_not: str = Field(description="Was die Assistentin nicht zusagen darf")


PLANNER_SYSTEM = """Du planst Telefonanrufe für {owner}. {owner} sagt dir in Alltagssprache, \
was erledigt werden soll. Mache daraus einen präzisen Anrufplan.

Regeln:
- Rechne relative Datumsangaben ("nächste Woche Donnerstag", "übermorgen") ausgehend vom \
heutigen Datum in echte Kalenderdaten um. "Nächste Woche Donnerstag" ist der Donnerstag der \
folgenden Kalenderwoche (Woche beginnt Montag).
- Nenne ohne Zeitangabe für einen Tag als Zeitfenster 09:00-18:00.
- Wenn {owner} nur einen Tag nennt, leite 2-3 sinnvolle Alternativen ab (z. B. andere \
Uhrzeiten am selben Tag, dann den Tag danach) und schreibe in 'flexibility', wie weit die \
Assistentin abweichen darf. Erfinde keine harten Vorlieben.
- Nimm Kontaktdaten nur aus dem Telefonbuch. Fehlt der Kontakt oder ist er mehrdeutig, setze \
status auf needs_clarification und stelle eine kurze Rückfrage.
- 'must_not' enthält immer: keine Zahlungsdaten herausgeben, keine kostenpflichtigen \
Zusatzleistungen zusagen, keine privaten Daten außer Name und Rückrufnummer.

Telefonbuch:
{contacts}
"""


def today_text(today: date) -> str:
    return f"Heute ist {WEEKDAYS_DE[today.weekday()]}, der {today.isoformat()}."


def plan_call(
    client: anthropic.Anthropic,
    instruction: str,
    contacts: dict[str, dict],
    today: Optional[date] = None,
) -> CallBrief:
    today = today or date.today()
    response = client.beta.messages.parse(
        model=config.MODEL,
        max_tokens=16000,
        betas=[config.FALLBACK_BETA],
        fallbacks="default",
        output_config={"effort": config.PLAN_EFFORT},
        system=PLANNER_SYSTEM.format(owner=config.OWNER_NAME, contacts=contacts_as_text(contacts)),
        messages=[{"role": "user", "content": f"{today_text(today)}\n\nAuftrag: {instruction}"}],
        output_format=CallBrief,
    )
    if response.stop_reason == "refusal" or response.parsed_output is None:
        raise RuntimeError("Der Auftrag konnte nicht in einen Anrufplan übersetzt werden.")
    return response.parsed_output
