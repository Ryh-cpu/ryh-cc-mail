# RyhCC Mail – Auftrag CCM2: Kontakte, Gruppen und Einwilligung

Für das bestehende Lovable-Projekt **`ryh-cc-mail-web`** (GitHub: `RyhGroup/ryh-cc-mail-web`). Baut auf CCM1 (`ccm1-versandoberflaeche.md`) und dem Design-Nachtrag auf. Alles aus CCM1 gilt weiter (Technik, API-Client, Fehlerbehandlung, Sicherheit, Design), soweit hier nichts anderes steht.

**Hinweis für Lars:** Diesen Text komplett in den Lovable-Chat einfügen. Dazu hochladen:
- `ryh-cc-mail/api/openapi.yaml` (aktueller Vertrag, enthält nach dem Einbau auch dieses Fragment)
- `ryh-cc-mail/api/fragments/contacts.yaml` (Vertrag dieses Auftrags, falls noch nicht in `openapi.yaml` eingebaut)

---

## 0. Worum es geht

Organisationen sollen ihre Kontakte in **Gruppen** ordnen, Kontakte **exportieren**, die **Einwilligung** für Newsletter nachweisbar verwalten, eine **Sperrliste** pflegen und Anfragen von Betroffenen erfüllen können (**Auskunft** und **Löschen**).

Hintergrund in einfachen Worten:
- Newsletter und Werbung dürfen nur an Personen gehen, die **ausdrücklich eingewilligt** haben. Die Organisation muss das **beweisen** können (wann, wie, welcher Text).
- Jede Person kann die Einwilligung **jederzeit widerrufen**. Abmeldungen wirken sofort.
- Gesperrte Adressen (Abmeldung, Beschwerde, unzustellbar) bekommen **nie** Werbung.
- Jede Person kann **Auskunft** über ihre Daten verlangen und ihre **Löschung**.
- Das orientiert sich an der DSGVO und an den vietnamesischen Regeln (Dekret 13/2023 zum Schutz personenbezogener Daten, Dekret 91/2020 gegen Spam). **Die rechtliche Prüfung steht noch aus**; die Texte unten sind Bedienhinweise, keine Rechtsberatung.

**Arbeitsteilung wie in CCM1:** Du baust nur die Oberfläche. Der Server prüft Rechte, Einwilligung und Sperren selbst und protokolliert alles. Keine Beispieldaten, keine erfundenen Zahlen.

**Nicht Teil dieses Auftrags:** Die öffentlichen Seiten **`/u/...`** (Abmelden) und **`/c/...`** (Bestätigung der Anmeldung) rendert der Server selbst. Lege für `/u` und `/c` **keine** Routen in der Oberfläche an. Newsletter-Versand und Kampagnen kommen in einem eigenen Auftrag.

## 1. Ergänzungen zu Technik und Sprache

- Alle Aufrufe über den bestehenden API-Client (`src/lib/api.ts`), Header `X-CCM-Request: 1` bei POST/PATCH/PUT/DELETE.
- Typen aus dem Vertrag neu erzeugen. Schema-Namen dieses Auftrags beginnen mit `Contacts…`.
- **Downloads** (CSV-Export, Datenauskunft): als normaler Link bzw. `window.location` auf die API-URL, damit der Browser die Datei mit dem Namen aus `Content-Disposition` speichert. Nicht per `fetch` in den Speicher laden und keine Blob-URLs bauen.
- **Datei-Uploads** (Sperrlisten-Import) als `multipart/form-data` wie beim Kontaktimport.
- **Sprachen: ab diesem Auftrag drei Sprachdateien, alle vollständig:** `src/i18n/en.json`, `src/i18n/de.json`, `src/i18n/vi.json`.
  - Alle drei haben dieselben Schlüssel und **alle Werte sind befüllt** (auch für die Texte aus CCM1). Die Texte für Einwilligung und Datenschutz stehen unten in allen drei Sprachen; übernimm sie wörtlich.
  - `npm run i18n:check` prüft alle drei Dateien und schlägt fehl, wenn ein Schlüssel fehlt oder leer ist.
  - Sprachumschalter im Benutzermenü: English / Deutsch / Tiếng Việt. Speichern über `PATCH /api/me/preferences`. Lehnt der Server `de` ab (422), die Wahl nur lokal halten (`localStorage` ist für Ansichtseinstellungen erlaubt) und keinen Fehler zeigen.
  - Deutsch: Sie-Form. Vietnamesisch: höflich-neutral („bạn“). Texte müssen auch 40 % länger ins Layout passen.

