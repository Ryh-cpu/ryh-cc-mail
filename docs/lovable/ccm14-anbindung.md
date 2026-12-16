# CCM14 – Vollständige Anbindung aller Produktbereiche (Vertrag 2.12.0)

Ziel: Alle bereits gebauten Bereiche sind in der Oberfläche nutzbar. Auf der Website gibt es keine Kennzeichnung „geplant“
oder „in Entwicklung“. Die Freigabe von Marketing je Organisation ist eine normale Einstellung des Betreibers. Ist Marketing
für eine Organisation nicht freigegeben, zeigt die Oberfläche das als Hinweis „Für Ihre Organisation nicht freigeschaltet“
(`features` aus `GET /api/me`). Es ist kein Entwicklungsstatus.

**Grundlage:** automatischer Abgleich des Vertrags (644 Operationen) mit `src/` (Stand 2026-12-16).
Gezählt wurden Pfade, die im Quelltext nicht vorkommen. Generische Listen- und Detailaufrufe (Basis + `/{id}`) gelten als angebunden.
Seiten, die der Server selbst ausliefert, sind ausgenommen: Abmelden, Double-Opt-in, Veranstaltungsantwort, Umfrage,
Präferenzcenter, öffentliche Formulare, Archiv, Klick- und Öffnungsmessung, Logo, Medien, Webhook.
**Offen: 367 Operationen.** Einzelne Treffer können über dynamisch zusammengesetzte Pfade bereits genutzt sein; bitte je Zeile prüfen.

## Reihenfolge
1. **Postfach, Posteingang, Umzug** (Webmail, Postfach-Einstellungen, Migrationscenter): Das wird für SheSlays gebraucht,
   sobald der Mailserver läuft (Umzug von Zoho).
2. **Team:** gemeinsame Bearbeitung, Zuweisen, Kommentare, Freigaben, Benachrichtigungen. Danach auf der Website „verfügbar“.
3. **Marketing-Erweiterungen, Automationen, Veranstaltungen, Formulare, Messung, Statistik.**
4. **KI:** Einstellungen je Organisation und je Funktion, Bestätigung der Auftragsverarbeitung, Verbrauch. Standard aus.
   Der Betreiber schaltet die Plattform frei.
5. **Betreiberkonsole und Recht.**

## Vorgaben für Team (Priorität 2, vollständig umsetzen)
- **Glocke und Benachrichtigungen:** `GET /api/collab/notifications/unread-count` (Abruf alle 30 s, nur im sichtbaren Tab),
  Liste mit `GET /api/collab/notifications`, Markieren mit `POST …/read`. Zähler in der Navigation: `GET /api/collab/summary`.
- **Je Element** (Konversation, Entwurf, Kampagne; `kind`/`item_id`) eine Seitenleiste mit:
  - Zuweisen: `PUT …/assignment`
  - Status: `PUT …/state`
  - Schlagwörter: `PUT …/tags`
  - Stern und Zurückstellen: `PUT …/star`, `PUT …/snooze`
  - Kommentare mit @-Erwähnung: `GET/POST …/comments`, Bearbeiten und Löschen innerhalb von 15 Minuten über `/api/collab/comments/{id}`, Fassungen über `…/history`
  - Verlauf: `GET …/timeline`
- **Gemeinsame Entwürfe:**
  - Sperre beim Öffnen: `POST /api/collab/drafts/{id}/lock`, Lebenszeichen alle 30 s, `DELETE` beim Verlassen
  - Fremde Sperre als „wird gerade von X bearbeitet“ anzeigen
- **Freigaben:**
  - Anfrage: `POST …/approval`
  - Liste „Zu entscheiden“ und „Meine Anfragen“: `GET /api/collab/approvals?scope=…`
  - Entscheiden: `…/approve`, `…/reject` (Begründung Pflicht), `…/withdraw`
- **Live-Aktualisierung:** `GET /api/collab/changes?since=…`. Polling wie in der Vertragsbeschreibung.
- **Einstellungen** (`org.settings`): `GET/PUT /api/collab/settings`.

## Vorgaben KI (Priorität 4)
- Seite **Einstellungen → KI** (`ai.settings`):
  - Schalter je Funktion (`allowed_features`)
  - Modell aus `models`
  - Schwärzen personenbezogener Daten (`redact_pii`)
  - Mailinhalte erlauben (`allow_mail_content`, mit Warnhinweis)
  - Bestätigungsdialog mit Text aus `GET /api/ai/data-processing`
- Funktionen nur anzeigen, wenn `GET /api/ai/features` sie als `enabled` meldet. Andernfalls den `reason` freundlich erklären.
- Verbrauch: `GET /api/ai/usage`.

## Offene Operationen je Bereich

