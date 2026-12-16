"""Maschinenlesbare Funktionsübersicht für Lovable (python -m ccm.featuremap > features.json).

Kombiniert den Katalog (features_catalog.json) mit dem tatsächlichen Betriebszustand: Tarif-Schlüssel je Tarif aus der
Datenbank und Verfügbarkeit externer Infrastruktur. Gibt nur Ja/Nein-Werte aus – nie Schlüssel, Adressen oder Kundendaten.
"""
import json
import os
import sys
import time
from pathlib import Path

CATALOG = Path(__file__).with_name("features_catalog.json")


def _infra(cur) -> dict:
    env = os.environ.get
    # nur freigegebene Spalten (die API-Rolle sieht keine Schlüsselspalte): verifizierte Standard-Absenderdomain vorhanden
    cur.execute("SELECT EXISTS (SELECT 1 FROM ccm.sender_identities WHERE is_default AND domain_status = 'verified') AS ok")
    sending = bool(cur.fetchone()["ok"])
    return {
        "identity_client": {"available": bool(env("CCM_OIDC_CLIENT_ID")), "note": "OIDC-Client der eigenen Anmeldung auth.ccmail.beryh.com (INBETRIEBNAHME A0)"},
        "resend_sending": {"available": sending, "note": "Versandschlüssel und verifizierte Absenderdomain (INBETRIEBNAHME A1)"},
        "resend_receiving": {"available": bool(env("RESEND_RECEIVING_KEY")), "note": "Empfangsschlüssel für den Org-Posteingang (INBETRIEBNAHME A3)"},
        "mail_server": {"available": bool(env("MAILCOW_API_URL")), "note": "Eigener Mailserver für Postfächer (INBETRIEBNAHME G)"},
        "ai_provider": {"available": env("CCM_AI_ENABLED", "0") == "1" and bool(env("CCM_AI_OPENAI_KEY") or env("CCM_AI_ANTHROPIC_KEY")),
                        "note": "KI-Anbieter mit Vertrag (INBETRIEBNAHME H1)"},
    }


def build(cur, revision: str = "", contract_version: str = "") -> dict:
    cat = json.loads(CATALOG.read_text(encoding="utf-8"))
    cur.execute("SELECT plan_id, name, active, features FROM ccm.plans ORDER BY plan_id")
    plans = {r["plan_id"]: {"name": r["name"], "active": r["active"],
                            "features": {k: v for k, v in (r["features"] or {}).items() if isinstance(v, bool)}}
             for r in cur.fetchall()}
    infra = _infra(cur)
    out = []
    for f in cat["features"]:
        pf = f.get("plan_feature")
        entitled = sorted(p for p, d in plans.items() if pf is None or d["features"].get(pf) is True)
        missing = [i for i in f.get("infrastructure", []) if not infra.get(i, {}).get("available")]
        implemented = f["status"] == "implemented"
        out.append({**f,
                    "implemented": implemented,
                    "deployed": implemented,          # Übersicht wird aus dem produktiven Stand erzeugt
                    "entitled_plans": entitled,
                    "infrastructure_missing": missing,
                    "usable_now": implemented and not missing,
                    "blocked_by_gates": f.get("gates", [])})
    return {"generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "revision": revision,
            "contract_version": contract_version, "gates": cat["gates"], "infrastructure": infra, "plans": plans,
            "features": out,
            "legend": {"implemented": "Backend fertig und automatisiert getestet", "deployed": "produktiv eingespielt",
                       "entitled_plans": "Tarife, die die Funktion enthalten", "blocked_by_gates":
                       "Sicherheits-/Einwilligungsfreigaben, die je Organisation zusätzlich erfüllt sein müssen (GET /api/me → features)",
                       "infrastructure_missing": "externe Voraussetzung fehlt noch", "usable_now":
                       "implementiert und Infrastruktur vorhanden (Freigaben je Organisation gelten weiterhin)"}}


def main() -> None:
    from . import db
    with db.system() as cur:
        data = build(cur, os.environ.get("CCM_REVISION", ""), os.environ.get("CCM_CONTRACT_VERSION", ""))
    json.dump(data, sys.stdout, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()
