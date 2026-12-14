# RyhCC Mail – Auftrag CCM2: Organisation, Mitglieder, Einladungen, Tarif, Sitzungen

Für das bestehende Lovable-Projekt **`ryh-cc-mail-web`** (GitHub: `RyhGroup/ryh-cc-mail-web`). Baut auf CCM1 auf.

**Hinweis für Lars:** Diesen Text komplett in den Lovable-Chat einfügen. Dazu hochladen:
- `ryh-cc-mail/api/openapi.yaml` (Grundvertrag)
- `ryh-cc-mail/api/fragments/org.yaml` (Vertrag dieses Auftrags)

---

## 0. Worum es geht

Die Einstellungen werden zu einem vollständigen Bereich für die Verwaltung einer Organisation: Branding und Sprache,
Mitglieder und Einladungen, Rollenübersicht, Verbrauch und Tarif, Sicherheit (Sitzungen), Datenexport und Löschantrag,
Protokoll. Dazu kommt eine **öffentliche Einladungsseite** (`/invite/:token`) und **Deutsch** als dritte Sprache.

Es gelten **alle Regeln aus CCM1 unverändert**, insbesondere:
- **Du baust nur die Oberfläche.** Kein Supabase, keine Lovable Cloud, keine Datenbank, keine Edge Functions, kein eigener Server-Code, keine Schlüssel, keine Aufrufe an fremde Dienste (auch nicht an Ryh Identity oder RyhPay).
- Alle Aufrufe relativ (`/api/...`, `/auth/...`) über den einen API-Client (`src/lib/api.ts`), `credentials: "same-origin"`, `X-CCM-Request: 1` bei POST/PATCH/PUT/DELETE.
- Typen aus dem Vertrag erzeugen (beide Dateien). Keine erfundenen Felder oder Endpunkte; Fehlendes in `docs/api-wuensche.md`.
- Keine Beispieldaten, keine Knöpfe, die Erfolg vortäuschen. Mock-Adapter nur mit `VITE_CCM_MOCK=1` und Band „MOCK DATA – not connected“.
- Kein `localStorage`/`sessionStorage` für Zugangsdaten oder Inhalte. **Einladungstokens und Einladungslinks werden nie gespeichert** (nicht in Storage, nicht in Analytics, nicht im Query-Cache länger als nötig).
- Strenge CSP: keine Inline-Skripte, keine externen Ressourcen.
- Die Sicherheit entscheidet der Server. Sichtbarkeit nach `me.permissions`; der Server prüft trotzdem.

## 1. Sprache: Englisch, Deutsch, Vietnamesisch

- Neue Datei `src/i18n/de.json` mit **denselben Schlüsseln** wie `en.json`. **Du füllst Deutsch vollständig** (Sie-Form, sachlich, kurz). `vi.json` bekommt die neuen Schlüssel mit leeren Werten.
- `npm run i18n:check` prüft alle drei Dateien.
- Sprachwahl wie in CCM1: `me.locale` → `org.default_locale` → `en`. Umschalter im Benutzermenü: **English / Deutsch / Tiếng Việt**. Speichern über `PATCH /api/me/preferences { locale }`. Eine Sprache erscheint im Umschalter, wenn ihre Datei zu mindestens 95 % befüllt ist (Deutsch ist dann sofort dabei).
- Datum/Zahlen mit `Intl` in der aktiven Sprache. Zeiten in Listen der Einstellungen zusätzlich mit der **Zeitzone der Organisation** (`settings.timezone`) anzeigen, wo es um Abrechnung oder Ablauf geht (Einladung läuft ab …, Monat).
- Alle Texte müssen auch 40 % länger ins Layout passen (Deutsch und Vietnamesisch).

## 2. Routen

