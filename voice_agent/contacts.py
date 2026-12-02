"""Kleines Telefonbuch: Name -> Nummer und Hinweise."""

from pathlib import Path

import yaml


def load_contacts(path: Path) -> dict[str, dict]:
    if not path.exists():
        example = path.with_name("contacts.example.yaml")
        if example.exists():
            path = example
        else:
            return {}
    with path.open(encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    return {str(k).lower(): v for k, v in data.items()}


def contacts_as_text(contacts: dict[str, dict]) -> str:
    if not contacts:
        return "(keine Kontakte gespeichert)"
    lines = []
    for key, c in contacts.items():
        line = f"- {key}: {c.get('name', key)}, Tel. {c.get('phone', '?')}"
        if c.get("notes"):
            line += f" – Hinweise: {c['notes']}"
        lines.append(line)
    return "\n".join(lines)
