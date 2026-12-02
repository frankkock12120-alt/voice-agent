"""Stufe 3: Echte Anrufe direkt über die Telekom (SIP, tel.t-online.de).

Geplanter Aufbau, alles auf einem Gerät in deinem Heimnetz (PC, Mini-PC oder Raspberry Pi):

    Telekom (tel.t-online.de) <-- SIP/RTP -->  SIP-Client (pjsua2 oder baresip)
                                               |  Audio 8/16 kHz
                                               v
                       Spracherkennung (STT, Streaming, Deutsch)
                                               |  Text
                                               v
                       CallAgent.respond()  (Claude)
                                               |  Text (gestreamt)
                                               v
                       Sprachausgabe (TTS, deutsche Frauenstimme)
                                               |  Audio
                                               v
                       zurück in den SIP-Client -> Telefonnetz

Die Schnittstelle unten ist das, was der Rest des Programms von der Telefonie erwartet.
"""

from typing import Iterator, Protocol


class PhoneLine(Protocol):
    def dial(self, number: str) -> None:
        """Wählt die Nummer über die Telekom und wartet, bis abgenommen wird."""

    def listen(self) -> Iterator[bytes]:
        """Liefert eingehendes Audio (PCM 16 bit mono) in kleinen Blöcken."""

    def play(self, pcm: bytes) -> None:
        """Spielt Audio in das Gespräch ein."""

    def hangup(self) -> None:
        """Legt auf."""
