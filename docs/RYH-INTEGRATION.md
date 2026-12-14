# RyhCC Mail in der Ryh-Welt – Integrationsprüfung (Stand 2026-12-14)

> **Entscheidung Lars (2026-12-14): zurückgestellt.** RyhCC Mail ist ein vollständig eigenständiges SaaS-Produkt; ein Unternehmen
> nutzt es ohne andere Ryh-Produkte. Technische Grundlagen im Hintergrund bleiben nur Ryh Identity (Anmeldung) und die
> vorbereitete RyhPay-Schnittstelle. Diese Prüfung dient nur als Referenz für später.

Grundsatz: keine Parallelsysteme, wo ein zentraler Dienst existiert. RyhCC Mail besitzt nur, was mandantenbezogene
Kommunikationsdaten sind (Verteiler, Einwilligungen, Versand, Postfach). Alles andere wird referenziert oder später angebunden.

| Bereich | Zentraler Dienst | Entscheidung für RyhCC Mail | Später nötiger Vertrag |
|---|---|---|---|
| Anmeldung, Benutzer, Organisationen | **Ryh Identity** (Zitadel, identity.beryh.com) | Einzige Anmeldung; Mitgliedschaften/Rollen lokal, optional aus Projektrollen | vorhanden (OIDC); Rollenabbildung vorbereitet |
| Personen-Adressbuch | **ryh-contacts** (contacts.beryh.com) – persönliches Hey-Ryh-Adressbuch, ohne Felder/Segmente/Einwilligung | Mandanten-Verteiler bleiben in RyhCC Mail (Geschäftsdaten der Organisation, nicht privates Adressbuch). Kontakte tragen `external_refs` für späteren Abgleich | App-Schlüssel je Organisation, `source=ryhccmail`, `ref`=Kontakt-ID; Organisations-Eigentümer in ryh-contacts fehlt noch |
| Veranstaltungen, Zu-/Absagen | **MemoRyhs (event-spaces)** hat Einladungen/RSVP, aber keine Server-API | RyhCC Mail verwaltet nur *Einladungsversand und Rückmeldungen per Mail* (schlanke Veranstaltung mit `external_ref` auf MemoRyhs/RyhCalendar). Keine Fotos, Tickets, Check-in | RSVP-API in event-spaces; dann wird RyhCC Mail zum Versandkanal und schreibt Rückmeldungen dorthin |
| Kalender, Erinnerungen | **RyhCalendar** (api.calendar.beryh.com, Benutzer-JWT per Handoff) | ICS-Anhang (RFC 5545) aus eigenem schlanken Generator; Erinnerungen sind Mails aus RyhCC Mail | Organisations-API in RyhCalendar (heute nur pro Benutzer) |
| Rechtstexte, Einwilligungswortlaut | **Ryh Legal** (legal.beryh.com, öffentliche JSON-API) | Einwilligungen speichern `text_version`; Impressum/Datenschutz-Links aus Ryh Legal (lokaler Rückfall) | In Ryh Legal fehlen AVV-Vorlage und E-Mail-Marketing-Einwilligungs-/Abmeldetexte |
| Abrechnung, Tarife | **RyhPay** (pay.ryh.de; Dienst-Assertion ES256 wie RyhEat) | Tarife ohne Preise, `price_ref` = RyhPay-Produkt; monatliche Verbrauchsereignisse (`ccm.billing_events`) | Abo-/Verbrauchsvertrag in RyhPay fehlt (Ledger deckt nur Bestellungen ab) – Entwurf `docs/ryhpay-contract.md` |
| Betreiber-Konsole, Support | **ryh-cc** (Staff-Konsole, Zammad, Chatwoot) | Eigene Betreiberansicht in RyhCC Mail (mandantenübergreifende Mail-Kennzahlen gibt es nirgends), Betreiber = Ryh-Identity-Benutzer mit MFA | Später Verlinkung aus der CC-Staff-Konsole; Tickets bleiben in Zammad |
| Notizen | **RyhNote** – nicht vorhanden | nichts gebaut | — |
| Kaisr | nicht vorhanden (kein Repo, keine Erwähnung) | nichts gebaut | Klärung durch Lars |

## Beobachtung: kein zentraler Versanddienst
Ryh Identity, ryh-cc, RyhCalendar, event-spaces und RyhSupport versenden jeweils selbst (Resend, Postmark, Twilio).
RyhCC Mail könnte später der gemeinsame Versandkanal der Ryh-Welt werden (Mandant „Ryh intern“, API-Schlüssel je Dienst,
Zustellstatus, Sperrlisten, Reputation an einer Stelle). Vorbereitet: mandantenfähige API, Idempotenz, Sperrlisten.
Nicht gebaut: Dienst-zu-Dienst-API-Schlüssel – Entscheidung von Lars nötig (Liste in `docs/INBETRIEBNAHME.md`).
