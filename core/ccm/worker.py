"""Worker: Versandjobs (gedrosselt, je Job fester Idempotency-Key), Virenprüfung der Anhänge (clamd), Aufwärmprüfung, Aufräumen.
Läuft als eigener Container mit der Datenbankrolle ccm_worker (CCM_WORKER_DB_DSN)."""
from __future__ import annotations

import base64
import hashlib
import json
import re
import uuid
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
    if job["kind"] == "campaign":
        # Newsletter: Einwilligung/Sperrliste erneut prüfen, Abmeldelink, Impressum, List-Unsubscribe (One-Click)
        from .w_campaigns import build_campaign_payload
        return build_campaign_payload(cur, job)
    # Geplante Nachricht (not_before): Rechte des Einreihenden und Versandmodus der Organisation gelten zum Versandzeitpunkt
    cur.execute("SELECT ccm.job_revalidate(%s) AS r", (job["job_id"],))
    if cur.fetchone()["r"]:
        raise LookupError("revalidation_failed")
    cur.execute("SELECT * FROM ccm.messages WHERE message_id = %s", (job["message_id"],))
    m = cur.fetchone()
    cur.execute("SELECT o.*, (o.logo_png IS NOT NULL) AS has_logo FROM ccm.orgs o WHERE org_id = %s", (job["org_id"],))
    o = cur.fetchone()
    cur.execute("SELECT * FROM ccm.sender_identities WHERE sender_id = %s", (m["sender_id"],))
    s = cur.fetchone()
    # Absenderidentität/Vertretung und Priorität (Strang Nachrichten-Extras); Identität wird hier erneut geprüft
    from . import w_msgextras as msgextras
    s, extra_headers = msgextras.job_identity(cur, job, s)
    api_key = unseal(bytes(s["api_key_enc"]), str(s["sender_id"]))
    logo = f"{PUBLIC_URL}/brand/{o['org_id']}/logo.png" if o["has_logo"] else None
    cur.execute("""SELECT email, name, role, contact_id FROM ccm.message_recipients
                    WHERE job_id = %s AND status NOT IN ('suppressed','cancelled') ORDER BY role, email_norm""", (job["job_id"],))
    rcpts = cur.fetchall()
    if not rcpts:
        raise LookupError("no_recipients")
    subject, body = m["subject"], m["body_html"]
    text_body = body
    if job["kind"] == "individual":
        r = rcpts[0]
        k = {}
        if r["contact_id"]:
            cur.execute("SELECT first_name, last_name, salutation, custom FROM ccm.contacts WHERE contact_id = %s", (r["contact_id"],))
            k = cur.fetchone() or {}
        vals = C.values_for({**k, "email": r["email"]}, o["display_name"])
        # Klickzählung (Opt-in der Organisation, nur reguläre Einzelnachrichten, nie je Empfänger): vor dem Einsetzen der
        # Platzhalter, damit personalisierte Links unverändert bleiben. Textfassung ohne Messlinks.
        text_body = C.fill(body, vals, escape=True)
        from . import tracking
        tr = tracking.for_job(cur, job)
        if tr:
            body = tr.body(body)
        subject, body = C.fill(subject, vals, escape=False), C.fill(body, vals, escape=True)
        to, cc, bcc = [_fmt(r["name"], r["email"])], [], []
    else:
        to = [_fmt(r["name"], r["email"]) for r in rcpts if r["role"] == "to"]
        cc = [_fmt(r["name"], r["email"]) for r in rcpts if r["role"] == "cc"]
        bcc = [r["email"] for r in rcpts if r["role"] == "bcc"]
        if not to:   # nur Cc/Bcc: Absender als To, damit niemand die Bcc-Liste sieht
            to = [s["from_email"]]
    payload = {"from": _fmt(s["from_name"], s["from_email"]), "to": to, "subject": C.safe_header(subject, 250),
               "html": C.layout(o, body, logo), "text": C.html_to_text(text_body) + C.text_footer(o),
               "tags": [{"name": "org", "value": o["org_id"].replace("-", "_")}, {"name": "job", "value": str(job["job_id"])}]}
    if cc:
        payload["cc"] = cc
    if bcc:
        payload["bcc"] = bcc
    if s["reply_to"]:
        payload["reply_to"] = s["reply_to"]
    payload["headers"] = {"Message-ID": f"<ccm-{job['job_id']}@{s['domain']}>"}   # Antworten finden so die Unterhaltung
    irt = (C.msgids(m["in_reply_to"]) or [None])[0]
    if irt:
        refs = C.msgids(m["references_hdr"])[-8:] or [irt]
        payload["headers"].update({"In-Reply-To": irt, "References": " ".join(refs)})
    cur.execute("""SELECT a.filename, a.content_type, a.data, a.scan_status FROM ccm.message_attachments ma
                    JOIN ccm.attachments a USING (attachment_id) WHERE ma.message_id = %s ORDER BY ma.position""", (m["message_id"],))
    atts = cur.fetchall()
    if any(a["scan_status"] != "clean" for a in atts):
        raise LookupError("attachment_not_clean")
    if atts:
        payload["attachments"] = [{"filename": a["filename"], "content_type": a["content_type"],
                                   "content": base64.b64encode(bytes(a["data"])).decode()} for a in atts]
    payload = msgextras.finish(cur, job, m, s, rcpts, payload, extra_headers)   # Kopfzeilen, Einladung je Job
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


