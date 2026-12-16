# CCM15 – Abdeckungsbericht (Pflichtformat, gilt zusammen mit CCM12–CCM14)

Lege im Web-Repo `docs/api-coverage.csv` an und halte sie bei jeder Lieferung aktuell. Sie enthält **eine Zeile je
Vertragsoperation (alle 644, nicht nur die 367 aus CCM14)**. Claude prüft die Datei nach jeder Lieferung maschinell gegen
den Vertrag und den Quelltext; eine Lieferung gilt erst als abgenommen, wenn die Prüfung ohne Fehler durchläuft.

```
method,path,status,fundstelle,begruendung
GET,/api/mailbox/folders,angebunden,src/lib/mailbox.ts:42;src/routes/mail.tsx,
POST,/hooks/resend,serverintern,,
DELETE,/api/admin/orgs/{org_id},nicht_erforderlich,,Löschen nur über Betreiberprozess X, Oberfläche zeigt Hinweis
POST,/api/migration/jobs/{job_id}/oauth/start,blockiert,src/routes/migration.tsx,Server liefert oauth_not_configured (Vertrag)
```

| status | Bedeutung | Pflicht |
|---|---|---|
| `angebunden` | Ein Benutzerablauf ruft die Operation direkt auf | `fundstelle`: Datei(en) mit dem Aufruf, mit `;` getrennt |
| `indirekt` | Wird über einen gemeinsamen Helfer bzw. dynamisch zusammengesetzten Pfad aufgerufen | `fundstelle`: Datei, in der der Pfad aufgebaut wird |
| `serverintern` | Seite oder Endpunkt, den der Server selbst ausliefert oder aufruft (Abmelden, Double-Opt-in, Formulare, Tracking, Webhook, Health, Anmelde-Rückkehr) | nur für diese Pfade zulässig |
| `nicht_erforderlich` | Bewusst keine Oberfläche (z. B. Alias-Pfad, reine Integrationsschnittstelle) | `begruendung` |
| `blockiert` | Oberfläche vorhanden, Server liefert derzeit einen Sperrcode (z. B. `mail_infrastructure_pending`, `oauth_not_configured`) | `begruendung` mit Fehlercode |

Regeln:
- Kein Status ohne echten Aufruf im Code. Keine Simulation, keine Ersatzdaten, keine Mock-Antworten im Produktivbuild.
- Alias-Pfade (`…/status` neben `…/state`, `…/history` neben `…/timeline`) nur einmal anbinden, der andere ist `nicht_erforderlich`.
- Nach jedem abgeschlossenen Bereich (Reihenfolge laut Auftrag) liefern; die CSV darf dazwischen noch Zeilen mit
  vorläufigem Status enthalten, muss aber immer vollständig und gültig sein.
