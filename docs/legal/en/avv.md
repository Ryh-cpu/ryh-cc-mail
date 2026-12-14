---
doc_key: avv
version: 0.1.0
language: en
status: draft
title: "Data Processing Agreement (DPA) pursuant to Art. 28 GDPR – RyhCC Mail"
valid_from: null
replaces: null
review_required: true
---

> **DRAFT – subject to legal review, not in force.**
> English convenience translation of the German reference version (`docs/legal/de/avv.md`). In case of discrepancies the German version prevails [OPEN: precedence clause to be reviewed].
> Working draft, not legal advice; does not replace review by a lawyer. Template for automatic generation per
> organisation (placeholders see `docs/legal/PLATZHALTER.md`).

**between**

{{org_name}} ({{org_legal_form}}), {{org_address}}, {{org_country}}, register/identifier {{org_register}}, represented by
{{org_representative}} – "Controller" or "Customer" –

**and**

Keyperion Germany GmbH, Große Gallusstraße 14, 60311 Frankfurt am Main, Germany, Amtsgericht Frankfurt am Main HRB 143014,
represented by the managing director Lars Kurjo – "Processor" or "Operator".

Organisation in the platform: `{{org_id}}`. Contract date: {{contract_date}}. DPA version: {{doc_version}}.

## 1. Subject matter and applicability

1.1 The Processor processes personal data on behalf of the Controller in the course of providing the
RyhCC Mail platform under the main contract (GTC, subscription terms or pilot agreement).

1.2 This DPA specifies the obligations under Art. 28(3) GDPR. In the event of conflicts, it takes precedence over the main contract
in data protection matters; special terms of the organisation (Annex 4) take precedence only insofar as they expressly deviate from the DPA.

1.3 If the Controller has its registered office outside the EU, this DPA additionally applies as a contract on data processing within
the meaning of the law applicable there (for Vietnam see Clause 14).

## 2. Nature, purpose and duration of the processing

2.1 Nature, purpose, data categories and data subjects are described in Annex 1.

2.2 The processing lasts as long as the main contract plus the periods under Clause 10.

## 3. Instructions

3.1 The Processor processes data only on documented instructions from the Controller, including with regard to
transfers to third countries, unless it is required by law to process the data; in that case it informs the Controller of this in advance,
insofar as permissible.

3.2 Instructions are in particular the configuration and operation of the platform by authorised users of the Controller
(e.g. sending, import, deletion, "forget contact", retention policy, AI and tracking settings) as well as instructions
in text form to {{org_contact_email}} or support@ryh.de.

3.3 If the Processor considers an instruction to be unlawful, it informs the Controller without undue delay and may suspend
its execution until confirmation.

## 4. Confidentiality

The Processor only deploys persons who are committed to confidentiality or are subject to a statutory
obligation of secrecy. [OPEN: demonstrate written confidentiality undertakings of the persons deployed.]

## 5. Security of processing

5.1 The Processor implements the technical and organisational measures pursuant to Art. 32 GDPR in accordance with Annex 2 (`tom`).

5.2 Measures may be further developed as long as the level of protection is not reduced. Material changes are
documented.

## 6. Sub-processors

6.1 The Controller grants general authorisation for the engagement of the sub-processors listed in Annex 3 (`subprocessors`).

6.2 The Processor informs the Controller of intended changes at least {{subprocessor_notice_days}} days in advance in
text form. The Controller may object for an important reason relating to data protection law; if no agreement is reached, it may
terminate the affected service or the contract. [OPEN: period, proposal 30 days.]

6.3 The Processor contractually obliges sub-processors to an equivalent level of protection (Art. 28(4) GDPR)
and is liable for their fault.

6.4 Functions with their own sub-processor that are switched off by default (AI) are used only upon
activation by the Controller.

## 7. Assistance with data subject rights

7.1 The platform provides the Controller with functions enabling it to fulfil data subject rights itself:
viewing and rectifying contact data, consent history with evidence, export (contacts as CSV, organisation export),
"forget contact" (deletes the contact and pseudonymises the address in the sending history; the block remains as a hash value),
unsubscribe and objection to tracking.

7.2 If a request is received by the Processor, it forwards it without undue delay and does not answer it itself.

## 8. Notification of personal data breaches

8.1 The Processor notifies the Controller of a breach without undue delay after becoming aware of it, with the aim of doing so within
{{breach_notice_hours}} hours, to {{org_security_contact}}. [OPEN: period; proposal 24 hours, so that the Controller can meet the
72-hour deadlines under Art. 33 GDPR and Art. 23 PDPL (Vietnam).]

8.2 The notification contains, insofar as known, the information under Art. 33(3) GDPR; missing information is provided subsequently.

8.3 Notifications to authorities and data subjects are the responsibility of the Controller; the Processor provides assistance.

## 9. Further assistance obligations

The Processor assists the Controller with data protection impact assessments, prior consultations and
– in the case of Vietnamese controllers – with the impact assessment for the processing and the impact assessment for
cross-border transfer (Clause 14) by providing the necessary information (including Annexes 1–3,
data flow description). [OPEN: remuneration for the effort.]

## 10. Deletion and return after the end of the contract

10.1 The Controller can export its data until the end of the contract.

10.2 Upon the end of the contract the organisation is terminated (sending blocked, sessions and invitations ended). After
{{post_contract_deletion_days}} days the Processor deletes the data, unless there is a statutory obligation to
retain it. The deletion is documented. [OPEN: period; final deletion is currently a manual,
documented Operator step – see ARCHITEKTUR-ABGLEICH.]