| Route | Inhalt | Zugriff |
|---|---|---|
| `/settings` | weiter zu `/settings/general` | angemeldet |
| `/settings/general` | Allgemein & Branding | alle lesen, ändern mit `org.settings` |
| `/settings/members` | Mitglieder & Einladungen | `org.members` (sonst Tab ausblenden) |
| `/settings/roles` | Rollenmatrix (nur lesen) | alle |
| `/settings/usage` | Verbrauch & Tarif | `usage.read` |
| `/settings/security` | Sitzungen | alle |
| `/settings/data` | Datenexport & Löschantrag | `org.export` bzw. `org.delete` (sonst Tab ausblenden) |
| `/settings/audit` | Protokoll | `org.audit` |
| `/invite/:token` | Einladungsseite | **öffentlich**, ohne Anmeldung |

**Layout:** Desktop: linke Tab-Leiste, rechts Inhalt (max. 960 px). Tablet (768–1023 px): Tabs als horizontale, scrollbare Leiste oben. Handy (< 768 px): Liste der Bereiche als eigene Seite, Klick öffnet den Bereich mit Zurück-Pfeil; Tabellen werden zu Karten; Dialoge als Vollbild-Sheet von unten.

## 3. Bereiche

### 3.1 Allgemein & Branding (`GET/PATCH /api/org/settings`, Logo über `PUT /api/org/logo`)

Formular in Abschnitten, ein „Save“-Knopf je Abschnitt (nur geänderte Felder senden), Fehler je Feld aus `details.fields` (`invalid`, `required`):
- **Organisation:** Anzeigename (1–80).
- **Branding:** Logo (Upload, Vorschau, CCM1-Regeln), Hauptfarbe `primary_color`, Zweitfarbe `secondary_color` (optional, „Remove“ sendet `null`). Farbwähler mit Hex-Eingabe und **Live-Vorschau** (Knopf, Kopfzeile, Link auf Weiß). Kontrast < 4.5:1 → gelber Hinweis „Low contrast – we will use a darker shade for buttons.“
- **Sprache & Zeit:** Standardsprache (`en`, `de`, `vi` aus `settings.locales`), Zeitzone (suchbare Auswahl der IANA-Zonen aus `Intl.supportedValuesOf('timeZone')`, Vorbelegung `Asia/Ho_Chi_Minh`; der Server prüft).
- **Fußzeile:** `footer_text` (mehrzeilig, max. 1000).
- **Impressum / Legal** (wird für Newsletter Pflicht): `legal_name` (einzeilig, 200), `legal_address` (mehrzeilig, 500), `legal_email`, `legal_website` (nur `https://`), `legal_register` (Register/Steuernummer, 200). Hinweis: „These details appear in the footer of newsletters and on the unsubscribe page.“
- **Absender** (nur lesen, aus `GET /api/org` → `sender`): Name, Adresse, Reply-To, Domain-Status. Knopf **„Request change…“** (mit `org.settings`) öffnet einen Dialog: neuer Anzeigename und/oder Reply-To, optionale Notiz → `POST /api/org/change-requests { kind: "sender_change", payload: { from_name?, reply_to?, note? } }`. Hinweis: „Changes to the sender are checked and applied by RyhCC support.“ Offene Anträge erscheinen darunter (`GET /api/org/change-requests`) mit Status-Etikett (pending/applied/rejected/cancelled) und „Withdraw“ (`DELETE`, bestätigen). `request_exists` → „There is already an open request.“
- Ohne `org.settings`: alles nur lesbar, Knöpfe ausgeblendet.
- Nach dem Speichern von Farbe/Sprache den Query-Cache für `/api/me` und `/api/org` neu laden (CSS-Variable `--brand` aktualisieren; `--brand-2` für die Zweitfarbe, nur dekorativ).

### 3.2 Mitglieder & Einladungen

