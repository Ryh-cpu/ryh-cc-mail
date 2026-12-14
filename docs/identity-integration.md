# RyhCC Mail an Ryh Identity (Zitadel v4) anbinden

Ryh Identity läuft unter `https://identity.beryh.com` (Zitadel v4). RyhCC Mail ist ein vertraulicher OIDC-Client
(Backend-for-Frontend): Der Browser sieht nie ein Token, der Server hält die Sitzung im Cookie `__Host-ccm`.

Grundsätze (verbindlich):
- Benutzer werden **nur** über `(issuer, subject)` zugeordnet, nie über die E-Mail.
- Mitgliedschaften entstehen nur durch den Betreiber (`deploy/ops/member.sh`, `deploy/ops/invite.sh`) oder durch eine
  **Einladung** einer berechtigten Person (owner/admin). Selbstregistrierung gibt es nicht.
- RyhCC Mail braucht für den Betrieb **kein** Admin-Token von Zitadel. Das Admin-PAT wird nur einmalig auf
  `ryh-identity-01` von `deploy/identity/setup-zitadel.py` benutzt und verlässt den Server nicht.

## 1. Einrichtung in Zitadel (einmalig, auf ryh-identity-01)

`deploy/identity/setup-zitadel.py` legt nur neue Objekte an, ist wiederholbar und zeigt ohne `--apply` nur eine Vorschau.

```bash
python3 setup-zitadel.py --customer-org SheSlays            # Vorschau
python3 setup-zitadel.py --customer-org SheSlays --apply    # ausführen
```

| Schritt | Was entsteht | Hinweise |
|---|---|---|
| 1. Projekt | „RyhCC Mail“ in der Organisation BeRyh, `projectRoleAssertion`, `projectRoleCheck`, `hasProjectCheck` | Rollenprüfung an: nur Benutzer mit einer Projektrolle bzw. aus einer berechtigten Organisation können sich anmelden |
| 2. Rollen | `owner`, `admin`, `sender`, `viewer` | Gleiche Schlüssel wie in `ccm.role_permissions` |
| 3. App | `ryhcc-mail-web`: Web, Authorization Code + PKCE, Client-Secret Basic, Redirect `https://ccmail.beryh.com/auth/callback`, Post-Logout `https://ccmail.beryh.com/`, `idTokenRoleAssertion`, `idTokenUserinfoAssertion` | Client-ID/Secret nur in `/root/ryhccmail-oidc.secret` (0600) → mit `deploy/set-secret.sh` nach `/opt/ryh-ccmail/.env` (`CCM_OIDC_CLIENT_ID`, `CCM_OIDC_CLIENT_SECRET`) |
| 4. Kundenorganisation | z. B. „SheSlays“ | Die ausgegebene ID ist `identity_org_id` für `deploy/ops/provision-org.sh` |
| 5. Projektfreigabe (Org Grant) | Projekt mit allen vier Rollen an die Kundenorganisation freigegeben | Erst dadurch können Konten dieser Organisation das Projekt nutzen |
| 6. Login-Richtlinie je Kundenorganisation | MFA-Pflicht (`forceMfa`), TOTP/U2F, Passkey als Mehrfaktor, **keine** Selbstregistrierung | MFA wird bei Zitadel erzwungen; RyhCC Mail prüft MFA nicht selbst |

Umgebungsvariablen in `/opt/ryh-ccmail/.env`:
`CCM_OIDC_ISSUER=https://identity.beryh.com`, `CCM_OIDC_CLIENT_ID`, `CCM_OIDC_CLIENT_SECRET`,
`CCM_OIDC_REDIRECT=https://ccmail.beryh.com/auth/callback`, `CCM_PUBLIC_URL=https://ccmail.beryh.com`.
Optional: `CCM_ZITADEL_ROLE_MAPPING=0` (Standard, siehe Abschnitt 6).

## 2. Organisation in RyhCC Mail anlegen

```bash
bash deploy/ops/provision-org.sh <org_id> "<Name>" "<Anzeigename>" <from_name> <from_email> <reply_to> <en|de|vi> <identity_org_id>
bash deploy/ops/plan.sh assign <org_id> pilot
bash deploy/ops/invite.sh <org_id> <email-der-ersten-person> owner      # gibt den Einladungslink aus
```

