# Architektur-Abgleich der rechtlichen Zusagen – RyhCC Mail

> **ENTWURF – rechtlich zu prüfen.** Stand 2026-12-14, Repository main 944522b. Keine Rechtsberatung.
> Jede Zusage der Dokumente unter `docs/legal/<sprache>/` ist hier mit Fundstelle belegt oder als nicht belegt markiert.
> Bewertung: **belegt** (Code/Konfiguration), **dokumentiert** (nur Projektdoku), **teilweise**, **nicht belegt**, **zu korrigieren**.
> Es werden keine Zertifizierungen (ISO 27001, SOC 2, BSI C5 o. Ä.) behauptet – keine ist belegt.

## 1. Hosting und Standort

| Zusage (Dokument) | Fundstelle | Bewertung |
|---|---|---|
| Betrieb auf einem Server ryh-ccmail-01 (sla 2, avv Anl. 1) | `deploy/compose.yml` Z. 1 | belegt |
| Hosting-Anbieter Hetzner (subprocessors 1) | nur Kommentar `deploy/backup.sh` Z. 3 | **nicht belegt** → als [ZU BESTÄTIGEN] geführt |
| Standort EU/Deutschland | – | **nicht belegt** → [OFFEN] |
| Keine Redundanz über Standorte (sla 2) | `deploy/compose.yml` (ein Compose-Projekt, ein Postgres) | belegt |

## 2. Zugang, Zugriff, Mandantentrennung

| Zusage | Fundstelle | Bewertung |
|---|---|---|
| Öffentlich nur 80/443 | `deploy/compose.yml` (nur `caddy` mit `ports`), `docs/betrieb-freigabe.md` 1.1 | belegt |
| SSH nur über Tailscale | `docs/betrieb-freigabe.md` 1.1, `docs/ENTSCHEIDUNGEN.md` (CI: „kein öffentlicher SSH-Zugang“) | dokumentiert (Firewall-Regel nicht im Repo für ryh-ccmail-01) |
| OIDC Code + PKCE, kein Token im Browser | `core/ccm/oidc.py` Z. 1–2 | belegt |
| MFA erzwungen für alle Kundenorganisationen | `docs/identity-integration.md` Abschn. 1 (forceMfa), `deploy/identity/setup-zitadel.py`; `require_mfa` nur lesbar (`docs/SAAS.md` 5) | belegt (Durchsetzung in Ryh Identity, nicht in RyhCC Mail) |
| Sitzung max. 12 h; Token nur als SHA-256 | `core/ccm/app.py` Z. 31 (`SESSION_TTL`), `core/ccm/security.py` (`token_hash`) | belegt |
| Sitzungen nach 2 h Inaktivität gelöscht | `core/sql/003_ccm_worker_helpers.sql` (`ccm.cleanup`) | belegt |
| RLS FORCE auf Mandantentabellen | `core/sql/001_ccm_core.sql` Z. 356–367, `004`, `006`, `docs/ENTWICKLUNG.md` | belegt |
| `org_guard` in SECURITY-DEFINER-Funktionen | `core/sql/001_ccm_core.sql` (`ccm.org_guard`) | belegt |
| Eigene Rollen ohne Rechteausweitung | `docs/SAAS.md` 4, `core/sql/170_saas.sql` | belegt |
| Betreiberkonsole nur mit MFA, Lesen protokolliert | `docs/SAAS.md` 9 | dokumentiert |
| Mandantentrennung getestet | `docs/ENTWICKLUNG.md` Tests (Pflicht je Strang) | dokumentiert |

## 3. Verschlüsselung

| Zusage | Fundstelle | Bewertung |
|---|---|---|
| HTTPS, HSTS 1 Jahr inkl. Subdomains | `deploy/Caddyfile` Z. 12–15 | belegt |
| Geheimnisse AES-256-GCM, an Datensatz gebunden | `core/ccm/security.py` Z. 1–47 | belegt |
| Postausgang (Rückruf/geplant) verschlüsselt | `deploy/compose.yml` Kommentar `CCM_SECRET_KEY` | dokumentiert |
| Externe Sicherung verschlüsselt | `deploy/backup.sh` Z. 18 (AES-256-CBC, PBKDF2) | belegt (nur wenn konfiguriert) |
| IMAP/Mailserver mit TLS-Prüfung | `deploy/compose.yml` `CCM_IMAP_TLS_VERIFY` Standard 1 | belegt (Mailserver nicht aktiv) |
| Verschlüsselung der Datenbank/Datenträger im Ruhezustand | – | **nicht belegt** → in `tom` 9 als [OFFEN]; **nicht zusagen** |
| Lokale Sicherungen verschlüsselt | `deploy/backup.sh` (lokal unverschlüsselt, nur `chmod 700`) | **nicht belegt** – lokale Dumps sind unverschlüsselt; Dokumente sagen nur „nur root“ |

