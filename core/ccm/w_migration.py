"""Strang Migrationscenter, Worker-Runden (Kopiermaschine IMAP → IMAP). Siehe docs/MIGRATION.md.

- preflight_round: Quelle anmelden, Ordner mit Anzahl/Größe auflisten, Ordnerplan anlegen (Sonderordner, Gmail-Labels,
  Ausschlüsse), Dauer schätzen.
- copy_round: einen fälligen Job (Lease, höchstens CCM_MIGRATION_MAX_PER_ORG gleichzeitig je Organisation) für eine
  Zeitscheibe (CCM_MIGRATION_SLICE_SECONDS) bearbeiten: je Ordner ab dem Wiederaufnahmepunkt (UIDVALIDITY + letzte UID)
  in UID-Blöcken lesen, Dubletten über HMAC-Hash (Message-ID + Größe + Datum) überspringen, per APPEND mit Flags und
  INTERNALDATE ins Ziel-Postfach schreiben (Dovecot-Master-Benutzer), Fortschritt nach jeder Nachricht festschreiben.
  Gedrosselt (Nachrichten/s, Bytes/s, Tageslimit des Anbieters). Pause/Abbruch wirken spätestens nach der laufenden
  Nachricht. Fehler: Wiederholung mit Backoff; Anmeldefehler/fehlende Zugangsdaten → pausiert mit Grundcode.
- housekeeping_round: Zugangsdaten nach Abschluss bzw. 7 Tagen löschen, alte Dubletten-Hashes entfernen.

Absturzsicherheit: Vor jedem APPEND wird inflight_uid festgeschrieben. Bricht der Lauf danach ab, prüft die Wiederaufnahme
für genau diese Nachricht per Message-ID im Zielordner, ob sie schon angekommen ist (kein Duplikat).
Logs enthalten nur Job-ID, Organisation, Ergebnis und Grundcodes – nie Adressen, Betreffe, Ordnernamen oder Zugangsdaten."""
from __future__ import annotations

import json
import os
import time
from datetime import datetime, timedelta, timezone

from . import db, migrate_imap as M
from .migrate_imap import AppendRejected, MigrationError
from .security import unseal

LEASE = "5 minutes"
SLICE_SECONDS = float(os.environ.get("CCM_MIGRATION_SLICE_SECONDS", "20"))
MAX_PER_ORG = int(os.environ.get("CCM_MIGRATION_MAX_PER_ORG", "2"))
MAX_MPS = float(os.environ.get("CCM_MIGRATION_MAX_MPS", "20"))           # 0 = unbegrenzt
MAX_BPS = float(os.environ.get("CCM_MIGRATION_MAX_BPS", str(10 * M.MB)))
EST_BPS = float(os.environ.get("CCM_MIGRATION_EST_BPS", str(2 * M.MB)))  # Annahme für die Dauerschätzung
FETCH_CHUNK = 100
RETRY_MAX = 10
BACKOFF = [60, 120, 300, 600, 1200, 1800, 3600]
ISSUE_CAP = 5000
MAX_FOLDERS = 500
PREFLIGHT_SIZE_CAP = 20000
TARGET_RECHECK = 600
HOUSE_INTERVAL = 600
CRED_TTL_DAYS = 7

# In Tests ersetzbar (Attrappen mit derselben Schnittstelle wie migrate_imap.ImapConnection)
CONNECT_SOURCE = M.connect_source
CONNECT_TARGET = M.connect_target
TARGET_CONFIGURED = M.target_configured
SLEEP = time.sleep
_state = {"house": 0.0}


def log(event: str, **kw):
    print(json.dumps({"svc": "ccm-worker", "mod": "migration", "event": event, **kw}, default=str), flush=True)


def key_env() -> dict:
    k = os.environ.get("CCM_MIGRATION_KEY", "")
    if not k:
        raise MigrationError("migration_key_missing")
    return {"CCM_SECRET_KEY": k}


def aad(job_id) -> str:
    return f"ccm-migration:{job_id}"