**Mitglieder** (`GET /api/org/members`, CCM1-Vertrag): Tabelle Name, E-Mail, Rolle, Status, letzte Anmeldung, „You“-Etikett. Je Zeile Menü:
- **Change role** (`PATCH /api/org/members/{user_id} { role }`) – Auswahl owner/admin/sender/viewer. Ist `me.role = admin`, sind owner-Zeilen ohne Menü und „owner“ ist nicht wählbar.
- **Deactivate / Reactivate** (`{ status: "disabled" | "active" }`) – Bestätigung: „The member is signed out immediately and cannot sign in until reactivated.“
- **Sign out everywhere** (`POST /api/org/members/{user_id}/sessions/revoke`) – Toast „Signed out from n sessions“.
- **Remove** (`DELETE`) – Bestätigung mit Namen; Hinweis „Their Ryh Identity account is not affected.“
- Fehler: `last_owner` → „The organisation needs at least one active owner. Make someone else owner first.“; `forbidden` mit `details.reason = admin_cannot_manage_owner` → „Only owners can change owners.“
- Eigene Zeile: Herabstufen/Entfernen möglich (Server prüft „letzter owner“); vorher deutliche Bestätigung „You will lose access to …“.

**Einladungen** (`GET /api/org/invitations`): Liste E-Mail, Rolle, Status (pending/accepted/expired/revoked), läuft ab am, eingeladen von („RyhCC support“ bei `created_by_label = operator`). Filter nach Status.
- Knopf **„Invite member“** → Dialog: E-Mail, Rolle (admin sieht kein owner), Erklärung der Rollen (Kurzfassung aus 3.3). `POST /api/org/invitations`.
- **Erfolg:** Dialog zeigt den Link **einmalig** (`invite_url`) mit „Copy link“ und dem Text: „Send this link to the person yourself (e.g. by email or chat). It is valid for 7 days and works once. The person must sign in with Ryh Identity using this email address.“ Kein automatischer Mailversand behaupten. Nach Schließen ist der Link weg (nur „Renew link“ erzeugt einen neuen).
- Je offener/abgelaufener Einladung: **Renew link** (`POST …/renew`, zeigt neuen Link wie oben; alter wird ungültig), **Revoke** (`DELETE`).
- Fehler: `invite_exists` → „This address already has an open invitation. Renew it instead.“; `limit_reached` mit `details.kind = members` → „Your plan allows {limit} members (including open invitations).“ mit Verweis auf „Usage & plan“.
- Kopf zeigt „Members: used / limit“ aus `GET /api/org/plan` → `quotas.members`.

### 3.3 Rollen (`GET /api/org/roles`, nur lesen)

Matrix: Zeilen = Rechte (`permissions`), Spalten = owner/admin/sender/viewer, Häkchen. Eigene Rolle (`my_role`) hervorgehoben. Für jedes Recht ein verständlicher Text (i18n-Schlüssel je Recht, z. B. `perm.messages.send` „Send emails“, `perm.org.members` „Manage members and invitations“, `perm.org.export` „Export organisation data“, `perm.org.delete` „Request deletion of the organisation“). Unbekannte Rechte mit ihrem technischen Namen anzeigen. Hinweis: „Roles are fixed. Ask an owner to change your role.“

### 3.4 Verbrauch & Tarif

- `GET /api/org/plan`: Tarifname, Kontingente als Balken: E-Mails im Monat (`emails_month`), Mitglieder, Kontakte, Speicher (Bytes menschenlesbar). `limit = null` → „Unlimited“. Ab 80 % orange, ab 100 % rot.
- `GET /api/org/usage` (CCM1): heute, Aufwärmstufe, Zustellqualität – bleibt wie in CCM1.
- `GET /api/org/usage/monthly?months=12`: Balkendiagramm (gesendet je Monat) und Tabelle Monat, gesendet, empfangen, Status. Laufender Monat (`closed = false`) als „in progress“. `billing_status`: `null` → „–“, `pending` → „Recorded“, `exported`/`acked` → „Billed“. Keine Preise, keine Beträge (kommen später von RyhPay).
- **Tarifwechsel:** Die API liefert noch keine Liste wählbarer Tarife. Deshalb **keinen** Knopf für einen Tarifwechsel bauen und keine Tarif-IDs erfinden; stattdessen in `docs/api-wuensche.md` „`GET /api/plans` (wählbare Tarife)“ eintragen. Ist `pending_plan_change` gesetzt, eine Info-Karte „Plan change to {plan_id} requested on {requested_at}“ zeigen.