## 2. Rechte und Sichtbarkeit

Neue Rechte in `me.permissions`:

| Recht | Rollen | erlaubt |
|---|---|---|
| `contacts.export` | owner, admin | CSV-Export, Datenauskunft je Kontakt |
| `contacts.consent` | owner, admin | Einwilligung mit Nachweis erfassen, Bestätigungsanfrage senden |
| `suppressions.manage` | owner, admin | Sperrliste pflegen (sperren, entsperren, importieren) |

Bestehende Rechte: Lesen mit `contacts.read`; Gruppen bearbeiten und Widerruf erfassen mit `contacts.write`; Kontakt vergessen mit `contacts.delete`.

Fehlt ein Recht, ist die Aktion **sichtbar, aber gesperrt**, mit Hinweis „Only owners and admins can do this.“ (Schlüssel `common.owner_admin_only`). Der Server prüft trotzdem.

## 3. Navigation

Unter **Contacts** jetzt Unterpunkte (Desktop: Reiter oben; Handy: Segment-Umschalter):
- **All contacts** (`/contacts`)
- **Groups** (`/contacts/groups`)
- **Blocked addresses** (`/contacts/suppressions`)

Kontaktdetail neu als eigene Seite: `/contacts/:contactId` (statt nur Seitenleiste). Die Bearbeiten-Seitenleiste aus CCM1 bleibt für Anlegen/Bearbeiten.

## 4. Seiten

### 4.1 Kontaktliste (`/contacts`, Erweiterung)

- **Neue Spalte „Newsletter“** mit Etikett aus `marketing_consent.status` und Sperre:
  - `granted` und keine Sperre: grün „Subscribed“
  - `pending`: gelb „Waiting for confirmation“
  - `withdrawn`: grau „Unsubscribed“
  - `none`: grau „No consent“
  - `suppressed` gesetzt: rot „Blocked“ (hat Vorrang)
- **Filter „Group“** (Auswahl aus `GET /api/contact-groups`) und **„Newsletter“** (none/pending/granted/withdrawn). Hinweis: Der Gruppen- und Einwilligungsfilter wirkt in der Liste nur clientseitig auf die geladenen Einträge, solange `GET /api/contacts` diese Filter nicht kennt. Wenn das stört, in `docs/api-wuensche.md` vermerken; **nicht** selbst Parameter erfinden.
- **Mehrfachauswahl** (Checkboxen, am Handy lange drücken): Aktionsleiste „Add to group…“ (Dialog mit Gruppenauswahl oder „New group“), „Remove from group…“. Höchstens 1000 auf einmal; bei mehr freundlich teilen.
  - Antwort `{ added, already_member, not_found }` als Toast: „12 added, 3 were already in the group.“
- **Knopf „Export“** (Recht `contacts.export`) öffnet den Export-Dialog (4.6).
- Zeilenklick öffnet `/contacts/:contactId`.

### 4.2 Gruppen (`/contacts/groups`, `/contacts/groups/:groupId`)

