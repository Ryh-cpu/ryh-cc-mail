---
doc_key: retention
version: 1.0.0
language: en
status: published
title: "Retention and Deletion Concept – RyhCC Mail"
valid_from: 2026-12-16
replaces: null
review_required: false
---

This English version is a translation of the German version; in case of discrepancies the German version prevails.

## 1. Principles

1. Data is stored only for as long as is necessary for the purpose or statutory obligations.
2. As controller, the customer determines the retention of its content via the organisation's retention policy.
3. A legal hold of the organisation prevents any final deletion in the database until it is lifted.
4. The security log (hash chain) is never modified by retention runs.

## 2. Automatic periods of the platform

| Data | Period | Mechanism |
|---|---|---|
| Sessions | at most 12 hours from sign-in (can be set shorter per organisation); deleted after expiry or 2 hours of inactivity | Worker clean-up |
| Sign-in transactions (OIDC) | until expiry | Worker clean-up |
| Raw import data | until the import's expiry time, emptied thereafter | Worker clean-up |
| Unused draft attachments | 7 days | Worker clean-up |
| Trash (conversations, own messages) | 1–90 days as set by the organisation (default 30), then finally deleted | Worker per organisation |
| Sent messages upon final deletion | at the earliest 7 days after last sending; content, address lists, attachments deleted; pseudonymous operational data (sending job, delivery event) remain | Database function |
| Consent tokens (double opt-in) | 90 days after use or expiry | Worker |
| System emails (e.g. confirmation emails) | 180 days after completion | Worker |
| Raw events of recipient-level tracking | 90 days; aggregated counters remain | Worker |
| Registrations (currently closed) | personal details deleted after confirmation, entries after 30 days | Worker |
| AI inputs and outputs | are not stored; only counters (calls, tokens) per month | – |
| Database backups (encrypted) | daily: 14 days; before updates: 30 days | automated backup; currently stored on the same server, an external backup target is not yet in place |

## 3. Retention policy of the organisation

| Setting | Effect |
|---|---|
| `mail_years` (number of years set by the organisation) | Age from which conversations are archived or deleted |
| `campaign_years` (number of years set by the organisation) | Age from which content of sent campaigns is emptied (name, figures, proof of sending remain) |
| `delete_after` | `never` (default), `archive` or `delete` (trash, then final deletion after the trash period) |
| `legal_hold` | no final deletion |

The policy runs at most once every 20 hours per organisation; a dry run shows the effect in advance. Only the owner
may change it.

## 4. Deletion at the request of data subjects

"Forget contact" deletes the contact including consents, groups and tokens, replaces the address in the sending history
and in address lists with a pseudonym, deletes raw tracking data of the recipient and cancels sending jobs not yet dispatched.
Content (subject/text) of messages already sent remains unchanged.

## 5. Permanently stored data

| Data | Currently | Justification |
|---|---|---|
| Suppression list (hash) | unlimited | necessary to permanently observe unsubscribes, bounces and complaints |
| Security log | currently unlimited | accountability and security of processing (Art. 5(2), Art. 32 GDPR) |
| Proof of consent | as long as the contact exists; deleted with the contact | proof of consent |
| Support requests | no automatic deletion; deleted on request | processing of the request |
| Billing data, invoices | statutory retention periods under HGB/AO (up to 10 years) | retention under commercial and tax law |
| Pseudonymous sending and delivery data | unlimited | Abuse prevention, emergency brake, limits |

## 6. End of contract

After the end of the contract the organisation is terminated (status `ended`, sending blocked, sessions and invitations ended). The
final deletion of the data is a separate, documented Operator step 30 days after the end of the contract.
