---
doc_key: security_policy
version: 1.0.0
language: en
status: published
title: "Security Policy and Vulnerability Reporting – RyhCC Mail"
valid_from: 2026-12-16
replaces: null
review_required: false
---

This English version is a translation of the German version; in case of discrepancies the German version prevails.

## 1. Purpose

This policy describes the security principles of RyhCC Mail, the obligations of customers and the procedure for reporting
vulnerabilities. The specific measures are set out in the TOMs (`tom`).

## 2. Security principles

1. Minimal public access: HTTPS only; administration only via a private network.
2. Strong authentication: Ryh Identity with enforced multi-factor authentication; no tokens in the browser.
3. Tenant separation in the database (Row Level Security) and least privilege.
4. Encryption in transit (TLS, HSTS) and encryption of stored secrets (AES-256-GCM).
5. Traceability: tamper-protected log without content.
6. Secure default settings: sending, marketing, AI and tracking off by default.
7. Tests before every deployment, fallback to the previous state, daily backup with weekly restore test.

## 3. Obligations of customers

1. Assign roles according to least privilege; remove departed members without undue delay.
2. Define permitted invitation domains and session duration in the security settings.
3. Use the attachment policy (`block_risky`) if risky file types are not needed.
4. Report suspected account takeover or data leakage to the Operator immediately via the customer's security contact.

## 4. Reporting vulnerabilities

4.1 Reporting channel: support@keyperion.de with the subject "Security".

4.2 Please report: affected address/function, steps to reproduce, possible impact, your contact details.

4.3 Please refrain from: accessing data of others, modifying or deleting data, denial of service, social
engineering, sending spam, automated mass scans.

4.4 Target response times (aimed for, not guaranteed): acknowledgement of receipt within 3 business days, initial assessment
within 10 business days.

4.5 Anyone who complies with these rules and reports vulnerabilities confidentially will not be subject to legal action by the Operator.

## 5. Security incidents

In the event of incidents involving personal data, the Operator informs affected customers in accordance with Clause 8 of the DPA. Organisation-wide notices
appear as a system message in the platform.

## 6. Certifications

The Operator currently holds no security certification and has not undergone an external penetration test.