- **Liste** `GET /api/contact-groups` (Suche `q`, „Load more“): Name, Beschreibung, `member_count`. `marketing_allowed_count` ist in der Liste immer `null` – nicht anzeigen.
- **Gruppendetail** zeigt `marketing_allowed_count` aus `GET /api/contact-groups/{id}` mit Erklärung im Tooltip: „Members who may receive newsletters (consent given, not blocked).“
- **Anlegen/Bearbeiten** (Recht `contacts.write`): Dialog mit Name (1–80, Pflicht) und Beschreibung (max. 300). `409 group_exists` → am Feld „A group with this name already exists.“
- **Löschen** mit Bestätigung: „Delete group “{name}”? The contacts stay in your contact list.“
- **Gruppendetail**: Kopf mit Name, Beschreibung, Zahlen. Darunter Mitglieder `GET /api/contact-groups/{id}/members` (Suche `q`, „Load more“) mit denselben Spalten wie die Kontaktliste und „Added“ (`added_at`).
  - „Add contacts“: Dialog mit Kontaktsuche (`GET /api/contacts?q=`), Mehrfachauswahl, dann `POST /api/contact-groups/{id}/members`.
  - Entfernen einzeln oder per Mehrfachauswahl: `POST /api/contact-groups/{id}/members/remove`.
  - „Export this group“ öffnet den Export-Dialog mit vorausgewählter Gruppe.

### 4.3 Kontaktdetail (`/contacts/:contactId`)

Daten: `GET /api/contacts/{id}/activity` (enthält Kontakt, Gruppen, Einwilligung ohne Verlauf, Zustellstatistik, Eingänge, Nachrichten).

**Kopf:** Name (oder E-Mail), E-Mail, Anrede, Organisation, Beziehung, Tags, Sprache, Herkunft. Knöpfe „Edit“ (Seitenleiste aus CCM1), „Write email“ (öffnet `/compose` mit dieser Adresse in To), Menü „…“ mit „Download data“ und „Forget this contact“ (4.7).

Ändert jemand beim Bearbeiten die **E-Mail-Adresse** eines Kontakts mit Einwilligung (`granted`/`pending`), vor dem Speichern warnen: „The newsletter consent belongs to the old address and will end. Send a confirmation request to the new address afterwards.“ Der Server setzt dann einen Widerruf mit Methode `address_changed`.

**Reiter** (am Handy untereinander als aufklappbare Abschnitte):

1. **Activity**
   - Kennzahlen aus `stats`: gesendet, zugestellt, fehlgeschlagen, als Spam markiert.
   - Tabelle der Nachrichten (`messages.items`, „Load more“ über `messages.next_cursor`): Betreff, Versandart, Klassifizierung, Rolle (To/Cc/Bcc/Individual), Status-Etikett mit Farben aus CCM1, Zeit. Klick öffnet `/messages/:id`; Newsletter-Zeilen haben `message_id = null` und `campaign_id`/`campaign_name` – Klick öffnet `/campaigns/:campaignId`.
   - „Received from this contact“ (`inbound`, max. 20): Betreff, Datum; Klick öffnet die Unterhaltung (nur wenn `features.inbox.enabled`).
   - Gruppen als Chips; „Manage groups“ öffnet einen Dialog mit Checkboxen aller Gruppen (Hinzufügen/Entfernen über die Gruppen-Endpunkte mit genau dieser `contact_id`).
2. **Newsletter consent** (4.4)
3. **Privacy** (4.7): Erklärtext, „Download data“, „Forget this contact“.

### 4.4 Einwilligung je Kontakt (Reiter „Newsletter consent“)

Daten: `GET /api/contacts/{id}/consents`.

**Statuskarte oben:**
- Großes Etikett aus `current.status` (Texte wie 4.1) und darunter **eine klare Aussage aus `marketing_allowed`**:
  - `true`: „This person may receive newsletters.“ (grün)
  - `false`: „This person will not receive newsletters.“ (grau) – plus Grund: Sperre (`suppressions[].reason`, Texte in 4.5) oder fehlende/widerrufene Einwilligung.