Ist `identity_org_id` gesetzt, können Einladungen dieser Organisation nur von Konten **dieser** Zitadel-Organisation
angenommen werden (Anspruch `urn:zitadel:iam:user:resourceowner:id`). Ohne `identity_org_id` reicht die bestätigte
E-Mail-Adresse (z. B. für Personen mit bestehendem BeRyh-Konto).

Alternativ (ohne Einladung): Konto in Zitadel anlegen und `deploy/ops/member.sh <org_id> <zitadel_user_id> <rolle>`.

## 3. Anmeldung (Ansprüche, die RyhCC Mail nutzt)

Scope: `openid email profile urn:zitadel:iam:user:resourceowner` (`core/ccm/oidc.py`). Das ID-Token wird über JWKS
geprüft (Signatur, `iss`, `aud`, `exp`, `nonce`, `azp`).

| Anspruch | Verwendung |
|---|---|
| `iss`, `sub` | Zuordnung des Benutzers (`ccm.users.identity_issuer/identity_subject`) – ausschließlich |
| `email`, `email_verified` | Anzeige; bei Einladungen muss `email_verified = true` und `email` gleich der eingeladenen Adresse sein. `email_verified = false` verhindert jede Anmeldung |
| `name` / `preferred_username` | Anzeigename |
| `urn:zitadel:iam:user:resourceowner:id` | Zitadel-Organisation des Kontos: Vorauswahl der Organisation bei mehreren Mitgliedschaften; Bedingung bei Einladungen, wenn `orgs.identity_org_id` gesetzt ist |
| `urn:zitadel:iam:org:project:roles` (und `…:project:<id>:roles`) | nur bei eingeschalteter Rollenabbildung (Abschnitt 6) |

Hilfsfunktionen ohne Adminrechte: `core/ccm/identity.py` (`parse_claims`, `invite_reject_reason`, `map_project_roles`,
`userinfo`). Tests mocken HTTP (`httpx.MockTransport`); es gibt keine echte Verbindung zu Zitadel in Tests.

## 4. Einladungen

1. owner/admin lädt ein (`POST /api/org/invitations` oder `deploy/ops/invite.sh`). Gespeichert wird nur der SHA-256
   des Tokens; der Link wird einmal angezeigt und von der einladenden Person geteilt:
   `https://ccmail.beryh.com/auth/login?invite=<token>` (bzw. Landeseite `/invite/<token>`). Gültig 7 Tage, einmal nutzbar.
   Kontingent: aktive Mitglieder + offene Einladungen ≤ `plans.max_members`.
2. `/auth/login?invite=<token>` merkt sich den Hash im Anmeldevorgang (`ccm.login_flows.invite_hash`) und leitet zu
   Zitadel. Die Person meldet sich an (oder legt dort ihr Konto an, wenn die Kundenorganisation das per Zitadel-Einladung
   vorsieht – Selbstregistrierung bleibt aus).
3. `/auth/callback` ruft `ccm.login_complete_v2(...)` auf. Die Datenbank bindet die Identität, wenn
   - die Einladung offen und nicht abgelaufen ist,
   - `email_verified = true` und die E-Mail (ohne Groß/Klein) der eingeladenen entspricht,
   - bei gesetztem `orgs.identity_org_id` der Anspruch `urn:zitadel:iam:user:resourceowner:id` gleich ist,
   - die Mitgliederzahl des Tarifs nicht überschritten ist.
   Dann entsteht der Benutzer (falls neu) und die Mitgliedschaft mit der eingeladenen Rolle; die Sitzung beginnt in der
   einladenden Organisation. Jede Annahme und Ablehnung wird protokolliert (ohne Adressen).
4. Passt etwas nicht, landet die Person auf `/invite/<token>?error=<code>`. Hat sie keine Mitgliedschaft, setzt der
   Server für 15 Minuten eine ausstehende Identität (`__Host-ccm-pending`); nach Abmelden/Neuanmelden mit dem richtigen
   Konto oder für `POST /api/invitations/{token}/accept`.

