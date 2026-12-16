---
doc_key: pilot_agreement
version: 1.0.0
language: de
status: published
title: "Pilotvereinbarung RyhCC Mail"
valid_from: 2026-12-16
replaces: null
review_required: false
---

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

2.1 Die Pilotphase beginnt am {{contract_start}} und dauert 90 Tage.

2.2 Eine Verlängerung oder der Übergang in ein Abonnement bedarf einer Vereinbarung in Textform. Ohne Vereinbarung endet die
Pilotphase automatisch; es entsteht keine Zahlungspflicht.

2.3 Jede Partei kann die Pilotphase mit einer Frist von 14 Tagen in Textform beenden; das Recht zur fristlosen Kündigung aus
wichtigem Grund bleibt unberührt.

## 3. Vergütung

Die Pilotphase ist kostenfrei. Kosten Dritter, die der Pilotkunde selbst beauftragt (z. B. eigene Domain, eigener
E-Mail-Dienst), trägt er selbst.

## 4. Stufenweise Freischaltung

4.1 **Stufe 0 – Einrichtung:** Organisation angelegt, Versand gesperrt (`locked`). Keine echten Kontaktdaten.

4.2 **Stufe 1 – interner Test:** Versand nur an höchstens drei vom Pilotkunden in Textform benannte Testempfänger
(`internal_only`). Es werden nur Test- oder eigene Daten verwendet. Versanddomain und Antwortadresse legen die Parteien bei der
Einrichtung gemeinsam fest.

4.3 **Stufe 2 – echte Daten und externer Versand:** erst, wenn alle folgenden Voraussetzungen erfüllt sind:
1. Auftragsverarbeitungsvertrag (`avv`) einschließlich Anlagen unterzeichnet;
2. Impressum/Absenderangaben des Pilotkunden (Firma, Anschrift) in der Plattform hinterlegt;
3. Prüfung nach vietnamesischem Datenschutzrecht abgeschlossen (insbesondere Folgenabschätzung für die grenzüberschreitende
   Übermittlung durch den Pilotkunden);
4. Vertrag/DPA mit dem Versanddienstleister (Resend) und Bestätigung der Übermittlungsgrundlage;
5. technische Prüfung (Zustellung, Bounce, Statusanzeige, Wiederherstellungstest) bestanden;
6. ausdrückliche Freigabe durch die Betreiberin (Lars Kurjo), die mit Name und Zeitpunkt protokolliert wird.

4.4 **Stufe 3 – Newsletter/Marketing:** zusätzlich nach rechtlicher Prüfung der Einwilligungsprozesse (DSGVO, UWG, Vietnam
Dekret 91/2020 und PDPL) und gesonderter Marketing-Freigabe durch die Betreiberin.

4.5 KI-Funktionen sind standardmäßig ausgeschaltet und werden nur genutzt, wenn der Pilotkunde sie selbst nach den
KI-Zusatzbedingungen (`ai_terms`) einschaltet. Die Öffnungs-/Klickmessung bleibt während der Pilotphase ausgeschaltet, sofern
nicht in Textform anders vereinbart; für ihre Aktivierung gilt die Rechtsgrundlage nach `anti_spam`.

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
Organisation beendet und die Daten werden 30 Tage nach dem Ende der Pilotphase gelöscht (AVV Ziffer 10). Testdaten können auf
Wunsch sofort gelöscht werden.

## 8. Haftung

Für die kostenfreie Pilotphase haftet die Betreiberin nur für Vorsatz und grobe Fahrlässigkeit, bei Verletzung von Leben, Körper
oder Gesundheit, nach dem Produkthaftungsgesetz sowie nach Art. 82 DSGVO.

## 9. Vertraulichkeit

Beide Parteien behandeln Informationen über die Pilotphase und die Plattform vertraulich. Die Betreiberin darf den Pilotkunden
nur mit dessen Zustimmung als Referenz nennen.

## 10. Schlussbestimmungen

Es gelten ergänzend die AGB. Sonderbedingungen: {{special_terms_ref}}. Maßgeblich ist die deutsche Fassung; die englische und die
vietnamesische Fassung sind Übersetzungen. Gerichtsstand ist Frankfurt am Main.

| Pilotkunde | Betreiberin |
|---|---|
| {{org_name}} | Keyperion Germany GmbH |
| {{signatory_name}}, {{signatory_role}} | Lars Kurjo, Geschäftsführer |
| {{contract_place}}, {{contract_date}} | {{contract_place}}, {{contract_date}} |