def _credentials(job: dict) -> tuple[str, str]:
    if not job.get("cred_enc"):
        raise MigrationError("credentials_required")
    try:
        d = json.loads(unseal(bytes(job["cred_enc"]), aad(job["job_id"]), env=key_env()))
    except MigrationError:
        raise
    except Exception:  # noqa: BLE001 – falscher Schlüssel/manipuliert: nie Details
        raise MigrationError("credentials_unreadable") from None
    if d.get("rt"):                                   # OAuth2 (ab 2.13.0): kurzlebiges Zugriffstoken je Verbindung
        return d.get("u") or job["source_username"], M.oauth_access_token(job["source_type"], d["rt"])
    return d.get("u") or job["source_username"], d.get("p") or ""


JOB_SQL = """SELECT j.*, p.source_type, p.host, p.port, p.security, p.auth_method, p.options,
                    m.address, m.status AS mailbox_status, m.sync_state AS mailbox_sync, m.quota_bytes, m.used_bytes
               FROM ccm.migration_jobs j JOIN ccm.migration_projects p ON p.project_id = j.project_id
               JOIN ccm.mailboxes m ON m.mailbox_id = j.mailbox_id WHERE j.job_id = %s"""


def _load(org: str, job_id) -> dict | None:
    with db.tenant(org) as cur:
        cur.execute(JOB_SQL, (job_id,))
        return cur.fetchone()


def _project(job: dict) -> dict:
    return {k: job[k] for k in ("source_type", "host", "port", "security", "auth_method")}


# ===================================================================================================== Vorabprüfung
def preflight_round() -> int:
    with db.system() as cur:
        cur.execute("SELECT * FROM ccm.migration_claim('preflight', interval '10 minutes', 0)")
        row = cur.fetchone()
    if not row:
        return 0
    org, job_id = row["org_id"], row["job_id"]
    job = _load(org, job_id)
    if job is None:
        return 0
    src = None
    try:
        user, secret = _credentials(job)
        src = CONNECT_SOURCE(_project(job), user, secret)
        del secret
        result, plan = _preflight(src, job)
    except MigrationError as e:
        with db.tenant(org) as cur:
            cur.execute("""UPDATE ccm.migration_jobs SET preflight_state = 'failed', preflight_error = %s, preflight_at = now(),
                                  preflight_lease_until = NULL, updated_at = now() WHERE job_id = %s""", (e.code, job_id))
        log("preflight", job=job_id, org=org, outcome="failed", code=e.code)
        return 1
    except Exception as e:  # noqa: BLE001
        with db.tenant(org) as cur:
            cur.execute("""UPDATE ccm.migration_jobs SET preflight_state = 'failed', preflight_error = 'internal_error',
                                  preflight_lease_until = NULL, updated_at = now() WHERE job_id = %s""", (job_id,))
        log("preflight", job=job_id, org=org, outcome="failed", code="internal:" + type(e).__name__)
        return 1
    finally:
        if src is not None:
            src.close()
    _store_plan(org, job_id, plan, result)
    log("preflight", job=job_id, org=org, outcome="ok", folders=len(plan))
    return 1