**Einbindung in `core/ccm/app.py` (Integrator):** `git apply docs/patches/app-invite.patch`. Der Patch ändert nur
`/auth/login` (Parameter `invite`, `ccm.login_begin_v2`), `/auth/callback` (`ccm.login_take_v2`,
`ccm.login_complete_v2` mit `email_verified` und Resource-Owner, Cookie `__Host-ccm-pending`, Rücksprung zur
Landeseite) sowie die Sprachprüfung (`de`) in `PATCH /api/me/preferences` und `PATCH /api/org`. Nach dem Einspielen läuft
`test_auth_flow_with_invite_after_patch` mit (vorher übersprungen).

## 5. Abmelden und Sitzungen

- `POST /auth/logout` beendet die Sitzung in RyhCC Mail und liefert `logout_url` (Zitadel `end_session` mit
  `post_logout_redirect_uri = https://ccmail.beryh.com/`). Die Oberfläche leitet dorthin weiter, damit auch die
  Zitadel-Sitzung endet.
- Sitzungen: 12 h, Leerlauf 2 h. Eigene Sitzungen: `GET /api/me/sessions`, einzeln oder „alle anderen“ beenden.
  owner/admin beenden Sitzungen eines Mitglieds; Deaktivieren und Entfernen beenden sie automatisch.
- Konto in Zitadel gesperrt/gelöscht: neue Anmeldung scheitert dort; bestehende Sitzungen laufen höchstens bis
  Leerlauf/Ablauf. Sofort beenden: Mitglied in RyhCC Mail deaktivieren.

## 6. Rollenabbildung aus Zitadel (später, standardmäßig aus)

Heute gilt: Die Rolle in RyhCC Mail steht in `ccm.memberships` (Einladung, Betreiber, owner/admin). Die Projektrollen
in Zitadel dienen nur der Zugangsprüfung (`projectRoleCheck`).

`core/ccm/identity.py:map_project_roles(claims, org_identity_id)` liefert die höchste ccm-Rolle, die Zitadel dem Konto
**für genau diese Zitadel-Organisation** gewährt (`owner > admin > sender > viewer`); Grants an fremde Organisationen
zählen nicht. Die Funktion ist aus, solange `CCM_ZITADEL_ROLE_MAPPING` nicht `1` ist.

Wenn der Betreiber sie einschaltet, ändert sich:
1. Scope um `urn:zitadel:iam:org:project:roles` ergänzen (bzw. Projekt-Einstellung „Rollen im Token“ ist durch
   `projectRoleAssertion`/`idTokenRoleAssertion` bereits aktiv).
2. Im Callback nach erfolgreicher Anmeldung: Ergebnis von `map_project_roles` mit der Mitgliedschaft vergleichen und
   nur über eine eigene SECURITY-DEFINER-Funktion setzen (Regel „letzter owner“ bleibt; Rolle nur für Organisationen
   mit `identity_org_id`). Der Patch dafür ist **nicht** Teil dieses Strangs.
3. Rollen werden dann in Zitadel gepflegt (Benutzer-Grants), die Rollenänderung in RyhCC Mail wird für diese
   Organisationen zur Anzeige; Einladungen bleiben für den Erstzugang.
4. Protokoll: jede abweichende Rolle als `member.role_synced` (alt/neu), ohne Adressen.

## 7. Prüfliste vor dem Livegang

- [ ] `setup-zitadel.py --apply` gelaufen, Secret per `set-secret.sh` übernommen, `/auth/login` leitet zu identity.beryh.com
- [ ] Kundenorganisation hat MFA-Pflicht und keine Selbstregistrierung
- [ ] `provision-org.sh` mit `identity_org_id`, Tarif zugewiesen (`plan.sh assign`)
- [ ] Patch `docs/patches/app-invite.patch` eingespielt, Tests grün (`deploy/test.sh`)
- [ ] erster owner über `invite.sh` eingeladen und angemeldet; Protokoll zeigt `invite.accepted`
- [ ] Abmelden führt über `logout_url` zurück auf `https://ccmail.beryh.com/`