- Seit wann, wie (`current.method`, Texte unten), Version des Einwilligungstextes (`current.text_version`).
- Wenn `double_opt_in` vorhanden: Zeile „Confirmation request sent {created_at}“ mit Zustand:
  - `state = waiting` und `mail_status = queued|sending`: „Being sent…“
  - `state = waiting` und `mail_status = sent`: „Waiting for the person to confirm (link valid until {expires_at}).“
  - `state = confirmed`: „Confirmed {used_at}.“
  - `state = expired`: „Link expired – not confirmed.“
  - `mail_status = blocked|failed`: rot „The confirmation email could not be sent ({mail_error}).“ mit Text je Code (siehe Fehlertabelle).

**Aktionen** (nebeneinander, am Handy untereinander):
1. **„Send confirmation request“** (Recht `contacts.consent`; der empfohlene Weg). Dialog:
   - Erklärung (Text `consent.doi_explain`, unten).
   - Feld **„Consent text version“** (Pflicht, 1–100 Zeichen, z. B. `newsletter-2026-12`), vorbelegt mit der zuletzt in dieser Organisation verwendeten Version (nur im Speicher der Sitzung halten).
   - Sprache der Mail: Auswahl English/Deutsch/Tiếng Việt, Standard = Sprache des Kontakts, sonst Organisationssprache.
   - `POST /api/contacts/{id}/consents/double-opt-in` → Toast „Confirmation request queued.“ und Daten neu laden. Danach 2× im Abstand von 5 s neu laden, um den Versandstatus zu zeigen.
   - Gesperrt mit Grund, wenn: Status schon `granted` („Already subscribed.“), Kontakt gesperrt („Blocked addresses cannot be contacted.“), `me.sending_mode = locked`.
2. **„Record consent with evidence“** (Recht `contacts.consent`). Für Einwilligungen, die nachweisbar **außerhalb** dieses Systems gegeben wurden. Dialog:
   - Warnhinweis (Text `consent.evidence_warning`, unten) – gut sichtbar, nicht wegklickbar.
   - Methode (Pflicht): „Signed form or written statement“ (`form`), „Documented existing consent (e.g. from another system)“ (`imported_evidence`).
   - Version des Einwilligungstextes (Pflicht).
   - Wann eingewilligt (Datum + Uhrzeit, Standard jetzt, nicht in der Zukunft) → `obtained_at`.
   - Hat sich die Person abgemeldet (jüngster Verlauf: Widerruf mit Methode `unsubscribe`, oder Sperre `unsubscribed`), diesen Knopf deaktivieren mit Hinweis „This person unsubscribed. Only a new confirmation request can subscribe them again.“ (Server: 409 `requires_double_opt_in`).
   - „How was consent given?“ (`note`, Pflicht, 3–500 Zeichen, mehrzeilig), Platzhalter „e.g. Paper form signed at the member meeting on 12 Nov 2026“.
   - „Where is the evidence kept?“ (`evidence_ref`, optional, max. 200), Platzhalter „e.g. Folder ‘Consents 2026’, no. 14“.
   - Checkbox (Pflicht): „I confirm that this person consented and that we can show the evidence if asked.“
   - `POST /api/contacts/{id}/consents`. Feldfehler aus `details.fields` am Feld zeigen.
3. **„Record withdrawal“** (Recht `contacts.write`), nur wenn Status `granted` oder `pending`. Dialog mit optionaler Notiz („e.g. Asked by phone on …“) und Hinweis „Takes effect immediately.“ → `POST /api/contacts/{id}/consents/withdraw`.

**Verlauf** (`items`, neueste zuerst) als Zeitleiste: Datum/Uhrzeit, Status-Etikett, Methode, Textversion, IP-Präfix (falls vorhanden, klein, Erklärung im Tooltip: „Shortened network address, stored as evidence when the person acted themselves.“) und aufklappbar die Nachweisdetails aus `evidence` (`note`, `evidence_ref`, `obtained_at`, `recorded_by` als „Recorded by a team member“, `via`). Unbekannte Felder aus `evidence` nicht anzeigen.

