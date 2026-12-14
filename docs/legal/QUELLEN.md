# Quellen der Rechtstext-Entwürfe RyhCC Mail

> **ENTWURF – rechtlich zu prüfen.** Abrufdatum aller Quellen: **2026-12-14**, soweit nicht anders angegeben.
> „geladen“ = Inhalt wurde abgerufen und ausgewertet; „nicht geladen“ = Seite blockiert/nicht erreichbar, Angaben beruhen auf
> Sekundärquellen oder allgemeinem Kenntnisstand und sind **ungeprüft**. Zitate sind bewusst kurz gehalten.

## 1. Unternehmensangaben

| Quelle | URL | Status | Verwendet für |
|---|---|---|---|
| Ryh Legal – Startseite | https://legal.beryh.com | geladen | Übersicht der Rechtsseiten |
| Ryh Legal – Impressum (Version 1.1, Stand 2026-08-27) | https://legal.beryh.com/impressum | geladen | Firma, Anschrift, Geschäftsführer, Register, Telefon, E-Mail, VSBG-Hinweis |
| Ryh Legal – Datenschutz (Version 1.4, Stand 2026-08-27) | https://legal.beryh.com/datenschutz | geladen | Verantwortliche, externer DSB (HeyData GmbH), Aufsichtsbehörde noch nicht benannt, Dienstleisterliste noch nicht veröffentlicht, Anthropic als Auftragsverarbeiter für KI im „Ryh Communication Center“ genannt, offene Platzhalter `[MISSING_TRANSFER_BASIS]`, `[MISSING_RETENTION]` |
| Ryh Legal – AGB (Version 1.1) | https://legal.beryh.com/agb | geladen | deutsches Recht, keine Verbraucherschlichtung |
| Ryh Legal – Cookies (Version 1.0) | https://legal.beryh.com/cookies | geladen | nur Erstanbieter-Speicher |
| Ryh Legal – Technologie-Register | https://legal.beryh.com/technologien | geladen | keine Drittanbieter-Requests |
| Ryh Legal – Sicherheit melden, Barrierefreiheit, Hinweise | https://legal.beryh.com/sicherheit u. a. | **nicht ausgewertet** | – |
| Lokales Repository ryh-legal-core (nur lesend) | `C:\Users\Stefan\Desktop\Claude_Ryh\ryh-legal-core\src\lib\compliance\company.ts` | gelesen | Abgleich: gleiche Firma, Anschrift, Register, GF, DSB; `vatId: null`, `supervisoryAuthority: null`; enthält zusätzlich nicht veröffentlichte Kontaktnummern (Mobil, Fax), die **nicht** übernommen wurden |

## 2. EU-Recht

| Rechtsakt | URL | Status |
|---|---|---|
| DSGVO (EU) 2016/679, Art. 28, 30, 32, 33, 34, 44–49 | https://eur-lex.europa.eu/eli/reg/2016/679/oj | nicht geladen (EUR-Lex blockierte automatisierte Abrufe); Inhalte allgemein bekannt, ungeprüft gegen Text |
| Standardvertragsklauseln, Durchführungsbeschluss (EU) 2021/914 (Module 1–4) | https://eur-lex.europa.eu/eli/dec_impl/2021/914/oj | nicht geladen |
| EU-US Data Privacy Framework, Durchführungsbeschluss (EU) 2023/1795 | https://eur-lex.europa.eu/eli/dec_impl/2023/1795/oj | nicht geladen; EuG T-553/23 (Latombe) vom 03.09.2025: Klage abgewiesen (Sekundärquellen); Rechtsmittel C-703/25 P anhängig (ABl. C/2025/6610, https://eur-lex.europa.eu/eli/C/2025/6610/oj), Stand ungeprüft |
| Liste der Angemessenheitsbeschlüsse | https://commission.europa.eu/law/law-topic/data-protection/international-dimension-data-protection/adequacy-decisions_en | geladen; **Vietnam nicht enthalten**; USA (DPF), UK u. a. enthalten |
| KI-Verordnung (EU) 2024/1689 (Art. 4, Art. 50) | https://eur-lex.europa.eu/eli/reg/2024/1689/oj | nicht geladen; Art. 50 gilt ab 02.08.2026 |
| Digital-Omnibus KI, Verordnung (EU) 2026/1744 | https://eur-lex.europa.eu/eli/reg/2026/1744/oj | nicht geladen; Existenz und Kernänderungen nur über Sekundärquellen (Kanzlei-Mitteilungen), **ungeprüft** |
| NIS2-Richtlinie (EU) 2022/2555 | https://eur-lex.europa.eu/eli/dir/2022/2555/oj | nicht geladen |

## 3. Deutsches Recht

