# CCM12 – Zwei Korrekturen aus der Abnahme (16.12.2026)

1. **Hinweis „Antworten kommen derzeit in Ihrem bestehenden Postfach an …“ im dunklen Modus unlesbar.**
   `src/components/mail/messages.tsx` (Zeile ~87, `<div className="notice">`): Im Dark Mode ist der Kasten weiß und die Schrift
   fast weiß. Bitte `.notice` für den Dark Mode mit dunklem Hintergrund (z. B. wie `.calm-hint`: `var(--brand-soft)`,
   Text `var(--foreground)`) gestalten; Kontrast mindestens 4,5:1 in hell und dunkel. Alle Stellen mit `.notice` prüfen.

2. **Sprachwahl „Deutsch“ wird nicht im Konto gespeichert.**
   `src/components/mail/shell.tsx` (Sprachauswahl, ~Zeile 390): `PATCH /api/me/preferences` wird nur für `en` und `vi`
   gesendet. Die API akzeptiert `de` ebenfalls. Bitte für alle drei Sprachen speichern
   (`if (me && ["en","de","vi"].includes(next))`). Gleiches in der öffentlichen Sprachauswahl prüfen, falls dort gespeichert wird.

Keine Vertragsänderung nötig.
