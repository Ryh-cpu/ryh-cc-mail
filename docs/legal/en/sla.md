---
doc_key: sla
version: 0.1.0
language: en
status: draft
title: "Service Description and Target Values – RyhCC Mail"
valid_from: null
replaces: null
review_required: true
---

> **DRAFT – subject to legal review, not in force.**
> English convenience translation of the German reference version (`docs/legal/de/sla.md`). In case of discrepancies the German version prevails [OPEN: precedence clause to be reviewed].
> Working draft, not legal advice. **All target values are aimed for and not guaranteed.** A guaranteed
> availability will only be agreed once it is substantiated by measurement.

## 1. Scope of services

Provision of the RyhCC Mail platform at https://ccmail.beryh.com (user interface, API, background processing,
public pages for unsubscribe, consent, forms, preference centre, archive) for {{org_name}} on the {{plan_name}} plan.

## 2. Operating environment

One server (ryh-ccmail-01) with database, application and worker; email sending via Resend; sign-in via Ryh Identity. The
platform is currently not designed redundantly across multiple locations. [TO BE CONFIRMED: hosting provider and location.]

## 3. Availability

3.1 Availability target: [OPEN: no value until measurement data are available. Proposal after three months of measurement.]

3.2 Dependencies outside the Operator's control (sending service provider, sign-in service in the event of failure of the server
ryh-identity-01, internet, recipient mail servers) are not part of the target.

## 4. Maintenance

Updates are applied after automated tests; a backup is made before every database change. The aim is short
interruptions outside the customer's main business hours ({{support_hours}}); time zone of the organisation (default
Asia/Ho_Chi_Minh). Planned longer maintenance is announced as a system message.

## 5. Backup and restore

| Metric | Target value (aimed for) | Basis |
|---|---|---|
| Database backup interval | daily (03:17 UTC) and before every update | Backup script |
| Data loss in the event of an incident (RPO) | up to 24 hours | daily backup |
| Recovery time (RTO) | [OPEN] | weekly restore test demonstrates feasibility, not duration |
| Retention of backups | 14 days (daily), 30 days (before updates) | Backup script |

## 6. Support

| Topic | Target value (aimed for) |
|---|---|
| Channel | Support function in the platform; email support@ryh.de ({{support_channel}}) |
| Support hours | {{support_hours}} [OPEN] |
| First response to a sending disruption | [OPEN: proposal 1 business day] |
| First response to other requests | [OPEN: proposal 3 business days] |

## 7. Incident communication

Disruptions and maintenance are displayed as a system message in the platform; in the event of personal data breaches Clause 8 of the DPA applies.

## 8. No service credits

As long as no availability is guaranteed, there are no service credits. Statutory rights remain unaffected.
Deviating commitments only in special terms (`special_terms`).