### 3.5 Sicherheit / Sitzungen

- `GET /api/me/sessions`: Liste Organisation, angemeldet seit, zuletzt aktiv, läuft ab, IP-Bereich (`ip_prefix`, bereits gekürzt, so anzeigen wie geliefert; `null` → „–“), „This device“ bei `is_current`.
- Je andere Sitzung **„Sign out“** (`DELETE /api/me/sessions/{session_id}`), oben **„Sign out all other sessions“** (`POST /api/me/sessions/revoke-others`, Toast mit Anzahl).
- Hinweis: „Sign-in and two-factor authentication are managed in Ryh Identity.“ Kein Link auf fremde Seiten außer `logout_url` beim Abmelden.

### 3.6 Daten: Export & Löschantrag

- **Export** (nur mit `org.export`): Knopf „Download export (JSON)“ → `GET /api/org/export` als Datei herunterladen (Blob aus der API-Antwort, Dateiname aus `Content-Disposition`). Erklärung: Inhalt (Einstellungen, Mitglieder, Einladungen, Verbrauch, Anträge, Anzahl Kontakte). „Contacts can be exported in Contacts.“ `rate_limited` → „Please try again later.“
- **Löschantrag** (nur mit `org.delete`): roter Abschnitt „Delete organisation“. Erklärung: „RyhCC support ends the organisation after review: nobody can sign in or send anymore. Data is deleted after the retention period. Download an export first.“ Dialog verlangt das **Eintippen der Organisations-ID** (`me.org.org_id`) und optional einen Grund → `POST /api/org/deletion-request { confirm_org_id, reason }`. Danach Status-Karte „Deletion requested on …“ mit „Withdraw request“ (`DELETE /api/org/change-requests/{id}`). `request_exists` → vorhandenen Antrag anzeigen.

### 3.7 Protokoll

Wie CCM1 (`GET /api/org/audit`, „Load more“). Zusätzlich lesbare Texte für die neuen Aktionen: `invite.created`, `invite.renewed`, `invite.revoked`, `invite.accepted`, `invite.rejected` (mit `details.reason`), `member.updated` (alt → neu), `member.removed`, `member.sessions_revoked`, `session.revoked`, `org.settings`, `change_request.created`, `change_request.cancelled`, `change_request.applied`, `change_request.rejected`, `org.deletion_requested`, `org.export`, `billing.exported`. Unbekannte Aktionen mit technischem Namen.

## 4. Einladungsseite `/invite/:token` (öffentlich)

Neutral gestaltet wie die Anmeldeseite, aber mit Logo/Farbe der einladenden Organisation aus der Antwort.

1. Beim Laden `GET /api/invitations/{token}` (ohne Sitzung). Das Token nur aus der URL lesen, nie speichern; `<meta name="referrer" content="no-referrer">` gilt bereits.
2. **404** → „This invitation link is not valid.“
3. `state`:
   - `valid`: „**{org.display_name}** invites you to RyhCC Mail as **{role}**.“ Darunter „Invitation for {email_hint}. Sign in with Ryh Identity using this email address.“ und „Valid until {expires_at}“. Knopf **„Sign in with Ryh Identity“** → `window.location.href = login_url` (volle Navigation, kein fetch).
     Ist `pending_identity = true`, zusätzlich Knopf **„Accept invitation“** → `POST /api/invitations/{token}/accept`; bei 200 weiter zu `/` (Query-Cache leeren).
   - `expired`: „This invitation has expired. Ask {org.display_name} for a new link.“
   - `used`: „This invitation has already been used.“ mit Knopf „Sign in“ (`/auth/login`).
   - `revoked`: „This invitation is no longer valid.“
