---
doc_key: tom
version: 1.0.0
language: en
status: published
title: "Technical and Organisational Measures (TOMs) (Art. 32 GDPR) – RyhCC Mail"
valid_from: 2026-12-16
replaces: null
review_required: false
---

This English version is a translation of the German version; in case of discrepancies the German version prevails.
This document is Annex 2 to the DPA.

## 1. Scope

The measures apply to the RyhCC Mail platform (API, worker, database, virus scanning, web server, sign-in service) on a
server of Hetzner Online GmbH in the Nuremberg data centre (Germany) as well as to its operation by Keyperion Germany GmbH. Sub-processors are subject to their own
measures (Annex 3).

## 2. Confidentiality

### 2.1 Physical access control
Data centre of the hosting provider Hetzner Online GmbH in Nuremberg, Germany. Physical access control is the responsibility of
the hosting provider under its own measures.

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
- Encryption of stored secrets (provider keys, access data for migrations and mailboxes, outbox for recall/scheduled
  sending) with AES-256-GCM, bound to the data record.
- One-time tokens (invitation, double opt-in, unsubscribe, tracking) stored as HMAC or only as a hash.
- Security log append-only and secured by a SHA-256 hash chain; retention runs do not modify it.
- Inputs are validated; HTML is sanitised; strict Content Security Policy without external sources; webmail does not load
  external images.
- Attachments are scanned for viruses (local ClamAV service).
- Write API calls require a dedicated request header (CSRF protection).

## 4. Availability and resilience

- Daily encrypted database backup (AES-256 or restic), retention 14 days; backup before every update, 30 days; checksum per
  file; backup directory readable only by root.
- Weekly automatic restore test in a disposable database.
- Backups are currently stored on the same server; an external backup target is not yet in place.
- Health checks of the services, worker heartbeats, operational events without content.
- Fallback to the previous state per release (rollback), additive database migrations, tests before every deployment.
- Sending protection: daily, monthly, hourly and warm-up limits, automatic emergency brake in the event of high bounce or
  complaint rates, fair distribution between organisations.
- No availability figures are guaranteed (see `sla`). For the planned own mail server the target values
  RPO 24 h / RTO 4 h apply (not yet in operation).

## 5. Procedures for regular review

- Continuous integration on every push (tests with database, Shellcheck, configuration check, secret scanning).
- Automated tests before every deployment covering all API operations, and contract check.
- New migrations are checked in advance against a copy of the live state.
- Internal security review of the overall state with documented corrections. An external penetration test has not been
  carried out.

## 6. Privacy-friendly default settings

External sending blocked until release; marketing off; AI off at three levels (Operator, plan, owner); open/click tracking
off; registration closed; external forwarding off; external images blocked; no access logs.

## 7. Deletion

See the deletion concept (`retention`): automatic periods for sessions, tokens, draft attachments, trash, raw tracking data,
registrations; retention policy per organisation; legal hold.

## 8. Organisational measures

- Operator roles (`operator_admin`, `operator_support` and others) with separate privileges; Operator actions logged.
- Releases relating to individuals (e.g. live sending, marketing) are stored with name and time.

## 9. Not in place

- Storage media and the database at rest are not additionally encrypted (transport encryption, encrypted secrets and
  encrypted backups are in place).
- An external backup target is not yet in place.
- No certification of the Operator (ISO 27001, SOC 2 or similar).
