---
doc_key: datenschutz
version: 1.0.0
language: en
status: published
title: "Privacy Notice RyhCC Mail (Website and Platform)"
valid_from: 2026-12-16
replaces: null
review_required: false
---

This English version is a translation of the German version; in case of discrepancies the German version prevails.

## 1. Controller

Keyperion Germany GmbH, Große Gallusstraße 14, 60311 Frankfurt am Main, Germany; represented by the managing director
Lars Kurjo; telephone +49 69 94323281; email support@ryh.de.

## 2. Data protection officer

HeyData GmbH, Schützenstraße 5, 10117 Berlin, datenschutz@heydata.eu (external data protection officer).

## 3. Scope and roles

3.1 This notice applies to the RyhCC Mail platform at https://ccmail.beryh.com and the associated public pages.

3.2 The Operator is the **controller** for: user accounts and sign-in, sessions, security and
operational logs, support, invoicing and communication with customers.

3.3 The Operator is the **processor** for all content that customers process in the platform (contacts,
consents, emails, campaigns, events, forms, statistics). The respective customer is the controller for this content. Recipients of such emails
should first direct their questions to the sender named in the legal notice of the email (see Section 9).

## 4. Accessing the platform

4.1 When the platform is accessed, the server processes your IP address as technically necessary to establish the connection. **No
access logs** are stored (web server without access log, application server with `--no-access-log`).

4.2 Where IP addresses are stored (security log, proof of consent), they are stored only in truncated form (/24 for IPv4, /48 for IPv6).

4.3 Cookies: After sign-in, a technically necessary session cookie (`__Host-ccm`) is set (§ 25(2) No. 2 TDDDG).
There are no analytics, advertising or third-party cookies and no embedding of external scripts, fonts or CDNs
(Content Security Policy without external sources).

4.4 Legal basis: Art. 6(1)(b) GDPR (provision of the service) and (f) (security of operations).

## 5. Sign-in via Ryh Identity

5.1 Sign-in takes place via Ryh Identity (https://auth.ccmail.beryh.com), a sign-in service of the Operator based on
Zitadel (OpenID Connect). The platform receives a verified ID token with identifier, email address and verification status; the
browser does not receive a token. Multi-factor authentication is enforced by Ryh Identity for all customer organisations.

5.2 Sessions expire after 12 hours at the latest and are removed after 2 hours of inactivity. Sign-in transactions are deleted
after expiry.

5.3 Legal basis: Art. 6(1)(b) and (f) GDPR.

## 6. User accounts, roles and security log

6.1 We store memberships, roles and settings of the users of an organisation.

6.2 Security-relevant actions are recorded in an append-only log secured by a hash chain
(actor, action, time, truncated IP). Email content, email addresses and keys are not stored there.

6.3 Legal basis: Art. 6(1)(b), (c) and (f) GDPR (accountability, abuse prevention, Art. 5(2) and Art. 32 GDPR).

## 7. Support

Support requests (subject, message, technical context, no files) are stored for processing; legal basis
Art. 6(1)(b) GDPR. Support requests are not deleted automatically; they are deleted on request.

## 8. Invoicing

For invoicing, organisation and contract data as well as usage figures (e.g. emails sent per month) are
processed. A connection to the RyhPay billing service has been prepared but is not yet active. Legal basis Art. 6
(1)(b) and (c) GDPR (retention under commercial and tax law).

## 9. Information for recipients of emails from our customers

9.1 Our customers send emails and newsletters with RyhCC Mail. The respective customer is the controller; we process the
data on its behalf.

9.2 Unsubscribe: Every newsletter contains a visible unsubscribe link and the `List-Unsubscribe` header with one-click (RFC
8058). The unsubscribe is stored as a block (hash value of the address only), which remains effective even after the contact has been deleted.

9.3 Consent confirmation (double opt-in): Confirmation takes place on a page by means of an explicit click (POST), so that
automatic link scanners do not trigger consent.

9.4 Open/click tracking is switched off by default. If a customer switches it on, there is either anonymous counting
(`aggregate`) or – only with the recipient's consent – recipient-level tracking (`per_recipient`). No
IP addresses and no user agents are stored. Tracking can be ended via the unsubscribe page.

9.5 External images are blocked in the webmail view.

## 10. AI functions

Optional AI assistance is switched off by default, is currently not active on the platform and is executed only upon an explicit
action by a user. Only if an organisation switches on AI itself is the task text (after redaction of email addresses, telephone
numbers, IBAN-like identifiers and long digit sequences) transmitted to OpenAI Ireland Ltd., Dublin; processing also takes place
by OpenAI, L.L.C., USA. Details: AI supplementary terms (`ai_terms`).

## 11. Recipients and sub-processors

We use service providers for hosting, email sending and – if activated – AI. The current list is set out in the document
`subprocessors`. Hosting: Hetzner Online GmbH, Industriestr. 25, 91710 Gunzenhausen, Germany; data centre Nuremberg,
Germany; no transfer to third countries.

## 12. Transfers to third countries

12.1 Hosting: Data is stored in Germany; hosting does not involve any transfer to third countries.

12.2 Email sending: Resend, Inc., USA. Sending for customer domains takes place in the EU region (Ireland); system emails
(invitations, sign-in) are sent via the region Japan, for which an adequacy decision of the European Commission exists. Basis:
data processing agreement of Resend including the EU Standard Contractual Clauses.

12.3 AI (only if an organisation switches on AI itself): OpenAI Ireland Ltd., Dublin; processing also by OpenAI, L.L.C., USA.
Transfers to the USA take place only in accordance with Art. 44 et seq. GDPR.

12.4 For customers outside the EU (e.g. Vietnam), data is transferred to the customer itself; for the basis see the DPA.

## 13. Storage period

See the deletion concept (`retention`). Brief overview: sessions at most 12 hours; backups 14 days (daily) or
30 days (before updates); security log currently without automatic deletion; support requests no automatic deletion,
deletion on request; invoices according to the statutory periods under HGB/AO (up to 10 years).

## 14. Your rights

You have the right of access (Art. 15), rectification (Art. 16), erasure (Art. 17), restriction (Art. 18),
data portability (Art. 20) and objection (Art. 21 GDPR). You may withdraw any consent given at any time with effect for the
future.

## 15. Right to lodge a complaint

You may lodge a complaint with a data protection supervisory authority (Art. 77 GDPR). The supervisory authority competent for the Operator is: Der Hessische Beauftragte für Datenschutz und
Informationsfreiheit (Hessian Commissioner for Data Protection and Freedom of Information), Gustav-Stresemann-Ring 1, 65189
Wiesbaden, Germany.

## 16. Changes

We adapt this notice when the platform changes; each change receives a new version.
