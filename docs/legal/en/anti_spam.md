---
doc_key: anti_spam
version: 0.1.0
language: en
status: draft
title: "Anti-Spam Policy – RyhCC Mail"
valid_from: null
replaces: null
review_required: true
---

> **DRAFT – subject to legal review, not in force.**
> English convenience translation of the German reference version (`docs/legal/de/anti_spam.md`). In case of discrepancies the German version prevails [OPEN: precedence clause to be reviewed].
> Working draft, not legal advice; does not replace review by a lawyer. Country notes are summaries, not a
> complete account (sources in `docs/legal/QUELLEN.md`).

## 1. Principle

The customer sends advertising emails (newsletters, campaigns, promotional automations) only to recipients who have previously given express
consent or for whom a statutory exception demonstrably applies. For newsletters, the platform technically
requires consent to have been given; the legal responsibility remains with the customer.

## 2. Consent and evidence

2.1 The recommended procedure is double opt-in: the platform sends a confirmation email; consent is deemed given only after
express confirmation on the confirmation page (click, not merely opening the link).

2.2 For each consent the following are stored: time, method (`double_opt_in`, `form`, `imported_evidence`), version of the
consent text, truncated IP address and evidence. The most recent entry per contact is authoritative.

2.3 Manually recorded or imported consents (`form`, `imported_evidence`) are only permissible if the customer holds
reliable evidence (e.g. signed form, log of the previous system) and states where it can be found.
After an unsubscribe, consent can only be restored by a new double opt-in by the person.

2.4 If the address of a contact changes, the consent is deemed withdrawn.

## 3. Mandatory information in every advertising email

1. Identifiable sender and complete legal notice of the customer (company name and address; without these details no
   campaign starts).
2. Visible unsubscribe link in the language of the message (en/de/vi) and `List-Unsubscribe` header with one-click (RFC 8058).
3. No misleading subject, no concealed headers.

## 4. Unsubscribe and suppression list

Unsubscribes take effect immediately and permanently; they are stored as a hash value and survive the deletion of the contact. Hard
bounces and complaints block the address; they cannot be unblocked.

## 5. List hygiene and thresholds

1. No purchased or third-party lists (see `aup`).
2. Warning thresholds: bounce rate 2 % (critical 4 %), complaint rate 0.05 % (critical 0.08 %).
3. Automatic emergency brake: if the bounce rate of the last 7 days reaches 4 % or the complaint rate 0.08 % (from 50 emails
   sent), the organisation's sending is suspended until the Operator releases it again.
4. New organisations start with warm-up stages (starting at 150 emails per day).

## 6. Country notes (summary)

| Law | Core obligations | Implementation in the platform |
|---|---|---|
| Germany – § 7 UWG | prior express consent, also B2B; exception for existing customers only if all requirements of § 7(3) UWG are met (notice at collection and in every email) | consent mandatory; an existing-customer exception is technically **not** provided |
| EU – GDPR / TDDDG § 25 | legal basis; consent for access to terminal equipment (e.g. tracking pixels) | tracking off by default; recipient-level only with consent |
| Vietnam – Decree 91/2020/ND-CP; PDPL Art. 28 | prior consent; label "[QC]" or "[AD]" at the beginning of the subject; at most 3 advertising emails per recipient and 24 hours, unless otherwise agreed; sender details (name, telephone, email, address, website) before the unsubscribe section; evidence for at least 1 year | [OPEN: subject labelling, frequency limit and telephone/website in the sender block are technically missing – see MARKETING-PRUEFUNG] |
| USA – CAN-SPAM | no misleading headers/subjects, identification as advertising, postal address, implement unsubscribe within 10 business days and keep it functional for 30 days | legal notice with address, immediate unsubscribe |
| Canada – CASL | express or (time-limited) implied consent, identification, unsubscribe within 10 business days | consent mandatory, immediate unsubscribe |

[OPEN: The information on Vietnam is based on secondary sources and an unofficial translation; a successor to Decree
91/2020 exists in draft form.]

## 7. Responsibility

The customer is responsible for the lawfulness of its sending. Breaches may lead to the suspension of sending and to termination
(`aup` Clause 5).
