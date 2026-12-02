"""Probe-Telefonat im Terminal: Du spielst den Friseur, die Assistentin ruft "an".

    python -m voice_agent.simulate "Vereinbare einen Termin bei meinem Friseur für nächste Woche Donnerstag"
"""

import json
import sys
from datetime import datetime

import anthropic

from . import config
from .call_agent import CallAgent
from .contacts import load_contacts
from .planner import plan_call


def main() -> int:
    instruction = " ".join(sys.argv[1:]).strip() or input("Was soll ich erledigen? > ")
    client = anthropic.Anthropic()
    contacts = load_contacts(config.CONTACTS_FILE)

    print("\nPlane den Anruf …")
    brief = plan_call(client, instruction, contacts)
    while brief.status == "needs_clarification":
        answer = input(f"Rückfrage: {brief.clarification_question}\n> ")
        instruction = f"{instruction}\nErgänzung: {answer}"
        brief = plan_call(client, instruction, contacts)

    print("\nAnrufplan:")
    print(brief.model_dump_json(indent=2))
    if input("\nSo anrufen? [J/n] ").strip().lower() in ("n", "nein"):
        return 0

    agent = CallAgent(client, brief)
    print(
        f"\n--- Simuliertes Telefonat mit {brief.contact_name} ({brief.phone}) ---\n"
        "Du bist jetzt die Gegenseite. Melde dich so, wie man am Telefon abnimmt.\n"
        "Leere Eingabe = Stille, 'auflegen' = du legst auf.\n"
    )

    result = None
    while result is None:
        heard = input("Gegenseite: ")
        if heard.strip().lower() == "auflegen":
            heard = "[Die Gegenseite hat aufgelegt.]"
        print(f"{config.AGENT_NAME}: ", end="", flush=True)
        turn = agent.respond(heard, on_text=lambda t: print(t, end="", flush=True))
        print()
        result = turn.result

    print("\n--- Gespräch beendet ---")
    print(f"Ergebnis: {result.outcome}")
    if result.appointment:
        print(f"Termin:   {result.appointment}")
    print(f"Notiz:    {result.summary}")

    config.CALLS_DIR.mkdir(exist_ok=True)
    log = config.CALLS_DIR / f"{datetime.now():%Y%m%d-%H%M%S}.json"
    log.write_text(
        json.dumps({"instruction": instruction, "brief": brief.model_dump(), "result": result.__dict__},
                   ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"Protokoll: {log}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
