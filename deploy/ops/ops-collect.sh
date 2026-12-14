#!/bin/bash
# Hostzustand für die Betreiber-API (GET /api/admin/ops/system, /mailservers, /storage, /backups) – cron alle 5 Minuten.
# Liest nur: Containerzustand des Projekts ryh-ccmail, Plattenplatz, Last, Speicher, Laufzeit des eigenen TLS-Zertifikats,
# Version (Commit, letzter Deploy), Datenbankgröße/Verbindungen/Migrationsstand, Größe der Sicherungen, Zustand der Mailserver
# (status.txt über den eingeschränkten SSH-Schlüssel wie mailcow/pull-status.sh; ohne MAILOPS_HOST: nicht konfiguriert).
# Schreibt ccm.ops_host_report(jsonb) (Migration 201) und /opt/ryh-ccmail/ops/host.json. Nie Inhalte, nie Geheimnisse.
#   bash ops-collect.sh            [--print]  zusätzlich JSON ausgeben
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
# shellcheck source=opslib.sh
. "$HERE/opslib.sh"
BACKUP_DIR=${BACKUP_DIR:-/opt/ryh-ccmail/backup}
TMP=$(mktemp -d); trap 'rm -rf "$TMP"' EXIT

# Dienste
docker ps -aq --filter label=com.docker.compose.project=ryh-ccmail | xargs -r docker inspect -f \
  '{{index .Config.Labels "com.docker.compose.service"}}|{{.State.Status}}|{{if .State.Health}}{{.State.Health.Status}}{{end}}|{{.State.StartedAt}}|{{.RestartCount}}' \
  > "$TMP/services" 2>/dev/null || true
# Platte
{ df -PB1 / | awk 'NR==2 {print "root", $2, $3, $4}'; df -PB1 /var/lib/docker | awk 'NR==2 {print "docker", $2, $3, $4}'; } > "$TMP/disk"
# Zertifikat des eigenen Hosts (über Caddy auf 127.0.0.1, SNI = öffentlicher Name)
HOST=$(envget CCM_PUBLIC_HOST); CERT_END=""
if [[ "$HOST" =~ ^[A-Za-z0-9.-]+$ ]]; then
  CERT_END=$(timeout 15 openssl s_client -connect 127.0.0.1:443 -servername "$HOST" </dev/null 2>/dev/null \
             | openssl x509 -noout -enddate 2>/dev/null | cut -d= -f2- || true)
