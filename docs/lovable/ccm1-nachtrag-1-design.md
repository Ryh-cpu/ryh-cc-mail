# RyhCC Mail – CCM1 Nachtrag 1: Design und Marke

**Hinweis für Lars:**
- Diesen Text in den Lovable-Chat einfügen.
- Dazu hochladen:
  - den Design-Entwurf (Posteingang mit lila Navigation)
  - die Markenbilder **als einzelne Dateien**: `logo-light.svg`, `logo-dark.svg`, `app-icon.png` (1024×1024), `og-image.png` (1200×630), `favicon.ico`
- Das Übersichtsbild mit allen Logos ist nur eine Vorschau. Lovable darf daraus keine Logos ausschneiden oder nachzeichnen.

Dieser Nachtrag **ersetzt Abschnitt 2 (Design)** des Auftrags CCM1. Alles andere gilt weiter, besonders die Regeln zu echten Daten, Sicherheit und Funktionsschaltern.

## 1. Gestaltung nach dem Entwurf

- **Navigation links:**
  - Dunkles Violett mit sanftem Verlauf: oben etwa `#2a1f6b`, unten `#4b2a8f`, dezente Welle unten rechts.
  - Weiße Schrift. Der aktive Punkt ist hell hinterlegt, Zähler stehen als runde Plaketten.
  - Am Handy wird daraus eine Schublade und eine untere Leiste.
- **Inhalt:** Hellgrau-lavendelfarbener Hintergrund (`#f5f4fb`). Karten in Weiß mit 16 px Rundung, sehr weicher Schatten.
- **Akzentfarbe des Produkts:** Violett-Verlauf `#8b5cf6` → `#6d28d9` (Knopf „Compose“, Fokus, Auswahl). Weiche Hintergründe in `#ede9fe`. Text dunkel `#1e1b3a`, gedämpft `#6b6890`.
- **Markenfarbe der Organisation** (`org.primary_color`): nur in **organisationsbezogenen** Elementen, nicht im ganzen Produkt-Rahmen. Das sind die Organisationskarte in der Navigation, das Vorschaubild der Mail-Vorlage und die Einstellungen. Die Kontrastregel aus CCM1 gilt weiter.
- **Typografie:** System-Schrift (`ui-sans-serif, system-ui, "Segoe UI", Roboto`), Überschriften 600–700. Sie muss vietnamesische Diakritika sauber darstellen.
- **Logo:** In der Navigation oben `logo-dark.svg`, auf hellen Flächen und der Anmeldeseite `logo-light.svg`. `app-icon.png` dient für PWA und Apple-Touch, `og-image.png` als OG-Bild, `favicon.ico` als Favicon.

## 2. Elemente des Entwurfs und wie sie umgesetzt werden

**Keine erfundenen Daten.** Die Namen, Mails und Zahlen im Entwurf sind nur Beispiele. Gezeigt wird nur, was die API liefert.

| Element im Entwurf | Umsetzung jetzt |
|---|---|
| Inbox mit Zähler | nur wenn `features.inbox.enabled` (Auftrag 4.5). Der Zähler kommt aus der Liste (`unread`). Sonst wird der Punkt ausgeblendet. |
| Sent, Drafts (Zähler) | wie Auftrag 4.3. Der Drafts-Zähler zählt die geladenen Entwürfe; „99+“ ab 100 |
| Scheduled | **ausblenden**, das Planen von Versand kommt später |
| Templates | gesperrt anzeigen (Schloss), Grund aus `features.templates` |
| Contacts | wie Auftrag 4.4 |
| Campaigns, Automation | gesperrt anzeigen (Schloss), Tooltip „Coming soon“ |
| Statistics | gesperrt anzeigen (Schloss). Die Zustellqualität steht vorerst unter Settings → Usage. |
| Organisationskarte mit Umschalter | Logo und `org.display_name`. Der Umschalter erscheint nur bei mehreren `memberships`. Die Unterzeile bleibt weg, die API liefert keinen Untertitel. |
| Usage-Kasten | aus `GET /api/org/usage`: `month.sent / month.cap`. Der Titel heißt „Usage (<Monat>)“, der Monat kommt über `Intl` in der aktiven Sprache. |
| Suche oben (Ctrl K) | vorerst nur **Suche in der aktuellen Liste** (`q` an den jeweiligen Endpunkt). Platzhalter „Search…“. Kein globaler Befehlsdialog. |
| Glocke (Benachrichtigungen) | **ausblenden** |
| Hilfe-Symbol | Link auf `/help`, eine statische Seite mit kurzen Erklärungen zu Versandarten, Klassifizierung, Import und Limits (Texte in `en.json`) |
| Sprachwahl EN | wie Auftrag 3: sichtbar erst, wenn `vi.json` mindestens 95 % befüllt ist. Bis dahin wird nur „EN“ ohne Menü gezeigt. |
| Benutzer oben rechts | Initialen-Avatar aus `display_name` (kein Foto), darunter `org.display_name` |
| Stern, Ordner, Tags, Papierkorb in der Mail-Ansicht | **vorerst ausblenden**. Archiv und Spam laufen über das Menü (⋮), wenn der Posteingang aktiv ist. |
| Antworten und Weiterleiten | wie Auftrag 4.5 (nur mit Posteingang) |
| Bilder in empfangenen Mails | nur im Sandbox-iframe. Externe Bilder sind blockiert, bis die Nutzerin sie freigibt (Auftrag 4.5). |

## 3. Leere Zustände

- Jede Liste hat einen freundlichen leeren Zustand mit Linien-Illustration (lucide-Icon groß, gedämpft) und **einer** passenden Aktion. Beispiel für Sent: „No emails sent yet“ mit dem Knopf „Compose“.
- Ist der Posteingang gesperrt, startet die Anwendung in **Sent**. Dort steht oben ein ruhiger Hinweis: „Replies currently arrive in your existing mailbox. The RyhCC Mail inbox is coming soon.“