4. **Rückkehr mit Fehler:** Der Server leitet nach der Anmeldung bei Problemen auf `/invite/:token?error=<code>` zurück. Meldung oberhalb der Karte:
   - `invite_email_mismatch` → „You signed in with a different email address. Sign out of Ryh Identity and sign in with the invited address.“ (Knopf „Sign in with another account“ → `login_url`; der Server fragt die Kontoauswahl ab.)
   - `invite_email_unverified` → „Please confirm your email address in Ryh Identity first.“
   - `invite_org_mismatch` → „This invitation is for members of {org.display_name}'s Ryh Identity organisation. Use the account you received from them.“
   - `invite_expired`, `invite_used`, `invite_invalid` → wie die Zustände oben.
   - `limit_reached` → „The organisation has reached its member limit. Please contact them.“
   - `account_disabled` → „Your account is disabled.“
   - `no_membership`, `login_failed` → „Sign-in did not work. Please try again.“
5. Accept-Fehler (`POST …/accept`) gleich behandeln; `401 unauthenticated` → zu `details.login_url` navigieren.
6. Sprache der Seite: Browser-Sprache, sonst `org.default_locale`, sonst `en`; Umschalter en/de/vi oben rechts (ohne Speichern).
7. Ist bereits jemand angemeldet (`GET /api/me` 200), trotzdem die Einladung zeigen; Knopf „Sign in with Ryh Identity“ führt zur Kontoauswahl und bindet die Einladung.

Die Anmeldeseite (`/login`) zeigt `?error=` wie bisher und zusätzlich die Codes aus Punkt 4.

## 5. Fehlercodes (zusätzlich zu CCM1)

| Code | Status | Text (en) |
|---|---|---|
| `last_owner` | 409 | „The organisation needs at least one active owner.“ |
| `invite_exists` | 409 | „This address already has an open invitation.“ |
| `invite_not_open` | 409 | „This invitation is no longer open.“ |
| `request_exists` | 409 | „There is already an open request.“ |
| `request_closed` | 409 | „This request is already closed.“ |
| `limit_reached` (+`details.kind`) | 429 | „Your plan limit for {kind} is reached ({used}/{limit}).“ – `kind`: `members` (Einladen, Mitglied reaktivieren), `contacts` (Kontakt anlegen, Import übernehmen; `adding` = neue Adressen), `storage_bytes` (Anhang hochladen). |
| `invite_invalid`, `invite_used`, `invite_expired` | 410 | siehe 4 |
| `invite_email_unverified`, `invite_email_mismatch`, `invite_org_mismatch`, `account_disabled` | 403 | siehe 4 |

## 6. Abnahme (prüft Claude am Server)

- Build fehlerfrei, `i18n:check` grün für en/de/vi, `de.json` vollständig befüllt.
- Alle Bereiche auf Handy (375 px), Tablet (768 px) und Desktop bedienbar; Tabellen am Handy als Karten.
- Einladungslink erscheint nur direkt nach Anlegen/Erneuern, wird nirgends gespeichert; die Einladungsseite funktioniert ohne Sitzung.
- Ohne `org.members`/`org.settings`/`org.export`/`org.delete` keine entsprechenden Knöpfe; der Server lehnt trotzdem ab.
- Keine Preise, keine erfundenen Tarife, kein vorgetäuschter Mailversand.
- Kein Aufruf außer `/api/*` und `/auth/*`.

## 7. Reihenfolge

1. Deutsch (`de.json`), Sprachumschalter mit drei Sprachen
2. Einladungsseite `/invite/:token` inkl. Fehlerrückkehr
3. Mitglieder & Einladungen
4. Allgemein & Branding inkl. Absender-Antrag
5. Rollen, Verbrauch & Tarif
6. Sicherheit, Daten, Protokoll

Jeden Schritt nach GitHub (`main`) bringen, sobald er fertig ist.
