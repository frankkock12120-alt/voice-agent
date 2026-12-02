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
| 2 | Stimme und Spracherkennung über ElevenLabs | ✅ gebaut |
| 3 | Echte Anrufe über die Telekom (SIP-Client) | ✅ gebaut, Zugang getestet; erster echter Anruf steht aus |
| 4 | Handy-App (Web-App vom Mac): Aufträge, Kontakte, Live-Mitlesen, Verlauf | ✅ gebaut |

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

## Echter Anruf

```bash
python -m voice_agent.voice                      # Stimmen anzeigen
python -m voice_agent.voice hoeren <VOICE_ID>    # Probe hören
python -m voice_agent.voice nehmen <VOICE_ID>    # Stimme festlegen
python -m voice_agent.call --an +49170... "Frag nach einem Termin am Freitag"   # Test: eigenes Handy
python -m voice_agent.call "Vereinbare einen Termin bei meinem Friseur für nächste Woche Donnerstag"
```

Ablauf eines Anrufs: Telekom-Anmeldung → Anruf → Gegenseite spricht → Spracherkennung
(ElevenLabs Scribe) → Claude antwortet → Stimme (ElevenLabs Flash, satzweise gestreamt) →
Telefonleitung. Lena hört nicht zu, während sie selbst spricht. Es wird kein Audio gespeichert.

## Handy-App

```bash
caffeinate -i python -m voice_agent.server
```

Das Terminal zeigt eine Adresse wie `http://192.168.2.114:8080/?t=…`. Auf dem Handy (im
selben WLAN) öffnen und über „Teilen“ → „Zum Home-Bildschirm“ als App ablegen.
`caffeinate` hält den Mac wach, solange der Server läuft. Der Schlüssel `?t=…` (in der
`.env` als `APP_TOKEN`) verhindert, dass andere Geräte im WLAN Lena anrufen lassen.

In der App: Kontakt wählen oder Nummer eingeben, Auftrag tippen oder diktieren, Anrufplan
prüfen, anrufen und live mitlesen, Ergebnis und Verlauf ansehen. Kontakte lassen sich von
Hand anlegen oder als .vcf-Datei aus dem Handy-Telefonbuch importieren.

## Aufbau

```
voice_agent/
  config.py       Einstellungen (.env)
  contacts.py     Telefonbuch (contacts.yaml)
  planner.py      Auftrag → strukturierter Anrufplan (Datum ausrechnen, Wunschtermine, Grenzen)
  call_agent.py   Gesprächsführung: hört Text, antwortet Text, beendet mit Ergebnis
  simulate.py     Probe-Telefonat im Terminal (Text)
  call.py         Echter Anruf mit Stimme
  voice.py        Stimme auswählen und probehören
  server.py       Webserver für die Handy-App
  web/            Oberfläche der Handy-App
  speech.py       ElevenLabs: Text → Sprache, Sprache → Text
  audio.py        G.711-Telefonaudio, Erkennung von Sprechpausen
  telephony/      sip.py = SIP-Telefon (Anmelden, Anrufen, RTP), sip_check.py = Zugangstest
```

Für die Planung und das Gespräch nutzt das Projekt Claude Opus 5.5 über die Anthropic API.
Pro Gesprächszug ist der Denkaufwand niedrig eingestellt, damit die Antwortzeit kurz bleibt.
Lehnen die Sicherheitsfilter einmal ab, springt automatisch ein Ersatzmodell ein.
