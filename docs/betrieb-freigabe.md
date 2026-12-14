# RyhCC Mail – Einrichtung und Freigabe

## 1. Server ryh-ccmail-01 (Claude, sobald Server im Tailnet)
1. Docker, Firewall (nur 80/443 öffentlich, SSH nur Tailscale), unattended-upgrades.
2. `git clone` nach `/opt/ryh-ccmail/repo`, `deploy/gen-env.sh`, `deploy/deploy.sh` (Tests müssen grün sein).
3. `deploy/web-deploy.sh` (Lovable-Build), cron für `deploy/backup.sh`.

## 2. Ryh Identity (Claude, sobald neues Admin-Token auf ryh-identity-01 liegt)
1. `python3 setup-zitadel.py --customer-org SheSlays` (Vorschau), dann `--apply`.
2. Client-ID/Secret ohne Anzeige übertragen:
   `ssh root@ryh-identity-01 cat /root/ryhccmail-oidc.secret | ssh root@ryh-ccmail-01 'cat >> /opt/ryh-ccmail/.env'`,
   danach Datei auf ryh-identity-01 löschen.
3. Benutzer in der Organisation SheSlays einladen (Lars/SheSlays), Rolle im Projekt „RyhCC Mail“ vergeben,
   dann `deploy/ops/member.sh sheslays <zitadel_user_id> <rolle>`.

## 3. Resend (Lars)
1. Team „dergutachter“ (Entscheidung Lars 14.12.2026: bestehendes Team nutzen), Domain notify.sheslays.com.vn verifiziert (EU).
2. API-Schlüssel „ccmail-send-sheslays“: nur Senden, nur diese Domain → `deploy/set-sender-key.sh sheslays`.
3. Webhook `https://ccmail.beryh.com/hooks/resend` (alle email.*-Ereignisse) → `deploy/set-secret.sh RESEND_WEBHOOK_SECRET`.
4. Für den Posteingang: Schlüssel mit Lesezugriff → `deploy/set-secret.sh RESEND_RECEIVING_KEY`.

## 4. Mandant
`deploy/ops/provision-org.sh sheslays "SheSlays" "SheSlays" "SheSlays" hallo@notify.sheslays.com.vn hallo@sheslays.com.vn en <identity_org_id>`
→ `set-mode.sh sheslays domain-verified` → `set-mode.sh sheslays test-add <adresse>` → `set-mode.sh sheslays internal_only`.

## 5. Freigabe extern (`set-mode.sh sheslays live <Name>`) – nur wenn alles erfüllt ist
- [ ] AVV/DPA mit SheSlays unterschrieben; Datenschutzhinweis (VN-Datenschutzrecht geprüft)
- [ ] Domain im neuen Team verifiziert; SPF/DKIM grün; eigener DMARC-Eintrag für notify (mind. p=none mit rua)
- [ ] Alle Tests grün auf dem Server; Mandantentrennung manuell mit zwei Test-Mandanten geprüft
- [ ] Testversand an interne Adressen: Zustellung, Bounce, Statusanzeige, Anhang (Virenprüfung) geprüft
- [ ] Sicherung und Wiederherstellung einmal geprobt
- [ ] Aufwärmstufe 1 (150/Tag) aktiv, Auto-Pause geprüft
Posteingang zusätzlich: Reply-To auf hallo@notify.sheslays.com.vn umstellen (Entscheidung Lars), dann `set-mode.sh sheslays inbox-on`.