| Norm | URL | Status |
|---|---|---|
| BDSG § 38 (Benennung DSB) | https://www.gesetze-im-internet.de/bdsg_2018/__38.html | geladen |
| TDDDG § 25 (Endgerätezugriff) | https://www.gesetze-im-internet.de/ttdsg/__25.html | geladen |
| DDG § 5 (Impressum) | https://www.gesetze-im-internet.de/ddg/__5.html | geladen |
| UWG § 7 (unzumutbare Belästigung, Abs. 2 Nr. 2, Abs. 3) | https://www.gesetze-im-internet.de/uwg_2004/__7.html | geladen |
| BGB § 310 (AGB gegenüber Unternehmern) | https://www.gesetze-im-internet.de/bgb/__310.html | geladen |
| BSIG 2025 § 28 (NIS2-Umsetzung, Schwellenwerte) | https://www.gesetze-im-internet.de/bsig_2025/__28.html | geladen; NIS2UmsuCG in Kraft seit 06.12.2025 (Sekundärquellen) |
| BGH, Urt. v. 10.02.2011 – I ZR 164/09 („Double-opt-in-Verfahren“) | – | nur Fundstelle, Entscheidung nicht geladen |

## 4. Vietnam

| Rechtsakt | URL | Status |
|---|---|---|
| Gesetz Nr. 91/2025/QH15 über den Schutz personenbezogener Daten (PDPL), in Kraft 01.01.2026 | amtlich: https://thuvienphapluat.vn/van-ban/Bo-may-hanh-chinh/Luat-Bao-ve-du-lieu-ca-nhan-2025-so-91-2025-QH15-625628.aspx | amtliche Seite nicht geladen (403); **nicht amtliche englische Übersetzung** geladen: https://static3.luatvietnam.vn/uploaded/vietlawfile/2025/7/91_2025_qh15_incom_110725173542.pdf |
| Verordnung Nr. 356/2025/ND-CP vom 31.12.2025 (Durchführung PDPL), in Kraft 01.01.2026 | https://thuvienphapluat.vn/van-ban/Quyen-dan-su/Nghi-dinh-356-2025-ND-CP-huong-dan-Luat-Bao-ve-du-lieu-ca-nhan-687428.aspx | **Primärtext nicht geladen**; ausgewertet: EY Vietnam Legal Alert März 2026 (https://www.ey.com/content/dam/ey-unified-site/ey-com/vi-vn/technical/tax/documents/ey-vietnam-legal-alert-march-2026-decree-no356-2025-nd-cp-providing-detailed-guidance-for-implementation-of-personal-data-protection-law-viet.pdf) |
| Verordnung Nr. 330/2026/ND-CP (Sanktionen Cybersicherheit/Datenschutz), in Kraft 19.08.2026 | – | nur Sekundärquellen, Bußgeldhöhen teilweise ungeprüft |
| Cybersicherheitsgesetz Nr. 116/2025/QH15, in Kraft 01.07.2026 (ersetzt 24/2018/QH14) | https://thuvienphapluat.vn/van-ban/Cong-nghe-thong-tin/Luat-An-ninh-mang-2025-so-116-2025-QH15-666020.aspx | nicht geladen (403); Sekundärquellen |
| Verordnung Nr. 333/2026/ND-CP (Datenlokalisierung ausländischer Unternehmen) bzw. früher 53/2022/ND-CP | https://www.ey.com/en_vn/technical/tax/tax-and-law-updates/legal-alert-decree-no-333-2026-nd-cp-providing-detailed-guidance-on-a-number-of-articles-of-the-law-on-cybersecurity | Sekundärquelle (EY); Aufhebung von 53/2022 ungeklärt |
| Verordnung Nr. 91/2020/ND-CP (Spam-Nachrichten, -E-Mails, -Anrufe) | über hethongphapluat.com (Kap. 2 und 3) | Sekundärveröffentlichung des Volltexts geladen; amtliche Seite 403; Nachfolgeverordnung im Entwurf (Stand ungeprüft) |

## 5. Internationaler Versand

| Rechtsakt | URL | Status |
|---|---|---|
| USA – CAN-SPAM Act, 15 U.S.C. 7701–7713; FTC Compliance Guide | https://www.ftc.gov/business-guidance/resources/can-spam-act-compliance-guide-business | geladen |
| Kanada – CASL, S.C. 2010, c. 23 | https://laws-lois.justice.gc.ca/eng/acts/E-1.6/ ; CRTC-Leitfaden https://crtc.gc.ca/eng/com500/guide.htm | nicht geladen (403); Angaben aus Suchergebnissen, ungeprüft |

## 6. Technische Quellen (Repository, Stand main 944522b)

Siehe Belegtabellen in `ARCHITEKTUR-ABGLEICH.md` und `UNTERAUFTRAGSVERARBEITER.md`.
