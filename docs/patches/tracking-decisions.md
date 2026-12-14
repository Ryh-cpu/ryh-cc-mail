<!-- Anfügen an docs/ENTSCHEIDUNGEN.md (neuer Abschnitt am Ende). Zusätzlich im Abschnitt „Kampagnen und Planung“ die Zeile
     „- Keine Öffnungs-/Klickverfolgung (Datenschutzentscheidung); Statistik aus Zustellereignissen.“ ersetzen durch:
     „- Öffnungs-/Klickmessung nur als Opt-in, siehe Abschnitt „Öffnungs-/Klickmessung“.“ -->

## Öffnungs-/Klickmessung (Strang 100)
- **Standard aus.** Stufe je Organisation (`ccm.tracking_settings.mode`): `off` | `aggregate` | `per_recipient`; zusätzlich
  je Kampagne (`campaigns.tracking`, Standard `off`, nur im Entwurf änderbar, höchstens die Stufe der Organisation).
  Senkt die Organisation die Stufe, gilt das sofort auch für bereits versandte Mails (gezählt wird nur noch, was erlaubt ist).
- `aggregate`: nur Zähler je Kampagne/Link/Stunde ohne Empfängerbezug; Tokens enthalten **keine** Job-ID.
- `per_recipient`: nur Newsletter-Kampagnen, nur mit bestätigter Rechtsgrundlage (Text ≥ 20 Zeichen, bestätigende Person,
  Zeitpunkt; neuer Text verlangt neue Bestätigung) und nur bei Empfängern, deren jüngste Marketing-Einwilligung erteilt ist und
  die Messung abdeckt: Einwilligungstext-Version in `tracking_settings.consent_versions` oder Nachweis
  `evidence.tracking = true`. Kein eigener Einwilligungszweck (Tabelle `consents` unverändert). Alle anderen Empfänger
  derselben Kampagne werden nur aggregiert gezählt. Auch dann gibt die API keine Listen „wer hat geöffnet/geklickt“ heraus;
  Gruppen unter 5 Empfängern ohne Interaktionszahlen.
- Reguläre Nachrichten nie empfängerbezogen und nie mit Pixel; höchstens aggregierte Klickzählung, wenn `regular_clicks`
  (Standard aus). Unterhaltungen, Testversand und der Textteil (text/plain) werden nie verändert.
- Keine IP-Adresse (auch nicht gehasht oder gekürzt) und kein User-Agent in der Datenbank; gespeichert wird nur die Klasse
  `bot` | `apple_mpp` | `other`. Die IP dient nur flüchtig der Ratenbegrenzung und der Apple-Erkennung (17.0.0.0/8).
- Maschinelle Öffnungen (Apple Mail Privacy Protection, Scanner/Bots) werden getrennt ausgewiesen und nie in Raten,
  Sendezeit-Hinweise oder Automatisierung einbezogen. Klicks per HEAD oder binnen 2 s nach Zustellung gelten als Link-Scanner.
- Eindeutige Öffnungen/Klicks werden beim Ereignis als Zähler festgeschrieben; Rohereignisse (`tracking_events`, nur bei
  `per_recipient`) werden nach 90 Tagen gelöscht (Worker `w_tracking`), Zähler (`tracking_counts`) bleiben.
- Widerspruch: Formular „Messung beenden“ unter der Abmeldeseite (`/u/.../no-tracking`, POST); speichert nur
  `email_hash` in `tracking_optouts`, löscht vorhandene Rohereignisse dieses Empfängers; Links funktionieren weiter.
- Nie umgeschrieben: eigene Pfade `/u/` (Abmeldung), `/c/` (DOI), `/e/` (RSVP), `/t/`, `/o/`, Links mit Abmelde-/RSVP-Wörtern,
  Platzhalter `{{…}}`, Anker, `javascript:`/`data:` und alles außer http/https (mailto nur auf Wunsch). Umschreiben mit
  `html.parser` der Standardbibliothek, nur das `href` des `<a>`-Tags wird ersetzt.
- Tokens: HMAC-SHA256 mit eigenem Schlüssel `CCM_TRACK_KEY` (≥ 32 Zeichen); ohne Schlüssel wird nichts umgeschrieben.
  `/t/{token}` leitet (302) ausschließlich auf die in `tracked_links` gespeicherte URL weiter (kein offener Redirect,
  nur http/https/mailto, URL-Prüfung auch per CHECK in der DB); manipulierte oder fremde Tokens → 404.
  `/o/{token}.gif` liefert ein 1×1-GIF mit `no-store`. Beide öffentlich, ohne Cookies, begrenzt je IP-Präfix; Pfade mit
  Token sollen im Proxy-Log nicht erscheinen.
- Statistik: Bericht je Kampagne (Zustellung, Öffnungen Mensch/Maschine, Klicks, CTR/CTOR, Linkkarte, Anbieter- und
  Sprachgruppen, Zeit bis zur Öffnung) und je Organisation (7/30/90/365 Tage lückenlos, Zustellbarkeit mit Schwellen 2 %/4 %
  Bounce und 0,05 %/0,08 % Beschwerden, Sendezeit-Hinweis nur bei Messung und ≥ 50 menschlichen Öffnungen). Lesen mit
  `stats.read`, Einstellungen mit `org.settings`; `statement_timeout` 5 s; CSV mit Formelschutz, Export protokolliert.
- Protokoll (`ccm.audit`) enthält Stufen und Schalter, nie Rechtsgrundlagentext, Adressen, URLs oder Schlüssel.
- Tariffunktion `tracking` (`ccm.org_feature`): ohne sie ist nur `off` wählbar.
- **Rechtsprüfung offen:** ePrivacy/TTDSG § 25 (Pixel = Zugriff auf Endgerät), DSGVO Art. 6/7, Vietnam Dekret 13/2023;
  Muster für Einwilligungstext und Datenschutzhinweis der Kunden.
