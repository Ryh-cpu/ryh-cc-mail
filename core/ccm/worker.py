"""Worker: Versandjobs (gedrosselt, je Job fester Idempotency-Key), Virenprüfung der Anhänge (clamd), Aufwärmprüfung, Aufräumen.
Läuft als eigener Container mit der Datenbankrolle ccm_worker (CCM_WORKER_DB_DSN)."""
from __future__ import annotations

import base64
import json
import os
import socket
import struct
import time
from datetime import datetime, timedelta, timezone

from . import content as C
from . import db, resend
from .security import unseal

RPS = float(os.environ.get("CCM_SEND_RPS", "5"))          # Resend erlaubt 10/s je Team, für alle Mandanten zusammen
LEASE = "3 minutes"
BACKOFF = [60, 300, 900, 1800, 3600, 7200]
PUBLIC_URL = os.environ.get("CCM_PUBLIC_URL", "https://ccmail.beryh.com").rstrip("/")


def log(event: str, **kw):
    print(json.dumps({"svc": "ccm-worker", "event": event, **kw}, default=str), flush=True)


def _fmt(name: str | None, email: str) -> str:
    n = (name or "").replace('"', "").replace("<", "").replace(">", "").replace("\r", "").replace("\n", "").strip()
    return f'"{n}" <{email}>' if n else email


def build_payload(cur, job: dict) -> tuple[dict, str]:
    """Baut die Mail eines Jobs im Mandantenkontext. -> (payload, api_key)"""
    cur.execute("SELECT * FROM ccm.messages WHERE message_id = %s", (job["message_id"],))
    m = cur.fetchone()
    cur.execute("SELECT o.*, (o.logo_png IS NOT NULL) AS has_logo FROM ccm.orgs o WHERE org_id = %s", (job["org_id"],))
    o = cur.fetchone()
    cur.execute("SELECT * FROM ccm.sender_identities WHERE sender_id = %s", (m["sender_id"],))
    s = cur.fetchone()
    api_key = unseal(bytes(s["api_key_enc"]), str(s["sender_id"]))
    logo = f"{PUBLIC_URL}/brand/{o['org_id']}/logo.png" if o["has_logo"] else None
    cur.execute("""SELECT email, name, role, contact_id FROM ccm.message_recipients
                    WHERE job_id = %s AND status NOT IN ('suppressed','cancelled') ORDER BY role, email_norm""", (job["job_id"],))
    rcpts = cur.fetchall()
    if not rcpts:
        raise LookupError("no_recipients")
    subject, body = m["subject"], m["body_html"]
    if job["kind"] == "individual":
        r = rcpts[0]
        k = {}
        if r["contact_id"]:
            cur.execute("SELECT first_name, last_name, salutation FROM ccm.contacts WHERE contact_id = %s", (r["contact_id"],))
            k = cur.fetchone() or {}
        vals = C.values_for({**k, "email": r["email"]}, o["display_name"])
        subject, body = C.fill(subject, vals, escape=False), C.fill(body, vals, escape=True)
        to, cc, bcc = [_fmt(r["name"], r["email"])], [], []
    else:
        to = [_fmt(r["name"], r["email"]) for r in rcpts if r["role"] == "to"]
        cc = [_fmt(r["name"], r["email"]) for r in rcpts if r["role"] == "cc"]
        bcc = [r["email"] for r in rcpts if r["role"] == "bcc"]
        if not to:   # nur Cc/Bcc: Absender als To, damit niemand die Bcc-Liste sieht
            to = [s["from_email"]]
    payload = {"from": _fmt(s["from_name"], s["from_email"]), "to": to, "subject": C.safe_header(subject, 250),
               "html": C.layout(o, body, logo), "text": C.html_to_text(body) + C.text_footer(o),
               "tags": [{"name": "org", "value": o["org_id"].replace("-", "_")}, {"name": "job", "value": str(job["job_id"])}]}
    if cc:
        payload["cc"] = cc
    if bcc:
        payload["bcc"] = bcc
    if s["reply_to"]:
        payload["reply_to"] = s["reply_to"]
    if m["in_reply_to"]:
        payload["headers"] = {"In-Reply-To": m["in_reply_to"], "References": m["references_hdr"] or m["in_reply_to"]}
    cur.execute("""SELECT a.filename, a.content_type, a.data, a.scan_status FROM ccm.message_attachments ma
                    JOIN ccm.attachments a USING (attachment_id) WHERE ma.message_id = %s ORDER BY ma.position""", (m["message_id"],))
    atts = cur.fetchall()
    if any(a["scan_status"] != "clean" for a in atts):
        raise LookupError("attachment_not_clean")
    if atts:
        payload["attachments"] = [{"filename": a["filename"], "content_type": a["content_type"],
                                   "content": base64.b64encode(bytes(a["data"])).decode()} for a in atts]
    return payload, api_key


