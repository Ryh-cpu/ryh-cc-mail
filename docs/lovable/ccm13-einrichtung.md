# CCM13 – Einrichtungsassistent mit Fortschritt (Vertrag 2.11.0)

Ziel: Neue Personen werden beim ersten Anmelden Schritt für Schritt durch die Einrichtung geführt; der Fortschritt ist immer sichtbar.

## 1. Dauerhafte Fortschrittsanzeige
- Solange `GET /api/onboarding` → `overall_completeness` < 100: in der Seitenleiste (über „Nutzung“) eine kompakte Karte
  „Einrichtung: xx % ausgefüllt“ mit Fortschrittsbalken; Klick öffnet den Assistenten. Bei 100 % ausblenden.
- Nach Änderungen (Speichern in einem Schritt) `/api/onboarding` neu laden.

## 2. Assistent (eigene Seite `/setup`, beim ersten Anmelden automatisch, wenn `personal.steps.name` = open)
Jeder Schritt hat „Speichern und weiter“ und „Später“ (Später = `PATCH /api/onboarding { later: [...] }` bei Organisationsschritten;
persönliche Schritte einfach überspringen). Reihenfolge:
1. **Ihr Name** – Vorname, Nachname → `PUT /api/me/profile`. Pflicht beim ersten Anmelden, aber „Später“ erlaubt.
2. **Firmendaten und Impressum** (nur mit Recht `org.settings`) – Firmenname, Anschrift, Telefon, E-Mail, Land, Zeitzone
   → bestehende Organisationseinstellungen (`legal_name`, `legal_address`, `legal_phone`, `legal_email`, `country`, `timezone`).
   Hinweis: Für Vietnam sind Firmenname, Anschrift und Telefon vor Marketingversand Pflicht.
3. **Erscheinungsbild** (nur `org.settings`) – Logo, Markenfarbe, Fußzeilentext → bestehende Endpunkte (`/api/org/logo`, Einstellungen).
4. **Signatur** – eigene Signatur anlegen und als Standard setzen → `POST /api/mailbox/signatures` (Vorlage aus Name, Firmendaten
   vorausfüllen, frei änderbar).
5. **Team** (nur `org.members`) – optional Personen einladen → `POST /api/org/invitations` mit `language`.
6. **Testmail** – an die eigene Adresse senden; Ergebnis im Assistenten anzeigen.
Abschluss: Übersicht der Schritte mit Status (aus `steps` und `personal.steps`) und dem Hinweis, dass die Freigabe für echten
Versand durch den Betreiber erfolgt.

## Regeln
- Keine Daten erfinden oder vorbelegen, außer aus vorhandenen Angaben (Name, Organisation).
- de/en/vi vollständig; keine Speicherung von Eingaben im Browser (kein localStorage für Formulardaten).
- Rollen beachten: Schritte ohne Recht nicht anzeigen (nicht nur deaktivieren).