**Texte für Methoden** (`consent.method.*`):

| method | en | de | vi |
|---|---|---|---|
| `double_opt_in` | Confirmed by email (double opt-in) | Per E-Mail bestätigt (Double-Opt-in) | Đã xác nhận qua email (xác nhận hai bước) |
| `form` | Signed form / written statement | Unterschriebenes Formular / schriftliche Erklärung | Mẫu đơn có chữ ký / văn bản đồng ý |
| `imported_evidence` | Documented existing consent | Dokumentierte bestehende Einwilligung | Sự đồng ý có sẵn đã được ghi nhận |
| `unsubscribe` | Unsubscribed via link | Über Abmeldelink abgemeldet | Hủy đăng ký qua liên kết |
| `manual_withdrawal` | Withdrawal recorded by team | Widerruf vom Team erfasst | Nhóm đã ghi nhận việc rút lại đồng ý |
| `address_changed` | Ended: email address changed | Beendet: E-Mail-Adresse geändert | Đã kết thúc: địa chỉ email đã thay đổi |

### 4.5 Gesperrte Adressen (`/contacts/suppressions`)

Daten: `GET /api/suppressions` (Filter `reason`, `scope`; Suche `q` = **genaue** E-Mail-Adresse; „Load more“; Gesamtzahl `total`).

- Erklärung oben (Text `suppressions.explain`, unten).
- **Tabelle** (am Handy Karten): Adresse (`email`, sonst „Unknown address · {hash_prefix}“ mit Tooltip „We only keep a fingerprint of addresses that are no longer in your contacts.“), Grund, Geltung (`scope`), Datum, Herkunft (`source`). Zeilen mit `contact_id` verlinken auf den Kontakt.
- **Gründe** (`suppressions.reason.*`):

| reason | en | de | vi |
|---|---|---|---|
| `unsubscribed` | Unsubscribed | Abgemeldet | Đã hủy đăng ký |
| `complaint` | Marked as spam | Als Spam gemeldet | Bị đánh dấu là thư rác |
| `hard_bounce` | Address does not exist | Adresse existiert nicht | Địa chỉ không tồn tại |
| `manual` | Blocked by your team | Von Ihrem Team gesperrt | Bị nhóm của bạn chặn |

- **Geltung**: `all` „All emails“ / „Alle E-Mails“ / „Tất cả email“; `marketing` „Newsletters only“ / „Nur Newsletter“ / „Chỉ bản tin“.
- **„Block address“** (Recht `suppressions.manage`): Dialog mit E-Mail und Geltung → `POST /api/suppressions`. `created = false` → Hinweis „This address was already blocked.“
- **„Import list“** (Recht `suppressions.manage`): CSV mit Kopfzeile und Spalte `email`, Geltung wählen → `POST /api/suppressions/import?scope=…`. Ergebnis: „{added} blocked, {already_suppressed} were already blocked, {duplicates_in_file} duplicates, {invalid} invalid rows.“
- **Entsperren** nur, wenn `removable = true` (Recht `suppressions.manage`). Bei `complaint` und `hard_bounce` keinen Knopf zeigen, sondern Hinweis „Cannot be unblocked: sending again would harm your delivery reputation.“
  - Dialog mit Pflicht-Checkbox: „The person has asked to receive emails again, or the block was a mistake.“
  - Bei `unsubscribed`: Nur die Person selbst kann eine Abmeldung aufheben – per Bestätigungsanfrage (Double-Opt-in); die Bestätigung entfernt die Sperre automatisch. Statt „Unblock“ Hinweis „Send a confirmation request from the contact's consent tab.“ Der Server lehnt das Entsperren sonst ab (409 `requires_double_opt_in`).
  - `POST /api/suppressions/remove { ref, scope, confirm: true }`.

