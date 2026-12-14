# Verzeichnis der Unterauftragsverarbeiter und externen Dienste – RyhCC Mail

> **ENTWURF – rechtlich zu prüfen, nicht in Kraft.** Stand 2026-12-14, Repository main 944522b. Keine Rechtsberatung.
> Grundlage für das Kundendokument `de|en|vi/subprocessors.md`.

**Unterscheidung:** *im Code angebunden* = Schnittstelle implementiert; *aktiv genutzt* = im Betrieb für Kundendaten in Gebrauch
(laut Repository-Doku). Ohne Beleg: [ZU BESTÄTIGEN] bzw. [OFFEN].

## 1. Unterauftragsverarbeiter (Kundendaten)

### 1.1 Hosting des Servers ryh-ccmail-01

| Merkmal | Inhalt |
|---|---|
| Anbieter | [ZU BESTÄTIGEN] – Hinweis im Repository: „Zusätzlich Hetzner-Backups des Servers“ (`deploy/backup.sh` Z. 3). Kein Vertrags-, Firmen- oder Standortnachweis im Repository. |
| Zweck | Betrieb von Datenbank (Postgres 17), API, Worker, ClamAV, Caddy (`deploy/compose.yml`) und lokalen Sicherungen (`/opt/ryh-ccmail/backup`) |
| Datenkategorien | alle Kunden- und Benutzerdaten |
| Betroffene | Kontakte, Empfänger, Benutzer der Kunden |
| Standort | [OFFEN: Rechenzentrum/Land – nicht belegt] |
| Vertragsgrundlage | [OFFEN: AVV mit dem Hosting-Anbieter nicht belegt] |
| Übermittlung | voraussichtlich keine Drittlandübermittlung, falls EU-Standort [ZU BESTÄTIGEN] |
| Code / Nutzung | Infrastruktur; **aktiv** (Produktivbetrieb unter ccmail.beryh.com, `docs/INBETRIEBNAHME.md` „Was bereits läuft“) |
| Server-Sicherungen beim Anbieter | laut Kommentar vorhanden [ZU BESTÄTIGEN: aktiviert, Aufbewahrung] |

### 1.2 Resend (E-Mail-Versand)

| Merkmal | Inhalt |
|---|---|
| Anbieter | Resend [OFFEN: Vertragspartner/Firma bestätigen] |
| Zweck | Versand ausgehender E-Mails (`core/ccm/resend.py`, `https://api.resend.com/emails`), Zustell-/Bounce-/Beschwerdeereignisse per Webhook (`/hooks/resend`, Svix-Signatur), optional Abruf eingehender E-Mails (`RESEND_RECEIVING_KEY`, `deploy/compose.yml`) |
| Datenkategorien | Absender, Empfängeradresse, Betreff, Inhalt (HTML/Text), Anhänge, Kopfzeilen (List-Unsubscribe), Zustellstatus; bei Empfang: eingehende Mails |
| Betroffene | Empfänger und Absender von E-Mails der Kunden |
| Standort | Unternehmenssitz USA [ZU BESTÄTIGEN]; Versanddomain `notify.sheslays.com.vn` im Team „dergutachter“ „verifiziert (EU)“ (`docs/betrieb-freigabe.md` Abschn. 3) – d. h. EU-Versandregion; Speicherung von Logs/Metadaten in den USA nicht ausgeschlossen [OFFEN] |
| Vertragsgrundlage | [OFFEN: Resend-DPA im Team „dergutachter“ – laut `docs/INBETRIEBNAHME.md` E2 Voraussetzung für Live-Versand, noch nicht abgeschlossen] |
| Übermittlung | [OFFEN: DPF-Zertifizierung prüfen; sonst SCC Modul 3 (Auftragsverarbeiter → Unterauftragsverarbeiter)] |
| Code / Nutzung | im Code angebunden; **aktiv** im Modus `internal_only` (nur Testempfänger, `docs/INBETRIEBNAHME.md` B); Live-Versand gesperrt bis AVV + Freigabe |
| Hinweis | Team „dergutachter“ ist ein bestehendes Resend-Konto (Entscheidung Lars 14.12.2026). [OFFEN: Ist dieses Konto der Keyperion Germany GmbH zugeordnet? Vertragspartner des Resend-DPA muss die Betreiberin sein.] |

### 1.3 Anthropic PBC (KI)

| Merkmal | Inhalt |
|---|---|
| Zweck | KI-Hilfen auf Benutzeraktion (`core/ccm/ai.py`, `https://api.anthropic.com`, Messages API) |
| Datenkategorien | Aufgabentext, ggf. freigegebene Mail-Inhalte; Schwärzung von E-Mail/IBAN/Telefon/Ziffernfolgen; keine IDs, kein `metadata` (`docs/KI-DATENSCHUTZ.md` Abschn. 2) |
| Standort | USA (`core/ccm/r_ai.py` Z. 217: `processing_region: "USA"`) |
| Vertragsgrundlage | [OFFEN: DPA mit Anthropic, `docs/KI-DATENSCHUTZ.md` Abschn. 8] |
| Übermittlung | [OFFEN: DPF oder SCC; Zero Data Retention; Nicht-Training schriftlich] |
| Code / Nutzung | im Code angebunden; **nicht aktiv** (`CCM_AI_ENABLED` Standard `0`, `deploy/compose.yml`; zusätzlich Tarif und Inhaber-Bestätigung) |
| Hinweis | legal.beryh.com/datenschutz Abschn. 21 nennt Anthropic bereits als Auftragsverarbeiter für ein „Ryh Communication Center“ (anderes Produkt, Übermittlungsgrundlage dort ebenfalls offen). |

