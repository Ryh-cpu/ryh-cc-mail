# RyhCC Mail ↔ RyhPay – Vertrag (Entwurf, noch nicht umgesetzt)

Stand: Vorbereitung. RyhCC Mail ruft RyhPay **nicht** auf und nimmt noch keine Rückrufe an. Heute gibt es nur den
Ausgang `ccm.billing_events` und den Betreiber-Export `deploy/ops/billing-export.sh`. Dieses Dokument legt fest, wie die
spätere Anbindung aussieht, damit beide Seiten unabhängig bauen können.

## 1. Begriffe und Daten in RyhCC Mail

| Feld | Bedeutung |
|---|---|
| `orgs.billing_ref` | Kunde in RyhPay (vom Betreiber gesetzt) |
| `orgs.plan_id` → `plans.price_ref` | Preis/Tarif in RyhPay |
| `plans.monthly_cap`, `max_members`, `max_contacts`, `storage_bytes` | Kontingente, in RyhCC Mail durchgesetzt (`ccm.quota_check`) |
| `billing_events` | ein Ereignis je Organisation, Monat (UTC) und Art; heute nur `emails_sent` |

Ereignis (JSON, so liefert es `billing-export.sh`):

```json
{
  "event_id": "7d1c…",
  "idempotency_key": "sheslays:2026-11:emails_sent",
  "org_id": "sheslays",
  "billing_ref": "cus_123",
  "period": "2026-11",
  "kind": "emails_sent",
  "quantity": 4182,
  "plan_id": "pilot",
  "price_ref": "price_abc",
  "created_at": "2026-12-01T00:14:03Z"
}
```

- Entstehung: Worker-Runde `w_org.org_round` (alle 15 min) schreibt für jeden **abgeschlossenen** Monat der letzten
  drei Monate die Summe aus `usage_ledger.kind = 'email_sent'` (nur Organisationen mit Menge > 0).
- Idempotenz: `idempotency_key = <org_id>:<YYYY-MM>:<kind>` ist eindeutig; erneute Läufe legen nichts doppelt an.
  RyhPay muss denselben Schlüssel als Idempotenzschlüssel verwenden.
- Zustände: `pending` → `exported` (an RyhPay übergeben) → `acked` (RyhPay hat verbucht). `reset` setzt
  `exported` → `pending` zurück, falls die Übergabe fehlschlug.
- Spätere Korrekturen: nie das Ereignis ändern; RyhPay bucht Gutschriften selbst. Neue Arten (`members`, `storage`)
  kommen als zusätzliche `kind` hinzu.

## 2. Übergabe heute (manuell, Betreiber)

```bash
bash deploy/ops/billing-export.sh preview            # ansehen
bash deploy/ops/billing-export.sh export > nov.json  # übergeben + als exported markieren
bash deploy/ops/billing-export.sh ack sheslays:2026-11:emails_sent
```

Der Export ist **nicht** über die öffentliche API erreichbar.

## 3. Spätere automatische Übergabe (Push von RyhCC Mail an RyhPay)

`POST https://pay.beryh.com/api/v1/usage-events` (Adresse wird von RyhPay festgelegt), Body = Ereignis wie oben.

Kopfzeilen:

| Header | Inhalt |
|---|---|
| `Idempotency-Key` | `idempotency_key` des Ereignisses |
| `X-Ryh-Timestamp` | Unix-Zeit in Sekunden |
| `X-Ryh-Signature` | `v1=` + hex(HMAC-SHA256(secret, `<timestamp>.<raw body>`)) |
| `Content-Type` | `application/json` |

Antworten von RyhPay: `200`/`201` = verbucht (RyhCC Mail setzt `acked`), `409` mit gleichem Inhalt = bereits verbucht
(ebenfalls `acked`), `4xx` sonst = Fehler ohne Wiederholung (Betreiber prüft), `5xx`/Zeitüberschreitung =
Wiederholung mit Backoff (1 min … 6 h), derselbe Schlüssel.

## 4. Rückrufe von RyhPay an RyhCC Mail (Webhook)

`POST https://ccmail.beryh.com/hooks/ryhpay` (Route unter `/hooks/*`, damit ohne CSRF-Header; Caddy leitet `/hooks/*`
bereits an die API).

Signatur wie oben, aber mit eigenem Geheimnis `RYHPAY_WEBHOOK_SECRET` (nur in `/opt/ryh-ccmail/.env`):

```
X-Ryh-Event-Id: evt_…            (eindeutig; doppelte werden ignoriert)
X-Ryh-Timestamp: 1765700000      (Abweichung > 300 s → 401)
X-Ryh-Signature: v1=<hex hmac_sha256(secret, timestamp + "." + body)>
```

Prüfung: konstante Laufzeit (`hmac.compare_digest`), mehrere `v1=`-Werte durch Leerzeichen getrennt erlaubt
(Schlüsselwechsel), Body max. 64 KB, nur JSON-Objekt.

Ereignisse:

| `type` | `data` | Wirkung in RyhCC Mail |
|---|---|---|
| `usage.acked` | `{ idempotency_key }` | `billing_events.status = acked` |
| `subscription.updated` | `{ billing_ref, org_id, price_ref, status: active\|past_due\|canceled }` | Tarif über `plans.price_ref` zuordnen; Änderung nur als `change_requests(kind = plan_change)` – der Betreiber übernimmt |
| `subscription.past_due` | `{ billing_ref, org_id, since }` | Hinweis im Protokoll; keine automatische Sperre |
| `subscription.canceled` | `{ billing_ref, org_id, effective_at }` | `change_requests(kind = org_deletion)` anlegen, Betreiber entscheidet |

Grundsätze: Kein Rückruf ändert Versandmodus, Rollen oder Daten direkt. Alles mit Wirkung auf den Mandanten läuft über
Änderungsanträge und den Betreiber. Jedes Ereignis wird protokolliert (`billing.<type>`, ohne Beträge oder Adressen).

## 5. Offene Punkte (vor Umsetzung klären)

- Endpunkt und Geheimnisverwaltung in RyhPay
- Abrechnung von Grundgebühr (Tarif) vs. Mengen: RyhPay hält Abos; RyhCC Mail liefert nur Mengen
- Zeitzone der Abrechnungsperiode: heute UTC-Monate
