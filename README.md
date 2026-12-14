# RyhCC Mail

Mandantenfähiges Mailmodul des Ryh Communication Centers: Versand, Kontakte, Verlauf, Zustellstatus, später Posteingang, Newsletter und Kampagnen.
Getrennt vom internen RyhCC: eigener Server (`ryh-ccmail-01`), eigene Datenbank, eigenes Resend-Team („RyhCC Mail External“).

| Teil | Ort |
|---|---|
| API-Vertrag | `api/openapi.yaml` |
| Oberfläche | Lovable, `RyhGroup/ryh-cc-mail-web` (Aufträge in `docs/lovable/`) |
| API und Worker | `core/ccm` (FastAPI, psycopg), Schema `core/sql` |
| Betrieb | `deploy/` |

## Regeln
- Mandant (`org_id`) nur aus der Sitzung; Mandantendaten nur in `db.tenant()` (RLS, FORCE). Systemvorgänge nur über SECURITY DEFINER-Funktionen.
- Kein kundenspezifischer Code: Branding, Absender, Sprache, Rollen, Limits und Tarif sind Daten (`deploy/ops/`).
- Marketing bleibt gesperrt (DB-Funktion und CHECK), bis Einwilligung, Abmeldung und Sperrliste produktiv sind.
- Externer Versand nur mit `sending_mode = live` (Freigabe mit Namen, protokolliert). Vorher `internal_only` an freigegebene Testadressen.
- Geheimnisse nur in `/opt/ryh-ccmail/.env` (chmod 600) bzw. verschlüsselt in der DB; Eingabe nur verdeckt über `deploy/set-*.sh`.
- Protokoll nur ergänzen (Hash-Kette), nie Inhalte, Adressen oder Schlüssel.

## Befehle (auf ryh-ccmail-01)
```bash
bash /opt/ryh-ccmail/repo/deploy/gen-env.sh      # einmalig
bash /opt/ryh-ccmail/repo/deploy/deploy.sh       # Tests, Migration, Start
bash /opt/ryh-ccmail/repo/deploy/test.sh         # nur Tests (Wegwerf-DB)
```
