---
doc_key: pilot_agreement
version: 0.1.0
language: de
status: draft
title: "Pilotvereinbarung RyhCC Mail"
valid_from: null
replaces: null
review_required: true
---

> **ENTWURF – rechtlich zu prüfen, nicht in Kraft.**
> Arbeitsentwurf, keine Rechtsberatung; ersetzt keine anwaltliche Prüfung. Vorlage für den Pilotkunden SheSlays, verwendbar
> für weitere Pilotkunden. **[ENTWURF – Laufzeit 90 Tage vorbehaltlich Bestätigung]**

**zwischen** {{org_name}} ({{org_legal_form}}), {{org_address}}, {{org_country}}, Kennung {{org_register}}, vertreten durch
{{org_representative}} („Pilotkunde“)

**und** Keyperion Germany GmbH, Große Gallusstraße 14, 60311 Frankfurt am Main, HRB 143014 (AG Frankfurt am Main), vertreten durch
den Geschäftsführer Lars Kurjo („Betreiberin“).

## 1. Gegenstand

1.1 Die Betreiberin stellt dem Pilotkunden RyhCC Mail für eine Pilotphase bereit, um die Plattform im Geschäftsbetrieb zu
erproben (Organisation `{{org_id}}`, Tarif {{plan_name}}).

1.2 Die Pilotphase dient der Erprobung. Funktionen können sich ändern; es werden keine Verfügbarkeits- oder Leistungszusagen
gegeben.

## 2. Laufzeit

2.1 Die Pilotphase beginnt am {{pilot_start}} und endet am {{pilot_end}} ({{pilot_duration_days}} Tage). **[ENTWURF – Laufzeit
90 Tage vorbehaltlich Bestätigung]**

2.2 Eine Verlängerung oder der Übergang in ein Abonnement bedarf einer Vereinbarung in Textform. Ohne Vereinbarung endet die
Pilotphase automatisch; es entsteht keine Zahlungspflicht.

2.3 Jede Partei kann die Pilotphase mit einer Frist von 14 Tagen in Textform beenden; das Recht zur fristlosen Kündigung aus
wichtigem Grund bleibt unberührt. [OFFEN: Frist bestätigen.]

## 3. Vergütung

Die Pilotphase ist {{pilot_fee}}. [OFFEN: kostenfrei oder individuelle Vergütung; bei Vergütung gelten die
Abonnementbedingungen entsprechend.] Kosten Dritter, die der Pilotkunde selbst beauftragt (z. B. eigene Domain, eigener
E-Mail-Dienst), trägt er selbst.

## 4. Stufenweise Freischaltung

4.1 **Stufe 0 – Einrichtung:** Organisation angelegt, Versand gesperrt (`locked`). Keine echten Kontaktdaten.

4.2 **Stufe 1 – interner Test:** Versand nur an höchstens drei vom Pilotkunden benannte Testempfänger ({{test_recipients}})
(`internal_only`). Es werden nur Test- oder eigene Daten verwendet. Versanddomain: {{sending_domain}}; Antwortadresse:
{{reply_to}}.

4.3 **Stufe 2 – echte Daten und externer Versand:** erst, wenn alle folgenden Voraussetzungen erfüllt sind:
1. Auftragsverarbeitungsvertrag (`avv`) einschließlich Anlagen unterzeichnet;
2. Impressum/Absenderangaben des Pilotkunden (Firma, Anschrift) in der Plattform hinterlegt;
3. Prüfung nach vietnamesischem Datenschutzrecht abgeschlossen (insbesondere Folgenabschätzung für die grenzüberschreitende
   Übermittlung durch den Pilotkunden, siehe `docs/legal/VIETNAM-SHESLAYS.md`);
4. Vertrag/DPA mit dem Versanddienstleister (Resend) und Bestätigung der Übermittlungsgrundlage;
5. technische Prüfung (Zustellung, Bounce, Statusanzeige, Wiederherstellungstest) bestanden;
6. ausdrückliche Freigabe durch die Betreiberin (Lars Kurjo), die mit Name und Zeitpunkt protokolliert wird.

4.4 **Stufe 3 – Newsletter/Marketing:** zusätzlich nach rechtlicher Prüfung der Einwilligungsprozesse (DSGVO, UWG, Vietnam
Dekret 91/2020 und PDPL) und gesonderter Marketing-Freigabe durch die Betreiberin.

4.5 KI-Funktionen und Öffnungs-/Klickmessung bleiben während der Pilotphase ausgeschaltet, sofern nicht in Textform anders
vereinbart; für ihre Aktivierung gelten `ai_terms` bzw. die Rechtsgrundlage nach `anti_spam`.

## 5. Pflichten des Pilotkunden

1. Nutzung nach AGB, Nutzungsrichtlinie und Anti-Spam-Richtlinie.
2. In Stufe 0 und 1 keine personenbezogenen Daten Dritter, außer den benannten Testempfängern mit deren Wissen.
3. Rückmeldungen zu Fehlern und Verbesserungen; die Betreiberin darf Rückmeldungen ohne Personenbezug zur Weiterentwicklung
   verwenden.
4. Benennung einer Ansprechperson: {{org_contact}}, {{org_contact_email}}.

## 6. Leistungen der Betreiberin

Einrichtung der Organisation, Anlage in Ryh Identity mit MFA-Pflicht, Einrichtung der Versanddomain, Unterstützung bei der
Einrichtung, Support über die Plattform. Keine Verfügbarkeitszusage (`sla` gilt als Zielbeschreibung).

## 7. Daten am Ende der Pilotphase

Der Pilotkunde kann seine Daten bis zum Ende exportieren. Geht die Pilotphase nicht in ein Abonnement über, wird die
Organisation beendet und die Daten werden nach {{post_contract_deletion_days}} Tagen gelöscht (AVV Ziffer 10). Testdaten können
auf Wunsch sofort gelöscht werden.

## 8. Haftung

Für die kostenfreie Pilotphase haftet die Betreiberin nur für Vorsatz und grobe Fahrlässigkeit, bei Verletzung von Leben, Körper
oder Gesundheit, nach dem Produkthaftungsgesetz sowie nach Art. 82 DSGVO. [OFFEN: Zulässigkeit der Beschränkung im B2B und bei
vergüteter Pilotphase prüfen.]

## 9. Vertraulichkeit

Beide Parteien behandeln Informationen über die Pilotphase und die Plattform vertraulich. Die Betreiberin darf den Pilotkunden
nur mit dessen Zustimmung als Referenz nennen.

## 10. Schlussbestimmungen

Es gelten ergänzend die AGB. Sonderbedingungen: {{special_terms_ref}}. Maßgeblich ist die {{governing_language}} Fassung
[OFFEN: Rangfolgeklausel prüfen]; die vietnamesische Fassung ist eine nicht geprüfte Übersetzung. Gerichtsstand
{{jurisdiction}} [OFFEN].

| Pilotkunde | Betreiberin |
|---|---|
| {{org_name}} | Keyperion Germany GmbH |
| {{signatory_name}}, {{signatory_role}} | {{operator_signatory_name}}, {{operator_signatory_role}} |
| {{contract_place}}, {{contract_date}} | {{contract_place}}, {{contract_date}} |
