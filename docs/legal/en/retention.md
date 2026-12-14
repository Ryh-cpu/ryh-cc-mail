---
doc_key: retention
version: 0.1.0
language: en
status: draft
title: "Retention and Deletion Concept – RyhCC Mail"
valid_from: null
replaces: null
review_required: true
---

> **DRAFT – subject to legal review, not in force.**
> English convenience translation of the German reference version (`docs/legal/de/retention.md`). In case of discrepancies the German version prevails [OPEN: precedence clause to be reviewed].
> Working draft, not legal advice. Periods and mechanisms are derived from the code (references in
> `docs/legal/ARCHITEKTUR-ABGLEICH.md`). Where no period is implemented, [OPEN] is stated.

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
| Trash (conversations, own messages) | {{retention_trash_days}} days (1–90, default 30), then finally deleted | Worker per organisation |
| Sent messages upon final deletion | at the earliest 7 days after last sending; content, address lists, attachments deleted; pseudonymous operational data (sending job, delivery event) remain | Database function |
| Consent tokens (double opt-in) | 90 days after use or expiry | Worker |
| System emails (e.g. confirmation emails) | 180 days after completion | Worker |
| Raw events of recipient-level tracking | 90 days; aggregated counters remain | Worker |
| Registrations (currently closed) | personal details deleted after confirmation, entries after 30 days | Worker |
| AI inputs and outputs | are not stored; only counters (calls, tokens) per month | – |
| Database backups | daily: 14 days; before updates: 30 days | Backup script |

## 3. Retention policy of the organisation

| Setting | Effect |
|---|---|
| `mail_years` ({{retention_mail_years}}) | Age from which conversations are archived or deleted |
| `campaign_years` ({{retention_campaign_years}}) | Age from which content of sent campaigns is emptied (name, figures, proof of sending remain) |
| `delete_after` | `never` (default), `archive` or `delete` (trash, then final deletion after the trash period) |
| `legal_hold` | no final deletion |

The policy runs at most once every 20 hours per organisation; a dry run shows the effect in advance. Only the owner
may change it.

## 4. Deletion at the request of data subjects

"Forget contact" deletes the contact including consents, groups and tokens, replaces the address in the sending history
and in address lists with a pseudonym, deletes raw tracking data of the recipient and cancels sending jobs not yet dispatched.
Content (subject/text) of messages already sent remains unchanged. [OPEN: Review whether content of sent messages
that names the person must additionally be deleted.]

## 5. Permanently stored data (justification required)

| Data | Currently | Justification / open |
|---|---|---|
| Suppression list (hash) | unlimited | necessary to permanently observe unsubscribes, bounces and complaints. [OPEN: confirm period and legal basis] |
| Security log | unlimited; setting `audit_retention_days` (365–3650) stored, but not yet effective | [OPEN: define period and implement technically without breaking the hash chain] |
| Proof of consent | as long as the contact exists; deleted with the contact | [OPEN: evidence may be required for longer after withdrawal/deletion (burden of proof, Decree 91/2020: at least 1 year)] |
| Support requests | no automatic deletion | [OPEN: period] |
| Billing data, invoices | no automatic deletion | retention under commercial and tax law [OPEN: confirm periods under HGB/AO] |
| Pseudonymous sending and delivery data | unlimited | Abuse prevention, emergency brake, limits [OPEN: period] |

## 6. End of contract

After the end of the contract the organisation is terminated (status `ended`, sending blocked, sessions and invitations ended). The
final deletion of the data is a separate, documented Operator step after {{post_contract_deletion_days}} days.
[OPEN: define period; a technical procedure for the complete deletion of an organisation is not implemented as a
function in the repository.]
