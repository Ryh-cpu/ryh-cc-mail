# Patch-Vorschlag für docs/INBETRIEBNAHME.md, Abschnitt G (nicht eingespielt – Freigabe durch den Integrator)

Strang Mailserver-Betrieb. Ersetzt den kompletten bisherigen Abschnitt „G. Eigener Mailserver für Geschäftspostfächer“
(von der Überschrift bis vor „## H. Optionale Funktionen“) durch den Text zwischen den Linien. Er enthält nur, was Lars
persönlich tun muss; alles andere erledigt Claude nach `docs/MAILSERVER-RUNBOOK.md`.

---

## G. Eigener Mailserver für Geschäftspostfächer (Rechner, wenn Postfächer gebraucht werden – nicht für den SheSlays-Start)
Newsletter/Systemmails laufen über Resend und brauchen das nicht. Für echte Postfächer (Zoho-Ersatz) brauchen wir einen eigenen
Mailserver. Nur diese Schritte kann nur du erledigen; nach jedem Schritt eine kurze Nachricht an Claude („G1 erledigt“).
Platzhalter: `<D>` = Plattformdomain (z. B. die Domain von RyhCC Mail), Mail-Host = `mx1.mail.<D>`.

1. **Server bestellen** (ca. 15 Min.): mind. 4 vCPU, 8 GB RAM, SSD ≥ 160 GB, Debian 12 oder Ubuntu 24.04, **eigene öffentliche
   IPv4 und IPv6**. Vor der Bestellung beim Anbieter **schriftlich bestätigen lassen**, dass Port 25 ein- und ausgehend offen ist
   (oder auf Antrag freigeschaltet wird) und dass du Reverse DNS selbst setzen kannst. Nicht ryh-ccmail-01, nicht der bestehende
   interne Mailcow von ryh-cc. Root-Zugang/Konsole nur dir; Claude bekommt Zugang ausschließlich über Tailscale (Schritt 5).
2. **Port 25 freischalten lassen** (nur falls der Anbieter sperrt, z. B. Hetzner Cloud): Support-Anfrage „Bitte ausgehenden
   Port 25/465 für Server <Name/IP> freischalten – eigener Mailserver für Geschäftspostfächer, rDNS gesetzt, Abuse-Kontakt
   abuse@mail.<D>“. Hetzner schaltet erst nach der ersten bezahlten Rechnung frei. Antwort an Claude weiterleiten.
3. **Reverse DNS** (beim Anbieter, 2 Min.): PTR der IPv4 **und** der IPv6 auf `mx1.mail.<D>` setzen.
4. **DNS beim Registrar von `<D>`** (10 Min.): zuerst nur `mx1.mail.<D>` A → IPv4 und AAAA → IPv6. Nach der Installation schickt
   Claude dir die vollständige Liste zum Kopieren (SPF `spf.mail.<D>`, MX/DMARC/MTA-STS/TLS-RPT/DKIM der Zone `mail.<D>`,
   autoconfig/autodiscover, SRV, CAA). Die Hauptdomain `<D>` selbst (MX, SPF, Website) bleibt dabei **unverändert**.
5. **Tailscale-Anmeldung bestätigen** (2 Min.): Claude meldet den neuen Server bei Tailscale an; du bestätigst das Gerät im
   Tailscale-Admin (login.tailscale.com → Machines) und erlaubst in der ACL nur ryh-ccmail-01 und deinen Admin-Geräten den Zugriff.
6. **Abuse-Kontakt beim Anbieter** (2 Min.): im Kundenkonto als Abuse-/Technik-Kontakt `abuse@mail.<D>` eintragen (geht an
   Claudes Betriebspostfach und an deine Adresse). Prüfen, dass `abuse@<D>` und `postmaster@<D>` beim bisherigen Mailanbieter
   von `<D>` existieren.
7. **Postmaster-Konten** (nach der Installation, 15 Min.): Google Postmaster Tools (Domain `mail.<D>` bestätigen – den TXT-Eintrag
   nennt Claude), Microsoft SNDS + JMRP (Server-IPs), Yahoo Complaint Feedback Loop. Meldungen gehen an `abuse@mail.<D>`.
8. **Sicherungs-Passwort aufbewahren** (1 Min.): Claude legt das Passwort der externen Mailserver-Sicherung verdeckt auf
   ryh-ccmail-01 ab; übernimm es zusätzlich in deinen Passwortmanager. Es wird nie im Chat gezeigt – du liest es selbst über die
   Anbieter-Konsole des Mailservers ab: `grep RESTIC_PASSWORD /opt/ryhcc-mailops/.env`.
   Das Ziel der externen Sicherung (z. B. Hetzner Storage Box mit eigenem Unterbenutzer) bestellst du in Schritt 1 mit.
9. **Freigabe Kundendomains:** Domains von Kunden (auch sheslays.com.vn) werden **erst** umgestellt, wenn du es ausdrücklich
   freigibst (nach bestandener Go-live-Liste und 1–2 Wochen Aufwärmphase); bis dahin bleibt Zoho unverändert.

---