## 4. Protokollierung

| Zusage | Fundstelle | Bewertung |
|---|---|---|
| Hash-Kette, nur ergänzbar | `core/sql/001_ccm_core.sql` Z. 325–350 (`prev_hash`, `digest … sha256`, `REVOKE ALL`) | belegt |
| Keine Inhalte/Adressen/Schlüssel im Protokoll | `docs/ENTWICKLUNG.md` (Regel), `docs/KI-DATENSCHUTZ.md` 1.7 | dokumentiert (Regel, nicht technisch erzwungen) |
| IP nur gekürzt /24, /48 | `core/ccm/security.py` (`ip_prefix`) | belegt |
| Keine Zugriffsprotokolle | `deploy/Caddyfile` Z. 6–7 (kein `log`), `core/Dockerfile` Z. 12 (`--no-access-log`) | belegt |
| Protokoll wird nie gelöscht; `audit_retention_days` ohne Wirkung | `docs/SAAS.md` 5 | belegt → **Löschfrist fehlt** (retention 5) |

## 5. Verfügbarkeit, Sicherung

| Zusage | Fundstelle | Bewertung |
|---|---|---|
| Tägliche Sicherung 03:17 UTC, 14 Tage; pre-deploy 30 Tage; Prüfsumme | `deploy/backup.sh` Z. 2, 12–14 | belegt |
| Wöchentlicher Wiederherstellungstest | `docs/ENTSCHEIDUNGEN.md` (Sicherung), `deploy/restore-test.sh` | belegt (Cron-Eintrag auf dem Server nicht im Repo geprüft) |
| Server-Sicherungen beim Anbieter | Kommentar `deploy/backup.sh` Z. 3 | **nicht belegt** → [ZU BESTÄTIGEN] |
| Externe Kopie aktiv | `deploy/backup.sh` Z. 15–19 (nur wenn `BACKUP_REMOTE`) | **nicht belegt**, laut INBETRIEBNAHME E6 noch zu bestellen |
| RPO 24 h (Datenbank) | folgt aus täglicher Sicherung | belegt als Zielwert |
| RTO | – | **nicht belegt** → [OFFEN] |
| Verfügbarkeitsquote | – | **nicht belegt** → bewusst keine Zahl (sla 3) |
| Rollback je Commit | `docs/ENTSCHEIDUNGEN.md`, `deploy/rollback.sh` | belegt |
| 426 Tests / 527 Operationen | `docs/INBETRIEBNAHME.md` „Was bereits läuft“ | dokumentiert (Stand-Angabe, ändert sich) |
| Mailserver RPO 24 h / RTO 4 h | `docs/ENTSCHEIDUNGEN.md` (Mailserver) | dokumentiert, Mailserver nicht in Betrieb |

## 6. Löschfristen

| Zusage (retention) | Fundstelle | Bewertung |
|---|---|---|
| Entwurfsanhänge 7 Tage | `core/sql/003_ccm_worker_helpers.sql` Z. 19–21 | belegt |
| Papierkorb 1–90, Standard 30 Tage | `core/sql/170_saas.sql` (`mailbox_purge_due`), `core/ccm/w_mailbox.py` | belegt |
| Gesendete Nachrichten: Löschen ≥ 7 Tage, pseudonyme Hülle | `core/sql/050_review_fixes.sql` (`mailbox_delete`), `docs/ENTSCHEIDUNGEN.md` | belegt |
| DOI-Token 90 Tage, Systemmails 180 Tage | `core/sql/020_contacts.sql` Z. 265–270 | belegt |
| Messrohdaten 90 Tage | `core/sql/100_tracking.sql` (`tracking_purge`), `docs/ENTSCHEIDUNGEN.md` | belegt |
| Registrierungen 30 Tage | `docs/SAAS.md` 2 | dokumentiert |
| Aufbewahrungsrichtlinie, Legal Hold | `core/sql/170_saas.sql` (`retention_apply`, `retention_hold_guard`), `core/ccm/w_saas.py` | belegt |
| „Kontakt vergessen“ | `core/sql/050_review_fixes.sql` Z. 659 ff., `128_tracking_forget.sql`, `140_campaigns_plus.sql` (`cplus_forget_contact`) | belegt |
| Löschung nach Vertragsende | `core/sql/040_org.sql` Z. 545: „endgültiges Löschen … eigener, dokumentierter Betreiberschritt“ | **nicht umgesetzt** – keine Funktion/kein Skript; Frist [OFFEN] |
| Supportanfragen, Rechnungen, Sperrliste, pseudonyme Versanddaten | keine Löschroutine gefunden | **nicht belegt** → [OFFEN] |
| Einwilligungsnachweis nach Kontaktlöschung | `consents … ON DELETE CASCADE` (`001_ccm_core.sql` Z. 181) | belegt – **Spannungsfeld**: Nachweis geht mit „vergessen“ verloren (Dekret 91/2020: 1 Jahr) |

