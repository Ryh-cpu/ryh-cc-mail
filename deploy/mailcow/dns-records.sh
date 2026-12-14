#!/bin/bash
# RyhCC Mail – DNS-Einträge für den Business-Mailserver ausgeben (ändert nichts, fragt nichts ab).
#
#   bash dns-records.sh <plattform-domain> <ipv4> [<ipv6>|-]
#   z. B. bash dns-records.sh example.net 203.0.113.10 2001:db8::10
#
# Optional: MAIL_SUB (Standard mail → mx1.mail.<plattform-domain>), STS_ID (MTA-STS-Policy-ID, Standard UTC-Zeitstempel;
# nur ändern, wenn sich die Policy ändert), CUSTOMER_EXAMPLE (Beispiel-Kundendomain im Abschnitt 3).
# Ausgabe im Zonendatei-Format; Zeilen mit ';' sind Erläuterungen. Abschnitt 3 entspricht core/ccm/dnscheck.py
# (expected_records) – geprüft in core/tests/test_mailserver_scripts.py und deploy/mailcow/selftest.sh.
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=lib.sh
. "$HERE/lib.sh"

D=${1:-}; V4=${2:-}; V6=${3:--}
D=${D,,}; D=${D%.}
valid_fqdn "$D" || die "Plattform-Domain ungültig: '$D'"
valid_ipv4 "$V4" || die "IPv4 ungültig: '$V4'"
[ "$V6" = - ] || valid_ipv6 "$V6" || die "IPv6 ungültig: '$V6'"
SUB=${MAIL_SUB:-mail}
valid_fqdn "$SUB.$D" || die "MAIL_SUB ungültig"
STS_ID=${STS_ID:-$(date -u +%Y%m%d%H%M)}
[[ "$STS_ID" =~ ^[A-Za-z0-9]{1,32}$ ]] || die "STS_ID ungültig"
CUST=${CUSTOMER_EXAMPLE:-kunde.example}

Z="$SUB.$D"                 # Mail-Zone der Plattform (Berichte, abuse/postmaster, SPF-Include)
MX="mx1.$Z"                 # Mail-Host (MX-Ziel, PTR, Zertifikat)
SPF_INC="spf.$Z"
RUA="dmarc-reports@$Z"
TLSRUA="tls-reports@$Z"
SPF_IPS="ip4:$V4"; [ "$V6" = - ] || SPF_IPS="$SPF_IPS ip6:$V6"

r() { printf '%-44s 3600 IN %-5s %s\n' "$1." "$2" "$3"; }

