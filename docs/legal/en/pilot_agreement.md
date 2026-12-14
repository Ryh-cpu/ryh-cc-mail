---
doc_key: pilot_agreement
version: 0.1.0
language: en
status: draft
title: "Pilot Agreement RyhCC Mail"
valid_from: null
replaces: null
review_required: true
---

> **DRAFT – subject to legal review, not in force.**
> English convenience translation of the German reference version (`docs/legal/de/pilot_agreement.md`). In case of discrepancies the German version prevails [OPEN: precedence clause to be reviewed].
> Working draft, not legal advice; does not replace review by a lawyer. Template for the pilot customer SheSlays, usable
> for further pilot customers. **[DRAFT – term of 90 days subject to confirmation]**

**between** {{org_name}} ({{org_legal_form}}), {{org_address}}, {{org_country}}, identifier {{org_register}}, represented by
{{org_representative}} ("Pilot Customer")

**and** Keyperion Germany GmbH, Große Gallusstraße 14, 60311 Frankfurt am Main, HRB 143014 (AG Frankfurt am Main), represented by
the managing director Lars Kurjo ("Operator").

## 1. Subject matter

1.1 The Operator provides RyhCC Mail to the Pilot Customer for a pilot phase in order to trial the platform in business
operations (organisation `{{org_id}}`, plan {{plan_name}}).

1.2 The pilot phase serves trial purposes. Functions may change; no availability or performance commitments
are given.

## 2. Term

2.1 The pilot phase begins on {{pilot_start}} and ends on {{pilot_end}} ({{pilot_duration_days}} days). **[DRAFT – term of 90 days subject to confirmation]**

2.2 An extension or the transition to a subscription requires an agreement in text form. Absent such an agreement the
pilot phase ends automatically; no payment obligation arises.

2.3 Either party may end the pilot phase with a notice period of 14 days in text form; the right to terminate without notice for
good cause remains unaffected. [OPEN: confirm period.]

## 3. Remuneration

The pilot phase is {{pilot_fee}}. [OPEN: free of charge or individual remuneration; in the case of remuneration the
subscription terms apply accordingly.] Third-party costs that the Pilot Customer engages itself (e.g. own domain, own
email service) are borne by the Pilot Customer.

## 4. Staged activation

4.1 **Stage 0 – set-up:** organisation created, sending blocked (`locked`). No real contact data.

4.2 **Stage 1 – internal test:** sending only to at most three test recipients named by the Pilot Customer ({{test_recipients}})
(`internal_only`). Only test data or the Pilot Customer's own data are used. Sending domain: {{sending_domain}}; reply-to address:
{{reply_to}}.

4.3 **Stage 2 – real data and external sending:** only once all of the following requirements are met:
1. Data Processing Agreement (`avv`) including annexes signed;
2. legal notice/sender details of the Pilot Customer (company name, address) stored in the platform;
3. review under Vietnamese data protection law completed (in particular the impact assessment for cross-border
   transfer by the Pilot Customer, see `docs/legal/VIETNAM-SHESLAYS.md`);
4. contract/DPA with the sending service provider (Resend) and confirmation of the transfer basis;
5. technical review (delivery, bounce, status display, restore test) passed;
6. express release by the Operator (Lars Kurjo), which is logged with name and time.

4.4 **Stage 3 – newsletter/marketing:** additionally after legal review of the consent processes (GDPR, UWG, Vietnam
Decree 91/2020 and PDPL) and separate marketing release by the Operator.

4.5 AI functions and open/click tracking remain switched off during the pilot phase, unless otherwise agreed in text
form; their activation is governed by `ai_terms` or the legal basis under `anti_spam`, respectively.

## 5. Obligations of the Pilot Customer

1. Use in accordance with the GTC, the Acceptable Use Policy and the Anti-Spam Policy.
2. In Stages 0 and 1 no personal data of third parties, except the named test recipients with their knowledge.
3. Feedback on errors and improvements; the Operator may use feedback without personal reference for further
   development.
4. Designation of a contact person: {{org_contact}}, {{org_contact_email}}.

## 6. Services of the Operator

Set-up of the organisation, creation in Ryh Identity with mandatory MFA, set-up of the sending domain, assistance with
set-up, support via the platform. No availability commitment (`sla` applies as a description of targets).

## 7. Data at the end of the pilot phase

The Pilot Customer can export its data until the end. If the pilot phase does not transition into a subscription, the
organisation is terminated and the data are deleted after {{post_contract_deletion_days}} days (DPA Clause 10). Test data can
be deleted immediately on request.

## 8. Liability

For the free pilot phase the Operator is liable only for intent and gross negligence, in the event of injury to life, body
or health, under the Product Liability Act and under Art. 82 GDPR. [OPEN: review admissibility of the limitation in B2B and for a
remunerated pilot phase.]

## 9. Confidentiality

Both parties treat information about the pilot phase and the platform as confidential. The Operator may name the Pilot Customer
as a reference only with its consent.

## 10. Final provisions

The GTC apply additionally. Special terms: {{special_terms_ref}}. The {{governing_language}} version is authoritative
[OPEN: review precedence clause]; the Vietnamese version is an unreviewed translation. Place of jurisdiction
{{jurisdiction}} [OPEN].

| Pilot Customer | Operator |
|---|---|
| {{org_name}} | Keyperion Germany GmbH |
| {{signatory_name}}, {{signatory_role}} | {{operator_signatory_name}}, {{operator_signatory_role}} |
| {{contract_place}}, {{contract_date}} | {{contract_place}}, {{contract_date}} |