### 1.4 Externes Sicherungsziel

| Merkmal | Inhalt |
|---|---|
| Anbieter | vorgesehen: Hetzner Storage Box (`docs/INBETRIEBNAHME.md` E6, `deploy/backup.sh` Z. 4) [ZU BESTÄTIGEN] |
| Daten | Datenbanksicherung, vor Übertragung verschlüsselt (AES-256-CBC, PBKDF2 200.000 Iterationen, `deploy/backup.sh` Z. 18) |
| Code / Nutzung | im Code angebunden; **aktiv nur, wenn `BACKUP_REMOTE` und `CCM_BACKUP_PASSPHRASE` gesetzt** [ZU BESTÄTIGEN: derzeit nicht belegt] |
| Vertrag / Standort | [OFFEN] |

### 1.5 Eigener Mailserver (Mailcow) für Postfächer

| Merkmal | Inhalt |
|---|---|
| Anbieter | [OFFEN] – Server muss noch bestellt werden (`docs/INBETRIEBNAHME.md` G1); ausdrücklich nicht ryh-ccmail-01 |
| Daten | Postfachinhalte, Webmail, Migration aus Fremdpostfächern |
| Code / Nutzung | im Code angebunden (`mailcow.py`, `imapgw.py`, `deploy/mailcow/*`); **nicht aktiv** (`MAILCOW_API_URL` leer → `mail_infrastructure_pending`) |
| Sicherung | nächtlich, verschlüsselt extern (restic), RPO 24 h / RTO 4 h als Ziel (`docs/ENTSCHEIDUNGEN.md`) |

## 2. Dienste, die nach derzeitiger Einschätzung keine Unterauftragsverarbeiter sind

| Dienst | Rolle | Datenbezug | Beleg | Einordnung |
|---|---|---|---|---|
| Ryh Identity (identity.beryh.com, Zitadel v4, Server ryh-identity-01) | Anmeldung (OIDC) | Benutzer: Kennung, E-Mail, Name, MFA | `docs/identity-integration.md`, `core/ccm/oidc.py` | eigener Dienst der Betreiberin („Ryh Identity“); **aktiv**. [ZU BESTÄTIGEN: Hosting-Anbieter von ryh-identity-01 – dieser wäre Unterauftragsverarbeiter für Benutzerdaten] |
| Tailscale | privates Verwaltungsnetz (SSH, Mailserver-API, IMAP) | verschlüsselter Verkehr (WireGuard), Geräte-/Verbindungsmetadaten | `docs/betrieb-freigabe.md` Abschn. 1, `deploy/mailcow/install.sh` | [OFFEN: rechtliche Einordnung; kein Klartextzugriff auf Inhalte, Relay-Server möglich] |
| Öffentliche DNS-Resolver 1.1.1.1, 9.9.9.9, 8.8.8.8 | DNS-Prüfung der Kundendomains | Domainnamen | `deploy/compose.yml` `CCM_DNS_RESOLVERS` | kein Personenbezug im Regelfall |
| GitHub (Repository Ryh-cpu/ryh-cc-mail, CI) | Quellcode, Tests | synthetische Testdaten | `docs/ENTSCHEIDUNGEN.md` (CI) | keine Kundendaten |
| Lovable | Oberflächen-Quellcode | keine Kundendaten | `docs/INBETRIEBNAHME.md` D | keine Kundendaten |
| ClamAV (lokaler Container) | Virenprüfung | Anhänge lokal | `deploy/compose.yml` | lokal; nur Signatur-Updates |
| Web-Push-Dienste der Browser | Benachrichtigungen | Abonnement-Endpunkte gespeichert | `core/ccm/r_webmail.py` (`"sending": False`) | **nicht aktiv** (kein Versand implementiert) |
| RyhPay | Abrechnung | Organisations-/Nutzungsdaten | `docs/ryhpay-contract.md`, `docs/ENTSCHEIDUNGEN.md` | vorgesehen, ohne externe Aufrufe |
| HeyData GmbH | externer DSB | – | legal.beryh.com/datenschutz | kein Auftragsverarbeiter |
| Zoho (des Kunden SheSlays) | E-Mail der Hauptdomain `sheslays.com.vn`, Reply-To `hallo@sheslays.com.vn` | Antworten der Empfänger | `docs/INBETRIEBNAHME.md` E1 | eigener Vertrag des Kunden; kein Unterauftragsverarbeiter der Betreiberin. Bei Migration (`migrate_imap.py`) liest RyhCC Mail auf Weisung aus Zoho. |

## 3. Kurzfassung (English)

| Service | Purpose | Location | Transfer basis | Status |
|---|---|---|---|---|
| Hosting provider of ryh-ccmail-01 (repo hints at Hetzner; to be confirmed) | hosting, backups | to be confirmed | EU (to be confirmed); DPA open | active |
| Resend | outbound email, delivery webhooks, optional inbound | US company, EU sending region | DPA open; DPF/SCC to be confirmed | active (test recipients only) |
| Anthropic PBC | optional AI assistance | USA | DPA/DPF/SCC/ZDR open | integrated, disabled |
| Hetzner Storage Box (planned) | encrypted off-site backup | to be confirmed | open | planned |
| Own mail server (Mailcow) | mailboxes/webmail | open | open | integrated, not in operation |
| Ryh Identity | login (operator's own service) | host of ryh-identity-01 to be confirmed | – | active |
