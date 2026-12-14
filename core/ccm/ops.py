"""Betreiberwerkzeuge ohne Datenbankrechte. `seal <aad>`: liest ein Geheimnis von stdin, gibt den AES-GCM-Chiffretext hex aus.
Der Klartext wird nie ausgegeben oder protokolliert; gespeichert wird nur der Chiffretext (deploy/set-sender-key.sh)."""
from __future__ import annotations

import sys
import uuid

from .security import seal


def main(argv: list[str]):
    if len(argv) != 3 or argv[1] != "seal":
        sys.exit("usage: python -m ccm.ops seal <sender_id>")
    aad = str(uuid.UUID(argv[2]))
    secret = sys.stdin.read().strip()
    if not secret.startswith("re_") or len(secret) > 200:
        sys.exit("ungültiger Schlüssel")
    sys.stdout.write(seal(secret, aad).hex())


if __name__ == "__main__":
    main(sys.argv)