def _preflight(src, job: dict) -> tuple[dict, list[dict]]:
    opts = M.project_options(job["options"])
    folders = src.list_folders()
    warnings = []
    if len(folders) > MAX_FOLDERS:
        folders, warnings = folders[:MAX_FOLDERS], ["too_many_folders"]
    plan = M.plan_folders(folders, job["source_type"], opts)
    too_large = 0
    for p in plan:
        p["messages_total"], p["bytes_total"] = 0, 0
        if p["exclude_reason"] in ("not_selectable", "non_mail_folder"):
            continue
        try:
            src.select(p["source_name"])
            uids = src.uids_after(0)
        except MigrationError as e:
            if e.retry:
                raise
            p["selected"], p["exclude_reason"] = False, "folder_unavailable"
            continue
        sample = uids[-PREFLIGHT_SIZE_CAP:]
        sizes = src.sizes(sample) if sample else {}
        total = sum(sizes.values())
        if sample and len(uids) > len(sample):
            total = int(total * len(uids) / len(sample))          # Hochrechnung für sehr große Ordner
        p["messages_total"], p["bytes_total"] = len(uids), total
        if p["selected"]:
            too_large += sum(1 for s in sizes.values() if s > int(opts["max_message_bytes"]))
    sel = [p for p in plan if p["selected"]]
    sel_msgs, sel_bytes = sum(p["messages_total"] for p in sel), sum(p["bytes_total"] for p in sel)
    est = sel_bytes / max(min(EST_BPS, MAX_BPS or EST_BPS), 1) + sel_msgs * 0.05
    daily = M.PRESETS.get(job["source_type"], {}).get("daily_bytes")
    if daily and sel_bytes > daily:
        est += (sel_bytes // daily) * 86400
        warnings.append("provider_daily_limit")
    if too_large:
        warnings.append("messages_too_large")
    free = None if job["quota_bytes"] is None else int(job["quota_bytes"]) - int(job["used_bytes"] or 0)
    if free is not None and sel_bytes > free:
        warnings.append("quota_insufficient")
    result = {"folders_count": len(plan), "messages": sum(p["messages_total"] for p in plan),
              "bytes": sum(p["bytes_total"] for p in plan), "selected_messages": sel_msgs, "selected_bytes": sel_bytes,
              "too_large_messages": too_large, "estimate_seconds": int(est), "warnings": warnings,
              "max_message_bytes": int(opts["max_message_bytes"])}
    return result, plan


def _store_plan(org: str, job_id, plan: list[dict], result: dict):
    with db.tenant(org) as cur:
        names = []
        for p in plan:
            names.append(p["source_name"])
            cur.execute("""INSERT INTO ccm.migration_folders(org_id, job_id, source_name, delimiter, special_use, target_name,
                                                             selected, exclude_reason, dedupe_scope, position, messages_total,
                                                             bytes_total)
                           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                           ON CONFLICT (job_id, source_name) DO UPDATE SET
                             delimiter = EXCLUDED.delimiter, special_use = EXCLUDED.special_use,
                             exclude_reason = EXCLUDED.exclude_reason, dedupe_scope = EXCLUDED.dedupe_scope,
                             position = EXCLUDED.position, messages_total = EXCLUDED.messages_total,
                             bytes_total = EXCLUDED.bytes_total, updated_at = now(),
                             selected = CASE WHEN ccm.migration_folders.user_set AND EXCLUDED.exclude_reason IS DISTINCT FROM
                                                  'not_selectable' THEN ccm.migration_folders.selected ELSE EXCLUDED.selected END,
                             target_name = CASE WHEN ccm.migration_folders.user_set THEN ccm.migration_folders.target_name
                                                ELSE EXCLUDED.target_name END""",
                        (org, job_id, p["source_name"], p["delimiter"], p["special_use"], p["target_name"], p["selected"],
                         p["exclude_reason"], p["dedupe_scope"], p["position"], p["messages_total"], p["bytes_total"]))
        cur.execute("""DELETE FROM ccm.migration_folders WHERE job_id = %s AND NOT (source_name = ANY(%s))
                          AND messages_done = 0 AND last_uid = 0""", (job_id, names))
        cur.execute("""UPDATE ccm.migration_folders SET status = CASE WHEN selected THEN
                              CASE WHEN status = 'excluded' THEN 'pending' ELSE status END ELSE 'excluded' END
                        WHERE job_id = %s""", (job_id,))
        _recount(cur, job_id)
        cur.execute("""UPDATE ccm.migration_jobs SET preflight_state = 'ok', preflight = %s, preflight_at = now(),
                              preflight_error = NULL, preflight_lease_until = NULL, updated_at = now() WHERE job_id = %s""",
                    (json.dumps(result), job_id))
    with db.system() as cur:
        cur.execute("SELECT ccm.migration_log(%s,%s,'migration.preflight.done',%s)",
                    (org, job_id, json.dumps({"folders": result["folders_count"], "messages": result["selected_messages"]})))


def _recount(cur, job_id):
    cur.execute("""UPDATE ccm.migration_jobs j SET folders_total = s.n, messages_total = s.m, bytes_total = s.b, updated_at = now()
                     FROM (SELECT count(*) AS n, coalesce(sum(messages_total), 0) AS m, coalesce(sum(bytes_total), 0) AS b
                             FROM ccm.migration_folders WHERE job_id = %s AND selected) s
                    WHERE j.job_id = %s""", (job_id, job_id))


# ===================================================================================================== Kopieren
class _Stop(Exception):
    def __init__(self, why: str):
        super().__init__(why)
        self.why = why


def copy_round() -> int:
    with db.system() as cur:
        cur.execute("SELECT * FROM ccm.migration_claim('copy', %s::interval, %s)", (LEASE, MAX_PER_ORG))
        row = cur.fetchone()
    if not row:
        return 0
    org, job_id = row["org_id"], row["job_id"]
    t0 = time.time()
    job = _load(org, job_id)
    if job is None:
        return 0
    if job["status"] == "cancelling":
        _finish(org, job_id, "cancelled")
        return 1
    if job["mailbox_status"] in ("deleting", "deleted"):
        _finish(org, job_id, "failed", "mailbox_unavailable")
        return 1
    if not TARGET_CONFIGURED() or job["mailbox_sync"] != "synced" or job["mailbox_status"] != "active":
        _release(org, job_id, t0, status="target_pending_infrastructure", wait="target_pending_infrastructure",
                 delay=TARGET_RECHECK)
        return 0
    if not job["cred_enc"]:
        _release(org, job_id, t0, status="paused", error="credentials_required")
        return 1
    daily = M.PRESETS.get(job["source_type"], {}).get("daily_bytes")
    now = datetime.now(timezone.utc)
    if daily and job["window_start"] and now < job["window_start"] + timedelta(days=1) and job["window_bytes"] >= daily:
        _release(org, job_id, t0, status="queued", wait="provider_daily_limit",
                 at=job["window_start"] + timedelta(days=1))
        return 0
    src = tgt = None
    try:
        user, secret = _credentials(job)
        src = CONNECT_SOURCE(_project(job), user, secret)
        del secret
        tgt = CONNECT_TARGET(job["address"])
        with db.tenant(org) as cur:
            cur.execute("""UPDATE ccm.migration_jobs SET status = 'running', started_at = coalesce(started_at, now()),
                                  wait_reason = NULL, updated_at = now(),
                                  window_start = CASE WHEN window_start IS NULL OR window_start < now() - interval '1 day'
                                                      THEN now() ELSE window_start END,
                                  window_bytes = CASE WHEN window_start IS NULL OR window_start < now() - interval '1 day'
                                                      THEN 0 ELSE window_bytes END
                            WHERE job_id = %s AND status IN ('queued','running','target_pending_infrastructure')
                            RETURNING window_start, window_bytes""", (job_id,))
            w = cur.fetchone()
        if not w:                                        # inzwischen pausiert/abgebrochen
            raise _Stop("status_changed")
        job.update(w)
        outcome = _run_slice(org, job, src, tgt, t0 + SLICE_SECONDS, daily)
    except _Stop as s:
        outcome = s.why
    except MigrationError as e:
        _error(org, job, t0, e)
        return 1
    except Exception as e:  # noqa: BLE001 – Job nicht verlieren
        _error(org, job, t0, MigrationError("internal_error", retry=True), detail=type(e).__name__)
        return 1
    finally:
        for c in (src, tgt):
            if c is not None:
                c.close()
    if outcome == "completed":
        _finish(org, job_id, "completed")
    elif outcome == "cancelling":
        _finish(org, job_id, "cancelled")
    elif outcome == "daily_limit":
        _release(org, job_id, t0, status="queued", wait="provider_daily_limit",
                 at=job["window_start"] + timedelta(days=1))
    else:                                                # Zeitscheibe zu Ende, pausiert oder Status geändert
        _release(org, job_id, t0, attempts_reset=True)
    log("slice", job=job_id, org=org, outcome=outcome, seconds=round(time.time() - t0, 1))
    return 1


def _run_slice(org: str, job: dict, src, tgt, deadline: float, daily: int | None) -> str:
    opts = M.project_options(job["options"])
    max_bytes = int(opts["max_message_bytes"])
    salt = bytes(job["dedupe_salt"])
    with db.tenant(org) as cur:
        cur.execute("""SELECT * FROM ccm.migration_folders WHERE job_id = %s AND selected AND status IN ('pending','running')
                        ORDER BY position""", (job["job_id"],))
        folders = cur.fetchall()
    if not folders:
        return "completed"
    target_folders = tgt.list_folders()
    sent = {"n": 0, "b": 0, "t": time.time()}
    for f in folders:
        tname = M.resolve_target_folder(target_folders, f["target_name"], f["special_use"])
        try:
            st = src.select(f["source_name"])
        except MigrationError as e:
            if e.retry:
                raise
            _folder_error(org, job["job_id"], f["folder_id"], e.code)
            continue
        tgt.ensure_folder(tname)
        if f["uidvalidity"] is not None and int(f["uidvalidity"]) != int(st["uidvalidity"]):
            # UIDVALIDITY geändert: Ordner neu lesen; die Dublettenprüfung verhindert doppelte Nachrichten im Ziel
            f["last_uid"], f["inflight_uid"] = 0, None
            with db.tenant(org) as cur:
                cur.execute("""UPDATE ccm.migration_folders SET uidvalidity = %s, last_uid = 0, inflight_uid = NULL,
                                      uidvalidity_resets = uidvalidity_resets + 1, status = 'running', updated_at = now()
                                WHERE folder_id = %s""", (st["uidvalidity"], f["folder_id"]))
        elif f["uidvalidity"] is None or f["status"] != "running":
            with db.tenant(org) as cur:
                cur.execute("UPDATE ccm.migration_folders SET uidvalidity = %s, status = 'running', updated_at = now() "
                            "WHERE folder_id = %s", (st["uidvalidity"], f["folder_id"]))
        uids = src.uids_after(int(f["last_uid"]))
        for i in range(0, len(uids), FETCH_CHUNK):
            chunk = uids[i:i + FETCH_CHUNK]
            metas = {m.uid: m for m in src.fetch_meta(chunk)}
            for uid in chunk:
                if time.time() >= deadline:
                    return "slice_done"
                m = metas.get(uid)
                res = _copy_one(src, tgt, f, tname, m, uid, salt, max_bytes, org, job["job_id"])
                status, wbytes = _commit(org, job["job_id"], f, uid, res)
                if res.get("bytes"):
                    sent["n"] += 1
                    sent["b"] += res["bytes"]
                    _throttle(sent, deadline)
                if status in ("paused", "cancelling", "cancelled"):
                    return "cancelling" if status in ("cancelling", "cancelled") else "paused"
                if daily and wbytes >= daily:
                    return "daily_limit"
        with db.tenant(org) as cur:
            cur.execute("""UPDATE ccm.migration_folders SET status = 'done', inflight_uid = NULL, updated_at = now()
                            WHERE folder_id = %s AND status = 'running'""", (f["folder_id"],))
            cur.execute("UPDATE ccm.migration_jobs SET folders_done = folders_done + 1, updated_at = now() WHERE job_id = %s",
                        (job["job_id"],))
    return "completed"


def _copy_one(src, tgt, f: dict, tname: str, m, uid: int, salt: bytes, max_bytes: int, org: str, job_id) -> dict:
    """-> {"kind": done|duplicate|skipped|failed, "reason", "bytes", "hashes"}"""
    if m is None:
        return {"kind": "skipped", "reason": "vanished"}
    if M.is_deleted(m.flags):
        return {"kind": "skipped", "reason": "marked_deleted", "size": m.size}
    if m.size > max_bytes:
        return {"kind": "skipped", "reason": "too_large", "size": m.size}
    key = M.message_key(m)
    hf, hg = M.dedupe_hash(salt, "f:" + tname, key), M.dedupe_hash(salt, "g", key)
    with db.tenant(org) as cur:
        cur.execute("SELECT hash FROM ccm.migration_dedupe WHERE job_id = %s AND hash = ANY(%s)", (job_id, [hf, hg]))
        seen = {bytes(r["hash"]) for r in cur.fetchall()}
    if hf in seen or (f["dedupe_scope"] == "global" and hg in seen):
        return {"kind": "duplicate", "hashes": [hf, hg]}
    mid = M.parse_message_id(m.header)
    if f.get("inflight_uid") and int(f["inflight_uid"]) == uid and mid and tgt.has_message_id(tname, mid):
        # Abbruch nach APPEND vor dem Festschreiben: Nachricht ist schon im Ziel
        return {"kind": "done", "bytes": m.size, "hashes": [hf, hg], "resumed": True}
    data = src.fetch_message(uid)
    if not data:
        return {"kind": "skipped", "reason": "vanished", "size": m.size}
    if len(data) > max_bytes:
        return {"kind": "skipped", "reason": "too_large", "size": len(data)}
    with db.tenant(org) as cur:
        cur.execute("UPDATE ccm.migration_folders SET inflight_uid = %s WHERE folder_id = %s", (uid, f["folder_id"]))
    f["inflight_uid"] = uid
    try:
        tgt.append(tname, M.clean_flags(m.flags), m.internaldate, data)
    except AppendRejected as e:
        return {"kind": "failed", "reason": e.code, "size": len(data)}
    finally:
        del data
    return {"kind": "done", "bytes": m.size, "hashes": [hf, hg]}


def _commit(org: str, job_id, f: dict, uid: int, res: dict) -> tuple[str, int]:
    k = res["kind"]
    with db.tenant(org) as cur:
        for h in res.get("hashes") or []:
            if k in ("done",):
                cur.execute("INSERT INTO ccm.migration_dedupe(org_id, job_id, hash) VALUES (%s,%s,%s) ON CONFLICT DO NOTHING",
                            (org, job_id, h))
        b = int(res.get("bytes") or 0)
        cur.execute(f"""UPDATE ccm.migration_folders SET last_uid = greatest(last_uid, %s), inflight_uid = NULL,
                               messages_done = messages_done + %s, messages_skipped = messages_skipped + %s,
                               messages_duplicate = messages_duplicate + %s, messages_failed = messages_failed + %s,
                               bytes_done = bytes_done + %s, updated_at = now() WHERE folder_id = %s""",
                    (uid, int(k == "done"), int(k == "skipped"), int(k == "duplicate"), int(k == "failed"), b, f["folder_id"]))
        f["inflight_uid"], f["last_uid"] = None, uid
        cur.execute("""UPDATE ccm.migration_jobs SET messages_done = messages_done + %s, messages_skipped = messages_skipped + %s,
                              messages_duplicate = messages_duplicate + %s, messages_failed = messages_failed + %s,
                              bytes_done = bytes_done + %s, window_bytes = window_bytes + %s, updated_at = now()
                        WHERE job_id = %s RETURNING status, window_bytes, messages_skipped + messages_failed AS issues""",
                    (int(k == "done"), int(k == "skipped"), int(k == "duplicate"), int(k == "failed"), b, b, job_id))
        j = cur.fetchone()
        if k in ("skipped", "failed") and j["issues"] <= ISSUE_CAP:
            cur.execute("""INSERT INTO ccm.migration_issues(org_id, job_id, folder_id, uid, size, kind, reason)
                           VALUES (%s,%s,%s,%s,%s,%s,%s)""", (org, job_id, f["folder_id"], uid, res.get("size"), k, res["reason"]))
    return j["status"], int(j["window_bytes"])


def _throttle(sent: dict, deadline: float):
    el = time.time() - sent["t"]
    need = max(sent["n"] / MAX_MPS if MAX_MPS > 0 else 0, sent["b"] / MAX_BPS if MAX_BPS > 0 else 0)
    if need > el:
        SLEEP(min(need - el, max(deadline - time.time(), 0)))


def _folder_error(org: str, job_id, folder_id, code: str):
    with db.tenant(org) as cur:
        cur.execute("UPDATE ccm.migration_folders SET status = 'error', last_error = %s, updated_at = now() WHERE folder_id = %s",
                    (code[:80], folder_id))
        cur.execute("UPDATE ccm.migration_jobs SET folders_done = folders_done + 1, updated_at = now() WHERE job_id = %s",
                    (job_id,))


def _release(org: str, job_id, t0: float, status: str | None = None, wait: str | None = None, error: str | None = None,
             delay: int = 0, at: datetime | None = None, attempts_reset: bool = False):
    """Lease freigeben. Status nur ändern, wenn der Job noch aktiv ist (eine Pause/ein Abbruch aus der API bleibt erhalten)."""
    nxt = at or (datetime.now(timezone.utc) + timedelta(seconds=delay))
    with db.tenant(org) as cur:
        cur.execute("""UPDATE ccm.migration_jobs SET lease_until = NULL, next_attempt_at = %s, updated_at = now(),
                              active_seconds = active_seconds + %s,
                              status = CASE WHEN status IN ('queued','running','target_pending_infrastructure') AND %s::text IS NOT NULL
                                            THEN %s::text ELSE status END,
                              wait_reason = CASE WHEN status IN ('queued','running','target_pending_infrastructure')
                                                 THEN %s::text ELSE wait_reason END,
                              last_error = CASE WHEN %s::text IS NOT NULL THEN %s::text WHEN %s::boolean THEN NULL ELSE last_error END,
                              attempts = CASE WHEN %s::boolean THEN 0 ELSE attempts END
                        WHERE job_id = %s""",
                    (nxt, max(time.time() - t0, 0), status, status, wait, error, error, attempts_reset, attempts_reset, job_id))


def _error(org: str, job: dict, t0: float, e: MigrationError, detail: str | None = None):
    job_id = job["job_id"]
    if e.code == "target_quota_exceeded" or not e.retry:
        _release(org, job_id, t0, status="paused", error=e.code)
        with db.system() as cur:
            cur.execute("SELECT ccm.migration_log(%s,%s,'migration.job.paused',%s)", (org, job_id, json.dumps({"code": e.code})))
        log("slice", job=job_id, org=org, outcome="paused", code=e.code)
        return
    attempts = int(job["attempts"]) + 1
    if attempts >= RETRY_MAX:
        _finish(org, job_id, "failed", e.code)
        log("slice", job=job_id, org=org, outcome="failed", code=e.code, detail=detail)
        return
    with db.tenant(org) as cur:
        cur.execute("UPDATE ccm.migration_jobs SET attempts = %s WHERE job_id = %s", (attempts, job_id))
    _release(org, job_id, t0, status="queued", wait="retry_backoff", error=e.code,
             delay=BACKOFF[min(attempts - 1, len(BACKOFF) - 1)])
    log("slice", job=job_id, org=org, outcome="retry", code=e.code, attempt=attempts, detail=detail)


def _finish(org: str, job_id, status: str, error: str | None = None):
    """Endzustand: completed[_with_errors] | cancelled | failed. Abgeschlossen/abgebrochen → Zugangsdaten sofort löschen."""
    with db.tenant(org) as cur:
        if status == "completed":
            cur.execute("""SELECT count(*) FILTER (WHERE status = 'error') AS errs FROM ccm.migration_folders
                            WHERE job_id = %s AND selected""", (job_id,))
            errs = cur.fetchone()["errs"]
            cur.execute("SELECT messages_failed FROM ccm.migration_jobs WHERE job_id = %s", (job_id,))
            if errs or cur.fetchone()["messages_failed"]:
                status = "completed_with_errors"
        wipe = status in ("completed", "completed_with_errors", "cancelled")
        cur.execute("""UPDATE ccm.migration_jobs SET status = %s, last_error = coalesce(%s, last_error), lease_until = NULL,
                              finished_at = now(), wait_reason = NULL, updated_at = now(),
                              cred_enc = CASE WHEN %s::boolean THEN NULL ELSE cred_enc END,
                              cred_wiped_at = CASE WHEN %s::boolean AND cred_enc IS NOT NULL THEN now() ELSE cred_wiped_at END
                        WHERE job_id = %s
                        RETURNING messages_done, messages_skipped, messages_duplicate, messages_failed, bytes_done""",
                    (status, error, wipe, wipe, job_id))
        r = cur.fetchone()
    action = {"completed": "migration.job.completed", "completed_with_errors": "migration.job.completed",
              "cancelled": "migration.job.cancelled", "failed": "migration.job.failed"}[status]
    with db.system() as cur:
        cur.execute("SELECT ccm.migration_log(%s,%s,%s,%s)",
                    (org, job_id, action, json.dumps({"status": status, **{k: int(v) for k, v in (r or {}).items()}})))
    log("finish", job=job_id, org=org, status=status, code=error)


# ===================================================================================================== Aufräumen
def housekeeping_round(force: bool = False) -> int:
    if not force and time.time() - _state["house"] < HOUSE_INTERVAL:
        return 0
    _state["house"] = time.time()
    with db.system() as cur:
        cur.execute("SELECT ccm.migration_housekeeping() AS n")
        n = cur.fetchone()["n"]
    if n:
        log("housekeeping", wiped=n)
    return 0


ROUNDS = [housekeeping_round, preflight_round, copy_round]
