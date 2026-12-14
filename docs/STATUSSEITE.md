# RyhCC Mail – Öffentliche Statusseite status.ccmail.beryh.com

## Aufbau

- **Datenquelle:** `GET https://ccmail.beryh.com/api/public/status` (ohne Anmeldung, `Cache-Control: public, max-age=30`,
  60 Abrufe/min je IP). Bereiche `sending`, `mailboxes`, `webmail`, `api`; aktive Störungen und Wartungen nur mit ihren
  öffentlichen Texten. Vertrag: `api/fragments/ops.yaml`.
- **Erzeugung:** `deploy/status/build.py` (nur Python-Standardbibliothek). `fetch` holt `/healthz` (3 Versuche) und die
  Statusdaten; `build` filtert über eine Positivliste (nur bekannte Felder, Texte gekürzt und HTML-maskiert) und schreibt
  `index.html` (de/en, ohne JavaScript, lädt alle 2 min neu), `style.css`, `status.json`.
- **Unabhängigkeit:** Die Seite läuft **nicht** auf ryh-ccmail-01, sondern auf Cloudflare Pages. Ein externer Lauf
  (GitHub Action, Vorlage `deploy/status/statuspage-workflow.yml`) baut sie alle 5 Minuten neu. Ist der Dienst nicht
  erreichbar, zeigt die Seite selbst „Störung“ (API) bzw. „unbekannt“ (übrige Bereiche); sind die Daten älter als 15
  Minuten, „unbekannt“. Fällt GitHub aus, bleibt der letzte Stand stehen (mit Zeitstempel).
- **Externer Health-Check:** derselbe Lauf. Bei Ausfall schlägt er fehl → GitHub benachrichtigt die Beobachter des Repositorys
  (Mail). Hinweis: GitHub-Cron ist nicht minutengenau (Verzögerungen bis ~15 min möglich). Für echte Alarmierung zusätzlich
  einen Uptime-Dienst auf `https://ccmail.beryh.com/healthz` richten (z. B. Cloudflare Health Checks oder einen externen
  Uptime-Monitor) – Entscheidung Lars.
- **Ausweichweg Push:** `deploy/ops/status-export.sh` (cron alle 5 min auf ryh-ccmail-01) erzeugt dieselbe Seite lokal unter
  `/opt/ryh-ccmail/ops/status-site` und lädt sie, wenn `STATUS_REMOTE` gesetzt ist, per rsync (eigener Schlüssel
  `/root/.ssh/ryhcc-status`) auf einen zweiten Host. Ohne `STATUS_REMOTE` nur lokale Vorschau.

## Datensparsamkeit (geprüft in `core/tests/test_ops.py` und durch `build.py`)

Keine IP-Adressen, Hostnamen, Versionen, Commits, internen Fehlercodes, Organisationsnamen, internen Notizen, gezielten
(mandantenbezogenen) Meldungen. Erscheinen nur Meldungen mit `public: true` und ohne `org_ids`.

## Bedienung (Betreiberkonsole)

Störung anlegen: `POST /api/admin/notices` mit `kind: incident`, `components`, `public: true`, `severity`, Titel/Text
(öffentlich) und optional `internal_notes` (nie öffentlich). Fortschritt: `POST /api/admin/notices/{id}/updates`
(`investigating → identified → monitoring → resolved`, öffentliche Mitteilung, Pflichtgrund). Wartung: `kind: maintenance`
mit `window_starts_at`/`window_ends_at` (`scheduled → in_progress → completed`/`cancelled`). Ohne Störung leitet die
Seite den Zustand selbst ab: Worker-Lebenszeichen/Versandrückstand → `sending`; Mailserver → `mailboxes`/`webmail`
(ohne Mailserver „nicht angeboten“).

## Einrichtung (manuell, Lars)

1. Cloudflare: Pages-Projekt anlegen (z. B. `ryhcc-status`, „Direct Upload“), Custom Domain `status.ccmail.beryh.com`.
2. Cloudflare-API-Token nur mit „Account → Cloudflare Pages → Edit“.
3. GitHub (dieses Repository oder ein eigenes kleines Repo): `deploy/status/statuspage-workflow.yml` nach
   `.github/workflows/statuspage.yml` kopieren; Secrets `CLOUDFLARE_API_TOKEN`, `CLOUDFLARE_ACCOUNT_ID`; Variablen
   `STATUS_PAGES_PROJECT=ryhcc-status`, `STATUS_ENABLED=true` (optional `STATUS_BASE_URL`).
4. Ersten Lauf von Hand starten („Run workflow“), Seite prüfen.
5. Benachrichtigungen für fehlgeschlagene Actions im GitHub-Profil einschalten.
