# Lovable-Auftrag CCM2 – Übersicht (Vollausbau RyhCC Mail)

Dieser Auftrag baut auf CCM1 auf (bestehende Oberfläche im Repo). Alle Regeln aus CCM1 gelten weiter:
kein Supabase, keine externen Dienste, nur relative Aufrufe auf `/api/...`, Header `X-CCM-Request: 1` bei schreibenden Aufrufen,
Fehlerformat `{"error": "<code>", "details": {...}}`, Listen mit `items` + `next_cursor`, keine Geheimnisse im Frontend,
E-Mail-Inhalte nur im sandboxed iframe (`sandbox=""`) mit eigener CSP.

## Reihenfolge der Teilaufträge
1. **ccm2-01 Sprachen und Geräte** (dieses Dokument, unten) – zuerst, weil alle weiteren Texte drei Sprachen brauchen.
2. **ccm2-postfach.md** – Papierkorb, Ordner, Weiterleiten, Allen antworten, Signaturen, Vorlagen, Suche, Sammelaktionen.
3. **ccm2-kontakte-einwilligung.md** – Gruppen, Export, Einwilligungen, Sperrliste, Betroffenenrechte.
4. **ccm2-organisation.md** – Einstellungen, Mitglieder, Einladungen, Rollen, Kontingent, Sitzungen, Datenexport.
5. **ccm2-kampagnen.md** – Geplanter Versand, Newsletter/Kampagnen, Statistik.

Jeder Teilauftrag ist eigenständig umsetzbar. Funktionen, die das Backend für einen Mandanten noch nicht freigibt,
erkennt die Oberfläche an den jeweiligen `.../features`-Endpunkten bzw. `GET /api/me` und zeigt dann einen ruhigen
Gesperrt-Zustand mit Erklärung (kein Fehler, kein leerer Bildschirm).

## ccm2-01 Sprachen und Geräte

### Sprachen: Englisch, Deutsch, Vietnamesisch (alle vollständig)
- Im Repo liegen fertige Übersetzungen der CCM1-Texte: `docs/lovable/i18n/de.json` und `docs/lovable/i18n/vi.json`
  (gleiche Schlüssel wie `src/i18n/en.json`). Übernehmen nach `src/i18n/de.json` / `src/i18n/vi.json`.
- `de` in i18next registrieren; Sprachumschalter in Kopfzeile und Anmeldeseite: English / Deutsch / Tiếng Việt
  (neuer Schlüssel `auth.german` = "Deutsch" in allen drei Dateien).
- Gespeicherte Sprache: `PATCH /api/me/preferences {"locale": "en"|"de"|"vi"}` (Backend akzeptiert `de` ab Organisationsmodul;
  bis dahin bei 422 lokal in `localStorage` merken und keinen Fehler zeigen).
- Jeder neue Text aus CCM2 kommt in alle drei Dateien. Keine fest eingebauten Texte. Datums-/Zahlformate über `Intl` mit der aktiven Sprache;
  Zeitzone der Organisation (`org.timezone`, Standard `Asia/Ho_Chi_Minh`) für geplante Zeiten.
- Vietnamesisch: Schrift mit vollständigen Diakritika (Inter deckt das ab), keine Großschreibung per CSS bei vietnamesischen Texten.

### Geräte: Smartphone, Tablet, Desktop
- Breakpoints: < 768 px Smartphone (Bottom-Navigation wie heute), 768–1199 px Tablet (einklappbare Seitenleiste als Icon-Leiste,
  Listen und Detail nebeneinander nur im Querformat), ≥ 1200 px Desktop (Seitenleiste fest, Postfach dreispaltig: Ordner | Liste | Lesebereich).
- Touch-Ziele mindestens 44 px, Sammelaktionen auf Touch per langem Druck bzw. Auswahlmodus.
- Editor (TipTap) auf dem Smartphone mit reduzierter, scrollbarer Werkzeugleiste.
- Prüfen in 375×812, 768×1024, 1024×768, 1440×900.

## Gemeinsame Fehlercodes (Ergänzung zu CCM1)
`marketing_locked` (403, Newsletter für die Organisation noch nicht freigeschaltet), `quota_exceeded` (429/403, Tarifgrenze),
`limit_reached` (429, Tages-/Monatsgrenze), `not_found` (404), `forbidden` (403), `conflict`/`version_conflict` (409), `invalid` (422 mit `details.fields`).
Jeder Code hat einen übersetzten, freundlichen Text; unbekannte Codes → allgemeiner Text mit Wiederholen-Schaltfläche.