# ---------------------------------------------------------------- Posteingang
RECEIVING_KEY = os.environ.get("RESEND_RECEIVING_KEY", "")
MAX_IN_ATTACHMENTS, MAX_IN_ATTACHMENT_BYTES = 10, 20 * 1024 * 1024
_CCM_ID = re.compile(r"<ccm-([0-9a-f-]{36})@", re.I)
_MSGID = re.compile(r"<[^<>\s]{1,490}>")


def _hdr(headers, name: str) -> str:
    if isinstance(headers, dict):
        for k, v in headers.items():
            if k.lower() == name:
                return v if isinstance(v, str) else " ".join(map(str, v))
    if isinstance(headers, list):
        for h in headers:
            if isinstance(h, dict) and str(h.get("name", "")).lower() == name:
                return str(h.get("value", ""))
    return ""


def _auth(headers) -> dict:
    ar = _hdr(headers, "authentication-results").lower()
    out = {}
    for k in ("spf", "dkim", "dmarc"):
        m = re.search(rf"\b{k}=(pass|fail|softfail|neutral|none|temperror|permerror)", ar)
        out[k] = ("pass" if m.group(1) == "pass" else "fail" if m.group(1) in ("fail", "softfail") else "none") if m else "none"
    return out


def _addrs(v) -> list[dict]:
    vals = v if isinstance(v, list) else ([v] if v else [])
    out = []
    for x in vals[:100]:
        name, email = C.parse_addr(str(x))
        if C.valid_email(email):
            out.append({"email": email, "name": (name or "")[:120] or None})
    return out


def _thread(cur, org: str, refs: list[str], subj_key: str, from_email: str) -> uuid.UUID | None:
    for r in reversed(refs):
        m = _CCM_ID.match(r)
        if m:
            try:
                uuid.UUID(m.group(1))
            except ValueError:
                continue
            cur.execute("""SELECT j.message_id, m.conversation_id FROM ccm.send_jobs j JOIN ccm.messages m USING (message_id)
                            WHERE j.job_id = %s""", (m.group(1),))
            row = cur.fetchone()
            if row:
                if row["conversation_id"]:
                    return row["conversation_id"]
                cur.execute("INSERT INTO ccm.conversations(org_id, subject, subject_key, folder, unread) "
                            "SELECT %s, subject, %s, 'inbox', true FROM ccm.messages WHERE message_id = %s RETURNING conversation_id",
                            (org, subj_key, row["message_id"]))
                cid = cur.fetchone()["conversation_id"]
                cur.execute("UPDATE ccm.messages SET conversation_id = %s WHERE message_id = %s", (cid, row["message_id"]))
                return cid
        cur.execute("SELECT conversation_id FROM ccm.inbound_messages WHERE message_id_hdr = %s AND conversation_id IS NOT NULL LIMIT 1", (r,))
        row = cur.fetchone()
        if row:
            return row["conversation_id"]
    if subj_key:
        cur.execute("""SELECT conversation_id FROM ccm.conversations WHERE subject_key = %s AND %s = ANY(participants)
                        AND last_message_at > now() - interval '30 days' ORDER BY last_message_at DESC LIMIT 1""", (subj_key, from_email))
        row = cur.fetchone()
        if row:
            return row["conversation_id"]
    return None


