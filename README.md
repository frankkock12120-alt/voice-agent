# Voice Agent – KI-Telefonassistentin

Du sagst: *„Vereinbare einen Termin bei meinem Friseur für nächste Woche Donnerstag.“*
Die Assistentin ruft über deinen Telekom-Anschluss an, meldet sich freundlich als deine
KI-Assistentin, bietet deine Wunschtermine an und meldet dir das Ergebnis.

## Geht das überhaupt? – Ja, mit drei Bedingungen

| Frage | Antwort |
|---|---|
| Wie kommt das Programm ins Telefonnetz? | **Direkt bei der Telekom als SIP-Client** (`tel.t-online.de`). Der Speedport Smart 3 kann keine eigenen IP-Telefone anmelden, das ist aber nicht nötig. Angerufene sehen deine normale Festnetznummer. |
| Wo muss das Programm laufen? | **In deinem Heimnetz** (PC, Mini-PC oder Raspberry Pi). Die Telekom nimmt SIP-Anmeldungen in der Regel nur aus dem eigenen Anschluss an. |
| Natürliche Stimme, schnell genug? | **Ja**, mit Streaming: Spracherkennung → Claude → Sprachausgabe mit deutscher Frauenstimme. Realistisch sind etwa 1–1,5 Sekunden Antwortzeit. Das merkt man, ist für Terminabsprachen aber gut nutzbar. |

**Zugang testen:** Trage die SIP-Daten in `.env` ein und starte auf deinem Rechner zu Hause
`python -m voice_agent.telephony.sip_check`. Das Skript meldet sich einmal an und sofort
wieder ab, ohne zu telefonieren.

**Tipp:** Nutze für den Voice Agent eine eigene Rufnummer (bei MagentaZuhause sind meist
mehrere inklusive). Dann kommen eingehende Anrufe nicht durcheinander.

### Rechtliches (kurz, keine Rechtsberatung)
- Die Assistentin sagt **gleich zu Beginn, dass sie eine KI ist**. Das wolltest du ohnehin,
  und die EU-KI-Verordnung verlangt diese Offenlegung.
- **Gespräche nicht als Audio aufzeichnen.** Heimliche Tonaufnahmen sind in Deutschland
  strafbar (§ 201 StGB). Das Programm speichert nur das Ergebnis (Termin und kurze Notiz).
- Nur eigene Termine bei Stellen, bei denen du Kunde bist. Keine Werbeanrufe.

## Fahrplan

| Stufe | Inhalt | Stand |
|---|---|---|
| 1 | Auftrag verstehen → Anrufplan; Gespräch als **Text-Simulation** im Terminal | ✅ gebaut |
| 2 | Sprache am PC: Mikrofon + Lautsprecher, deutsche Frauenstimme (TTS), Spracherkennung (STT) | offen |
| 3 | Echte Anrufe über die Telekom (SIP-Client) | Zugangstest `sip_check` fertig, Anrufe offen |
| 4 | App: Auftrag per Sprache vom Handy, Ergebnis als Benachrichtigung, Termin in den Kalender | offen |

## Stufe 1 ausprobieren

```bash
cd voice-agent
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env              # API-Schlüssel und deinen Namen eintragen
cp contacts.example.yaml contacts.yaml   # deinen Friseur eintragen
python -m voice_agent.simulate "Vereinbare einen Termin bei meinem Friseur für nächste Woche Donnerstag"
```

Du spielst dann den Friseur und tippst, was er am Telefon sagen würde. So lässt sich die
Gesprächsführung testen und verbessern, bevor echtes Geld für Telefon und Stimme fließt.

## Aufbau

```
voice_agent/
  config.py       Einstellungen (.env)
  contacts.py     Telefonbuch (contacts.yaml)
  planner.py      Auftrag → strukturierter Anrufplan (Datum ausrechnen, Wunschtermine, Grenzen)
  call_agent.py   Gesprächsführung: hört Text, antwortet Text, beendet mit Ergebnis
  simulate.py     Probe-Telefonat im Terminal
  telephony/      Stufe 3: SIP bei der Telekom (sip_check.py = Zugangstest)
```

Für die Planung und das Gespräch nutzt das Projekt Claude Opus 5.5 über die Anthropic API.
Pro Gesprächszug ist der Denkaufwand niedrig eingestellt, damit die Antwortzeit kurz bleibt.
Lehnen die Sicherheitsfilter einmal ab, springt automatisch ein Ersatzmodell ein.