### 4.6 Export (Dialog)

- Recht `contacts.export`. Filter: Gruppe, Tag, Beziehung, Newsletter-Status (alle optional; Vorbelegung aus der aktuellen Liste bzw. Gruppe).
- Hinweis (Text `export.warning`, unten).
- Knopf „Download CSV“ → Download von `GET /api/contacts/export/csv?…` (siehe 1, kein `fetch`).
- `429 rate_limited` → „Too many exports. Please try again later.“

### 4.7 Datenschutz: Auskunft und Vergessen (Reiter „Privacy“)

- Erklärtext `privacy.explain` (unten).
- **„Download data (JSON)“** (Recht `contacts.export`) → Download von `GET /api/contacts/{id}/data-export`. Hinweis: „Send this file only to the person themselves, through a secure channel.“
- **„Forget this contact“** (Recht `contacts.delete`), roter Knopf, **starke Bestätigung** in einem Dialog:
  1. Text `privacy.forget_explain` (unten) mit Aufzählung, was gelöscht und was behalten wird.
  2. Checkbox „Also block this address permanently“ (`suppress`), **Standard an**, Erklärung: „Recommended. Prevents the address from being contacted again, e.g. after a new import. Only a fingerprint is kept.“
  3. Eingabefeld: „Type the email address to confirm“ – der Knopf ist erst aktiv, wenn die Eingabe (ohne Groß/Klein) der Adresse entspricht.
  4. Knopf „Forget permanently“ → `POST /api/contacts/{id}/forget { confirm_email, suppress }`. Während der Anfrage gesperrt.
  - Danach: Toast „Contact forgotten.“, Weiterleitung zu `/contacts`, Query-Cache für Kontakte, Gruppen und Sperrliste leeren.

## 5. Feste Texte (Einwilligung und Datenschutz, wörtlich übernehmen)

