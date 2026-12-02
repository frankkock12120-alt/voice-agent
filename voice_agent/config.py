"""Zentrale Einstellungen, gelesen aus der .env-Datei im Projektordner."""

import os
from pathlib import Path

from dotenv import load_dotenv

PROJECT_DIR = Path(__file__).resolve().parent.parent
load_dotenv(PROJECT_DIR / ".env")

# Modell für Planung und Gespräch.
MODEL = os.getenv("VOICE_AGENT_MODEL", "claude-opus-5-5")

# Bei einer Ablehnung durch die Sicherheitsfilter beantwortet die API die
# Anfrage automatisch mit einem passenden Ersatzmodell.
FALLBACK_BETA = "server-side-fallback-2026-07-01"

# Am Telefon zählt jede Millisekunde: wenig Denkaufwand pro Gesprächszug.
CALL_EFFORT = os.getenv("CALL_EFFORT", "low")
PLAN_EFFORT = os.getenv("PLAN_EFFORT", "medium")

OWNER_NAME = os.getenv("OWNER_NAME", "Max Mustermann")
AGENT_NAME = os.getenv("AGENT_NAME", "Lena")
# Standard-Anrede, wenn weder Auftrag noch Kontakt etwas anderes sagen: "Sie" oder "Du"
DEFAULT_ADDRESS = "Du" if os.getenv("ANREDE", "Sie").strip().lower() == "du" else "Sie"

CONTACTS_FILE = Path(os.getenv("CONTACTS_FILE", PROJECT_DIR / "contacts.yaml"))
CALLS_DIR = PROJECT_DIR / "calls"
