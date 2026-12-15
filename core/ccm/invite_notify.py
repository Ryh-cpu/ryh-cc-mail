"""Systemversand für Einladungen von der Kommandozeile (deploy/ops/invite.sh). Eingabe als JSON über stdin
({org_id, email, role, token, language?}), damit das Token nicht in Prozesslisten erscheint. Ausgabe: Status ohne Token."""
from __future__ import annotations

import json
import sys

from .r_org import system_delivery
from .security import token_hash


def main() -> int:
    d = json.loads(sys.stdin.read())
    sd = system_delivery(d["org_id"], d["email"].strip().lower(), d["role"], d["token"], d.get("language"),
                         f"invite-cli-{token_hash(d['token'])[:8].hex()}")
    print(json.dumps(sd))
    return 0 if sd["mail"] in ("sent", "not_configured") and sd["account"] != "failed" else 1


if __name__ == "__main__":
    sys.exit(main())
