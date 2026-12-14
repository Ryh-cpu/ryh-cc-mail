---
doc_key: ai_terms
version: 0.1.0
language: en
status: draft
title: "AI Supplementary Terms and Information on AI Data Processing – RyhCC Mail"
valid_from: null
replaces: null
review_required: true
---

> **DRAFT – subject to legal review, not in force.**
> English convenience translation of the German reference version (`docs/legal/de/ai_terms.md`). In case of discrepancies the German version prevails [OPEN: precedence clause to be reviewed].
> Working draft, not legal advice; does not replace review by a lawyer. This document is intended as the binding text for
> technical confirmation (`/legal/ai-data-processing`, version {{ai_dpa_version}}; currently in the code
> `2026-12-ai-1`). If the text changes, the version in the code must be incremented so that owners confirm again.

## 1. Applicability

These terms supplement the GTC and the DPA when an organisation uses AI functions of RyhCC Mail.

## 2. Activation

AI functions are switched off by default. They become available only when (1) the Operator has activated them globally,
(2) the plan includes them and (3) the owner of the organisation switches them on and confirms this text in the current version.
The confirming person, time and version are stored. The owner determines which functions are permitted,
whether existing mail content may be used (default: no) and whether redaction is active (default: yes).

## 3. Functions

Writing from bullet points, improving, subject suggestions, newsletter draft, search assistance (without mail content); reply suggestion,
summary and translation of received emails (only with release of the mail content).

## 4. Data processing

4.1 Each call takes place only upon an explicit action by a signed-in user. There is no automatic processing in the
background.

4.2 Only the task text (instruction, draft, where applicable released mail content) is transmitted. Before transmission,
email addresses, IBAN-like identifiers, telephone numbers of 8 or more digits and digit sequences of 6 or more digits are replaced by placeholders
and restored in the response. Names, addresses and free text are not detected; redaction is a
minimisation, not anonymisation.

4.3 No user, organisation or contact identifiers are transmitted.

4.4 Sub-processor: Anthropic PBC (USA), Messages API. Processing in the USA. [OPEN: DPA with Anthropic,
transfer basis (EU-US Data Privacy Framework or standard contractual clauses), data residency options.]

4.5 Retention: RyhCC Mail stores neither inputs nor outputs, including in logs; only function,
result, token counts, model and number of redactions are stored. At the provider, absent a separate agreement, its
standard retention applies (e.g. for abuse monitoring). [OPEN: Zero Data Retention agreement with Anthropic.]

4.6 No training: According to the provider's commercial terms, API inputs and outputs are not used for
training by default. [OPEN: obtain written confirmation.] The Operator does not use customer data for training.

## 5. Results

5.1 AI results are suggestions. Nothing is automatically sent, stored or changed. The user reviews every
result before use.

5.2 Results may be incorrect, incomplete or unsuitable. Injected instructions in mail content are treated as data;
complete protection is not possible.

## 6. Obligations of the customer

1. Not to enter special categories of personal data or confidential data of third parties into AI calls without a legal
   basis.
2. To review results before sending and take responsibility for them.
3. To fulfil its own information obligations (privacy notice, where applicable notice of AI assistance).
4. To instruct employees in the use of AI (cf. Art. 4 EU AI Act (EU) 2024/1689).

## 7. Classification under the EU AI Act (EU) 2024/1689

The functions are assistance functions for text creation and not high-risk applications. Transparency obligations under Art. 50
apply since 2 August 2026. [OPEN: Review whether the Operator qualifies as provider or deployer within the meaning of Art. 50,
whether machine-readable marking of AI-generated texts (Art. 50(2)) is required and which amendments of the
Omnibus Regulation (EU) 2026/1744 apply.]

## 8. Quotas and limits

Monthly token quota per organisation according to the plan (without a plan value 200,000 tokens), rate limiting per user, time limit
per call. When the quota is reached, AI calls are blocked until the end of the month.

## 9. Deactivation

The owner can switch off AI at any time. The Operator can switch off AI globally with immediate effect (e.g. in the event of security incidents
or loss of the contractual basis with the provider).

## 10. Liability

The liability provisions of the GTC apply. The Operator assumes no warranty for the accuracy or suitability of the AI results.