def store_inbound(cur, item: dict, data: dict):
    org = item["org_id"]
    headers = data.get("headers") or {}
    from_name, from_email = C.parse_addr(str(data.get("from") or ""))
    from_email = from_email if C.valid_email(from_email) else "unknown@invalid"
    msgid = (C.msgids(str(data.get("message_id") or _hdr(headers, "message-id"))) or [None])[0]
    irt = (C.msgids(_hdr(headers, "in-reply-to")) or [None])[0]
    refs = C.msgids(_hdr(headers, "references"))[-20:]
    refs_hdr = " ".join(refs)[-3900:] or None
    if irt and irt not in refs:
        refs.append(irt)
    subject = re.sub(r"[\r\n]+", " ", str(data.get("subject") or ""))[:250]
    text = str(data.get("text") or "")[:500000]
    html_ = C.clean_inbound_html(str(data.get("html") or ""))[:1000000] if data.get("html") else None
    if not text and html_:
        text = C.html_to_text(html_)[:500000]
    auth = _auth(headers)
    skey = C.subject_key(subject)

    atts = []
    for i, a in enumerate((data.get("attachments") or [])[:MAX_IN_ATTACHMENTS]):
        fn = re.sub(r"[\r\n/\\]", "_", str(a.get("filename") or f"attachment-{i + 1}"))[:200] or f"attachment-{i + 1}"
        url, size = a.get("download_url") or "", int(a.get("size") or 0)
        if not url or size > MAX_IN_ATTACHMENT_BYTES:
            continue
        blob = resend.download(url, MAX_IN_ATTACHMENT_BYTES)
        if blob is None:
            raise RuntimeError("attachment_download")
        if not blob:
            continue
        atts.append((fn, str(a.get("content_type") or "application/octet-stream")[:100], blob))

    cid = _thread(cur, org, refs, skey, from_email)
    spam = auth["dmarc"] == "fail" or (auth["spf"] == "fail" and auth["dkim"] != "pass")
    if cid is None:
        cur.execute("""INSERT INTO ccm.conversations(org_id, subject, subject_key, folder) VALUES (%s,%s,%s,%s)
                       RETURNING conversation_id""", (org, subject, skey, "spam" if spam else "inbox"))
        cid = cur.fetchone()["conversation_id"]
    cur.execute("""UPDATE ccm.inbound_messages SET conversation_id = %s, fetch_status = 'fetched', message_id_hdr = %s, in_reply_to = %s,
                          references_hdr = %s, from_email = %s, from_name = %s, to_addrs = %s, cc_addrs = %s, subject = %s,
                          body_html = %s, body_text = %s, auth = %s WHERE inbound_id = %s""",
                (cid, msgid, irt, refs_hdr, from_email, (from_name or "")[:200] or None, json.dumps(_addrs(data.get("to"))),
                 json.dumps(_addrs(data.get("cc"))), subject, html_, text, json.dumps(auth), item["inbound_id"]))
    for pos, (fn, ctype, blob) in enumerate(atts):
        cur.execute("""INSERT INTO ccm.attachments(org_id, direction, filename, content_type, size, sha256, data)
                       VALUES (%s,'in',%s,%s,%s,%s,%s) RETURNING attachment_id""",
                    (org, fn, ctype, len(blob), hashlib.sha256(blob).digest(), blob))
        aid = cur.fetchone()["attachment_id"]
        cur.execute("INSERT INTO ccm.inbound_attachments(org_id, inbound_id, attachment_id, position) VALUES (%s,%s,%s,%s)",
                    (org, item["inbound_id"], aid, pos))
    cur.execute("""UPDATE ccm.conversations SET unread = true, message_count = message_count + 1,
                          folder = CASE WHEN folder = 'archive' THEN 'inbox' ELSE folder END,
                          participants = (SELECT array_agg(DISTINCT p) FROM unnest(participants || %s::text) p),
                          last_from = %s, snippet = %s, has_attachments = has_attachments OR %s,
                          last_message_at = greatest(last_message_at, now()) WHERE conversation_id = %s""",
                (from_email, (from_name or from_email)[:200], C.snippet(text), bool(atts), cid))


def inbound_round() -> int:
    if not RECEIVING_KEY:
        return 0
    with db.system() as cur:
        cur.execute("SELECT * FROM ccm.pending_inbound(10)")
        todo = cur.fetchall()
    for item in todo:
        status, data = resend.get_received(RECEIVING_KEY, item["provider_email_id"])
        try:
            if status == "ok":
                with db.tenant(item["org_id"]) as cur:
                    store_inbound(cur, item, data)
                log("inbound", org=item["org_id"], inbound=item["inbound_id"], outcome="stored")
                continue
        except Exception as e:  # noqa: BLE001
            status = "retry"
            log("inbound_error", inbound=item["inbound_id"], error=type(e).__name__)
        give_up = status == "failed" or item["attempts"] + 1 >= 8
        with db.tenant(item["org_id"]) as cur:
            cur.execute("""UPDATE ccm.inbound_messages SET attempts = attempts + 1, fetch_status = %s,
                                  next_attempt_at = now() + make_interval(secs => %s) WHERE inbound_id = %s""",
                        ("failed" if give_up else "pending", min(60 * 2 ** item["attempts"], 3600), item["inbound_id"]))
        log("inbound", org=item["org_id"], inbound=item["inbound_id"], outcome="failed" if give_up else "retry")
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


def module_rounds():
    """Ausbaumodule ccm/w_<bereich>.py stellen ROUNDS = [funktion, ...] bereit; jede liefert die Zahl bearbeiteter Einträge."""
    import importlib
    import pkgutil
    from . import __path__ as pkg
    rounds = []
    for name in sorted(x.name for x in pkgutil.iter_modules(pkg) if x.name.startswith("w_")):
        rounds += list(getattr(importlib.import_module(f"ccm.{name}"), "ROUNDS", []))
    return rounds


def main():
    db.pool("CCM_WORKER_DB_DSN")
    last_house = 0.0
    extra = module_rounds()
    while True:
        busy = 0
        try:
            busy += scan_round()
            busy += send_round()
            busy += inbound_round()
            for r in extra:
                busy += r() or 0
            if time.time() - last_house > 600:
                housekeeping()
                last_house = time.time()
        except Exception as e:  # noqa: BLE001
            log("loop_error", error=type(e).__name__)   # keine Details: können Adressen enthalten
            db.ops_event("worker", "loop_error:" + type(e).__name__)
            time.sleep(5)
        if not busy:
            time.sleep(2)


if __name__ == "__main__":
    main()