10.3 Backups are not specifically purged but expire after their retention period (daily 14 days, before
updates 30 days); until then they are protected against access.

10.4 Hash values of the suppression list and the security log may be retained for longer for evidentiary purposes. [OPEN:
admissibility and period.]

## 11. Evidence and audits

11.1 The Processor provides the information required for demonstrating compliance (in particular this DPA, the TOMs,
the list of sub-processors and extracts of the organisation's security log).

11.2 On-site audits or audits by appointed auditors are possible after notification with reasonable notice (at least
{{notice_period_days}} days), during business hours and while preserving the confidentiality of other customers.

11.3 The Processor currently holds **no** certification (e.g. ISO 27001, SOC 2) and claims none.

## 12. Transfers to third countries

12.1 Transfers to sub-processors outside the EEA take place only on the basis of Art. 44 et seq. GDPR
(adequacy decision including the EU-US Data Privacy Framework, standard contractual clauses pursuant to Implementing Decision (EU)
2021/914 or other appropriate safeguards). Details in Annex 3.

12.2 If the Controller has its registered office in a third country without an adequacy decision (e.g. Vietnam), the
transfer back to it takes place on the basis of the standard contractual clauses Module 4 (processor to controller), which
become part of this DPA as Annex 5. [OPEN: necessity and design to be reviewed by a lawyer.]

## 13. Liability

Art. 82 GDPR applies. Otherwise, the liability provisions of the main contract apply.

## 14. Addendum for controllers with a connection to Vietnam

14.1 If the Controller processes personal data within the scope of Law No. 91/2025/QH15 on the Protection of
Personal Data (PDPL, in force since 01.01.2026) and Decree No. 356/2025/ND-CP, the following applies in addition:

a) The Controller is the "Bên kiểm soát dữ liệu cá nhân" (controller), the Processor the "Bên xử lý dữ liệu cá
nhân" (processor) within the meaning of Art. 2 PDPL. The Processor processes only in accordance with this contract.

b) The use of the platform operated outside Vietnam constitutes a cross-border transfer. The preparation and
submission of the impact assessment for cross-border transfer to the competent authority of the Ministry of
Public Security (A05) is the responsibility of the Controller; the Processor provides the necessary information (Clause 9).
[OPEN: allocation of roles and obligations to be reviewed by a lawyer under Vietnamese law; see `docs/legal/VIETNAM-SHESLAYS.md`.]

c) Consents under Art. 9 PDPL are obtained and evidenced by the Controller; the platform stores the time, method,
text version and evidence.

d) The Processor notifies breaches in accordance with Clause 8, so that the Controller can meet the 72-hour notification deadline to A05.

e) The Processor cooperates, insofar as legally permissible, with the competent Vietnamese authorities and
informs the Controller of requests, insofar as permissible. [OPEN: review conflict with EU law in the case of authority requests.]

## 15. Final provisions

15.1 The law of the main contract applies; Clause 14 and mandatory data protection law remain unaffected.

15.2 Amendments require text form. The {{governing_language}} version is authoritative. [OPEN: review precedence clause of the
language versions.]

## Annex 1 – Description of the processing

| Characteristic | Content |
|---|---|
| Purposes | {{processing_purposes}} – default: provision of an email and communication platform: sending and receiving emails, management of contacts and consents, newsletters/campaigns, automations, event mailings, forms, preference centre, statistics, collaboration, where applicable mailboxes/webmail and AI assistance |
| Data subjects | {{data_subject_categories}} – default: contacts of the Customer (customers, prospects, subscribers, business partners, guests), recipients and senders of emails, users (employees) of the Customer |
| Data categories | {{data_categories}} – default: master data (name, email, telephone, language, fields chosen by the Customer), consent and unsubscribe data (time, method, text version, truncated IP, evidence), communication content (subject, text, attachments), sending and delivery data (status, bounces, complaints), tracking data if activated (aggregated counters; with `per_recipient` recipient-level opens/clicks without IP/user agent), usage and log data of the users |
| Special categories (Art. 9 GDPR) | not intended; the Customer does not process such data without a separate agreement |
| Activated modules | {{enabled_modules}} |
| Tracking | {{tracking_mode}} |
| AI | {{ai_enabled}} (version of AI confirmation: {{ai_dpa_version}}) |
| Retention | Trash {{retention_trash_days}} days; conversations {{retention_mail_years}} years; campaign content {{retention_campaign_years}} years; otherwise `retention` |
| Place of processing | Server ryh-ccmail-01 [TO BE CONFIRMED: provider and location; repository indicates Hetzner] and sub-processors pursuant to Annex 3 |

## Annex 2 – Technical and organisational measures

Document `tom` in the version valid at the time of conclusion of the contract.

## Annex 3 – Sub-processors

Document `subprocessors` in the version valid at the time of conclusion of the contract.

## Annex 4 – Special terms of the organisation

{{special_terms_ref}} (document `special_terms`), insofar as agreed.

## Annex 5 – Standard contractual clauses (only for controllers in third countries without an adequacy decision)

[OPEN: attach SCC Module 4 pursuant to Implementing Decision (EU) 2021/914 with completed annexes.]

## Signatures

| Controller | Processor |
|---|---|
| {{org_name}} | Keyperion Germany GmbH |
| {{signatory_name}}, {{signatory_role}} | {{operator_signatory_name}}, {{operator_signatory_role}} |
| Place/date: {{contract_place}}, {{contract_date}} | Place/date: {{contract_place}}, {{contract_date}} |