## 7. Einwilligung, Abmeldung, Messung

Siehe `MARKETING-PRUEFUNG.md` (Fundstellen dort). Alle Zusagen in `anti_spam` und `datenschutz` 9 sind belegt, mit Ausnahme
der vietnamesischen Pflichten (Betreffkennzeichnung, Frequenzgrenze, Telefon/Website im Absenderblock) – **nicht umgesetzt**.

## 8. KI

| Zusage (ai_terms) | Fundstelle | Bewertung |
|---|---|---|
| Dreifach aus, Bestätigung mit Version | `docs/KI-DATENSCHUTZ.md` 1.1–1.2, `core/ccm/ai.py` Z. 26 (`DPA_VERSION`), `core/sql/120_ai.sql` (CHECK) | belegt |
| Nur auf Benutzeraktion, kein Worker | `docs/ENTWICKLUNG.md` (KI: „bewusst keiner“), `docs/KI-DATENSCHUTZ.md` 1.3 | belegt |
| Schwärzung | `docs/KI-DATENSCHUTZ.md` 1.5, `core/ccm/ai.py` | belegt |
| Keine Inhalte in Logs/DB | `docs/KI-DATENSCHUTZ.md` 1.7 | dokumentiert |
| Anbieter Anthropic, USA | `core/ccm/r_ai.py` Z. 217 | belegt |
| Kein Training, keine Aufbewahrung beim Anbieter | `docs/KI-DATENSCHUTZ.md` 1.8 und 2 („zu prüfen“) | **nicht belegt** (vertraglich offen) – im Text als [OFFEN] |
| `/api/ai/data-processing` meldet `retention: "none"`, `training_on_customer_data: false` | `core/ccm/r_ai.py` Z. 217–219 | **zu korrigieren**: Die API behauptet Werte, die vertraglich noch nicht bestätigt sind (`verify`-Liste daneben). Empfehlung: `retention: "provider_default_unconfirmed"` bis ZDR vorliegt |
| Text unter `/legal/ai-data-processing` | `core/ccm/r_ai.py` Z. 219 | Dokument fehlt bisher → `ai_terms` ist der Entwurf dafür |

## 9. Zusagen in den Dokumenten, die bewusst offen bleiben

- Haftungshöchstbetrag, Gerichtsstand, Sprachrangfolge, Kündigungs-/Ankündigungsfristen.
- Meldefrist an Kunden (Vorschlag 24 h) – kein technischer Prozess belegt.
- Vertraulichkeitsverpflichtung/Schulung des Personals – nicht belegt.
- Testempfänger „höchstens drei“ (pilot_agreement 4.2) – nur vertraglich; technisch nicht begrenzt (`ccm.test_recipients` ohne
  Obergrenze).

## 10. Korrekturbedarf im Code/Doku (für den Technikstrang)

1. `r_ai.py` `ai_dpa()`: Werte `retention`/`training_on_customer_data` als „unbestätigt“ ausweisen, bis Verträge vorliegen.
2. Löschverfahren „Organisation endgültig löschen“ als Skript/Funktion mit Protokoll umsetzen.
3. `audit_retention_days` wirksam machen (z. B. Abschneiden der Kette mit signiertem Anker-Hash).
4. Löschfristen für Supportanfragen und pseudonyme Versanddaten festlegen und umsetzen.
5. Einwilligungsnachweis bei „Kontakt vergessen“ als minimierten Nachweis (Hash, Zeitpunkt, Methode, Textversion) aufbewahren
   oder bewusst entscheiden.
6. Lokale Sicherungen verschlüsseln oder Datenträgerverschlüsselung des Servers bestätigen.
7. Externe Sicherungskopie tatsächlich aktivieren (E6).

## English summary

All commitments in the legal drafts were checked against code and repository documentation. Confirmed by code: tenant isolation
(forced RLS), OIDC with PKCE and enforced MFA (via Ryh Identity), 12-hour sessions with hashed tokens, AES-256-GCM for stored
secrets, HTTPS/HSTS, append-only hash-chained audit log, no access logs, daily database backups (14/30 days) with weekly restore
test, automatic deletion periods (drafts 7 days, trash 30 days default, DOI tokens 90 days, tracking raw data 90 days), AI off by
default. Not evidenced and therefore not promised: hosting provider and location (repo only hints at Hetzner), encryption at rest,
encrypted local backups, active off-site backup, availability figures, RTO, deletion procedure after contract end, retention for
audit log/support tickets/suppression hashes, any certification. To correct: the AI endpoint reports `retention: "none"` and
`training_on_customer_data: false` although these are not yet contractually confirmed.