| Schlüssel | en | de | vi |
|---|---|---|---|
| `consent.intro` | Newsletters and promotional emails may only be sent to people who have clearly agreed. You must be able to show when and how they agreed. People can withdraw at any time, and every newsletter contains an unsubscribe link. | Newsletter und Werbe-E-Mails dürfen nur an Personen gehen, die eindeutig zugestimmt haben. Sie müssen zeigen können, wann und wie sie zugestimmt haben. Jede Person kann jederzeit widerrufen, und jeder Newsletter enthält einen Abmeldelink. | Bản tin và email quảng cáo chỉ được gửi đến những người đã đồng ý rõ ràng. Bạn phải chứng minh được họ đã đồng ý khi nào và bằng cách nào. Mọi người có thể rút lại sự đồng ý bất cứ lúc nào, và mỗi bản tin đều có liên kết hủy đăng ký. |
| `consent.doi_explain` | We send the person an email with a confirmation link. Only when they click and confirm are they subscribed. This is the safest way to prove consent. The link is valid for 7 days. | Wir senden der Person eine E-Mail mit Bestätigungslink. Erst wenn sie klickt und bestätigt, ist sie angemeldet. So lässt sich die Einwilligung am sichersten nachweisen. Der Link ist 7 Tage gültig. | Chúng tôi gửi cho người này một email có liên kết xác nhận. Chỉ khi họ nhấp và xác nhận thì mới được đăng ký. Đây là cách an toàn nhất để chứng minh sự đồng ý. Liên kết có hiệu lực trong 7 ngày. |
| `consent.evidence_warning` | Only record consent that the person really gave and that you can prove, e.g. with a signed form. Membership, a purchase or an existing contact is not consent. If in doubt, send a confirmation request instead. | Erfassen Sie nur Einwilligungen, die die Person wirklich gegeben hat und die Sie belegen können, z. B. mit einem unterschriebenen Formular. Mitgliedschaft, ein Kauf oder ein bestehender Kontakt sind keine Einwilligung. Im Zweifel senden Sie stattdessen eine Bestätigungsanfrage. | Chỉ ghi nhận sự đồng ý mà người đó thực sự đã đưa ra và bạn có thể chứng minh, ví dụ bằng mẫu đơn có chữ ký. Việc là hội viên, mua hàng hay đã có liên hệ không phải là sự đồng ý. Nếu không chắc chắn, hãy gửi yêu cầu xác nhận. |
| `consent.withdraw_explain` | Withdrawal takes effect immediately. The person will not receive newsletters any more. | Der Widerruf wirkt sofort. Die Person erhält keine Newsletter mehr. | Việc rút lại đồng ý có hiệu lực ngay lập tức. Người này sẽ không nhận bản tin nữa. |
| `consent.text_version_help` | A short name for the consent wording the person agreed to, e.g. “newsletter-2026-12”. Keep a copy of each version. | Kurzer Name für den Einwilligungstext, dem die Person zugestimmt hat, z. B. „newsletter-2026-12“. Bewahren Sie jede Version auf. | Tên ngắn cho nội dung đồng ý mà người đó đã chấp nhận, ví dụ “newsletter-2026-12”. Hãy lưu lại từng phiên bản. |
| `suppressions.explain` | Blocked addresses never receive newsletters. Addresses blocked for “All emails” receive no emails at all from this system. Unsubscribes, spam reports and non-existent addresses are added automatically. | Gesperrte Adressen erhalten nie Newsletter. Adressen mit Geltung „Alle E-Mails“ erhalten aus diesem System überhaupt keine E-Mails. Abmeldungen, Spam-Meldungen und nicht existierende Adressen werden automatisch eingetragen. | Địa chỉ bị chặn không bao giờ nhận bản tin. Địa chỉ bị chặn với phạm vi “Tất cả email” sẽ không nhận bất kỳ email nào từ hệ thống này. Các yêu cầu hủy đăng ký, báo cáo thư rác và địa chỉ không tồn tại được thêm tự động. |
| `export.warning` | The file contains personal data. Store it securely, share it only with people who need it, and delete it when you no longer need it. The export is recorded in the audit log. | Die Datei enthält personenbezogene Daten. Speichern Sie sie sicher, geben Sie sie nur an Personen weiter, die sie brauchen, und löschen Sie sie, wenn Sie sie nicht mehr benötigen. Der Export wird im Protokoll vermerkt. | Tệp chứa dữ liệu cá nhân. Hãy lưu trữ an toàn, chỉ chia sẻ với người cần thiết và xóa khi không còn cần. Việc xuất dữ liệu được ghi lại trong nhật ký. |
| `privacy.explain` | People can ask what data you hold about them and ask you to delete it. Answer such requests promptly. Here you can download everything stored about this contact or forget the contact. | Personen können fragen, welche Daten Sie über sie gespeichert haben, und die Löschung verlangen. Beantworten Sie solche Anfragen zügig. Hier können Sie alle gespeicherten Daten dieses Kontakts herunterladen oder den Kontakt vergessen. | Mọi người có quyền hỏi bạn đang lưu dữ liệu gì về họ và yêu cầu xóa. Hãy trả lời các yêu cầu này kịp thời. Tại đây bạn có thể tải xuống toàn bộ dữ liệu của liên hệ này hoặc xóa liên hệ. |
| `privacy.forget_explain` | This deletes the contact, its consent history and group memberships, and replaces the address in your sending and inbox history with “deleted@invalid”. Message texts are not changed. This cannot be undone. | Dadurch werden der Kontakt, sein Einwilligungsverlauf und seine Gruppenzugehörigkeiten gelöscht, und die Adresse wird im Versand- und Posteingangsverlauf durch „deleted@invalid“ ersetzt. Nachrichtentexte bleiben unverändert. Das kann nicht rückgängig gemacht werden. | Thao tác này sẽ xóa liên hệ, lịch sử đồng ý và các nhóm của liên hệ, đồng thời thay địa chỉ trong lịch sử gửi và hộp thư đến bằng “deleted@invalid”. Nội dung tin nhắn không thay đổi. Không thể hoàn tác. |