cat <<EOF
; RyhCC Mail – DNS-Einträge für den Business-Mailserver (Plattform-Domain $D)
; Erzeugt mit deploy/mailcow/dns-records.sh. TTL 3600 (vor einem IP-Wechsel auf 300 senken).
;
; Variablen für /opt/ryh-ccmail/.env auf ryh-ccmail-01:
;   CCM_MAIL_HOST=$MX
;   CCM_MAIL_SPF_INCLUDE=$SPF_INC
;   CCM_DMARC_RUA=$RUA
;   CCM_TLSRPT_RUA=$TLSRUA
;
; == 1. Beim Server-Anbieter: Reverse DNS (PTR) ==
; PTR $V4 -> $MX.
EOF
[ "$V6" = - ] || echo "; PTR $V6 -> $MX."
[ "$V6" != - ] || echo "; (keine IPv6 angegeben – ohne IPv6 kein AAAA/PTR v6; Mailcow dann mit ENABLE_IPV6=false)"
cat <<EOF
;
; == 2. Beim DNS-Anbieter der Plattform-Domain $D (nur die Zone $Z, die Hauptdomain bleibt unberührt) ==
; Mail-Host (A/AAAA = PTR, FCrDNS) und SPF für den HELO-Namen
EOF
r "$MX" A "$V4"
[ "$V6" = - ] || r "$MX" AAAA "$V6"
r "$MX" TXT "\"v=spf1 a -all\""
echo "; SPF-Include für alle Kundendomains (IP-Wechsel = nur dieser Eintrag)"
r "$SPF_INC" TXT "\"v=spf1 $SPF_IPS -all\""
echo "; Mail-Zone der Plattform: Postfächer reports@/ops@, Aliasse postmaster@ abuse@ dmarc-reports@ tls-reports@"
r "$Z" MX "10 $MX."
r "$Z" TXT "\"v=spf1 include:$SPF_INC -all\""
echo "; DKIM der Mail-Zone: Wert nach der Installation mit 'configure.sh dkim' ausgeben (Selektor dkim, 2048 Bit)"
echo "; dkim._domainkey.$Z. 3600 IN TXT \"v=DKIM1; k=rsa; p=<aus Mailcow>\""
r "_dmarc.$Z" TXT "\"v=DMARC1; p=none; rua=mailto:$RUA; adkim=r; aspf=r\""
echo "; Erlaubt DMARC-Berichte fremder Domains (Kundendomains) an $RUA (RFC 7489 §7.1)"
r "*._report._dmarc.$Z" TXT "\"v=DMARC1\""
echo "; MTA-STS und TLS-Berichte (Policy liefert der Mail-Host unter https://mta-sts.$Z/.well-known/mta-sts.txt)"
r "_mta-sts.$Z" TXT "\"v=STSv1; id=$STS_ID\""
r "mta-sts.$Z" CNAME "$MX."
r "_smtp._tls.$Z" TXT "\"v=TLSRPTv1; rua=mailto:$TLSRUA\""
echo "; Client-Einrichtung (Thunderbird, Outlook, Apple Mail, RFC 6186/8314)"
r "autoconfig.$Z" CNAME "$MX."
r "autodiscover.$Z" CNAME "$MX."
r "_autodiscover._tcp.$Z" SRV "0 1 443 $MX."
r "_submissions._tcp.$Z" SRV "0 1 465 $MX."
r "_submission._tcp.$Z" SRV "0 1 587 $MX."
r "_imaps._tcp.$Z" SRV "0 1 993 $MX."
r "_imap._tcp.$Z" SRV "0 0 0 ."
r "_pop3._tcp.$Z" SRV "0 0 0 ."
r "_pop3s._tcp.$Z" SRV "0 0 0 ."
echo "; Nur Let's Encrypt darf Zertifikate für die Mail-Zone ausstellen"
r "$Z" CAA "0 issue \"letsencrypt.org\""
cat <<EOF
;
; == 3. Je Kundendomain (Beispiel $CUST) – der DNS-Assistent von RyhCC Mail zeigt die echten Werte ==
; Pflicht: Eigentum, MX, SPF, DKIM. Empfohlen: DMARC (nach 2–4 Wochen sauberer Berichte p=quarantine).
; Optional (je Domain in RyhCC Mail einschaltbar): MTA-STS, TLS-RPT. Autodiscover/Autoconfig für Mail-Programme.
; Marketing-Subdomains (notify.*) bekommen NUR die Resend-Einträge – nie diesen MX/SPF.
EOF
r "_ryhcc-verify.$CUST" TXT "\"ryhcc-verify=<token aus RyhCC Mail>\""
r "$CUST" MX "10 $MX."
r "$CUST" TXT "\"v=spf1 include:$SPF_INC ~all\""
r "dkim._domainkey.$CUST" TXT "\"<DKIM-Wert aus RyhCC Mail>\""
r "_dmarc.$CUST" TXT "\"v=DMARC1; p=none; rua=mailto:$RUA; adkim=r; aspf=r\""
r "autodiscover.$CUST" CNAME "$MX."
r "autoconfig.$CUST" CNAME "$MX."
r "_mta-sts.$CUST" TXT "\"v=STSv1; id=<JJJJMMTTHHMM>\""
r "mta-sts.$CUST" CNAME "$MX."
r "_smtp._tls.$CUST" TXT "\"v=TLSRPTv1; rua=mailto:$TLSRUA\""
