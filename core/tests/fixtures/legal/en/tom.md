---
doc_key: tom
version: 0.1.0
language: en
status: draft
title: "Technical and Organisational Measures (TOMs) (Art. 32 GDPR) – RyhCC Mail"
valid_from: null
replaces: null
review_required: true
---

> **DRAFT – subject to legal review, not in force.**
> English convenience translation of the German reference version (`docs/legal/de/tom.md`). In case of discrepancies the German version prevails [OPEN: precedence clause to be reviewed].
> Working draft, not legal advice. Annex 2 to the DPA. Only what is evidenced in the repository is described (references in
> `docs/legal/ARCHITEKTUR-ABGLEICH.md`). Anything not evidenced is marked as [OPEN] or [TO BE CONFIRMED]. There are no
> certifications.

## 1. Scope

The measures apply to the RyhCC Mail platform (API, worker, database, virus scanning, web server) on the server
ryh-ccmail-01 as well as to its operation by Keyperion Germany GmbH. Sub-processors are subject to their own
measures (Annex 3).

## 2. Confidentiality

### 2.1 Physical access control
Data centre of the hosting provider. [TO BE CONFIRMED: provider, location and its physical access measures; the repository mentions
Hetzner backups of the server, but no location.]

### 2.2 System access control
- Only HTTP/HTTPS (ports 80/443) are publicly reachable; all other services only internally or on 127.0.0.1.
- Administrative access (SSH) only via the private Tailscale network; no public SSH access.
- User sign-in exclusively via Ryh Identity (OpenID Connect, authorization code with PKCE, confidential
  client); multi-factor authentication is enforced for all customer organisations.
- Operator console only for registered operators and only with MFA; every read access is logged.
- Session token: 32 bytes of randomness, stored in the database only as a SHA-256 hash; session at most 12 hours.
- Secrets are taken over via a one-time input page (input only, valid for 30 minutes) and are not displayed.

### 2.3 Data access control
- Tenant separation in the database by Row Level Security (enforced, `FORCE`) on all tenant tables; tenant derived only from
  the session.
- Separate database roles for API and worker with minimal privileges; cross-tenant functions only as reviewed
  `SECURITY DEFINER` functions with an additional tenant check (`org_guard`).
- Role and permission concept per organisation (owner, admin, sender, viewer, custom roles without privilege escalation; secured by
  database triggers).
- Automated tests verify for each functional area that foreign identifiers are not accessible.

### 2.4 Separation control
Multi-tenant data storage with RLS (see 2.3); test and development runs on disposable databases, not on
production data.

### 2.5 Pseudonymisation and data minimisation
- Suppression list only as a SHA-256 hash of organisation and address.
- "Forget contact" replaces addresses in the sending history with pseudonyms.
- IP addresses only truncated (/24, /48) in the log; for open/click tracking no IP and no user agent in the database.
- No access logs of web server and application server.
- AI: redaction of email addresses, telephone numbers, IBAN-like identifiers and long digit sequences before transmission
  (minimisation, not anonymisation).

## 3. Integrity

- Transport encryption: HTTPS with automatically managed certificates, HSTS (1 year, incl. subdomains); mail server
  and IMAP connections with TLS verification via the private network.
- Encryption of stored secrets (provider keys, outbox for recall/scheduled sending) with AES-256-GCM,
  bound to the data record.
- One-time tokens (invitation, double opt-in, unsubscribe, tracking) stored as HMAC or only as a hash.
- Log (`ccm.audit`) append-only and secured by a SHA-256 hash chain; retention runs do not modify it.
- Inputs are validated; HTML is sanitised; strict Content Security Policy without external sources; webmail does not load
  external images.
- Attachments are scanned for viruses (local ClamAV service).
- Write API calls require a dedicated request header (CSRF protection).

## 4. Availability and resilience

- Daily database backup (03:17 UTC), retention 14 days; backup before every update, 30 days; checksum per file;
  backup directory readable only by root.
- Weekly automatic restore test in a disposable database.
- External, encrypted copy (AES-256, key derivation PBKDF2) **prepared**, but only active if a target is
  configured. [TO BE CONFIRMED: external backup target active? Recommendation INBETRIEBNAHME E6: Hetzner Storage Box.]
- Additional backups of the entire server at the hosting provider. [TO BE CONFIRMED: activated, retention.]
- Health checks of the services, worker heartbeats, operational events without content.
- Fallback to the previous state per commit (rollback), additive database migrations, tests before every deployment.
- Sending protection: daily, monthly, hourly and warm-up limits, automatic emergency brake in the event of high bounce or
  complaint rates, fair distribution between organisations.
- No availability figures are guaranteed (see `sla`). For the planned own mail server the target values
  RPO 24 h / RTO 4 h apply (not yet in operation).

## 5. Procedures for regular review

- Continuous integration on every push (tests with database, Shellcheck, configuration check, secret scanning).
- Automated tests before every deployment (currently 426 tests, all 527 API operations covered) and contract check.
- New migrations are checked in advance against a copy of the live state.
- Internal security review of the overall state with documented corrections. [OPEN: external penetration test – not
  carried out.]

## 6. Privacy-friendly default settings

External sending blocked until release; marketing off; AI off at three levels (Operator, plan, owner); open/click tracking
off; registration closed; external forwarding off; external images blocked; no access logs.

## 7. Deletion

See the deletion concept (`retention`): automatic periods for sessions, tokens, draft attachments, trash, raw tracking data,
registrations; retention policy per organisation; legal hold.

## 8. Organisational measures

- Operator roles (`operator_admin`, `operator_support` and others) with separate privileges; Operator actions logged.
- Releases relating to individuals (e.g. live sending, marketing) are stored with name and time.
- [OPEN: document confidentiality undertaking, training, emergency and incident process, permission review in text
  form.]

## 9. Not guaranteed / open

- [OPEN: encryption of storage media or of the database at rest – not evidenced in the repository.]
- [OPEN: location and certifications of the data centre.]
- No certification of the Operator (ISO 27001, SOC 2 or similar).
