---
doc_key: subprocessors
version: 0.1.0
language: en
status: draft
title: "Sub-processors – RyhCC Mail"
valid_from: null
replaces: null
review_required: true
---

> **DRAFT – subject to legal review, not in force.**
> English convenience translation of the German reference version (`docs/legal/de/subprocessors.md`). In case of discrepancies the German version prevails [OPEN: precedence clause to be reviewed].
> Working draft, not legal advice. Annex 3 to the DPA. Detailed derivation with references:
> `docs/legal/UNTERAUFTRAGSVERARBEITER.md`.

## 1. Explanation

Listed are service providers that process or may process personal data of customers on behalf of Keyperion Germany GmbH.
Status: **active** = used for customer data; **conditional** = only if the customer activates the function;
**planned** = connected or planned, currently not active.

## 2. List

| No. | Service provider | Purpose | Data categories | Location | Transfer basis | Status |
|---|---|---|---|---|---|---|
| 1 | [TO BE CONFIRMED: Hetzner (exact company name)] | Hosting of the server ryh-ccmail-01 (database, application, backups), server backups | all customer data | [TO BE CONFIRMED: data centre, EU] | within the EU/EEA [TO BE CONFIRMED] | active |
| 2 | Resend [OPEN: exact company name, presumably Resend, Inc., USA] | Sending of outgoing emails, delivery and complaint events (webhook), optionally retrieval of incoming emails | Recipient address, sender, subject, content, attachments, delivery status | Registered office USA; sending domain set up in EU region | [OPEN: confirm EU-US DPF certification or SCC Module 3; conclude DPA] | active (currently test recipients only) |
| 3 | Anthropic PBC, USA | AI assistance (writing, reply suggestion, summarising, translating, etc.) upon user action | Task text, where applicable released mail content, redacted; no identifiers | USA | [OPEN: DPA, DPF/SCC, Zero Data Retention] | conditional (off by default; globally deactivated) |
| 4 | [TO BE CONFIRMED: Hetzner Storage Box (exact company name)] | external encrypted backup copy | encrypted database backup | [TO BE CONFIRMED] | within the EU [TO BE CONFIRMED] | planned |
| 5 | [OPEN: provider of the own mail server] | Mailboxes, webmail, IMAP/SMTP (Mailcow) | Mailbox content | [OPEN] | [OPEN] | planned (not in operation) |

## 3. Not sub-processors (for clarification)

| Service | Reason |
|---|---|
| Ryh Identity (identity.beryh.com) | own sign-in service of the Operator (Zitadel, server ryh-identity-01). [TO BE CONFIRMED: hosting provider of this server – would possibly be a further sub-processor for user data.] |
| HeyData GmbH | external data protection officer, not a processor |
| Tailscale | private administration network (end-to-end encrypted); processes device and connection metadata, no customer data in plain text. [OPEN: legal classification] |
| Public DNS resolvers (1.1.1.1, 9.9.9.9, 8.8.8.8) | Checking DNS records of customer domains; domain names only |
| GitHub, Lovable | Source code, tests with synthetic data, user interface build; no customer data |
| ClamAV (local) | Virus scanning on the Operator's own server; only signature updates from the internet |
| Zoho (of the customer) | Email service of the customer for its main domain; engaged by the customer itself |
| RyhPay | Billing service; connection prepared, without external calls; no contact data |

## 4. Changes

Changes are announced in accordance with Clause 6 of the DPA. Each change to this list constitutes a new version.