### Team (Zusammenarbeit) – Priorität 1 (28)
| Methode | Pfad | Zweck | Recht |
|---|---|---|---|
| GET | `/api/collab/settings` | Freigabeeinstellungen und Kennwerte (Polling, Sperrdauer, Bearbeitungsfenster). Alle Rolle | session |
| PUT | `/api/collab/settings` | Freigabeeinstellungen ändern (org.settings). Nur gesendete Felder ändern sich. | org.settings |
| GET | `/api/collab/summary` | Zähler für Navigation und Glocke. | session |
| PUT | `/api/collab/items/{kind}/{item_id}/assignment` | Zuweisen (aktives Mitglied) oder Zuweisung aufheben (null). Recht collab.assign. Benachric | collab.assign |
| PUT | `/api/collab/items/{kind}/{item_id}/state` | Bearbeitungsstatus setzen. Recht collab.assign. Alias-Pfad …/status und Alias-Feld `status | collab.assign |
| PUT | `/api/collab/items/{kind}/{item_id}/star` | Persönlicher Stern (nur conversation, alle Rollen mit Leserecht). | session |
| PUT | `/api/collab/items/{kind}/{item_id}/tags` | Org-Schlagwörter setzen (ersetzt die Liste; max. 20, je 1–40 Zeichen, ohne Komma; doppelte | collab.assign |
| PUT | `/api/collab/items/{kind}/{item_id}/snooze` | Persönlich zurückstellen bis snoozed_until (Zukunft, höchstens 366 Tage, mit Zeitzone) ode | session |
| POST | `/api/collab/items/{kind}/{item_id}/approval` | Freigabe für einen Entwurf anfragen (messages.send). Optionaler Header Idempotency-Key (uu | messages.read,messages.send |
| GET | `/api/collab/items/{kind}/{item_id}/comments` | Interne Kommentare, älteste zuerst; next_cursor holt die folgenden. Gelöschte erscheinen a | session |
| POST | `/api/collab/items/{kind}/{item_id}/comments` | Kommentar anlegen (collab.comment). Benachrichtigt Erwähnte und die zugewiesene Person. | collab.comment |
| PATCH | `/api/collab/comments/{comment_id}` | Eigenen Kommentar bearbeiten (≤ 15 Min. nach Anlegen). Neu Erwähnte werden benachrichtigt. | collab.comment |
| DELETE | `/api/collab/comments/{comment_id}` | Eigenen Kommentar löschen (≤ 15 Min.). Platzhalter bleibt, frühere Fassung im Verlauf. | collab.comment |
| GET | `/api/collab/comments/{comment_id}/history` | Frühere Fassungen (Autorin oder org.audit). | session |
| GET | `/api/collab/items/{kind}/{item_id}/timeline` | Einheitlicher Verlauf (neueste zuerst; Alias-Pfad …/history; jeder Eintrag hat id, actor,  | session |
| GET | `/api/collab/notifications` | Eigene Benachrichtigungen, neueste zuerst. | session |
| GET | `/api/collab/notifications/unread-count` | Zahl ungelesener Benachrichtigungen (Glocke). | session |
| POST | `/api/collab/notifications/read` | Als gelesen markieren ({ids} oder {all:true}); {ids, read:false} setzt auf ungelesen. Frem | session |
| POST | `/api/collab/drafts/{message_id}/lock` | Weiche Sperre holen/verlängern (Lebenszeichen alle 30 s, verfällt nach 120 s). force=true  | messages.read,messages.write |
| DELETE | `/api/collab/drafts/{message_id}/lock` | Eigene Sperre freigeben (fremde bleiben unverändert). | messages.read,messages.write |
| GET | `/api/collab/approvals` | Freigabeanfragen. scope to_decide (Freigebende; fremde Anfragen) / mine / all (Freigebende | messages.read |
| GET | `/api/collab/approvals/{approval_id}` |  | messages.read |
| POST | `/api/collab/approvals/{approval_id}/approve` | Freigeben und sofort einreihen (siehe Beschreibung oben). | messages.read |
| POST | `/api/collab/approvals/{approval_id}/reject` | Ablehnen mit Begründung (Pflicht, Text). | messages.read |
| POST | `/api/collab/approvals/{approval_id}/withdraw` | Eigene offene Anfrage zurückziehen. | messages.read |
| GET | `/api/collab/changes` | Änderungen seit `since` (Polling, siehe Beschreibung). Ohne/zu altes since → reset=true (a | session |
| PUT | `/api/collab/items/{kind}/{item_id}/status` | Bearbeitungsstatus setzen. Recht collab.assign. Alias-Pfad …/status und Alias-Feld `status | collab.assign |
| GET | `/api/collab/items/{kind}/{item_id}/history` | Einheitlicher Verlauf (neueste zuerst; Alias-Pfad …/history; jeder Eintrag hat id, actor,  | session |

### Postfach / Webmail – Priorität 1 (Mailserver SheSlays) (36)
| Methode | Pfad | Zweck | Recht |
|---|---|---|---|
| GET | `/api/webmail/status` | Zustand (Mailserver eingerichtet?), Versandrichtlinie, Grenzen. | webmail.use |
| GET | `/api/webmail/settings` | Versandrichtlinie der Organisation. | webmail.use |
| PATCH | `/api/webmail/settings` | Versandrichtlinie ändern (webmail.admin). | webmail.admin |
| GET | `/api/webmail/sending-policy` | Versandrichtlinie (Lovable-Sicht, gleiche Daten wie /settings plus Spannen). | webmail.use |
| PUT | `/api/webmail/sending-policy` | Versandrichtlinie ändern (webmail.admin), z. B. `{ undo_seconds: 15 }`. | webmail.admin,webmail.use |
| PUT | `/api/webmail/mailboxes/{mailbox_id}/signature-default` | Standardsignatur je Postfach für mich (Signaturen aus `/api/mailbox/signatures`; `null` =  | webmail.use |
| GET | `/api/webmail/mailboxes/{mailbox_id}/folders` | Ordner mit Sonderrollen und Zählern (Posteingang zuerst). | webmail.use |
| POST | `/api/webmail/mailboxes/{mailbox_id}/folders` | Ordner anlegen (manage). Name ohne Trennzeichen; Unterordner über parent_id. | webmail.use |
| PATCH | `/api/webmail/mailboxes/{mailbox_id}/folders/{folder_id}` | Umbenennen (manage; nicht für Sonderordner). | webmail.use |
| DELETE | `/api/webmail/mailboxes/{mailbox_id}/folders/{folder_id}` | Leeren Ordner löschen (manage). | webmail.use |
| GET | `/api/webmail/mailboxes/{mailbox_id}/folders/{folder_id}/messages` | Nachrichtenliste (UID-Blättern, Sortierung, Filter, optional nach Unterhaltung gruppiert). | webmail.use |
| GET | `/api/webmail/mailboxes/{mailbox_id}/folders/{folder_id}/messages/{uid}` | Mail lesen (bereinigtes HTML, entfernte Bilder gesperrt, Text, Anhangliste). Markiert stan | webmail.use |
| GET | `/api/webmail/mailboxes/{mailbox_id}/folders/{folder_id}/messages/{uid}/attachments/{part_id}` | Anhang herunterladen – immer `application/octet-stream`, `Content-Disposition: attachment` | webmail.use |
| GET | `/api/webmail/mailboxes/{mailbox_id}/folders/{folder_id}/messages/{uid}/raw` | Originalmail (.eml) herunterladen. | webmail.use |
| GET | `/api/webmail/mailboxes/{mailbox_id}/folders/{folder_id}/messages/{uid}/thread` | Unterhaltung (dieser Ordner, Posteingang, Gesendet, Archiv; nach Datum). | webmail.use |
| GET | `/api/webmail/mailboxes/{mailbox_id}/folders/{folder_id}/messages/{uid}/compose` | Vorbelegung für Antworten/Allen antworten/Weiterleiten/Entwurf öffnen (send-Recht). | webmail.use |
| POST | `/api/webmail/mailboxes/{mailbox_id}/folders/{folder_id}/actions` | Mehrere Mails bearbeiten (höchstens 500 UIDs, Snooze 50). | webmail.use |
| GET | `/api/webmail/mailboxes/{mailbox_id}/folders/{folder_id}/sync` | Delta-Abgleich für den Sitzungs-Cache im Arbeitsspeicher (CONDSTORE/QRESYNC). | webmail.use |
| POST | `/api/webmail/mailboxes/{mailbox_id}/search` | Erweiterte Suche (ein Ordner oder alle; ohne Papierkorb/Spam, außer include_trash_spam). | webmail.use |
| POST | `/api/webmail/mailboxes/{mailbox_id}/drafts` | Entwurf speichern (IMAP APPEND in „Entwürfe“; replace_uid ersetzt den vorigen Stand). | webmail.use |
| POST | `/api/webmail/mailboxes/{mailbox_id}/send` | Senden – landet im Postausgang; ohne send_at nach dem Rückgängig-Fenster (5–30 s), mit sen | webmail.send,webmail.use |
| GET | `/api/webmail/outbox` | Mein Postausgang (pending = wartend/sendend; all = auch erledigt, 30 Tage). | webmail.use |
| POST | `/api/webmail/outbox/{outbox_id}/recall` | Rückgängig / geplanten Versand zurücknehmen. Liefert den Inhalt zum Weiterbearbeiten (`dra | webmail.send |
| POST | `/api/webmail/outbox/{outbox_id}/cancel` | Gleich wie /recall (Alias). | webmail.send |
| GET | `/api/webmail/mailboxes/{mailbox_id}/snoozed` | Wartende Snoozes des Postfachs. | webmail.use |
| DELETE | `/api/webmail/snoozes/{snooze_id}` | Jetzt aufwecken (der Worker legt die Mail innerhalb von ~15 s zurück in den Posteingang). | webmail.use |
| GET | `/api/webmail/vacation/templates` | Vorlagen für Abwesenheitsnotizen (en, de, vi) mit Platzhaltern {end_date} und {contact} (d | webmail.use |
| GET | `/api/webmail/mailboxes/{mailbox_id}/sieve` | Vorschau des erzeugten Sieve-Skripts (manage; nur zur Kontrolle, nicht bearbeitbar). | webmail.use |
| POST | `/api/webmail/mailboxes/{mailbox_id}/quarantine/{qid}/release` | Freigeben (manage) – die Mail wird zugestellt. | webmail.use |
| GET | `/api/webmail/mailboxes/{mailbox_id}/spam-settings` |  | webmail.use |
| PUT | `/api/webmail/mailboxes/{mailbox_id}/spam-settings` | Spam-Schwellen (Rspamd über Mailcow; low = Junk-Ordner, high = ablehnen). | webmail.use |
| GET | `/api/webmail/changes` | Änderungen seit `since` (neue Mails, Zähler) für meine Postfächer; alle ~30 s abfragen, so | webmail.use |
| GET | `/api/webmail/push/config` | Web-Push-Konfiguration (öffentlicher VAPID-Schlüssel). `sending = false`: Push-Versand ist | webmail.use |
| GET | `/api/webmail/push/subscriptions` | Meine Push-Abos (nur Anbieter-Host, nie die volle Endpunkt-URL). | webmail.use |
| POST | `/api/webmail/push/subscriptions` | Abo speichern (PushSubscription.toJSON(); nur bekannte Push-Dienste, höchstens 10). | webmail.use |
| DELETE | `/api/webmail/push/subscriptions/{subscription_id}` |  | webmail.use |

### Postfach-Einstellungen – Priorität 1 (13)
| Methode | Pfad | Zweck | Recht |
|---|---|---|---|
| GET | `/api/mailbox/features` | Welche Postfach-Funktionen für diese Organisation freigeschaltet sind. | session |
| GET | `/api/mailbox/counters` | Zähler für die Seitenleiste. `folders` ist null ohne Posteingang (oder ohne `inbox.read`), | session |
| GET | `/api/mailbox/conversations` | Unterhaltungen je Systemordner (inkl. `trash`) oder je eigenem Ordner (`custom_folder_id`, | inbox.read |
| POST | `/api/mailbox/conversations/{conversation_id}/trash` | In den Papierkorb (Recht `inbox.write`). Wiederholung ist unschädlich. | inbox.write |
| POST | `/api/mailbox/conversations/{conversation_id}/restore` | Aus dem Papierkorb in den vorherigen Ordner. | inbox.write |
| PUT | `/api/mailbox/conversations/{conversation_id}/custom-folder` | Eigenen Ordner zuordnen oder entfernen (`custom_folder_id: null`). `archive: true` nimmt s | inbox.write |
| DELETE | `/api/mailbox/conversations/{conversation_id}` | Endgültig löschen (nur aus dem Papierkorb; Rechte `inbox.write` und `mailbox.delete`). Nic | inbox.write,mailbox.delete |
| POST | `/api/mailbox/conversations/bulk` | Sammelaktion auf bis zu 200 Unterhaltungen (Recht `inbox.write`). Unbekannte oder fremde I | inbox.write |
| POST | `/api/mailbox/messages/{message_id}/trash` | Nachricht in den Papierkorb (Recht `messages.write`). | messages.write |
| POST | `/api/mailbox/trash/empty` | Papierkorb leeren (Recht `mailbox.delete`; Nachrichten nur mit `messages.write`, Unterhalt | mailbox.delete |
| POST | `/api/mailbox/drafts` | Vorbefüllten Entwurf anlegen (Recht `messages.write`; bei Quelle aus dem Posteingang zusät | messages.write |
| POST | `/api/mailbox/templates/{template_id}/draft` | Neuen Entwurf aus der Vorlage (Betreff und Text). `mode` wie bei `POST /api/messages` (`in | messages.write |
| GET | `/api/mailbox/search` | Suche über Unterhaltungen (Betreff, letzter Absender, Vorschautext; nur mit Posteingang un | session |

### Posteingang – Priorität 1 (1)
| Methode | Pfad | Zweck | Recht |
|---|---|---|---|
| GET | `/api/inbound/{inbound_id}/body` | Bereinigtes HTML einer eingegangenen Mail. Externe Bilder sind entfernt, bis `?remote_imag | inbox.read |

### Umzug von Zoho u. a. (Migrationscenter) – Priorität 1 (SheSlays-Umzug) (20)
| Methode | Pfad | Zweck | Recht |
|---|---|---|---|
| GET | `/api/migration/sources` | Anbieter-Voreinstellungen (Host, Port, Anmeldeart, Hinweis-Codes für die Hilfe-Texte) | migration.manage |
| GET | `/api/migration/projects` | Projekte (eine Quelle = Anbieter + Server, Optionen für alle Jobs) | migration.manage |
| POST | `/api/migration/projects` | Projekt anlegen (Host wird per DNS geprüft, private/interne Ziele abgelehnt) | migration.manage |
| GET | `/api/migration/projects/{project_id}` | Projekt | migration.manage |
| PATCH | `/api/migration/projects/{project_id}` | Name, Optionen oder Status (active/archived) ändern; Host/Port/Anbieter sind fest | migration.manage |
| DELETE | `/api/migration/projects/{project_id}` | Projekt samt beendeter Jobs löschen (409 migration_active bei laufenden Jobs) | migration.manage |
| POST | `/api/migration/projects/{project_id}/jobs` | Job in einem Projekt anlegen | migration.manage |
| PUT | `/api/migration/jobs/{job_id}/credentials` | Zugangsdaten setzen/ersetzen (nur schreibbar; 7 Tage gültig). Höchstens 60 je Stunde und O | migration.manage |
| DELETE | `/api/migration/jobs/{job_id}/credentials` | Zugangsdaten sofort löschen (aktiver Job wird pausiert mit credentials_required) | migration.manage |
| POST | `/api/migration/jobs/{job_id}/preflight` | Vorabprüfung anstoßen (Worker verbindet sich, listet Ordner mit Anzahl/Größe, schätzt Daue | migration.manage |
| GET | `/api/migration/jobs/{job_id}/folders` | Ordnerzuordnung (aus der Vorabprüfung) | migration.manage |
| PATCH | `/api/migration/jobs/{job_id}/folders` | Ordner an-/abwählen oder Zielnamen ändern (nur draft/paused/failed). Bleibt bei erneuter V | migration.manage |
| POST | `/api/migration/jobs/{job_id}/start` | Kopieren starten (queued oder target_pending_infrastructure) | migration.manage |
| POST | `/api/migration/jobs/{job_id}/pause` | Pausieren (wirkt spätestens nach der laufenden Nachricht) | migration.manage |
| POST | `/api/migration/jobs/{job_id}/resume` | Fortsetzen (paused/failed) – macht am Merkpunkt weiter, ohne Dubletten | migration.manage |
| POST | `/api/migration/jobs/{job_id}/cancel` | Abbrechen (bereits Kopiertes bleibt im Ziel; Zugangsdaten werden gelöscht). cancelling, bi | migration.manage |
| GET | `/api/migration/jobs/{job_id}/progress` | Leichtgewichtiger Fortschritt für das Dashboard (alle 3–5 s abfragen) | migration.manage |
| POST | `/api/migration/jobs/{job_id}/oauth/start` | OAuth2-Anmeldung bei der Quelle starten – vorbereitet, liefert derzeit immer 409 oauth_not | migration.manage |
| GET | `/api/migration/jobs/{job_id}/report` | Abschlussbericht ohne Inhalte (keine Betreffe/Absender/Message-IDs; nur Ordner, UIDs, Größ | migration.manage |
| POST | `/api/migration/contacts/imports` | Kontakte-Datei mit Voreinstellung in die bestehende Import-Vorschau laden (danach POST /ap | contacts.import |

### Eigenes Konto (1)
| Methode | Pfad | Zweck | Recht |
|---|---|---|---|
| PUT | `/api/me/profile` | Eigenen Namen setzen (Einrichtung beim ersten Anmelden; ab 2.11.0). | session |

### Einrichtung, Tarif, Rollen (16)
| Methode | Pfad | Zweck | Recht |
|---|---|---|---|
| GET | `/api/features` | Je Produktfunktion Tarif-Berechtigung und aktuelle Schranken (jedes Mitglied). | session |
| GET | `/api/signup/form` | Formular-Token (Bot-Schutz) – vor dem Absenden holen; frühestens nach `min_seconds` absend | public |
| GET | `/api/signup/slug` | Kennung prüfen (auch bei geschlossener Registrierung, 60/min je IP-Netz). | public |
| POST | `/api/signup/verify` | E-Mail bestätigen → Organisation (onboarding, Versand gesperrt, Marketing aus, Tarif trial | public |
| GET | `/api/onboarding` | Checkliste mit berechneten Schritten (aus echten Daten) und manuellen Markierungen. | session |
| PATCH | `/api/onboarding` | Manuelle Markierungen (done/skipped/open) und „später erinnern“ setzen (org.settings). | org.settings |
| GET | `/api/roles` | Systemrollen (unveränderlich) und eigene Rollen der Organisation, mit Mitgliederzahl und z | session |
| POST | `/api/roles` | Eigene Rolle anlegen (org.roles). Rechte ⊆ catalogue und ⊆ eigene Rechte. | org.roles |
| PUT | `/api/roles/{role_id}` | Eigene Rolle ändern (nur genannte Felder). Wirkt sofort für alle Mitglieder der Rolle. | org.roles |
| DELETE | `/api/roles/{role_id}` | Eigene Rolle löschen (nur ohne Mitglieder → sonst 409 role_in_use). | org.roles |
| POST | `/api/roles/{role_id}/members` | Mitglied dieser Rolle zuordnen (org.members; eigene Rolle zusätzlich org.roles). Inhaber → | org.members |
| GET | `/api/org/retention/preview` | Probelauf – was der nächste Lauf ändern würde (nichts wird geändert). | org.settings |
| GET | `/api/billing/invoices/{invoice_id}/pdf` | PDF (application/pdf, Download). Nur über `download_url` (exp + sig); abgelaufen → 403 lin | billing.read |
| POST | `/api/support/{ticket_id}/replies` | Antwort an den Betreiber (öffnet das Ticket wieder). | support.write |
| POST | `/api/support/{ticket_id}/close` | Ticket schließen. | support.write |
| GET | `/api/notices` | Aktive Systemmeldungen für diese Organisation (kritisch zuerst). Als Band oben anzeigen. | session |

### Organisation (10)
| Methode | Pfad | Zweck | Recht |
|---|---|---|---|
| POST | `/api/invitations/{token}/accept` | Einladung mit der ausstehenden Identität (Cookie `__Host-ccm-pending`) annehmen. Erfolg se | public |
| GET | `/api/org/invitations` | Einladungen (Recht `org.members`), neueste zuerst, max. 200. | org.members |
| POST | `/api/org/invitations` | Einladen (Recht `org.members`). admin darf keine owner einladen. Prüft das Kontingent `mem | org.members |
| POST | `/api/org/invitations/{invitation_id}/renew` | Neues Token und neue Frist (7 Tage) für eine offene oder abgelaufene Einladung. Altes Toke | org.members |
| DELETE | `/api/org/invitations/{invitation_id}` | Einladung widerrufen. | org.members |
| POST | `/api/org/members/{user_id}/sessions/revoke` | Alle Sitzungen des Mitglieds in dieser Organisation beenden (Recht `org.members`; admin ni | org.members |
| GET | `/api/org/usage/monthly` | Verbrauch je Monat (UTC), neuester zuerst, inkl. laufendem Monat (Recht `usage.read`). | usage.read |
| GET | `/api/org/change-requests` | Anträge an den Betreiber (Recht `org.settings`), neueste zuerst. | org.settings |
| POST | `/api/org/change-requests` | Antrag stellen (Recht `org.settings`): Absenderänderung (`sender_change`: from_name, reply | org.settings |
| DELETE | `/api/org/change-requests/{request_id}` | Offenen Antrag zurückziehen (Löschantrag nur durch owner). | org.settings |

### Domains (14)
| Methode | Pfad | Zweck | Recht |
|---|---|---|---|
| GET | `/api/mail/infrastructure` | Zustand der Mailserver-Infrastruktur und Client-Einstellungen (IMAP/SMTP). | mailboxes.read |
| GET | `/api/mail/settings` | Einstellungen der Organisation für Business-Mail. | mailboxes.read |
| PATCH | `/api/mail/settings` | Externe Weiterleitung erlauben/verbieten (nur domains.manage, protokolliert). Ausschalten  | domains.manage |
| POST | `/api/domains/{domain_id}/verify` | Eigentumsnachweis prüfen (TXT `_ryhcc-verify.<domain>`). Rate-Limit 30 je 5 min. | domains.manage |
| GET | `/api/domains/{domain_id}/checks` | Letzte Prüfungen (neueste zuerst, höchstens 50). | mailboxes.read |
| POST | `/api/mail/mailboxes/{mailbox_id}/restore` | Postfach in der Löschfrist wiederherstellen. | mailboxes.manage |
| PUT | `/api/mail/mailboxes/{mailbox_id}/forwarding` | Weiterleitung setzen (leere Liste = aus). Persönlich: Inhaber oder Admin; gemeinsam: Mitgl | mailboxes.read |
| GET | `/api/mail/mailboxes/{mailbox_id}/members` | Mitglieder eines gemeinsamen Postfachs. | mailboxes.read |
| PUT | `/api/mail/mailboxes/{mailbox_id}/members/{user_id}` | Mitglied hinzufügen/Rechte setzen (Admin oder Mitglied mit manage). send_as/manage verlang | mailboxes.read |
| DELETE | `/api/mail/mailboxes/{mailbox_id}/members/{user_id}` | Mitglied entfernen (widerruft dessen App-Passwörter für dieses Postfach). | mailboxes.read |
| GET | `/api/mail/mailboxes/{mailbox_id}/app-passwords` | Eigene aktive App-Passwörter (Admins sehen alle). Nie das Passwort selbst. | mailboxes.read |
| POST | `/api/mail/mailboxes/{mailbox_id}/app-passwords` | App-Passwort erzeugen (persönlich: Inhaber; gemeinsam: Mitglied mit read; smtp nur mit Sen | mailboxes.read |
| DELETE | `/api/mail/mailboxes/{mailbox_id}/app-passwords/{app_password_id}` | App-Passwort widerrufen (eigenes oder als Admin). | mailboxes.read |
| GET | `/api/mail/storage` | Speicher der Organisation (Tarif) – Anhänge, zugeteilte Postfach-Kontingente, Verbrauch je | mailboxes.read |

### Nachrichten (9)
| Methode | Pfad | Zweck | Recht |
|---|---|---|---|
| GET | `/api/messages/{message_id}/delivery-log` | Inhaltsfreies Zustellprotokoll einer eigenen Nachricht (mit vollständigen Empfängeradresse | messages.read |
| PATCH | `/api/messages/{message_id}/mode` | Versandart eines Entwurfs wechseln (messages.write; für individual zusätzlich messages.sen | messages.write |
| GET | `/api/messages/{message_id}/options` | Nachrichtenoptionen lesen (messages.read) | messages.read |
| PUT | `/api/messages/{message_id}/options` | Optionen eines Entwurfs setzen (messages.write). PATCH ist gleichwertig. | messages.write |
| PATCH | `/api/messages/{message_id}/options` | Wie PUT | messages.write |
| GET | `/api/messages/{message_id}/eml` | Nachricht als EML (messages.read) | messages.read |
| GET | `/api/messages/{message_id}/invite` | Einladung eines Entwurfs lesen (messages.read) – 404 wenn keine | messages.read |
| POST | `/api/messages/{message_id}/invite` | Termineinladung anhängen oder ersetzen (messages.write) | messages.write |
| DELETE | `/api/messages/{message_id}/invite` | Einladung entfernen (messages.write) – 404 wenn keine | messages.write |

### Versand (1)
| Methode | Pfad | Zweck | Recht |
|---|---|---|---|
| POST | `/api/messages/{message_id}/recall` | Senden rückgängig (messages.send; nur wer eingereiht hat, oder owner/admin) | messages.send |

### Geplanter Versand (3)
| Methode | Pfad | Zweck | Recht |
|---|---|---|---|
| POST | `/api/messages/{message_id}/schedule` | Reguläre Nachricht geplant senden (Recht messages.send). Wie /send, plus send_at. | messages.send |
| GET | `/api/messages/{message_id}/schedule` | Geplanter Zeitpunkt einer Nachricht (Recht messages.read) | messages.read |
| GET | `/api/scheduled/messages` | Geplante, noch nicht fällige Nachrichten (max. 100, nächste zuerst; Recht messages.read) | messages.read |

### Kontakte (17)
| Methode | Pfad | Zweck | Recht |
|---|---|---|---|
| GET | `/api/contacts/export/csv` | CSV-Export (UTF-8 mit BOM, Trennzeichen Komma, gestreamt). Werte, die mit = + - @ beginnen | contacts.export |
| GET | `/api/contacts/{contact_id}/consents` | Einwilligung (Zweck marketing) mit Verlauf, Sperren und letzter Bestätigungsanfrage. Recht | contacts.read |
| POST | `/api/contacts/{contact_id}/consents` | Einwilligung mit Nachweis erfassen (z. B. unterschriebenes Formular, Anmeldeformular mit B | contacts.consent |
| POST | `/api/contacts/{contact_id}/consents/withdraw` | Widerruf erfassen (z. B. telefonisch). Wirkt sofort, idempotent. Recht `contacts.write`. | contacts.write |
| POST | `/api/contacts/{contact_id}/consents/double-opt-in` | Bestätigungsanfrage (Double-Opt-in) senden: legt Status `pending` an und schickt eine Mail | contacts.consent |
| GET | `/api/contacts/{contact_id}/activity` | Kontaktdetail mit Gruppen, Einwilligung, Zustellstatistik, letzten eingegangenen Mails und | contacts.read |
| GET | `/api/contacts/{contact_id}/data-export` | Datenauskunft als JSON-Datei (Kontakt, Einwilligungen, Gruppen, Sperren, empfangene Nachri | contacts.export |
| POST | `/api/contacts/{contact_id}/forget` | Kontakt vergessen: löscht Kontakt, Einwilligungen und Gruppenzugehörigkeiten und ersetzt d | contacts.delete |
| GET | `/api/suppressions` | Sperrliste. Die Adresse wird nur gezeigt, wenn es einen Kontakt dazu gibt; sonst nur `hash | contacts.read |
| POST | `/api/suppressions` | Adresse sperren (reason `manual`). Idempotent (200 mit created=false, wenn schon gesperrt) | suppressions.manage |
| POST | `/api/suppressions/remove` | Sperre aufheben – nur reason `manual` oder `unsubscribed`, nur mit `confirm: true`. Beschw | suppressions.manage |
| POST | `/api/suppressions/import` | CSV mit Spalte email (Kopfzeile, max. 2 MB, 5.000 Zeilen) als manuelle Sperren übernehmen. | suppressions.manage |
| GET | `/api/contacts/{contact_id}/notes` | Notizen zu einem Kontakt (contacts.read), neueste zuerst | contacts.read |
| POST | `/api/contacts/{contact_id}/notes` | Notiz anlegen (contacts.write), höchstens 5000 Zeichen, 500 je Kontakt | contacts.write |
| PATCH | `/api/contacts/{contact_id}/notes/{note_id}` | Notiz ändern (nur Verfasser, contacts.write) | contacts.write |
| DELETE | `/api/contacts/{contact_id}/notes/{note_id}` | Notiz löschen (Verfasser mit contacts.write oder contacts.delete) | contacts.write |
| GET | `/api/contacts/{contact_id}/history` | Kommunikationsverlauf ohne Inhalte (contacts.read), neueste zuerst | contacts.read |

### Segmente (5)
| Methode | Pfad | Zweck | Recht |
|---|---|---|---|
| GET | `/api/contacts/{contact_id}/custom` | Feldwerte und Geburtstag eines Kontakts. Recht `contacts.read`. | contacts.read |
| PATCH | `/api/contacts/{contact_id}/custom` | Feldwerte zusammenführen (nur genannte Schlüssel; `null`, `""` oder `[]` entfernen den Wer | contacts.write |
| POST | `/api/segments/preview` | Definition auswerten, ohne zu speichern: Anzahl, davon newsletterfähig (Einwilligung grant | contacts.read,segments.read |
| POST | `/api/segments/{segment_id}/refresh` | Stand jetzt neu berechnen. Recht `segments.write`. Höchstens 60 je 10 Minuten und Organisa | segments.write |
| GET | `/api/segments/{segment_id}/contacts` | Mitglieder (Kontakte wie in `/api/contacts`). Rechte `segments.read` und `contacts.read`. | contacts.read,segments.read |

### Kampagnen (11)
| Methode | Pfad | Zweck | Recht |
|---|---|---|---|
| GET | `/api/campaigns/features` | Freischaltung des Newsletter-Moduls und Hilfsangaben für die Oberfläche (Recht campaigns.r | campaigns.read |
| POST | `/api/campaigns/audience/preview` | Live-Zählung einer Auswahl (Gruppen/Tags) mit Einwilligungs- und Sperrfilter (Recht campai | campaigns.read |
| POST | `/api/campaigns/{campaign_id}/duplicate` | Kopie als neuer Entwurf (Recht campaigns.write) | campaigns.write |
| POST | `/api/campaigns/{campaign_id}/preview` | Gerenderte Mail (HTML nur im Sandbox-iframe zeigen) für einen Beispielempfänger | campaigns.read |
| POST | `/api/campaigns/{campaign_id}/test` | Testversand nur an freigegebene Testadressen der Organisation (Recht campaigns.write; max. | campaigns.write |
| POST | `/api/campaigns/{campaign_id}/send` | Sofort versenden (Recht campaigns.send). Bestätigung mit Version und Empfängerzahl aus /ch | campaigns.send |
| POST | `/api/campaigns/{campaign_id}/schedule` | Planen (Recht campaigns.send). Start zum Termin im Server; Einwilligungen werden dann erne | campaigns.send |
| POST | `/api/campaigns/{campaign_id}/unschedule` | Planung zurücknehmen → `draft` (Recht campaigns.send; sonst 409 `invalid_state`) | campaigns.send |
| POST | `/api/campaigns/{campaign_id}/resume` | Fortsetzen (`paused` → `sending`; prüft Freischaltung/Versandmodus erneut; Recht campaigns | campaigns.send |
| POST | `/api/campaigns/{campaign_id}/cancel` | Abbrechen (`scheduled`/`sending`/`paused` → `cancelled`); noch nicht begonnene Mails und w | campaigns.send |
| GET | `/api/campaigns/{campaign_id}/recipients` | Zustellstatus je Empfänger (ohne Testversand; Recht campaigns.read) | campaigns.read |

### Marketing-Erweiterungen (Umfragen, A/B, Präferenzen, Archiv …) (38)
| Methode | Pfad | Zweck | Recht |
|---|---|---|---|
| GET | `/api/campaigns-plus/features` | Schalter, erlaubte A/B-Kriterien und Folgeversand-Zielgruppen, Medienverbrauch | campaigns.read |
| POST | `/api/campaigns-plus/import-html/check` | HTML-Import prüfen (bereinigt, ohne Speichern), höchstens 500 KB | campaigns.write |
| POST | `/api/campaigns/{campaign_id}/import-html` | Bereinigtes HTML in den Entwurf übernehmen (Inhalt oder Sprachfassung) | campaigns.write |
| POST | `/api/content-blocks/{block_id}/render` | Block mit { values } rendern → { html, dynamic_errors, unknown_values } (Werte escaped, Er | campaigns.read |
| POST | `/api/campaigns-plus/blocks/render` | Visueller Editor – Bausteine prüfen und rendern (ohne Speichern) | campaigns.read |
| POST | `/api/campaigns-plus/dynamic/check` | Dynamische Inhalte prüfen { subject?, preheader?, body_html?, sample? } → { valid, errors, | campaigns.read |
| GET | `/api/campaigns-plus/dynamic/fields` | Felder/Operatoren für {{#if}} (locale, relationship, tags, custom.<key>) | campaigns.read |
| POST | `/api/campaigns/{campaign_id}/preview-plus` | Vorschau mit dynamischen Inhalten { recipient_index? / contact_id?, locale? } → { subject, | campaigns.read |
| GET | `/api/campaigns/{campaign_id}/ab` | A/B-Test mit Varianten und Ergebnissen | campaigns.read |
| PUT | `/api/campaigns/{campaign_id}/ab` | A/B-Test konfigurieren (nur Entwurf, Zustand draft); Kampagne startet danach nur über /ab/ | campaigns.write |
| DELETE | `/api/campaigns/{campaign_id}/ab` | A/B-Konfiguration entfernen (nur draft) | campaigns.write |
| POST | `/api/campaigns/{campaign_id}/ab/check` | Vorabprüfung → { recipient_count, test_count, remainder_count, per_variant, blockers[] } | campaigns.read |
| POST | `/api/campaigns/{campaign_id}/ab/start` | Test starten (Idempotency-Key, confirm {version, recipient_count}) | campaigns.send |
| POST | `/api/campaigns/{campaign_id}/ab/winner` | Gewinner von Hand { variant_id } (testing/awaiting_choice) | campaigns.send |
| PUT | `/api/contacts/{contact_id}/timezone` | Zeitzone setzen { timezone: IANA / null } | contacts.write |
| POST | `/api/campaigns/{campaign_id}/local-time/preview` | { local_time: 'YYYY-MM-DDTHH:MM' } → Versandzeitpunkte je Zeitzone | campaigns.read |
| POST | `/api/campaigns/{campaign_id}/schedule-local` | Versand zur Ortszeit der Empfänger (Idempotency-Key, { local_time, confirm }) | campaigns.send |
| GET | `/api/campaigns/{campaign_id}/local-time` | Plan und Fortschritt (waiting, sent) | campaigns.read |
| POST | `/api/campaigns/{campaign_id}/schedule-plus` | Planen in der Form der Oberfläche (send_at, recipient_timezone, follow_up) | campaigns.send |
| GET | `/api/campaigns/{campaign_id}/followups` | Folgekampagnen → { items: CampaignsPlusFollowup[], next_cursor } | campaigns.read |
| POST | `/api/campaigns/{campaign_id}/followups` | Folgekampagne als Entwurf { audience: non_clickers/non_openers/all_received/segment, delay | campaigns.write |
| GET | `/api/campaigns/{campaign_id}/followup` | Folgeversand dieser (Kind-)Kampagne inkl. estimate | campaigns.read |
| PATCH | `/api/campaigns/{campaign_id}/followup` | audience/delay_days ändern (nur draft) | campaigns.write |
| POST | `/api/campaigns/{campaign_id}/followup/arm` | Scharf schalten { version } (campaigns.send) | campaigns.send |
| POST | `/api/campaigns/{campaign_id}/followup/disarm` | Zurück auf Entwurf | campaigns.send |
| GET | `/api/campaigns/{campaign_id}/polls` | Umfragen → { items (+ in_content), next_cursor } | campaigns.read |
| POST | `/api/campaigns/{campaign_id}/polls` | Umfrage anlegen { question, options[2..6] } (nur Entwurf) → mit links[] und snippet_html z | campaigns.write |
| PATCH | `/api/polls/{poll_id}` | { question?, options? (nur Entwurf), status: open/closed } | campaigns.write |
| DELETE | `/api/polls/{poll_id}` | Löschen (nur Entwurf) | campaigns.write |
| GET | `/api/polls/{poll_id}/results` | Ergebnis { options[{index,label,count,share}], total, per_recipient_answers, anonymous_ans | campaigns.read |
| GET | `/api/preference-center/settings` | Einstellungen (+ feature = Tarif-Schalter preference_center) | campaigns.read |
| PUT | `/api/preference-center/settings` | { enabled, allow_pause, allow_language, intro {en,de,vi} } (org.settings) | org.settings |
| GET | `/api/campaigns/{campaign_id}/archive` | { published, slug, url } | campaigns.read |
| PUT | `/api/campaigns/{campaign_id}/archive` | { published, slug? } → { slug, published, url, visible } | campaigns.write |
| GET | `/api/campaigns/{campaign_id}/report` | Bericht JSON (campaign, delivery, engagement, ab_test, polls, followups); ?tz | campaigns.read |
| GET | `/api/campaigns/{campaign_id}/report.csv` | CSV (BOM, section,metric,value; Formeln entschärft) | campaigns.read |
| GET | `/api/campaigns/{campaign_id}/report.html` | Druckfassung (Print-CSS, A4) | campaigns.read |
| POST | `/api/campaigns/{campaign_id}/duplicate-plus` | Duplizieren inkl. Messung, Bausteinen, A/B-Konfiguration/Varianten, Umfragen (neue IDs) | campaigns.write |

### Automationen (8)
| Methode | Pfad | Zweck | Recht |
|---|---|---|---|
| GET | `/api/automations/templates` | Vorlagen welcome, birthday, reminder (Texte en/de/vi) | automation.read |
| POST | `/api/automations/{automation_id}/activate` | Aktivieren (aus draft oder paused). Prüft Funktionsfreigabe, Verantwortlichen, Marketing-F | automation.write |
| POST | `/api/automations/{automation_id}/pause` | Pausieren (laufende Läufe warten; Wartezeiten laufen weiter) | automation.write |
| GET | `/api/automations/{automation_id}/stats` |  | automation.read |
| GET | `/api/automations/{automation_id}/runs` | Läufe, neueste Einschreibung zuerst | automation.read |
| POST | `/api/automations/{automation_id}/runs/{run_id}/cancel` | Lauf abbrechen (active/blocked) | automation.write |
| POST | `/api/automations/{automation_id}/enroll` | Kontakte manuell einschreiben (Auslöser manual; nicht im Entwurf) | automation.write |
| POST | `/api/automations/{automation_id}/test` | Testversand eines Versandschritts an eine freigegebene Testadresse (20 je Stunde und Perso | automation.write |

### Veranstaltungen (7)
| Methode | Pfad | Zweck | Recht |
|---|---|---|---|
| GET | `/api/events/features` | Freischaltung und Grenzen des Moduls (Recht events.read) | events.read |
| POST | `/api/events/{event_id}/cancel` | Absagen (Recht events.write; mit notify zusätzlich events.send). Wiederholung ist unschädl | events.write |
| PATCH | `/api/events/{event_id}/invitees/{invitee_id}` | Antwort durch Veranstalter ändern (Recht events.write, protokolliert); Kapazität wird nich | events.write |
| DELETE | `/api/events/{event_id}/invitees/{invitee_id}` | Einladung entfernen (Recht events.write) | events.write |
| GET | `/api/events/{event_id}/stats` | Kennzahlen (Recht events.read) | events.read |
| GET | `/api/events/{event_id}/export.csv` | Rückmeldungen als CSV (Recht events.write; UTF-8 mit BOM, Formeln entschärft, protokollier | events.write |
| GET | `/api/events/{event_id}/event.ics` | ICS-Datei der Veranstaltung (Recht events.read) | events.read |

### Formulare (2)
| Methode | Pfad | Zweck | Recht |
|---|---|---|---|
| POST | `/api/forms/preview` | Live-Vorschau (auch ungespeichert) als vollständiges HTML für ein sandbox-iframe (`srcdoc` | automation.read |
| GET | `/api/forms/{form_id}/embed` | Einbettungscode (iframe und einfaches HTML-Formular) und Adressen der JSON-Variante | automation.read |

### Messung (Öffnungen/Klicks) (4)
| Methode | Pfad | Zweck | Recht |
|---|---|---|---|
| GET | `/api/tracking/settings` | Messeinstellungen der Organisation (Recht stats.read) | stats.read |
| PUT | `/api/tracking/settings` | Messeinstellungen ändern (Recht org.settings, höchstens 30 je Stunde) | org.settings |
| GET | `/api/tracking/campaigns/{campaign_id}` | Messmodus einer Kampagne (Recht campaigns.read) | campaigns.read |
| PUT | `/api/tracking/campaigns/{campaign_id}` | Messmodus einer Kampagne setzen (Recht campaigns.write, nur Entwurf) | campaigns.write |

### Statistik (5)
| Methode | Pfad | Zweck | Recht |
|---|---|---|---|
| GET | `/api/campaigns/{campaign_id}/stats` | Statistik einer Kampagne mit Tagesreihe (Recht campaigns.read) | campaigns.read |
| GET | `/api/stats/overview` | Versandstatistik der Organisation (Nachrichten und Kampagnen) über Kalendertage (Recht sta | stats.read |
| GET | `/api/tracking/campaigns/{campaign_id}/report` | Kampagnenbericht mit Zustellung, Öffnungen, Klicks, Linkkarte, Aufschlüsselungen (Recht st | stats.read |
| GET | `/api/tracking/campaigns/{campaign_id}/report.csv` | Kampagnenbericht als CSV (Recht stats.read, 20 je Stunde) | stats.read |
| GET | `/api/tracking/report.csv` | Tagesverlauf der Organisation als CSV (eine Zeile je Tag plus Summenzeile `total`; 20 je S | stats.read |

### Datenschutz (Auskunft, Löschung) (7)
| Methode | Pfad | Zweck | Recht |
|---|---|---|---|
| POST | `/api/privacy/requests/{dsr_id}/execute` | Anfrage über die bestehenden Funktionen ausführen (Export, Berichtigung, Vergessen, Widers | contacts.export |
| GET | `/api/privacy/retention` | Geltende Aufbewahrungsfristen (Katalog + Einstellungen der Organisation) und letzte Löschl | org.settings |
| GET | `/api/privacy/consent-texts` | Festgehaltene Wortlaute der Einwilligungstexte (Nachweis zu `consents.text_version`). | contacts.consent |
| POST | `/api/privacy/consent-texts` | Wortlaut einer Version festhalten (unveränderlich; gleicher Text → 200, anderer Text zur s | contacts.consent |
| GET | `/api/privacy/consent-templates` | Mustertexte für Einwilligungen (Marketing, Messung) in de/en/vi mit Version – Entwurf, rec | session |
| POST | `/api/privacy/consents` | Manuelle Einwilligung/Widerruf mit strukturiertem Nachweis (Quelle, Datum, Text-/Formularv | contacts.consent |
| GET | `/api/privacy/consent-stats` | Einwilligungen nach Nachweisart (jüngster Stand je Kontakt/Zweck), getrennt mit und ohne D | contacts.consent |

### Rechtstexte für Kunden (12)
| Methode | Pfad | Zweck | Recht |
|---|---|---|---|
| GET | `/api/legal/documents` | Aktuell gültige veröffentlichte Dokumente (je doc_key und Sprache die neueste), mit Pflich | session |
| GET | `/api/legal/documents/{doc_key}` | Dokument mit Text (Markdown). Ohne `version` die aktuell gültige; nur veröffentlichte Vers | session |
| GET | `/api/legal/documents/{doc_key}/pdf` | Dokument als PDF (deterministisch, SHA-256 im Fuß). | session |
| POST | `/api/legal/contracts/preview` | Individuelle Vorschau (z. B. AVV) ohne Speichern – immer Entwurf; fehlende Angaben in `mis | org.security |
| POST | `/api/legal/contracts/{contract_id}/sign` | Vertrag für die Organisation unterzeichnen (danach Gegenzeichnung durch den Betreiber, nie | org.security |
| GET | `/api/legal/contracts/{contract_id}/pdf` | Vertrag als PDF (deterministisch, Hash im Fuß; ENTWURF solange nicht unterzeichnet bzw. Vo | org.security |
| GET | `/api/legal/terms` | Veröffentlichte individuelle Bedingungen und Anlagen der Organisation (z. B. Pilotbedingun | org.security |
| GET | `/api/legal/terms/{term_id}/pdf` | PDF einer individuellen Bedingung (falls hochgeladen). | org.security |
| GET | `/api/legal/incidents` | Vom Betreiber freigegebene Mitteilungen zu Sicherheitsvorfällen, die die Organisation betr | org.audit |
| GET | `/api/legal/operator-access` | Zugriffe des Betreibers auf die Organisation (aus dem Protokoll; ohne Inhalte, ohne Namen, | org.audit |
| GET | `/api/legal/support-access` | Zustimmung zu inhaltlichem Support-Zugriff (befristet) – aktuell und Verlauf. | org.security |
| PUT | `/api/legal/support-access` | Support-Zugriff erteilen (`enabled: true`, `reason`, `hours` 1–168) oder widerrufen (`enab | org.security |

### KI (4)
| Methode | Pfad | Zweck | Recht |
|---|---|---|---|
| GET | `/api/ai/usage` | KI-Verbrauch des laufenden Monats (UTC) (Recht ai.use oder usage.read) | session |
| POST | `/api/ai/subject-suggestions` | 3–5 Betreffvorschläge zu einem Text | ai.use |
| POST | `/api/ai/newsletter-draft` | Newsletter-Entwurf aus Thema und Zielgruppe (zusätzlich Recht campaigns.write) | ai.use |
| POST | `/api/ai/search-assist` | Suchanfrage in natürlicher Sprache → Filter für bestehende Suchendpunkte (keine Mail-Inhal | ai.use |

### Betreiberkonsole (/admin) (81)
| Methode | Pfad | Zweck | Recht |
|---|---|---|---|
| GET | `/api/admin/me` | Betreiber zur Sitzung. 200 → Konsole anzeigen; 404 → keine Konsole; 403 mfa_required → Hin | operator |
| GET | `/api/admin/orgs` | Organisationen mit Kennzahlen, Filtern und Seiten (nach org_id). | operator |
| GET | `/api/admin/orgs/{org_id}` | Detail einer Organisation (wird protokolliert). | operator |
| POST | `/api/admin/orgs/{org_id}/pause` | Versand der Organisation anhalten (status paused, paused_reason operator). Anmeldung bleib | operator_admin |
| POST | `/api/admin/orgs/{org_id}/resume` | Versand fortsetzen (status active, hebt auch eine Notbremse auf – Grund vorher in der Qual | operator_admin |
| POST | `/api/admin/orgs/{org_id}/sending-mode` | Versandmodus. `live` nur mit `approved_by` und `confirm = "LIVE <org_id>"` und verifiziert | operator_admin |
| POST | `/api/admin/orgs/{org_id}/warmup` | Aufwärmstufe setzen (1–10, Tagesgrenzen siehe Resend-Empfehlung). Hebt „gehalten“ auf. | operator_admin |
| POST | `/api/admin/orgs/{org_id}/plan` | Tarif zuweisen (nur aktive Tarife). `result.warnings` nennt überschrittene Grenzen (es wir | operator_admin |
| PATCH | `/api/admin/orgs/{org_id}/limits` | Grenzen je Organisation überschreiben (nur genannte Felder; `null` bei den beiden Caps = T | operator_admin |
| POST | `/api/admin/orgs/{org_id}/marketing` | Marketing/Newsletter frei- oder abschalten. Einschalten mit `approved_by` und `confirm = " | operator_admin |
| PUT | `/api/admin/orgs/{org_id}/features/{feature}` | Feature-Schalter je Organisation setzen (`true`/`false`) oder Override entfernen (`null` → | operator_admin |
| GET | `/api/admin/orgs/{org_id}/collections` | Zugewiesene exklusive Vorlagenkollektionen der Organisation (inkl. gesperrter, mit Grund u | operator |
| PUT | `/api/admin/orgs/{org_id}/collections/{collection_key}` | Kollektion zuweisen (`can_use: true`), sperren (`false`) oder Eintrag entfernen (`null`).  | operator_admin |
| POST | `/api/admin/orgs/{org_id}/revoke-sessions` | Alle Sitzungen der Organisation beenden (die eigene Betreibersitzung bleibt). `confirm = " | operator_admin |
| GET | `/api/admin/domains` | Absenderdomains aller Organisationen mit letztem DNS-Prüfergebnis. | operator |
| POST | `/api/admin/domains/{sender_id}/verify` | Absenderdomain als verifiziert markieren (nach grüner Prüfung im Resend-Team). | operator_admin |
| POST | `/api/admin/domains/{sender_id}/checks` | DNS-Prüfergebnis festhalten (manuell/Skript/Provider). Kein Pflichtgrund; wird protokollie | operator_admin |
| GET | `/api/admin/change-requests` | Änderungsanträge aller Organisationen (Standard nur offene; `status=all` für alle, höchste | operator |
| POST | `/api/admin/change-requests/{request_id}/decide` | Antrag anwenden oder ablehnen. sender_change → Standardabsender (Name/Reply-To); plan_chan | operator_admin |
| GET | `/api/admin/plans/{plan_id}/history` | Versionen eines Tarifs, neueste zuerst (auch Änderungen über deploy/ops/plan.sh). | operator |
| GET | `/api/admin/usage` | Verbrauch gesamt, je Tarif, Tagesreihe und stärkste Organisationen (Monat). | operator |
| GET | `/api/admin/quality` | Zustellqualität aller Organisationen (Tagesreihe und je Organisation, Schwellen). | operator |
| GET | `/api/admin/errors` | Technische Fehler und Warnungen (ops_events), neueste zuerst, mit Zusammenfassung je Kompo | operator |
| GET | `/api/admin/abuse` | Missbrauchsschutz – Auffälligkeiten der letzten Tage. | operator |
| GET | `/api/admin/audit` | Betreiberprotokoll (Konsole und Betreiberskripte), neueste zuerst. Leseaufrufe nur mit `vi | operator |
| GET | `/api/admin/controlling/usage` | Verbrauch aller Organisationen in einem Monat (Standard laufender Monat). Ohne Kosten/Prei | operator |
| GET | `/api/admin/controlling/usage/{org_id}` | Verbrauchsverlauf einer Organisation (Monate, neueste zuerst) und Tageswerte der letzten 3 | operator |
| GET | `/api/admin/controlling/currencies` | Bekannte Währungen (ISO 4217, Nachkommastellen) und aktuelle Berichtswährung. | operator |
| GET | `/api/admin/controlling/alerts` | Warnungen (höchstens 500, zuletzt gesehen zuerst). Art `unprofitable` sieht nur operator_a | operator |
| POST | `/api/admin/controlling/alerts/{alert_id}/acknowledge` | Offene Warnung bestätigen (bleibt sichtbar, wird nicht erneut gemeldet, bis sie geschlosse | operator_admin |
| POST | `/api/admin/controlling/alerts/{alert_id}/close` | Warnung schließen (Grund = Abschlussvermerk). Für denselben Zeitraum wird sie nicht erneut | operator_admin |
| POST | `/api/admin/controlling/collect` | Verbrauch einer Organisation sofort berechnen (sonst stündlich durch den Worker): offene V | operator_admin |
| GET | `/api/admin/controlling/report` | Kosten- und Ergebnisrechnung eines Monats (Standard laufender Monat) je Organisation, Tari | operator_admin |
| GET | `/api/admin/controlling/report.csv` | Wie `report` als CSV (UTF-8 mit BOM): je Organisation eine Summenzeile und eine Zeile je K | operator_admin |
| GET | `/api/admin/controlling/cost-prices` | Alle Einkaufspreis-Versionen (`current` = heute gültige Version je Kostenart und Dimension | operator_admin |
| POST | `/api/admin/controlling/cost-prices` | Neue Einkaufspreis-Version anlegen (nie überschreiben). `payment` verlangt `percent_bp` (+ | operator_admin |
| GET | `/api/admin/controlling/fx-rates` | Alle Wechselkurs-Versionen. Fehlt ein direkter Kurs, wird der Kehrwert der Gegenrichtung v | operator_admin |
| POST | `/api/admin/controlling/fx-rates` | Neuen Wechselkurs ab `valid_from` erfassen (1 `base` = `rate` `quote`). | operator_admin |
| GET | `/api/admin/controlling/config` | Wirksame Einstellungen und Schwellen sowie ihr vollständiger Verlauf. | operator_admin |
| PUT | `/api/admin/controlling/config/{key}` | Neue Version einer Einstellung (ab `valid_from`, Standard sofort). Schwellen-Objekte werde | operator_admin |
| PUT | `/api/admin/controlling/sales/plans/{plan_id}` | Sichtbarkeit eines Tarifs setzen. `bookable` ist nur als `false` erlaubt (sonst 422 `not_a | operator_admin |
| POST | `/api/admin/controlling/sales/plans/{plan_id}/prices` | Neue Preisversion eines Tarifs (Währung, Region `*`/ISO-Land/Kennung, Intervall). Nicht fr | operator_admin |
| PUT | `/api/admin/controlling/sales/addons/{addon_id}` | Sichtbarkeit eines Zusatzpakets setzen (`bookable` nur `false`). | operator_admin |
| POST | `/api/admin/controlling/sales/addons/{addon_id}/prices` | Neue Preisversion eines Zusatzpakets. Nicht freigegeben. | operator_admin |
| POST | `/api/admin/controlling/sales/prices/{kind}/{price_id}/release` | Preisversion bzw. Vereinbarung für Mandanten freigeben (endgültig). `confirm` muss exakt ` | operator_admin |
| GET | `/api/admin/controlling/sales/agreements` | Individuelle Preisvereinbarungen (alle Versionen) und Preisprofile (Region/Währung) der Or | operator_admin |
| POST | `/api/admin/controlling/sales/agreements` | Neue Version einer individuellen Vereinbarung (ersetzt ab `valid_from` den Tarifpreis; Bet | operator_admin |
| PUT | `/api/admin/controlling/orgs/{org_id}/pricing` | Preisprofil einer Organisation – Region (Auswahl regionaler Preisversionen, sonst `*`) und | operator_admin |
| GET | `/api/admin/controlling/provider-invoices` | Erfasste Anbieterrechnungen (tatsächliche Kosten), optional überlappend mit einem Monat bz | operator_admin |
| POST | `/api/admin/controlling/provider-invoices` | Anbieterrechnung erfassen: Zeitraum (höchstens 400 Tage, wird tagesanteilig auf Monate ver | operator_admin |
| POST | `/api/admin/controlling/provider-invoices/{invoice_id}/void` | Erfasste Rechnung stornieren (bleibt sichtbar, zählt nicht mehr). Bereits storniert → 409  | operator_admin |
| GET | `/api/admin/queues` | Warteschlangen je Strom (Tiefe, fällig, zurückgestellt, ältester Eintrag, Fehler 24 h, Dea | operator |
| GET | `/api/admin/queues/dead-letter` | Endgültig fehlgeschlagene Einträge eines Stroms (30 Tage), neueste zuerst; `requeueable` z | operator |
| POST | `/api/admin/queues/dead-letter/{stream}/{item_id}/requeue` | Erneut einreihen, nur wo keine Doppelsendung entstehen kann: `transactional` (Job `failed` | operator_admin |
| GET | `/api/admin/delivery/stats` | Plattformweite Zustellstatistik (Empfänger, Versandtag UTC): delivered/bounced/complained/ | operator |
| GET | `/api/admin/delivery/messages/{message_id}` | Inhaltsfreies Zustellprotokoll einer Nachricht (Message-ID, Versuche mit Zeitpunkt, Empfän | operator |
| GET | `/api/admin/reputation` | Reputation je Organisation (Fenster 24 h/7 Tage je Strom, Marketingpause, Notbremse) mit S | operator |
| POST | `/api/admin/reputation/{org_id}/marketing/pause` | Marketing der Organisation pausieren (laufende Kampagnen → paused; transaktionaler Versand | operator_admin |
| POST | `/api/admin/reputation/{org_id}/marketing/release` | Marketingpause aufheben. Pausierte Kampagnen bleiben pausiert und werden von der Organisat | operator_admin |
| GET | `/api/admin/security/blocks` | Versandsperren (kompromittierte Konten/Postfächer), aktive oder alle (höchstens 500). | operator |
| POST | `/api/admin/security/blocks` | Versand einer Person (user_id) oder eines Postfachs (mailbox_id) manuell sperren; offene,  | operator_admin |
| POST | `/api/admin/security/blocks/{block_id}/release` | Versandsperre aufheben (Pflichtgrund). Der Wächter zählt danach nur Aktivität ab der Aufhe | operator_admin |
| GET | `/api/admin/security/events` | Sicherheitsereignisse (Sperren, Anomalien, Marketingpausen, Qualitätswarnungen), neueste z | operator |
| GET | `/api/admin/ops/mailservers` | Mailserver je Host (Zustand, Version, Zertifikat, Last, Befunde) – ohne Mailserver status  | operator |
| GET | `/api/admin/ops/storage` | Speicherverbrauch – Datenbank (größte Tabellen), Sicherungen, je Organisation (Anhänge, Me | operator |
| GET | `/api/admin/ops/storage/orgs/{org_id}` | Speicher einer Organisation je Postfach (Adresse nur für operator_admin/operator_support,  | operator |
| GET | `/api/admin/ops/mailboxes/{mailbox_id}` | Postfachdiagnose – Abgleich mit dem Mailserver, Quota, Domainprüfung, letzte Zustellfehler | operator |
| GET | `/api/admin/ops/backups` | Sicherungen (letzter Erfolg, Dauer, Ziele nach Art, Liste) und Wiederherstellungsprüfung ( | operator |
| POST | `/api/admin/notices/{notice_id}/updates` | Fortschritt einer Störung/Wartung: neuer Status und/oder öffentliche Mitteilung (`message` | operator_admin |
| GET | `/api/admin/quotas` | Betreiber – Verbrauch gegen Grenzen je Organisation (Mitglieder, Kontakte, Speicher, Mails | operator |
| GET | `/api/admin/subscriptions` | Betreiber – Tarif, Zusatzpakete, offene Anträge, letzte Rechnung, renews_at (aus Rechnungs | operator |
| GET | `/api/admin/domains/overview` | Betreiber – Versand- (kind sending) und Postfach-Domains (kind mail) aller Organisationen. | operator |
| GET | `/api/admin/health` | Betreiber – Zustand (Datenbank-Latenz, Warteschlangen, Worker-Lebenszeichen, Fehler 24 h,  | operator |
| GET | `/api/admin/notices` | Betreiber – alle Systemmeldungen. | operator |
| POST | `/api/admin/notices` | Systemmeldung anlegen (operator_admin). | operator_admin |
| PUT | `/api/admin/notices/{notice_id}` | Systemmeldung ändern (nur genannte Felder; operator_admin). | operator_admin |
| DELETE | `/api/admin/notices/{notice_id}` | Systemmeldung löschen (operator_admin). | operator_admin |
| GET | `/api/admin/support` | Betreiber – Support-Tickets aller Organisationen (höchstens 500, neueste zuerst). | operator |
| GET | `/api/admin/support/{ticket_id}` | Betreiber – Ticket mit Antworten. | operator |
| POST | `/api/admin/support/{ticket_id}/reply` | Antworten (operator_admin, operator_support); `close: true` schließt zugleich. | operator |
| POST | `/api/admin/support/{ticket_id}/close` | Ticket schließen (operator_admin, operator_support). | operator |

### Betreiberkonsole – Recht (14)
| Methode | Pfad | Zweck | Recht |
|---|---|---|---|
| POST | `/api/admin/legal/documents/import` | Markdown-Dateien mit Frontmatter importieren (docs/legal/<sprache>/<doc_key>.md). Immer dr | operator_admin |
| POST | `/api/admin/legal/documents/{document_id}/status` | Statuswechsel im Lebenszyklus (nur erlaubte Übergänge; published mit `confirm`). | operator_admin |
| GET | `/api/admin/legal/documents/{document_id}/pdf` | Dokumentversion als PDF (ENTWURF, solange nicht veröffentlicht). | operator |
| GET | `/api/admin/legal/orgs/{org_id}/contract-fields` | Vertragsangaben der Organisation (Platzhalter aus docs/legal/PLATZHALTER.md, die nicht aus | operator |
| PUT | `/api/admin/legal/orgs/{org_id}/contract-fields` | Vertragsangaben ersetzen (z. B. fee_amount, pilot_start, pilot_duration_days, jurisdiction | operator_admin |
| POST | `/api/admin/legal/orgs/{org_id}/contracts` | Vertragsentwurf für eine Organisation vorbereiten (nie unterzeichnet). `allow_unpublished` | operator_admin |
| POST | `/api/admin/legal/orgs/{org_id}/terms` | Individuelle Bedingung/Anlage anlegen (Text und/oder PDF ≤ 5 MB als base64). Immer draft. | operator_admin |
| POST | `/api/admin/legal/terms/{term_id}/status` | Statuswechsel einer individuellen Bedingung (published mit `confirm = "PUBLISH <term_id>"` | operator_admin |
| POST | `/api/admin/legal/contracts/{contract_id}/countersign` | Gegenzeichnung (nur nach Unterschrift der Organisation; `signatory_name`, `confirm = "COUN | operator_admin |
| POST | `/api/admin/legal/contracts/{contract_id}/terminate` | Vertrag beenden (Grund wird gespeichert). | operator_admin |
| GET | `/api/admin/legal/contracts/{contract_id}/pdf` | Vertrag als PDF. | operator |
| POST | `/api/admin/legal/subprocessors/publish` | Liste (aktive + vorgesehene Einträge) als neue Version veröffentlichen; `confirm = "PUBLIS | operator_admin |
| POST | `/api/admin/legal/incidents/{incident_id}/notice` | Kundenmitteilung für die betroffenen Organisationen in der App freigeben (`confirm = "NOTI | operator_admin |
| PUT | `/api/admin/legal/dsr-deadlines/{jurisdiction}` | Frist (Tage) für Betroffenenanfragen je Rechtsordnung setzen (gilt für neue Anfragen). | operator_admin |

## Website
- Alle Bereiche als verfügbar darstellen, sobald sie in der Oberfläche angebunden sind. Keine Roadmap, keine Einstufung „geplant“.
- Den Posteingang erst bewerben, wenn er für die Organisation eingeschaltet ist; bis dahin neutral formulieren, z. B. „Postfach inklusive Umzug“.
- KI als Funktion beschreiben, die je Organisation einschaltbar ist. Keine Zusagen zu Datenstandort oder Speicherung beim Anbieter.
