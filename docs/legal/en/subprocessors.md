---
doc_key: subprocessors
version: 1.0.0
language: en
status: published
title: "Sub-processors – RyhCC Mail"
valid_from: 2026-12-16
replaces: null
review_required: false
---

This English version is a translation of the German version; in case of discrepancies the German version prevails.
This list is Annex 3 to the DPA.

## 1. Explanation

Listed are service providers that process or may process personal data of customers on behalf of Keyperion Germany GmbH.
Status: **active** = used for customer data; **conditional** = only if the customer activates the function.

## 2. List

| No. | Service provider | Purpose | Data categories | Location | Transfer basis | Status |
|---|---|---|---|---|---|---|
| 1 | Hetzner Online GmbH, Industriestr. 25, 91710 Gunzenhausen, Germany | Hosting of the server (database, application, sign-in service, backups) | all customer data | Data centre Nuremberg, Germany | within the EU; no transfer to third countries | active |
| 2 | Resend, Inc., USA | Sending of outgoing emails, delivery and complaint events | Recipient address, sender, subject, content, attachments, delivery status | Sending for customer domains: EU region (Ireland); system emails (invitations, sign-in): region Japan | Resend data processing agreement including the EU Standard Contractual Clauses; for the Japan region additionally the adequacy decision of the European Commission | active |
| 3 | OpenAI Ireland Ltd., Dublin, Ireland; processing also by OpenAI, L.L.C., USA | AI assistance (writing, reply suggestion, summarising, translating, etc.) upon user action | Task text, where applicable released mail content | Ireland / USA | transfer to the USA only in accordance with Art. 44 et seq. GDPR | conditional (only if an organisation switches on AI itself; off by default; currently not active on the platform) |

The Operator's own mail server (mailboxes) is not yet in operation. This list will be supplemented as a new version before it is
put into operation.

## 3. Not sub-processors (for clarification)

| Service | Reason |
|---|---|
| Ryh Identity (auth.ccmail.beryh.com) | own sign-in service of the Operator (Zitadel), operated on the same server at Hetzner; no further sub-processor |
| HeyData GmbH | external data protection officer, not a processor |
| Tailscale | private administration network (end-to-end encrypted); processes device and connection metadata, no customer data in plain text |
| Public DNS resolvers (1.1.1.1, 9.9.9.9, 8.8.8.8) | Checking DNS records of customer domains; domain names only |
| GitHub, Lovable | Source code, tests with synthetic data, user interface build; no customer data |
| ClamAV (local) | Virus scanning on the Operator's own server; only signature updates from the internet |
| Zoho (of the customer) | Email service of the customer for its main domain; engaged by the customer itself |
| RyhPay | Billing service; connection prepared, without external calls; no contact data |

## 4. Changes

Changes are announced in accordance with Clause 6 of the DPA. Each change to this list constitutes a new version.