fi
CERT_EPOCH=$( [ -n "$CERT_END" ] && date -d "$CERT_END" +%s 2>/dev/null || echo "")
# Version
REV=$(git -C "$OPS_REPO" rev-parse --short=12 HEAD 2>/dev/null || echo "")
LAST_DEPLOY=$(tail -n 1 /opt/ryh-ccmail/deploy.log 2>/dev/null || echo "")
CONTRACT=$(cat "$OPS_REPO/api/VERSION" 2>/dev/null || echo "")
# Datenbank (Superuser, nur Kennzahlen)
DBLINE=$(ops_psql "SELECT pg_database_size('ccm'), (SELECT count(*) FROM pg_stat_activity WHERE datname = 'ccm'),
                          (SELECT count(*) FROM public.ccm_migrations), (SELECT max(name) FROM public.ccm_migrations)" 2>/dev/null || echo "")
# Sicherungen
BDIR=$(du -sb "$BACKUP_DIR" 2>/dev/null | cut -f1 || echo 0)
BENC=$(du -sb "$BACKUP_DIR/restic" 2>/dev/null | cut -f1 || echo 0)
BPLAIN=$(find "$BACKUP_DIR" -maxdepth 1 -name 'ccm-*.dump' 2>/dev/null | wc -l)
# Mailserver (optional)
MHOST=$(envget MAILOPS_HOST); MCFG=$( { [ -n "$MHOST" ] || [ -n "$(envget MAILCOW_API_URL)" ]; } && echo 1 || echo 0)
: > "$TMP/mail"
if [ -n "$MHOST" ] && [[ "$MHOST" =~ ^[A-Za-z0-9.-]+$ ]] && [ -f /root/.ssh/ryhcc-mailops ]; then
  if timeout 30 ssh -i /root/.ssh/ryhcc-mailops -o BatchMode=yes -o ConnectTimeout=10 -o StrictHostKeyChecking=accept-new \
       -o UserKnownHostsFile=/root/.ssh/known_hosts.ryhcc-mailops "mailops@$MHOST" status > "$TMP/mail" 2>/dev/null; then
    echo "reachable 1" >> "$TMP/mail"
  else
    echo "reachable 0" > "$TMP/mail"
  fi
fi

J=$(python3 - "$TMP" "$HOST" "${CERT_EPOCH:-}" "$REV" "$LAST_DEPLOY" "$CONTRACT" "$DBLINE" "$BDIR" "$BENC" "$BPLAIN" "$MCFG" \
     "${MAILOPS_LABEL:-mailserver-1}" <<'PY'
import json, os, re, sys, time
tmp, host, cert, rev, last_deploy, contract, dbline, bdir, benc, bplain, mcfg, mlabel = sys.argv[1:]
now = int(time.time())
def read(n):
    p = os.path.join(tmp, n)
    return open(p).read().splitlines() if os.path.exists(p) else []
services = []
for l in read("services"):
    p = l.split("|")
    if len(p) >= 5 and p[0]:
        services.append({"name": p[0], "state": p[1], "health": p[2] or None, "started_at": p[3][:19] + "Z", "restarts": int(p[4] or 0)})
services.sort(key=lambda s: s["name"])
disk = {}
for l in read("disk"):
    n, total, used, avail = l.split()
    disk[n] = {"total_bytes": int(total), "used_bytes": int(used), "avail_bytes": int(avail),
               "used_pct": round(100 * int(used) / max(int(total), 1), 1)}
load = open("/proc/loadavg").read().split()[:3]
mem = {k: int(v.split()[0]) * 1024 for k, v in (l.split(":", 1) for l in open("/proc/meminfo")) if k in ("MemTotal", "MemAvailable")}
db = dbline.split("|") if dbline else []
deploy = last_deploy.split()
ms = []
mail = read("mail")
if mail:
    kv = {}
    findings = {"error": 0, "warn": 0}
    codes = []
    for l in mail:
        p = l.split()
        if len(p) >= 2 and p[0] in ("generated", "overall", "reachable"):
            kv[p[0]] = p[1]
        elif len(p) >= 2 and p[0] in ("error", "warn", "info") and re.fullmatch(r"[a-z][a-z0-9_.:-]{0,79}", p[1]):
            if p[0] != "info":
                findings[p[0]] += 1
                codes.append({"level": p[0], "code": p[1]})
            kv["v:" + p[1]] = p[2] if len(p) > 2 else None
    gen = int(kv["generated"]) if kv.get("generated", "").isdigit() else None
    age = now - gen if gen else None
    reach = kv.get("reachable") == "1"
    st = ("down" if not reach or "v:mailcow_down" in kv else "stale" if age is None or age > 900
          else "ok" if kv.get("overall") in ("ok", "info") else "degraded")
    num = lambda v: float(v) if v and re.fullmatch(r"-?\d+(\.\d+)?", v) else None
    ms.append({"label": mlabel, "status": st, "reachable": reach, "generated_at": gen, "age_s": age,
               "overall": kv.get("overall"), "findings": findings, "codes": codes[:30],
               # nur, wenn der Mailserver die Werte selbst meldet (status.txt), sonst null – keine erfundenen Werte
               "version": kv.get("v:mailcow_version") or kv.get("v:mailcow_version_drift"),
               "cert_days_left": num(kv.get("v:cert_days")), "load_1m": num(kv.get("v:load")),
               "disk_used_pct": num((kv.get("v:disk_used_pct") or "").rstrip("%"))})
out = {
    "collected_at": now, "services": services, "disk": disk,
    "load": {"1m": float(load[0]), "5m": float(load[1]), "15m": float(load[2]), "cpus": os.cpu_count()},
    "memory": {"total_bytes": mem.get("MemTotal"), "available_bytes": mem.get("MemAvailable")},
    "uptime_s": int(float(open("/proc/uptime").read().split()[0])),
    "cert": ({"not_after": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(int(cert))), "days_left": (int(cert) - now) // 86400}
             if cert.isdigit() else {"not_after": None, "days_left": None}),
    "version": {"commit": rev or None, "deployed_at": deploy[0] if deploy else None, "contract": contract or None},
    "database": ({"size_bytes": int(db[0]), "connections": int(db[1]), "migrations": int(db[2]), "last_migration": db[3]}
                 if len(db) == 4 else {}),
    "backups": {"dir_bytes": int(bdir or 0), "encrypted_bytes": int(benc or 0), "plain_files": int(bplain or 0)},
    "mail_configured": mcfg == "1", "mailservers": ms}
print(json.dumps(out, separators=(",", ":")))
PY
)
state_write host.json "$J"
ops_report ops_host_report "$J"
[ "${1:-}" = --print ] && printf '%s\n' "$J"
exit 0
