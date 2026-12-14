<!-- Anfügen an docs/ENTSCHEIDUNGEN.md (neuer Abschnitt am Ende). Gehört zu core/sql/190_flow_limits.sql,
     core/tests/test_flow_limits.py und docs/patches/flow-admin-limits.patch. -->

## Automationen und Veranstaltungsmails: Durchsatz, Ketten, Wiederholungen, Fairness (190)
- **Eigene Durchsatzgrenzen je Organisation:** Seit 129 zählen Automations- und Veranstaltungsmails nicht mehr gegen
  `per_user_hourly_sends`. Dafür gelten `org_limits.automation_hourly_sends` (Standard 200/h) und
  `org_limits.event_hourly_sends` (Standard 500/h), je Organisation im gleitenden Stundenfenster. Gezählt werden
  eingereihte Automationsnachrichten plus gestartete Einzel-Kampagnen einer Automation bzw. eingereihte Veranstaltungsmails.
  Wert 0 hält den jeweiligen Strom einer Organisation an (Betreiber-Schalter). Bewusst nur je Organisation (kein
  Tarifwert): Betreiber ändert die Werte über `PATCH /api/admin/orgs/{org}/limits` (Schlüssel ergänzt, Patch
  `flow-admin-limits.patch`). Die Prüfung läuft unter der Sperre von `org_limits` (wie `enqueue_message`), parallele Worker
  überschreiten die Grenze nicht.
- **Über der Grenze: zurückstellen, nicht scheitern.** Läufe gehen auf `blocked` mit Grund `flow_limit`, Veranstaltungsmails
  bleiben `pending` mit `last_error = 'flow_limit:event_hourly_sends'`; nächster Versuch, sobald im Fenster Platz ist
  (älteste Mail + 1 h) plus Streuung bis 5 Minuten. Zurückstellen verbraucht keine Versuche. Die Fälligkeitsliste für
  Veranstaltungsmails liefert je Organisation höchstens die Restgrenze (kein unnötiges Rendern).
- **Tages-, Monats- und Aufwärmgrenzen** gelten unverändert für beide Ströme (Versand nur über `enqueue_message` bzw.
  `campaign_blockers`; Stundengrenze der Aufwärmstufe in `claim_jobs`). Storno (Veranstaltung absagen, Nachricht
  stornieren) und endgültig gescheiterte Jobs geben das Kontingent frei.
- **Ketten von Automationen:** Einziger Weg, mit dem ein Schritt eine weitere Automation auslöst, ist `add_to_group` →
  Auslöser `contact_added_to_group` (Einwilligung, Geburtstag, Datum, Formular entstehen nie aus Schritten). Die
  Mitgliedschaft merkt sich den auslösenden Lauf (`contact_group_members.added_by_run`), der neue Lauf erhält
  `depth = Tiefe + 1` und `origin_run_id`. Höchstens 3 Folgestufen (Tiefe 0–3); tiefere Ketten werden nicht eingeschrieben
  und als `ops_event automation/chain_depth_exceeded` (ohne Kontaktbezug) gemeldet. Endlosschleifen (A → B → A) waren
  schon durch den eindeutigen Instanzschlüssel je Automation und Kontakt (`group:<id>`) ausgeschlossen; das bleibt.
- **Abklingzeit:** Ereignis-Auslöser (Gruppe, Einwilligung) schreiben denselben Kontakt höchstens einmal je 24 h in dieselbe
  Automation ein (wiederholtes Widerrufen/Erteilen löst nicht jedes Mal eine Willkommensmail aus). Nach der Abklingzeit
  löst eine neue Einwilligung wieder aus. `trigger_config.cooldown_hours` (1–8760) wird in SQL ausgewertet, die API
  übernimmt den Schlüssel derzeit nicht (Standard 24 h).
- **Doppelte Ausführung:** Läufe (`FOR UPDATE SKIP LOCKED`, Fälligkeit erneut geprüft), Erkennung (`SKIP LOCKED` auf der
  Automation, eindeutiger Instanzschlüssel, `birthday:<jahr>`), Versandschritt (Idempotenzschlüssel `auto:<lauf>:<schritt>`),
  Veranstaltungsmails (Zeilensperre, Idempotenzschlüssel, Erinnerungen `evrem:<event>:<offset>:<gast>`), Versandjobs
  (`claim_jobs` mit `SKIP LOCKED`) sind gegen parallele Worker geprüft. Neu: `event_process_mailing` beachtet die
  Rückstellung (`next_attempt_at`) auch unter der Sperre. Reaktivieren einer Automation sendet nichts erneut.
- **Wiederholungsgrenzen:** Automationsläufe weiterhin höchstens 72 gesperrte Versuche (`blocked_too_long:<grund>`).
  Veranstaltungsmails neu höchstens 48 Versuche (`too_many_attempts:<code>`), Abstand 15 min × 2^Versuche (höchstens 6 h,
  Tagesgrenze: bis zum Rücksetzzeitpunkt). Ablauf: Erinnerungen nach 24 h, Einladungen und Absagen nach 72 h (vorher
  einheitlich 24 h – zu kurz, wenn Tages- oder Durchsatzgrenze greift); Code `expired:<letzter Fehler>`.
  Einzel-Kampagnen aus Automationen sind normale Versandjobs (höchstens 6 Versuche/23 h, danach Kontingent frei).
- **Betreiberpause und Notbremse** (`orgs.status = 'paused'` bzw. `org_limits.paused_reason`): fällige Läufe und
  Veranstaltungsmails dieser Organisationen werden nicht vergeben und verbrauchen keine Versuche (vorher liefen Läufe bei
  längerer Notbremse nach 72 Versuchen auf `failed`, Veranstaltungsmails nach 24 h). Nach der Freigabe geht es weiter;
  Ablaufzeiten der Veranstaltungsmails gelten trotzdem (keine veralteten Erinnerungen).
- **Fairness:** `claim_jobs`, `automation_due_runs` und `event_due_mailings` verteilen jede Runde reihum je Organisation
  (zuerst der älteste Eintrag jeder Organisation, dann der zweite …). Eine große Veranstaltung oder Automation einer
  Organisation verzögert andere Organisationen höchstens um eine Runde. `claim_jobs` zieht außerdem die Reststunde der
  Aufwärmstufe je Organisation ab (vorher konnte ein Stapel die Stundengrenze um bis zu `_limit` überschreiten).
  Signaturen unverändert.
- Mandanten sehen Grenzen und Verbrauch über `ccm.flow_limits(org)` (mit `org_guard`; noch kein Endpunkt).