Alle übrigen Texte dieses Auftrags (Knöpfe, Überschriften, Toasts, Tooltips) legst du in allen drei Sprachen an. Die englischen Texte in diesem Auftrag sind verbindlich, Deutsch und Vietnamesisch übersetzt du sinngemäß, kurz und freundlich.

## 6. Neue Fehlercodes

| Code | Status | Verhalten (en) |
|---|---|---|
| `group_exists` | 409 | Am Namensfeld: „A group with this name already exists.“ |
| `consent_already_granted` | 409 | „This person has already confirmed.“ |
| `suppressed` | 409 | „This address is blocked ({details.reason}).“ |
| `suppression_not_removable` | 409 | „Spam reports and non-existent addresses cannot be unblocked.“ |
| `requires_double_opt_in` | 409 | „This person unsubscribed. Only a new confirmation request (double opt-in) can subscribe them again.“ |
| `send_blocked` mit `recipient_not_allowed_in_test_mode` | 422 | „Test mode: confirmation requests can only go to approved test addresses.“ |
| `sending_locked` | 403 | „Sending is not yet enabled for your organisation.“ |
| `rate_limited` | 429 | Beim Double-Opt-in: „A request was sent a few minutes ago. Please wait before sending another.“ Sonst wie CCM1. |
| `invalid` mit `confirm_email: mismatch` | 422 | „The email address does not match.“ |

`mail_error` beim Double-Opt-in (`consent.mail_error.*`): `sending_locked` „Sending is not enabled.“, `recipient_not_allowed_in_test_mode` „Test mode: not an approved test address.“, `suppressed` „The address is blocked.“, `no_sender` „No verified sender address.“, `contact_missing` „The contact no longer exists.“, alles andere „The email could not be sent.“

## 7. Geräte

- **Desktop:** Tabellen, Kontaktdetail mit Reitern, Dialoge zentriert (max. 560 px).
- **Tablet (768–1024 px):** Tabellen mit weniger Spalten (Herkunft und Tags ausblenden), Detailreiter bleiben.
- **Handy (375 px):** Listen als Karten, Aktionen in einer unteren Aktionsleiste bzw. im Menü „…“, Reiter als aufklappbare Abschnitte, Dialoge als Vollbild-Blätter von unten. Mehrfachauswahl per langem Drücken. Alle Knöpfe mindestens 44 px hoch.

## 8. Abnahme (prüft Claude am Server)

- Build fehlerfrei, `npm run i18n:check` grün für **en, de und vi** (keine leeren Werte).
- Kein Aufruf außer `/api/*` und `/auth/*`; keine Routen `/u/*` oder `/c/*` in der Oberfläche.
- Downloads (CSV, JSON) laufen über die API-URL, keine Blob-URLs.
- „Forget“ ist nur nach Eingabe der passenden Adresse möglich; Knöpfe sind während laufender Anfragen gesperrt.
- Entsperren von Beschwerden/harten Bounces ist nicht anbietbar.
- Ohne die neuen Rechte sind die Aktionen gesperrt (Test mit Rolle `sender` und `viewer`).
- Alle Seiten auf 375 px, 768 px und Desktop bedienbar.

## 9. Reihenfolge

1. i18n auf drei Sprachen umstellen (inkl. CCM1-Texte), `i18n:check` erweitern
2. Gruppen (4.2) und Erweiterungen der Kontaktliste (4.1)
3. Kontaktdetail mit Aktivität (4.3)
4. Einwilligung (4.4) mit den Texten aus 5
5. Gesperrte Adressen (4.5)
6. Export (4.6) und Datenschutz (4.7)

Jeden Schritt nach GitHub (`main`) bringen, sobald er fertig ist.