def send_round() -> int:
    with db.system() as cur:
        cur.execute("SELECT * FROM ccm.claim_jobs(%s, %s::interval)", (10, LEASE))
        jobs = cur.fetchall()
    for job in jobs:
        t0 = time.time()
        outcome, pid, err = "failed", None, None
        try:
            with db.tenant(job["org_id"]) as cur:
                payload, key = build_payload(cur, job)
            outcome, pid, err = resend.send(key, payload, job["provider_key"])
        except LookupError as e:
            outcome, err = "failed", str(e)
        except Exception as e:  # noqa: BLE001 – Job nicht verlieren, später erneut versuchen
            outcome, err = "retry", f"internal:{type(e).__name__}"
        retry_at = datetime.now(timezone.utc) + timedelta(seconds=BACKOFF[min(job["attempts"] - 1, len(BACKOFF) - 1)])
        with db.system() as cur:
            cur.execute("SELECT ccm.job_result(%s,%s,%s,%s,%s)", (job["job_id"], outcome, pid, err, retry_at))
        log("job", job=job["job_id"], org=job["org_id"], outcome=outcome, error=err, attempt=job["attempts"])
        time.sleep(max(0.0, 1.0 / RPS - (time.time() - t0)))
    return len(jobs)


def clamd_scan(data: bytes) -> tuple[str, str | None]:
    host, port = os.environ.get("CCM_CLAMD_HOST", "clamav"), int(os.environ.get("CCM_CLAMD_PORT", "3310"))
    with socket.create_connection((host, port), timeout=60) as s:
        s.sendall(b"zINSTREAM\0")
        for i in range(0, len(data), 65536):
            chunk = data[i:i + 65536]
            s.sendall(struct.pack("!I", len(chunk)) + chunk)
        s.sendall(struct.pack("!I", 0))
        reply = b""
        while not reply.endswith(b"\0"):
            part = s.recv(4096)
            if not part:
                break
            reply += part
    text = reply.rstrip(b"\0").decode(errors="replace")
    if text.endswith("OK"):
        return "clean", None
    if "FOUND" in text:
        return "infected", text.split(":", 1)[-1].replace("FOUND", "").strip()[:200]
    return "error", text[:200]


def scan_round() -> int:
    with db.system() as cur:
        cur.execute("SELECT * FROM ccm.pending_attachments(20)")
        todo = cur.fetchall()
    for a in todo:
        with db.tenant(a["org_id"]) as cur:
            cur.execute("SELECT data FROM ccm.attachments WHERE attachment_id = %s AND scan_status = 'pending' FOR UPDATE SKIP LOCKED",
                        (a["attachment_id"],))
            row = cur.fetchone()
            if not row:
                continue
            try:
                status, detail = clamd_scan(bytes(row["data"]))
            except OSError as e:
                log("scan_unavailable", error=type(e).__name__)
                return 0          # Scanner nicht erreichbar: Anhang bleibt 'pending' und wird nicht versendet
            cur.execute("UPDATE ccm.attachments SET scan_status = %s, scan_detail = %s, scanned_at = now() WHERE attachment_id = %s",
                        (status, detail, a["attachment_id"]))
        log("scan", attachment=a["attachment_id"], status=status)
    return len(todo)


def housekeeping():
    with db.system() as cur:
        cur.execute("SELECT ccm.cleanup()")
        cur.execute("SELECT org_id FROM ccm.active_orgs()")
        orgs = [r["org_id"] for r in cur.fetchall()]
        for org in orgs:
            cur.execute("SELECT ccm.warmup_review(%s) AS r", (org,))
            r = cur.fetchone()["r"]
            if r and not r.get("skipped"):
                log("warmup", org=org, **r)


def main():
    db.pool("CCM_WORKER_DB_DSN")
    last_house = 0.0
    while True:
        busy = 0
        try:
            busy += scan_round()
            busy += send_round()
            if time.time() - last_house > 600:
                housekeeping()
                last_house = time.time()
        except Exception as e:  # noqa: BLE001
            log("loop_error", error=type(e).__name__, detail=str(e)[:200])
            time.sleep(5)
        if not busy:
            time.sleep(2)


if __name__ == "__main__":
    main()
