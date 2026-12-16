---
doc_key: sla
version: 1.0.0
language: en
status: published
title: "Service Description and Target Values – RyhCC Mail"
valid_from: 2026-12-16
replaces: null
review_required: false
---

This English version is a translation of the German version; in case of discrepancies the German version prevails.
**All target values are aimed for and not guaranteed.** A guaranteed availability will only be agreed once it is substantiated
by measurement.

## 1. Scope of services

Provision of the RyhCC Mail platform at https://ccmail.beryh.com (user interface, API, background processing,
public pages for unsubscribe, consent, forms, preference centre, archive) for the customer on the booked plan.

## 2. Operating environment

One server at Hetzner Online GmbH in the Nuremberg data centre (Germany) with database, application, worker and the sign-in
service Ryh Identity; email sending via Resend. The platform is currently not designed redundantly across multiple locations.

## 3. Availability

3.1 Availability target: no availability is guaranteed; no percentage value is agreed.

3.2 Dependencies outside the Operator's control (sending service provider, internet, recipient mail servers) are not part of the
target.

## 4. Maintenance

Updates are applied after automated tests; a backup is made before every database change. The aim is short
interruptions outside the customer's main business hours; time zone of the organisation (default
Asia/Ho_Chi_Minh). Planned longer maintenance is announced as a system message.

## 5. Backup and restore

| Metric | Target value (aimed for) | Basis |
|---|---|---|
| Database backup interval | daily and before every update | automated, encrypted backup |
| Data loss in the event of an incident (RPO) | up to 24 hours | daily backup |
| Recovery time (RTO) | no target value agreed | weekly automatic restore test demonstrates feasibility, not duration |
| Retention of backups | 14 days (daily), 30 days (before updates) | automated backup |
| Storage location of backups | currently the same server; an external backup target is not yet in place | – |

## 6. Support

| Topic | Target value (aimed for) |
|---|---|
| Channel | Support function in the platform; email support@ryh.de; telephone +49 69 94323281; help centre https://help.ryh.de |
| Acknowledgement of receipt | 1 business day |
| Resolution target | 3 business days |

## 7. Incident communication

Disruptions and maintenance are displayed as a system message in the platform; in the event of personal data breaches Clause 8 of the DPA applies.

## 8. No service credits

As long as no availability is guaranteed, there are no service credits. Statutory rights remain unaffected.
Deviating commitments only in special terms (`special_terms`).
