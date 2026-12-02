"""Telefonbuch: Name -> Nummer und Hinweise, gespeichert in contacts.yaml.

Kontakte kommen von Hand dazu oder per vCard-Datei (.vcf) aus dem Handy-Telefonbuch.
"""

import quopri
import re
import threading
from pathlib import Path

import yaml

_lock = threading.Lock()


def load_contacts(path: Path) -> dict[str, dict]:
    if not path.exists():
        return {}
    with path.open(encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    return {str(k).lower(): v for k, v in data.items()}


def save_contacts(path: Path, contacts: dict[str, dict]) -> None:
    ordered = dict(sorted(contacts.items(), key=lambda kv: str(kv[1].get("name", kv[0])).lower()))
    tmp = path.with_suffix(".tmp")
    tmp.write_text(yaml.safe_dump(ordered, allow_unicode=True, sort_keys=False), encoding="utf-8")
    tmp.replace(path)


def contacts_as_text(contacts: dict[str, dict]) -> str:
    if not contacts:
        return "(keine Kontakte gespeichert)"
    lines = []
    for key, c in contacts.items():
        line = f"- {key}: {c.get('name', key)}, Tel. {c.get('phone', '?')}"
        if c.get("anrede"):
            line += f" – Anrede: {c['anrede']}"
        if c.get("notes"):
            line += f" – Hinweise: {c['notes']}"
        lines.append(line)
    return "\n".join(lines)


def make_key(name: str, existing: dict[str, dict]) -> str:
    base = re.sub(r"[^a-z0-9äöüß]+", "-", name.lower()).strip("-") or "kontakt"
    key, n = base, 2
    while key in existing:
        key, n = f"{base}-{n}", n + 1
    return key


def upsert_contact(path: Path, name: str, phone: str, notes: str = "", key: str = "",
                   anrede: str | None = None) -> str:
    """Legt einen Kontakt an oder ändert ihn. Liefert den Schlüssel."""
    name, phone = name.strip(), phone.strip()
    if not name or not re.search(r"\d{3,}", phone):
        raise ValueError("Bitte Name und Telefonnummer angeben.")
    with _lock:
        contacts = load_contacts(path)
        if not key or key not in contacts:
            key = next((k for k, c in contacts.items()
                        if _digits(c.get("phone", "")) == _digits(phone)
                        and str(c.get("name", "")).lower() == name.lower()), "") or make_key(name, contacts)
        entry = {"name": name, "phone": phone, "notes": notes.strip()}
        previous = contacts.get(key, {}).get("anrede")
        anrede = previous if anrede is None else anrede
        if anrede in ("Du", "Sie"):
            entry["anrede"] = anrede
        contacts[key] = entry
        save_contacts(path, contacts)
    return key


def delete_contact(path: Path, key: str) -> None:
    with _lock:
        contacts = load_contacts(path)
        contacts.pop(key, None)
        save_contacts(path, contacts)


def _digits(phone: str) -> str:
    d = re.sub(r"\D", "", phone)
    if d.startswith("49"):
        d = "0" + d[2:]
    elif d.startswith("0049"):
        d = "0" + d[4:]
    return d


# --- vCard ------------------------------------------------------------------

def _unfold(text: str) -> list[str]:
    lines: list[str] = []
    for raw in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if raw[:1] in (" ", "\t") and lines:
            lines[-1] += raw[1:]
        elif lines and lines[-1].endswith("=") and "QUOTED-PRINTABLE" in lines[-1].upper():
            lines[-1] = lines[-1][:-1] + raw  # weiche Zeilenumbrüche bei Quoted-Printable
        else:
            lines.append(raw)
    return lines


def _value(params: str, value: str) -> str:
    if "QUOTED-PRINTABLE" in params.upper():
        charset = re.search(r"CHARSET=([\w-]+)", params, re.IGNORECASE)
        value = quopri.decodestring(value.encode()).decode(charset.group(1) if charset else "utf-8", "replace")
    return value.replace("\\,", ",").replace("\\;", ";").replace("\\n", " ").replace("\\N", " ").strip()


def parse_vcards(text: str) -> list[dict]:
    """Liest eine .vcf-Datei (ein oder mehrere Kontakte)."""
    cards, card = [], None
    for line in _unfold(text):
        if not line.strip():
            continue
        upper = line.upper()
        if upper.startswith("BEGIN:VCARD"):
            card = {"fn": "", "n": "", "org": "", "note": "", "tels": []}
            continue
        if upper.startswith("END:VCARD"):
            if card is not None:
                cards.append(card)
            card = None
            continue
        if card is None or ":" not in line:
            continue
        head, value = line.split(":", 1)
        prop, _, params = head.partition(";")
        prop = prop.split(".")[-1].upper()  # "item1.TEL" -> "TEL"
        value = _value(params, value)
        if prop == "FN":
            card["fn"] = value
        elif prop == "N":
            parts = value.split(";")
            card["n"] = " ".join(p for p in (parts[1:2] + parts[:1]) if p).strip()
        elif prop == "ORG":
            card["org"] = value.replace(";", " ").strip()
        elif prop == "NOTE":
            card["note"] = value
        elif prop == "TEL" and value:
            mobile = bool(re.search(r"CELL|MOBILE|IPHONE", params, re.IGNORECASE))
            card["tels"].append((value, mobile))
    result = []
    for c in cards:
        name = c["fn"] or c["n"] or c["org"]
        if not name or not c["tels"]:
            continue
        tels = sorted(c["tels"], key=lambda t: not t[1])  # Handynummer zuerst
        phone = tels[0][0]
        notes = c["note"]
        others = [t[0] for t in tels[1:]]
        if others:
            notes = (notes + " " if notes else "") + "Weitere Nummern: " + ", ".join(others)
        if c["org"] and c["org"] != name:
            notes = (notes + " " if notes else "") + f"Firma: {c['org']}"
        result.append({"name": name, "phone": phone, "notes": notes.strip()})
    return result


def import_vcards(path: Path, text: str) -> int:
    count = 0
    for c in parse_vcards(text):
        upsert_contact(path, c["name"], c["phone"], c["notes"])
        count += 1
    return count
