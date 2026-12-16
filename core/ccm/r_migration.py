"""Strang Migrationscenter (Umzug von Zoho Mail, Google Workspace, Microsoft 365 oder IMAP). Vertrag: api/fragments/migration.yaml.

Projekte (Quelle mit Anbieter-Voreinstellung), Postfach-Jobs (Quellkonto → Ziel-Postfach), Zugangsdaten (nur schreibbar,
verschlüsselt mit CCM_MIGRATION_KEY, gelöscht nach Abschluss oder 7 Tagen), Vorabprüfung, Ordnerzuordnung, Start/Pause/
Fortsetzen/Abbruch, Fortschritt, Bericht (JSON/CSV, ohne Inhalte), Kontakte-Import (vCard, Google-/Outlook-/Zoho-CSV) über
die bestehende Import-Pipeline. Recht migration.manage (owner/admin) und Tariffunktion 'migration'; Kontakte-Import mit
contacts.import wie der normale CSV-Import. Kopieren selbst: core/ccm/w_migration.py. Mandant nur aus der Sitzung (RLS)."""
from __future__ import annotations

import csv
import io
import json
import os
import re
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, File, Form, Request, Response, UploadFile

from . import csvimport, db, migrate_imap as M, vcard
from .content import valid_email
from .app import LIMIT, Fail, audit, body_json, ctx, dec_cursor, enc_cursor, lim, need, raw_body
from .security import new_token, seal, token_hash
from .app import PUBLIC_URL

router = APIRouter()

CRED_TTL = timedelta(days=7)
ACTIVE = ("queued", "running", "target_pending_infrastructure", "cancelling")
EDITABLE = ("draft", "paused", "failed")
TERMINAL = ("cancelled", "completed", "completed_with_errors")
MAX_PROJECTS, MAX_JOBS = 50, 1000
_CTRL = re.compile(r"[\x00-\x1f\x7f<>\"]")
_USER = re.compile(r"^[^\x00-\x20<>\"]{1,254}$")
JOB_COLS = ("j.job_id, j.project_id, j.mailbox_id, j.source_username, j.has_credentials, j.cred_set_at, j.cred_expires_at, "
            "j.cred_wiped_at, j.status, j.preflight_state, j.preflight, j.preflight_at, j.preflight_error, j.last_error, "
            "j.attempts, j.next_attempt_at, j.lease_until, j.wait_reason, j.folders_total, j.folders_done, j.messages_total, "
            "j.messages_done, j.messages_skipped, j.messages_duplicate, j.messages_failed, j.bytes_total, j.bytes_done, "
            "j.active_seconds, j.started_at, j.finished_at, j.created_at, j.updated_at, "
            "m.address AS mailbox_address, m.status AS mailbox_status, m.sync_state AS mailbox_sync_state, "
            "m.quota_bytes AS mailbox_quota_bytes, m.used_bytes AS mailbox_used_bytes, "
            "p.name AS project_name, p.source_type, p.host AS source_host, p.auth_method")
JOB_FROM = ("FROM ccm.migration_jobs j JOIN ccm.migration_projects p ON p.project_id = j.project_id "
            "JOIN ccm.mailboxes m ON m.mailbox_id = j.mailbox_id")
P_COLS = "project_id, name, source_type, host, port, security, auth_method, options, status, created_at, updated_at"
F_COLS = ("folder_id, source_name, special_use, target_name, selected, user_set, exclude_reason, dedupe_scope, position, "
          "messages_total, bytes_total, uidvalidity_resets, messages_done, messages_skipped, messages_duplicate, "
          "messages_failed, bytes_done, status, last_error")


# =====================================================================================================  Hilfen
@contextmanager
def _tx(org: str):
    try:
        with db.tenant(org) as cur:
            yield cur
    except Fail as e:
        if e.code == "conflict":
            raise Fail(409, "mailbox_busy") from None
        if e.status == 400 and e.code in ("not_found",):
            raise Fail(404, e.code) from None
        raise


def _invalid(field: str, reason: str = "invalid"):
    raise Fail(422, "invalid", {"fields": {field: reason}})


def _gate(cur, c: dict):
    need(c, "migration.manage")
    cur.execute("SELECT ccm.org_feature(%s, 'migration') AS ok", (c["org_id"],))
    if not cur.fetchone()["ok"]:
        raise Fail(403, "feature_disabled", {"feature": "migration"})


def _key_env() -> dict:
    k = os.environ.get("CCM_MIGRATION_KEY", "")
    if not k:
        raise Fail(503, "migration_key_missing")
    return {"CCM_SECRET_KEY": k}


def seal_credentials(job_id, username: str, password: str) -> bytes:
    """AES-256-GCM (ccm.security.seal) mit eigenem Schlüssel; AAD bindet an den Job. Klartext nur in diesem Aufruf."""
    try:
        return seal(json.dumps({"u": username, "p": password}), f"ccm-migration:{job_id}", env=_key_env())
    except (ValueError, RuntimeError, TypeError):
        raise Fail(503, "migration_key_missing") from None


def _text(d: dict, key: str, maxlen: int, required: bool = False) -> str | None:
    v = d.get(key)
    if v is None or (isinstance(v, str) and not v.strip()):
        if required:
            _invalid(key, "required")
        return None
    if not isinstance(v, str) or len(v.strip()) > maxlen or _CTRL.search(v):
        _invalid(key)
    return v.strip()


def _options(v, base: dict | None = None) -> dict:
    out = dict(base or {})
    if v is None:
        return out
    if not isinstance(v, dict) or any(k not in M.OPTION_DEFAULTS for k in v):
        _invalid("options")
    for k in ("exclude_spam", "exclude_trash"):
        if k in v:
            if not isinstance(v[k], bool):
                _invalid(f"options.{k}")
            out[k] = v[k]
    if "gmail_all_mail" in v:
        if v["gmail_all_mail"] not in ("archive_unlabeled", "exclude"):
            _invalid("options.gmail_all_mail")
        out["gmail_all_mail"] = v["gmail_all_mail"]
    if "max_message_bytes" in v:
        x = v["max_message_bytes"]
        if not isinstance(x, int) or isinstance(x, bool) or not (1 * M.MB <= x <= 200 * M.MB):
            _invalid("options.max_message_bytes")
        out["max_message_bytes"] = x
    return out


def _project(cur, project_id) -> dict:
    cur.execute(f"SELECT {P_COLS} FROM ccm.migration_projects WHERE project_id = %s", (project_id,))
    p = cur.fetchone()
    if not p:
        raise Fail(404, "not_found")
    return p


def _project_out(cur, p: dict) -> dict:
    p = dict(p)
    p["options"] = M.project_options(p["options"])
    p["oauth_available"] = M.oauth_configured(p["source_type"])
    cur.execute("""SELECT count(*) AS jobs, count(*) FILTER (WHERE status IN ('queued','running','target_pending_infrastructure',
                                                                            'cancelling','paused')) AS active,
                          count(*) FILTER (WHERE status IN ('completed','completed_with_errors')) AS done
                     FROM ccm.migration_jobs WHERE project_id = %s""", (p["project_id"],))
    p["job_counts"] = cur.fetchone()
    return p


def _job(cur, job_id) -> dict:
    cur.execute(f"SELECT {JOB_COLS} {JOB_FROM} WHERE j.job_id = %s", (job_id,))
    j = cur.fetchone()
    if not j:
        raise Fail(404, "not_found")
    return j


def progress(j: dict) -> dict:
    """Prozent (nach Bytes, sonst Nachrichten), Rate und Restzeit aus der aktiven Kopierzeit."""
    bt, bd = int(j["bytes_total"] or 0), int(j["bytes_done"] or 0)
    mt = int(j["messages_total"] or 0)
    md = int(j["messages_done"] or 0) + int(j["messages_skipped"] or 0) + int(j["messages_duplicate"] or 0) + \
        int(j["messages_failed"] or 0)
    pct = min(100.0, 100.0 * bd / bt) if bt else (min(100.0, 100.0 * md / mt) if mt else 0.0)
    if j["status"] in ("completed", "completed_with_errors"):
        pct = 100.0
    secs = float(j["active_seconds"] or 0)
    rate = bd / secs if secs >= 5 and bd else None
    eta = int(max(bt - bd, 0) / rate) if rate and j["status"] in ACTIVE + ("paused",) else None
    return {"percent": round(pct, 1), "messages_processed": md, "bytes_per_second": int(rate) if rate else None,
            "eta_seconds": eta}


def _actions(j: dict) -> list[str]:
    s, out = j["status"], []
    if s == "draft":
        out += ["preflight", "start", "cancel", "delete"]
    if s in ("queued", "running", "target_pending_infrastructure"):
        out += ["pause", "cancel"]
    if s in ("paused", "failed"):
        out += ["resume", "preflight", "cancel", "delete"]
    if s in TERMINAL:
        out += ["delete"]
    return out


def _job_out(j: dict) -> dict:
    o = dict(j)
    free = None if o["mailbox_quota_bytes"] is None else int(o["mailbox_quota_bytes"]) - int(o["mailbox_used_bytes"] or 0)
    o["target"] = {"address": o.pop("mailbox_address"), "status": o.pop("mailbox_status"),
                   "sync_state": o.pop("mailbox_sync_state"), "quota_bytes": o.pop("mailbox_quota_bytes"),
                   "used_bytes": o.pop("mailbox_used_bytes"), "free_bytes": free,
                   "fits": None if free is None else int(o["bytes_total"] or 0) - int(o["bytes_done"] or 0) <= free,
                   "infrastructure_ready": M.target_announced() and j["mailbox_sync_state"] == "synced"}
    o["credentials"] = {"present": o.pop("has_credentials"), "set_at": o.pop("cred_set_at"),
                        "expires_at": o.pop("cred_expires_at"), "wiped_at": o.pop("cred_wiped_at")}
    o["source"] = {"type": o.pop("source_type"), "host": o.pop("source_host"), "account": o.pop("source_username"),
                   "auth_method": o.pop("auth_method")}
    o["worker_active"] = bool(o["lease_until"] and o["lease_until"] > datetime.now(timezone.utc))
    o.pop("lease_until")
    pr = progress(j)
    # Felder der bestehenden Lovable-Oberfläche: id, provider, progress (0–100), messages, duplicates_skipped
    o["id"] = o["job_id"]
    o["provider"] = {"imap_generic": "imap"}.get(o["source"]["type"], o["source"]["type"])
    o["progress"] = pr["percent"]
    o["progress_detail"] = pr
    o["messages"] = int(o["messages_done"] or 0)
    o["duplicates_skipped"] = int(o["messages_duplicate"] or 0)
    o["actions"] = _actions(j)
    return o


def _load_editable(cur, c, job_id) -> dict:
    _gate(cur, c)
    j = _job(cur, job_id)
    cur.execute("SELECT 1 FROM ccm.migration_jobs WHERE job_id = %s FOR UPDATE", (job_id,))
    return j


# =====================================================================================================  Anbieter
@router.get("/api/migration/sources")
def sources(req: Request):
    c = ctx(req)
    with db.tenant(c["org_id"]) as cur:
        _gate(cur, c)
    out = []
    for k, p in M.PRESETS.items():
        out.append({"source_type": k, "host": p["host"], "hosts": p["hosts"], "port": p["port"], "security": p["security"],
                    "auth_methods": p["auth"], "oauth_available": M.oauth_configured(k), "daily_bytes_limit": p["daily_bytes"],
                    "notes": p["notes"]})
    return {"items": out, "option_defaults": M.OPTION_DEFAULTS, "allowed_ports": [{"port": 993, "security": "ssl"},
                                                                                   {"port": 143, "security": "starttls"}],
            "contact_presets": list(vcard.PRESETS), "credentials_ttl_days": CRED_TTL.days,
            "target_infrastructure_ready": M.target_announced()}


# =====================================================================================================  Projekte
@router.get("/api/migration/projects")
def projects_list(req: Request, status: str = "active"):
    c = ctx(req)
    if status not in ("active", "archived", "all"):
        _invalid("status")
    with db.tenant(c["org_id"]) as cur:
        _gate(cur, c)
        cur.execute(f"SELECT {P_COLS} FROM ccm.migration_projects WHERE %s = 'all' OR status = %s ORDER BY created_at DESC",
                    (status, status))
        return {"items": [_project_out(cur, p) for p in cur.fetchall()], "next_cursor": None}


@router.post("/api/migration/projects", status_code=201)
def projects_create(req: Request, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    d = body_json(raw, 20_000)
    name = _text(d, "name", 120, required=True)
    st, host, port, security, auth, opts = _project_values(d)
    with _tx(c["org_id"]) as cur:
        _gate(cur, c)
        p = _insert_project(cur, c, req, name, st, host, port, security, auth, opts)
        return _project_out(cur, p)


def _insert_project(cur, c, req, name, st, host, port, security, auth, opts) -> dict:
    cur.execute("SELECT count(*) AS n FROM ccm.migration_projects WHERE status = 'active'")
    if cur.fetchone()["n"] >= MAX_PROJECTS:
        raise Fail(429, "limit_reached", {"kind": "migration_projects", "limit": MAX_PROJECTS})
    cur.execute(f"""INSERT INTO ccm.migration_projects(org_id, name, source_type, host, port, security, auth_method, options,
                                                       created_by)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING {P_COLS}""",
                (c["org_id"], name, st, host, port, security, auth, json.dumps(opts), c["user_id"]))
    p = cur.fetchone()
    audit(cur, c, "migration.project.created", "migration_project", str(p["project_id"]),
          {"source_type": st, "port": port, "auth_method": auth}, req)
    return p


def _project_values(d: dict) -> tuple:
    """Quelle prüfen (Anbieter-Voreinstellung, erlaubte Hosts/Ports, SSRF) -> (source_type, host, port, security, auth, options)"""
    st = d.get("source_type")
    if st not in M.PRESETS:
        _invalid("source_type")
    pre = M.PRESETS[st]
    host = d.get("host") or pre["host"]
    port = d.get("port", pre["port"])
    security = d.get("security") or ("starttls" if port == 143 else pre["security"])
    auth = d.get("auth_method") or pre["auth"][0]
    if not host:
        _invalid("host", "required")
    if not isinstance(port, int) or isinstance(port, bool):
        _invalid("port")
    if auth not in pre["auth"]:
        _invalid("auth_method")
    try:
        host = M.norm_host(host)
        if pre["hosts"] and host not in pre["hosts"]:
            _invalid("host", "not_allowed_for_source_type")
        host, _ = M.validate_source(host, port, security)
    except M.MigrationError as e:
        raise Fail(422, "invalid", {"fields": {"host" if e.code.startswith("host") else "port": e.code}}) from None
    return st, host, port, security, auth, _options(d.get("options"), {})


@router.get("/api/migration/projects/{project_id}")
def projects_get(req: Request, project_id: uuid.UUID):
    c = ctx(req)
    with db.tenant(c["org_id"]) as cur:
        _gate(cur, c)
        return _project_out(cur, _project(cur, project_id))


@router.patch("/api/migration/projects/{project_id}")
def projects_patch(req: Request, project_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    d = body_json(raw, 20_000)
    if any(k not in ("name", "options", "status") for k in d):
        _invalid(next(k for k in d if k not in ("name", "options", "status")), "not_editable")
    with _tx(c["org_id"]) as cur:
        _gate(cur, c)
        p = _project(cur, project_id)
        name = _text(d, "name", 120) if "name" in d else p["name"]
        if "name" in d and not name:
            _invalid("name", "required")
        opts = _options(d.get("options"), p["options"]) if "options" in d else p["options"]
        status = d.get("status", p["status"])
        if status not in ("active", "archived"):
            _invalid("status")
        if status == "archived":
            cur.execute("SELECT count(*) AS n FROM ccm.migration_jobs WHERE project_id = %s AND status IN "
                        "('queued','running','target_pending_infrastructure','cancelling')", (project_id,))
            if cur.fetchone()["n"]:
                raise Fail(409, "migration_active")
        cur.execute(f"""UPDATE ccm.migration_projects SET name = %s, options = %s, status = %s, updated_at = now()
                        WHERE project_id = %s RETURNING {P_COLS}""", (name, json.dumps(opts), status, project_id))
        p = cur.fetchone()
        audit(cur, c, "migration.project.updated", "migration_project", str(project_id), {"fields": sorted(d)}, req)
        return _project_out(cur, p)


@router.delete("/api/migration/projects/{project_id}", status_code=204)
def projects_delete(req: Request, project_id: uuid.UUID):
    c = ctx(req)
    with _tx(c["org_id"]) as cur:
        _gate(cur, c)
        _project(cur, project_id)
        cur.execute("""SELECT count(*) AS n FROM ccm.migration_jobs WHERE project_id = %s
                        AND (status IN ('queued','running','target_pending_infrastructure','cancelling') OR lease_until > now())""",
                    (project_id,))
        if cur.fetchone()["n"]:
            raise Fail(409, "migration_active")
        cur.execute("DELETE FROM ccm.migration_projects WHERE project_id = %s", (project_id,))
        audit(cur, c, "migration.project.deleted", "migration_project", str(project_id), None, req)
    return Response(status_code=204)


# =====================================================================================================  Jobs
@router.get("/api/migration/jobs")
def jobs_list(req: Request, project_id: uuid.UUID | None = None, status: str = "", limit: int = 50, cursor: str | None = None):
    c = ctx(req)
    cur_ = dec_cursor(cursor)
    where, args = ["TRUE"], []
    if project_id:
        where.append("j.project_id = %s")
        args.append(project_id)
    if status:
        if status not in ("draft", "active", "paused", "failed", "finished") and status not in ACTIVE + EDITABLE + TERMINAL:
            _invalid("status")
        groups = {"active": ACTIVE, "finished": TERMINAL}
        where.append("j.status = ANY(%s)")
        args.append(list(groups.get(status, (status,))))
    if cur_:
        where.append("(j.created_at, j.job_id) < (%s, %s::uuid)")
        args += list(cur_)
    n = lim(limit)
    with db.tenant(c["org_id"]) as cur:
        _gate(cur, c)
        cur.execute(f"SELECT {JOB_COLS} {JOB_FROM} WHERE {' AND '.join(where)} ORDER BY j.created_at DESC, j.job_id DESC LIMIT %s",
                    args + [n + 1])
        rows = cur.fetchall()
    more = len(rows) > n
    rows = rows[:n]
    return {"items": [_job_out(r) for r in rows],
            "next_cursor": enc_cursor(rows[-1]["created_at"], rows[-1]["job_id"]) if more else None}


@router.post("/api/migration/projects/{project_id}/jobs", status_code=201)
def jobs_create(req: Request, project_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    d = body_json(raw, 20_000)
    try:
        mailbox_id = str(uuid.UUID(str(d.get("mailbox_id"))))
    except ValueError:
        _invalid("mailbox_id")
    user = d.get("source_username")
    if not isinstance(user, str) or not _USER.match(user.strip()):
        _invalid("source_username", "required" if not user else "invalid")
    user = user.strip()
    pw = d.get("password")
    if pw is not None and (not isinstance(pw, str) or not 1 <= len(pw) <= 1024 or "\x00" in pw):
        _invalid("password")
    with _tx(c["org_id"]) as cur:
        _gate(cur, c)
        p = _project(cur, project_id)
        if p["status"] != "active":
            raise Fail(409, "project_archived")
        job_id = _insert_job(cur, c, req, project_id, mailbox_id, user, pw)
        pw = None
        return _job_out(_job(cur, job_id))


def _insert_job(cur, c, req, project_id, mailbox_id: str, user: str, pw: str | None):
    cur.execute("SELECT status FROM ccm.mailboxes WHERE mailbox_id = %s AND status <> 'deleted'", (mailbox_id,))
    mb = cur.fetchone()
    if not mb:
        _invalid("mailbox_id", "unknown_mailbox")
    if mb["status"] != "active":
        raise Fail(409, "mailbox_unavailable")
    cur.execute("SELECT count(*) AS n FROM ccm.migration_jobs")
    if cur.fetchone()["n"] >= MAX_JOBS:
        raise Fail(429, "limit_reached", {"kind": "migration_jobs", "limit": MAX_JOBS})
    cur.execute("""INSERT INTO ccm.migration_jobs(org_id, project_id, mailbox_id, source_username, created_by)
                   VALUES (%s,%s,%s,%s,%s) RETURNING job_id""", (c["org_id"], project_id, mailbox_id, user, c["user_id"]))
    job_id = cur.fetchone()["job_id"]
    if pw is not None:
        _set_credentials(cur, job_id, user, pw)
    audit(cur, c, "migration.job.created", "migration_job", str(job_id),
          {"project_id": str(project_id), "mailbox_id": mailbox_id}, req)
    return job_id


PROVIDERS = {"zoho": "zoho", "google": "google", "microsoft": "microsoft", "imap": "imap_generic"}
PROVIDER_OF = {v: k for k, v in PROVIDERS.items()}


@router.post("/api/migration/jobs", status_code=201)
def jobs_create_simple(req: Request, raw: bytes = Depends(raw_body)):
    """Vereinfachte Anlage für die bestehende Lovable-Oberfläche: {provider, scope, source, mailbox_id}.
    source = {username, password?, host?, port?, security?}. Projekt je (Anbieter, Host, Port) wird wiederverwendet oder
    angelegt. scope: nur 'mail' (Kalender außerhalb des Umfangs, Kontakte über /api/migration/contacts/import)."""
    c = ctx(req)
    d = body_json(raw, 20_000)
    prov = d.get("provider")
    if prov not in PROVIDERS:
        _invalid("provider")
    scope = d.get("scope", "mail")
    if scope != "mail":
        _invalid("scope", {"calendar": "calendar_not_supported", "contacts": "use_contacts_import"}.get(scope, "invalid")
                 if isinstance(scope, str) else "invalid")
    src = d.get("source")
    if not isinstance(src, dict) or any(k not in ("username", "account", "password", "host", "port", "security", "mailbox_id")
                                        for k in src):
        _invalid("source")
    mid = d.get("mailbox_id") or src.get("mailbox_id")
    try:
        mailbox_id = str(uuid.UUID(str(mid)))
    except ValueError:
        _invalid("mailbox_id", "required" if not mid else "invalid")
    user = src.get("username") or src.get("account")
    if not isinstance(user, str) or not _USER.match(user.strip()):
        _invalid("source.username", "required" if not user else "invalid")
    user = user.strip()
    pw = src.get("password")
    if pw is not None and (not isinstance(pw, str) or not 1 <= len(pw) <= 1024 or "\x00" in pw):
        _invalid("source.password")
    st, host, port, security, auth, opts = _project_values(
        {"source_type": PROVIDERS[prov], **{k: src[k] for k in ("host", "port", "security") if k in src}})
    with _tx(c["org_id"]) as cur:
        _gate(cur, c)
        cur.execute(f"""SELECT {P_COLS} FROM ccm.migration_projects WHERE status = 'active' AND source_type = %s AND host = %s
                          AND port = %s ORDER BY created_at LIMIT 1""", (st, host, port))
        p = cur.fetchone() or _insert_project(cur, c, req, f"{prov} – {host}"[:120], st, host, port, security, auth, opts)
        job_id = _insert_job(cur, c, req, p["project_id"], mailbox_id, user, pw)
        pw = src["password"] = None
        return _job_out(_job(cur, job_id))


def _set_credentials(cur, job_id, user: str, pw: str):
    blob = seal_credentials(job_id, user, pw)
    cur.execute("""UPDATE ccm.migration_jobs SET cred_enc = %s, cred_set_at = now(), cred_expires_at = now() + %s::interval,
                          cred_wiped_at = NULL, updated_at = now() WHERE job_id = %s""",
                (blob, f"{CRED_TTL.days} days", job_id))


@router.get("/api/migration/jobs/{job_id}")
def jobs_get(req: Request, job_id: uuid.UUID):
    c = ctx(req)
    with db.tenant(c["org_id"]) as cur:
        _gate(cur, c)
        return _job_out(_job(cur, job_id))


@router.delete("/api/migration/jobs/{job_id}", status_code=204)
def jobs_delete(req: Request, job_id: uuid.UUID):
    c = ctx(req)
    with _tx(c["org_id"]) as cur:
        j = _load_editable(cur, c, job_id)
        if j["status"] in ACTIVE or (j["lease_until"] and j["lease_until"] > datetime.now(timezone.utc)):
            raise Fail(409, "job_busy")
        cur.execute("DELETE FROM ccm.migration_jobs WHERE job_id = %s", (job_id,))
        audit(cur, c, "migration.job.deleted", "migration_job", str(job_id), None, req)
    return Response(status_code=204)


@router.put("/api/migration/jobs/{job_id}/credentials")
def credentials_put(req: Request, job_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    """Nur schreiben: Die API kann gespeicherte Zugangsdaten nicht lesen (Spaltenrechte); Antwort ohne Werte. Das Protokoll
    vermerkt nur, DASS Zugangsdaten gesetzt wurden."""
    c = ctx(req)
    d = body_json(raw, 5_000)
    pw = d.get("password")
    if not isinstance(pw, str) or not 1 <= len(pw) <= 1024 or "\x00" in pw:
        _invalid("password", "required")
    user = d.get("source_username")
    if user is not None and (not isinstance(user, str) or not _USER.match(user.strip())):
        _invalid("source_username")
    LIMIT.check(f"mig-cred:{c['org_id']}", 60, 3600)
    with _tx(c["org_id"]) as cur:
        j = _load_editable(cur, c, job_id)
        if j["status"] in TERMINAL:
            raise Fail(409, "job_finished")
        if j["status"] in ("running", "cancelling") or (j["lease_until"] and j["lease_until"] > datetime.now(timezone.utc)):
            raise Fail(409, "job_busy")
        if user is not None:
            cur.execute("UPDATE ccm.migration_jobs SET source_username = %s WHERE job_id = %s", (user.strip(), job_id))
        _set_credentials(cur, job_id, (user or j["source_username"]).strip(), pw)
        pw = d["password"] = None
        audit(cur, c, "migration.job.credentials_set", "migration_job", str(job_id), None, req)
        j = _job(cur, job_id)
    return {"present": j["has_credentials"], "set_at": j["cred_set_at"], "expires_at": j["cred_expires_at"]}


@router.delete("/api/migration/jobs/{job_id}/credentials", status_code=204)
def credentials_delete(req: Request, job_id: uuid.UUID):
    c = ctx(req)
    with _tx(c["org_id"]) as cur:
        j = _load_editable(cur, c, job_id)
        if j["status"] in ("running",) and j["lease_until"] and j["lease_until"] > datetime.now(timezone.utc):
            raise Fail(409, "job_busy")
        cur.execute("""UPDATE ccm.migration_jobs SET cred_enc = NULL, cred_wiped_at = CASE WHEN has_credentials THEN now()
                              ELSE cred_wiped_at END, updated_at = now(),
                              status = CASE WHEN status IN ('queued','running','target_pending_infrastructure') THEN 'paused'
                                            ELSE status END,
                              last_error = CASE WHEN status IN ('queued','running','target_pending_infrastructure')
                                                THEN 'credentials_required' ELSE last_error END
                        WHERE job_id = %s""", (job_id,))
        audit(cur, c, "migration.job.credentials_deleted", "migration_job", str(job_id), None, req)
    return Response(status_code=204)


@router.post("/api/migration/jobs/{job_id}/preflight", status_code=202)
def jobs_preflight(req: Request, job_id: uuid.UUID):
    c = ctx(req)
    LIMIT.check(f"mig-preflight:{c['org_id']}", 30, 3600)
    with _tx(c["org_id"]) as cur:
        j = _load_editable(cur, c, job_id)
        if j["status"] not in EDITABLE:
            raise Fail(409, "job_busy")
        if j["auth_method"] == "oauth2" and not M.oauth_configured(j["source_type"]):
            raise Fail(409, "oauth_not_configured")
        if not j["has_credentials"]:
            raise Fail(409, "credentials_required")
        if j["preflight_state"] in ("requested", "running"):
            return _job_out(j)
        cur.execute("""UPDATE ccm.migration_jobs SET preflight_state = 'requested', preflight_error = NULL, updated_at = now()
                        WHERE job_id = %s""", (job_id,))
        audit(cur, c, "migration.job.preflight_requested", "migration_job", str(job_id), None, req)
        return _job_out(_job(cur, job_id))


@router.get("/api/migration/jobs/{job_id}/folders")
def folders_list(req: Request, job_id: uuid.UUID):
    c = ctx(req)
    with db.tenant(c["org_id"]) as cur:
        _gate(cur, c)
        _job(cur, job_id)
        cur.execute(f"SELECT {F_COLS} FROM ccm.migration_folders WHERE job_id = %s ORDER BY position, source_name", (job_id,))
        return {"items": cur.fetchall(), "next_cursor": None}


def valid_target_name(v) -> str:
    if not isinstance(v, str):
        _invalid("target_name")
    v = v.strip().strip("/")
    parts = v.split("/")
    if not v or len(v) > 300 or len(parts) > 10 or any(not p.strip() or len(p) > 100 or p in (".", "..")
                                                        or re.search(r"[\x00-\x1f\x7f*%\\\"]", p) for p in parts):
        _invalid("target_name")
    if parts[0].upper() == "INBOX":
        parts[0] = "INBOX"
    return "/".join(p.strip() for p in parts)


@router.patch("/api/migration/jobs/{job_id}/folders")
def folders_patch(req: Request, job_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    d = body_json(raw, 200_000)
    items = d.get("folders")
    if not isinstance(items, list) or not 1 <= len(items) <= 500:
        _invalid("folders")
    with _tx(c["org_id"]) as cur:
        j = _load_editable(cur, c, job_id)
        if j["status"] not in EDITABLE:
            raise Fail(409, "job_busy")
        for it in items:
            if not isinstance(it, dict):
                _invalid("folders")
            try:
                fid = str(uuid.UUID(str(it.get("folder_id"))))
            except ValueError:
                _invalid("folder_id")
            cur.execute("SELECT folder_id, selected, target_name, exclude_reason FROM ccm.migration_folders "
                        "WHERE folder_id = %s AND job_id = %s", (fid, job_id))
            f = cur.fetchone()
            if not f:
                _invalid("folder_id", "unknown_folder")
            sel = it.get("selected", f["selected"])
            if not isinstance(sel, bool):
                _invalid("selected")
            if sel and f["exclude_reason"] in ("not_selectable", "non_mail_folder"):
                _invalid("selected", f["exclude_reason"])
            tn = valid_target_name(it["target_name"]) if "target_name" in it else f["target_name"]
            cur.execute("""UPDATE ccm.migration_folders SET selected = %s, target_name = %s, user_set = true, updated_at = now()
                            WHERE folder_id = %s""", (sel, tn, fid))
        # Status der Ordner an die Auswahl anpassen (nur über die Worker-Rolle änderbar → hier über die Zählung)
        cur.execute("""UPDATE ccm.migration_jobs j SET folders_total = s.n, messages_total = s.m, bytes_total = s.b,
                              updated_at = now()
                         FROM (SELECT count(*) AS n, coalesce(sum(messages_total), 0) AS m, coalesce(sum(bytes_total), 0) AS b
                                 FROM ccm.migration_folders WHERE job_id = %s AND selected) s
                        WHERE j.job_id = %s""", (job_id, job_id))
        audit(cur, c, "migration.job.folders_updated", "migration_job", str(job_id), {"count": len(items)}, req)
        cur.execute(f"SELECT {F_COLS} FROM ccm.migration_folders WHERE job_id = %s ORDER BY position, source_name", (job_id,))
        return {"items": cur.fetchall(), "next_cursor": None}


def _queue_state(j: dict) -> str:
    return "queued" if M.target_announced() and j["mailbox_sync_state"] == "synced" else "target_pending_infrastructure"


@router.post("/api/migration/jobs/{job_id}/start")
def jobs_start(req: Request, job_id: uuid.UUID):
    c = ctx(req)
    with _tx(c["org_id"]) as cur:
        j = _load_editable(cur, c, job_id)
        if j["status"] != "draft":
            raise Fail(409, "job_not_draft", {"status": j["status"]})
        if j["auth_method"] == "oauth2" and not M.oauth_configured(j["source_type"]):
            raise Fail(409, "oauth_not_configured")
        if not j["has_credentials"]:
            raise Fail(409, "credentials_required")
        if j["preflight_state"] != "ok":
            raise Fail(409, "preflight_required")
        if j["mailbox_status"] != "active":
            raise Fail(409, "mailbox_unavailable")
        cur.execute("SELECT count(*) AS n FROM ccm.migration_folders WHERE job_id = %s AND selected", (job_id,))
        if not cur.fetchone()["n"]:
            raise Fail(409, "no_folders_selected")
        free = None if j["mailbox_quota_bytes"] is None else int(j["mailbox_quota_bytes"]) - int(j["mailbox_used_bytes"] or 0)
        if free is not None and int(j["bytes_total"]) > free:
            raise Fail(409, "quota_insufficient", {"required_bytes": int(j["bytes_total"]), "available_bytes": max(free, 0)})
        st = _queue_state(j)
        cur.execute("""UPDATE ccm.migration_jobs SET status = %s, last_error = NULL, attempts = 0, next_attempt_at = now(),
                              wait_reason = CASE WHEN %s = 'target_pending_infrastructure' THEN 'target_pending_infrastructure' END,
                              updated_at = now() WHERE job_id = %s""", (st, st, job_id))
        audit(cur, c, "migration.job.started", "migration_job", str(job_id),
              {"folders": int(j["folders_total"]), "messages": int(j["messages_total"])}, req)
        return _job_out(_job(cur, job_id))


@router.post("/api/migration/jobs/{job_id}/pause")
def jobs_pause(req: Request, job_id: uuid.UUID):
    c = ctx(req)
    with _tx(c["org_id"]) as cur:
        j = _load_editable(cur, c, job_id)
        if j["status"] not in ("queued", "running", "target_pending_infrastructure"):
            raise Fail(409, "job_not_active", {"status": j["status"]})
        cur.execute("UPDATE ccm.migration_jobs SET status = 'paused', wait_reason = NULL, last_error = NULL, updated_at = now() WHERE job_id = %s",
                    (job_id,))
        audit(cur, c, "migration.job.paused", "migration_job", str(job_id), None, req)
        return _job_out(_job(cur, job_id))


@router.post("/api/migration/jobs/{job_id}/resume")
def jobs_resume(req: Request, job_id: uuid.UUID):
    c = ctx(req)
    with _tx(c["org_id"]) as cur:
        j = _load_editable(cur, c, job_id)
        if j["status"] not in ("paused", "failed"):
            raise Fail(409, "job_not_paused", {"status": j["status"]})
        if j["auth_method"] == "oauth2" and not M.oauth_configured(j["source_type"]):
            raise Fail(409, "oauth_not_configured")
        if not j["has_credentials"]:
            raise Fail(409, "credentials_required")
        if j["mailbox_status"] != "active":
            raise Fail(409, "mailbox_unavailable")
        st = _queue_state(j)
        cur.execute("""UPDATE ccm.migration_jobs SET status = %s, last_error = NULL, attempts = 0, next_attempt_at = now(),
                              finished_at = NULL,
                              wait_reason = CASE WHEN %s = 'target_pending_infrastructure' THEN 'target_pending_infrastructure' END,
                              updated_at = now() WHERE job_id = %s""", (st, st, job_id))
        audit(cur, c, "migration.job.resumed", "migration_job", str(job_id), None, req)
        return _job_out(_job(cur, job_id))


@router.post("/api/migration/jobs/{job_id}/cancel")
def jobs_cancel(req: Request, job_id: uuid.UUID):
    """Abbruch: bereits kopierte Nachrichten bleiben im Ziel. Läuft der Worker gerade, beendet er die laufende Nachricht
    (Status cancelling → cancelled). Zugangsdaten werden gelöscht."""
    c = ctx(req)
    with _tx(c["org_id"]) as cur:
        j = _load_editable(cur, c, job_id)
        if j["status"] in TERMINAL or j["status"] == "cancelling":
            raise Fail(409, "job_finished", {"status": j["status"]})
        busy = bool(j["lease_until"] and j["lease_until"] > datetime.now(timezone.utc))
        if busy:
            cur.execute("UPDATE ccm.migration_jobs SET status = 'cancelling', updated_at = now() WHERE job_id = %s", (job_id,))
        else:
            cur.execute("""UPDATE ccm.migration_jobs SET status = 'cancelled', finished_at = now(), wait_reason = NULL,
                                  cred_enc = NULL, cred_wiped_at = CASE WHEN has_credentials THEN now() ELSE cred_wiped_at END,
                                  updated_at = now() WHERE job_id = %s""", (job_id,))
        audit(cur, c, "migration.job.cancelled", "migration_job", str(job_id), None, req)
        return _job_out(_job(cur, job_id))


@router.get("/api/migration/jobs/{job_id}/progress")
def jobs_progress(req: Request, job_id: uuid.UUID):
    c = ctx(req)
    with db.tenant(c["org_id"]) as cur:
        _gate(cur, c)
        j = _job(cur, job_id)
        cur.execute("""SELECT folder_id, source_name, target_name, status, messages_total, messages_done, messages_skipped,
                              messages_duplicate, messages_failed, bytes_done
                         FROM ccm.migration_folders WHERE job_id = %s AND selected ORDER BY position""", (job_id,))
        fl = cur.fetchall()
    return {"job_id": j["job_id"], "status": j["status"], "wait_reason": j["wait_reason"], "last_error": j["last_error"],
            "folders_total": j["folders_total"], "folders_done": j["folders_done"], "messages_total": j["messages_total"],
            "messages_done": j["messages_done"], "messages_skipped": j["messages_skipped"],
            "messages_duplicate": j["messages_duplicate"], "messages_failed": j["messages_failed"],
            "bytes_total": j["bytes_total"], "bytes_done": j["bytes_done"], "next_attempt_at": j["next_attempt_at"],
            "worker_active": bool(j["lease_until"] and j["lease_until"] > datetime.now(timezone.utc)),
            **progress(j), "progress": progress(j)["percent"], "id": j["job_id"], "duplicates_skipped": j["messages_duplicate"], "folders": fl}


OAUTH_REDIRECT = f"{PUBLIC_URL}/api/migration/oauth/callback"


def _pkce(state: str) -> tuple[str, str]:
    """PKCE ohne gespeichertes Geheimnis: verifier = HMAC(CCM_MIGRATION_KEY, state), challenge = S256(verifier)."""
    import base64
    import hashlib
    import hmac
    key = _key_env()["CCM_SECRET_KEY"].encode()
    v = base64.urlsafe_b64encode(hmac.new(key, f"pkce:{state}".encode(), hashlib.sha256).digest()).rstrip(b"=").decode()
    ch = base64.urlsafe_b64encode(hashlib.sha256(v.encode()).digest()).rstrip(b"=").decode()
    return v, ch


@router.post("/api/migration/jobs/{job_id}/oauth/start")
def jobs_oauth_start(req: Request, job_id: uuid.UUID):
    """OAuth2-Anmeldung bei Google/Microsoft starten (ab 2.13.0). Antwort: Adresse, die der Browser öffnet. Nach der Zustimmung
    kehrt der Browser zu /api/migration/oauth/callback zurück; dort werden die Zugangsdaten verschlüsselt am Auftrag gespeichert."""
    c = ctx(req)
    LIMIT.check(f"mig-oauth:{c['user_id']}", 10, 600)
    with _tx(c["org_id"]) as cur:
        j = _load_editable(cur, c, job_id)
        if j["auth_method"] != "oauth2":
            raise Fail(409, "invalid_state", {"reason": "auth_method_not_oauth2"})
        if not M.oauth_configured(j["source_type"]):
            raise Fail(409, "oauth_not_configured", {"source_type": j["source_type"]})
        if j["status"] in ACTIVE:
            raise Fail(409, "job_busy")
        state = new_token()
        _, challenge = _pkce(state)
        cur.execute("SELECT ccm.migration_oauth_begin(%s,%s,%s,%s)", (token_hash(state), c["org_id"], job_id, c["user_id"]))
        audit(cur, c, "migration.job.oauth_started", "migration_job", str(job_id), {"source_type": j["source_type"]}, req)
    url = M.oauth_authorize_url(j["source_type"], state, challenge, OAUTH_REDIRECT, j["source_username"])
    return {"authorize_url": url, "expires_in": 600, "redirect_uri": OAUTH_REDIRECT}


def _oauth_back(job_id, result: str) -> Response:
    q = f"job={job_id}&oauth={result}" if job_id else f"oauth={result}"
    return Response(status_code=303, headers={"Location": f"{PUBLIC_URL}/migration?{q}", "Cache-Control": "no-store"})


@router.get("/api/migration/oauth/callback")
def oauth_callback(req: Request, state: str = "", code: str = "", error: str = ""):
    """Rückkehr vom Anbieter (ohne Sitzung: SameSite=Strict). Bindung allein über den einmaligen state. Ergebnis als
    Weiterleitung auf /migration?job=…&oauth=connected|denied|account_mismatch|failed|expired (keine Fehlertexte des Anbieters)."""
    from .app import client_ip
    from .security import ip_prefix
    LIMIT.check(f"mig-oauth-cb:{ip_prefix(client_ip(req))}", 30, 600)
    if not state or len(state) > 200:
        return _oauth_back(None, "expired")
    with db.system() as cur:
        cur.execute("SELECT * FROM ccm.migration_oauth_consume(%s)", (token_hash(state),))
        s = cur.fetchone()
    if not s:
        return _oauth_back(None, "expired")
    org, job_id, uid = s["org_id"], s["job_id"], s["user_id"]
    c = {"org_id": org, "user_id": uid}
    if error or not code or len(code) > 2000:
        with db.tenant(org) as cur:
            audit(cur, c, "migration.job.oauth_denied", "migration_job", str(job_id), None, req)
        return _oauth_back(job_id, "denied")
    with db.tenant(org) as cur:
        j = _job(cur, job_id)
    verifier, _ = _pkce(state)
    try:
        rt, email = M.oauth_exchange(j["source_type"], code, verifier, OAUTH_REDIRECT)
    except M.MigrationError as e:
        with db.tenant(org) as cur:
            audit(cur, c, "migration.job.oauth_failed", "migration_job", str(job_id), {"code": e.code}, req)
        return _oauth_back(job_id, "failed")
    if email and email != j["source_username"].strip().lower():
        rt = None
        with db.tenant(org) as cur:
            audit(cur, c, "migration.job.oauth_account_mismatch", "migration_job", str(job_id), None, req)
        return _oauth_back(job_id, "account_mismatch")
    blob = seal(json.dumps({"u": j["source_username"], "rt": rt}), f"ccm-migration:{job_id}", env=_key_env())
    rt = None
    with _tx(org) as cur:
        cur.execute("""UPDATE ccm.migration_jobs SET cred_enc = %s, cred_set_at = now(), cred_expires_at = now() + %s::interval,
                              cred_wiped_at = NULL, updated_at = now() WHERE job_id = %s""", (blob, f"{CRED_TTL.days} days", job_id))
        audit(cur, c, "migration.job.credentials_set", "migration_job", str(job_id), {"method": "oauth2"}, req)
    return _oauth_back(job_id, "connected")


# =====================================================================================================  Bericht
REPORT_NOTES = ["no_message_content", "calendar_not_migrated", "contacts_separate_import"]


def build_report(cur, job_id) -> dict:
    """Bericht ohne Inhalte: keine Betreffe, keine Absender/Empfänger, keine Message-IDs – nur Ordnernamen, UIDs, Größen,
    Grundcodes und Zähler. Adressen: nur das Quellkonto und das Ziel-Postfach selbst."""
    j = _job(cur, job_id)
    cur.execute(f"SELECT {F_COLS} FROM ccm.migration_folders WHERE job_id = %s ORDER BY position, source_name", (job_id,))
    folders = cur.fetchall()
    cur.execute("""SELECT i.kind, i.reason, i.uid, i.size, f.source_name AS folder FROM ccm.migration_issues i
                     LEFT JOIN ccm.migration_folders f ON f.folder_id = i.folder_id
                    WHERE i.job_id = %s ORDER BY i.issue_id LIMIT 5001""", (job_id,))
    issues = cur.fetchall()
    reasons: dict[str, int] = {}
    for i in issues:
        reasons[i["reason"]] = reasons.get(i["reason"], 0) + 1
    return {
        "report_version": 1, "generated_at": datetime.now(timezone.utc),
        "job": {"job_id": j["job_id"], "status": j["status"], "last_error": j["last_error"], "source_type": j["source_type"],
                "source_host": j["source_host"], "source_account": j["source_username"],
                "target_mailbox": j["mailbox_address"], "created_at": j["created_at"], "started_at": j["started_at"],
                "finished_at": j["finished_at"], "active_seconds": int(j["active_seconds"] or 0)},
        "totals": {"folders_total": j["folders_total"], "folders_done": j["folders_done"],
                   "messages_total": j["messages_total"], "messages_copied": j["messages_done"],
                   "messages_skipped": j["messages_skipped"], "messages_duplicate": j["messages_duplicate"],
                   "messages_failed": j["messages_failed"], "bytes_total": j["bytes_total"], "bytes_copied": j["bytes_done"]},
        "folders": [{"source_folder": f["source_name"], "target_folder": f["target_name"], "special_use": f["special_use"],
                     "selected": f["selected"], "exclude_reason": f["exclude_reason"], "status": f["status"],
                     "last_error": f["last_error"], "messages_total": f["messages_total"],
                     "messages_copied": f["messages_done"], "messages_skipped": f["messages_skipped"],
                     "messages_duplicate": f["messages_duplicate"], "messages_failed": f["messages_failed"],
                     "bytes_copied": f["bytes_done"], "uidvalidity_resets": f["uidvalidity_resets"]} for f in folders],
        "issues": [{"folder": i["folder"], "uid": i["uid"], "size_bytes": i["size"], "kind": i["kind"], "reason": i["reason"]}
                   for i in issues[:5000]],
        "issues_by_reason": reasons, "issues_truncated": len(issues) > 5000 or
        (int(j["messages_skipped"]) + int(j["messages_failed"]) > 5000),
        "notes": REPORT_NOTES}


def _cell(v) -> str:
    s = "" if v is None else str(v)
    s = re.sub(r"[\r\n\t]+", " ", s)
    return "'" + s if s[:1] in ("=", "+", "-", "@", "|", "%") else s


def report_csv(r: dict) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    cols = ["section", "source_folder", "target_folder", "status_or_kind", "reason", "uid", "size_bytes", "messages_total",
            "messages_copied", "messages_skipped", "messages_duplicate", "messages_failed", "bytes_copied"]
    w.writerow(cols)
    t, jb = r["totals"], r["job"]
    w.writerow([_cell(x) for x in ["summary", jb["source_account"], jb["target_mailbox"], jb["status"], jb["last_error"], "",
                                   "", t["messages_total"], t["messages_copied"], t["messages_skipped"],
                                   t["messages_duplicate"], t["messages_failed"], t["bytes_copied"]]])
    for f in r["folders"]:
        w.writerow([_cell(x) for x in ["folder", f["source_folder"], f["target_folder"], f["status"],
                                       f["exclude_reason"] or f["last_error"] or "", "", "", f["messages_total"],
                                       f["messages_copied"], f["messages_skipped"], f["messages_duplicate"],
                                       f["messages_failed"], f["bytes_copied"]]])
    for i in r["issues"]:
        w.writerow([_cell(x) for x in ["issue", i["folder"], "", i["kind"], i["reason"], i["uid"], i["size_bytes"],
                                       "", "", "", "", "", ""]])
    return ("﻿" + buf.getvalue()).encode("utf-8")


@router.get("/api/migration/jobs/{job_id}/report")
def jobs_report(req: Request, job_id: uuid.UUID, format: str = "json"):
    c = ctx(req)
    if format not in ("json", "csv"):
        _invalid("format")
    with db.tenant(c["org_id"]) as cur:
        _gate(cur, c)
        r = build_report(cur, job_id)
        audit(cur, c, "migration.report.exported", "migration_job", str(job_id), {"format": format}, req)
    if format == "csv":
        return Response(report_csv(r), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="migration-report-{job_id}.csv"'})
    from fastapi.encoders import jsonable_encoder
    return Response(json.dumps(jsonable_encoder(r), ensure_ascii=False), media_type="application/json",
                    headers={"Content-Disposition": f'attachment; filename="migration-report-{job_id}.json"'})


# =====================================================================================================  Kontakte
IMPORT_COLS = "import_id, status, filename, row_count, columns, suggested_mapping, sample, result"
PHONE_ALIASES = ("phone", "telefon", "telephone", "mobile", "handy", "mobiltelefon", "số điện thoại", "điện thoại")
TITLE_ALIASES = ("job_title", "job title", "position", "title", "jobtitel", "berufsbezeichnung", "chức danh", "chức vụ")


@router.post("/api/migration/contacts/imports", status_code=201)
def contacts_import(req: Request, file: UploadFile = File(...), preset: str = Form(...)):
    """vCard oder Anbieter-CSV → einheitliche CSV → ccm.imports (wie POST /api/contacts/imports). Übernehmen mit dem
    bestehenden POST /api/contacts/imports/{import_id}/commit. Es wird KEINE Einwilligung übernommen oder angelegt."""
    c = ctx(req)
    need(c, "contacts.import")
    if preset not in vcard.PRESETS:
        _invalid("preset")
    LIMIT.check(f"import:{c['org_id']}", 20, 3600)
    data = file.file.read(vcard.MAX_BYTES + 1)
    norm, rows, stats = vcard.convert(data, preset)
    sample = [{k: (r.get(k) or "")[:100] for k in vcard.COLUMNS} for r in rows[:5]]
    ext = "vcf" if preset == "vcard" else "csv"
    name = os.path.basename(file.filename or f"contacts.{ext}")[:200].replace("\r", "").replace("\n", "") or f"contacts.{ext}"
    from .app import _import_custom_aliases
    with db.tenant(c["org_id"]) as cur:
        aliases = _import_custom_aliases(cur)
        mapping = {k: k for k in ("email", "first_name", "last_name", "salutation", "organisation", "locale", "tags", "birthday")}
        mapping["phone"] = "phone" if "phone" in csvimport.FIELDS else next((aliases[a] for a in PHONE_ALIASES if a in aliases), "ignore")
        mapping["job_title"] = "position" if "position" in csvimport.FIELDS else next((aliases[a] for a in TITLE_ALIASES if a in aliases), "ignore")
        cur.execute(f"""INSERT INTO ccm.imports(org_id, created_by, filename, row_count, columns, sample, suggested_mapping, data)
                        VALUES (%s,%s,%s,%s,%s,%s,%s,%s) RETURNING {IMPORT_COLS}""",
                    (c["org_id"], c["user_id"], name, len(rows), json.dumps(vcard.COLUMNS), json.dumps(sample),
                     json.dumps(mapping), norm))
        r = cur.fetchone()
        audit(cur, c, "import.uploaded", "import", str(r["import_id"]), {"rows": len(rows), "preset": preset}, req)
    return {**r, "preset": preset, "stats": stats, "marketing_consent": "none_imported",
            "commit_path": f"/api/contacts/imports/{r['import_id']}/commit"}


# Direkter Import (bestehende Lovable-Oberfläche parst .vcf im Browser): JSON {contacts: [...]} oder rohe .vcf im Body.
# Antwort: {created, updated, unchanged, skipped: [{index, reason}]}. Bestehende Kontakte (gleiche Adresse): nur leere
# Felder werden ergänzt. Keine Einwilligung – Marketing erst nach Double-Opt-in.
DIRECT_FIELDS = {"first_name": 80, "last_name": 80, "salutation": 80, "organisation": 120, "position": 120,
                 "department": 120, "phone": 40}
DIRECT_MAX = 5000


def _direct_rows(items: list) -> tuple[list[tuple[int, dict]], list[dict]]:
    good, skipped, seen = [], [], set()
    for idx, x in enumerate(items):
        if not isinstance(x, dict):
            skipped.append({"index": idx, "reason": "invalid"})
            continue
        x = dict(x)
        if "title" in x and "position" not in x:
            x["position"] = x.pop("title")
        email = x.get("email")
        if not isinstance(email, str) or not valid_email(email.strip()):
            skipped.append({"index": idx, "reason": "email_invalid"})
            continue
        norm = email.strip().lower()
        if norm in seen:
            skipped.append({"index": idx, "reason": "duplicate_in_file"})
            continue
        rec, bad = {"email": email.strip(), "email_norm": norm}, False
        for f, mx in DIRECT_FIELDS.items():
            v = x.get(f)
            if v is None:
                rec[f] = None
                continue
            if not isinstance(v, str) or len(v) > 1000:
                bad = True
                break
            rec[f] = (vcard.phone(v) if f == "phone" else vcard.clean(v, mx)) or None
        if bad:
            skipped.append({"index": idx, "reason": "value_invalid"})
            continue
        seen.add(norm)
        good.append((idx, rec))
    return good, skipped


@router.post("/api/migration/contacts/import")
def contacts_import_direct(req: Request, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "contacts.import")
    LIMIT.check(f"import:{c['org_id']}", 20, 3600)
    ctype = (req.headers.get("content-type") or "").split(";")[0].strip().lower()
    rel, note = None, "Migration (vCard)"
    if ctype in ("text/vcard", "text/x-vcard", "text/directory"):
        rows, _ = vcard.parse_vcards(raw)
        items = [{"email": r["email"], "first_name": r["first_name"], "last_name": r["last_name"],
                  "salutation": r["salutation"], "organisation": r["organisation"], "position": r["job_title"],
                  "phone": r["phone"]} for r in rows]
    else:
        d = body_json(raw, 4_000_000)
        items = d.get("contacts")
        if not isinstance(items, list) or not items:
            _invalid("contacts", "required")
        rel = d.get("relationship")
        if rel is not None:
            from .app import RELATIONSHIPS
            if rel not in RELATIONSHIPS:
                _invalid("relationship")
        if d.get("source_note") is not None:
            note = _text(d, "source_note", 200) or note
        note = note if len(note) >= 3 else "Migration"
    if len(items) > DIRECT_MAX:
        raise Fail(422, "too_many_contacts", {"max": DIRECT_MAX})
    good, skipped = _direct_rows(items)
    created = updated = unchanged = 0
    cols = list(DIRECT_FIELDS)
    with db.tenant(c["org_id"]) as cur:
        cur.execute("SELECT count(*) AS n FROM (SELECT DISTINCT unnest(%s::text[]) AS e) x "
                    "WHERE NOT EXISTS (SELECT 1 FROM ccm.contacts k WHERE k.email_norm = x.e)", ([r["email_norm"] for _, r in good],))
        from .app import quota
        quota(cur, c["org_id"], "contacts", cur.fetchone()["n"])
        for idx, r in good:
            cur.execute(f"""INSERT INTO ccm.contacts(org_id, email, email_norm, {', '.join(cols)}, relationship, source,
                                                     source_note, created_by)
                            VALUES (%s,%s,%s,{', '.join(['%s'] * len(cols))},%s,'import',%s,%s)
                            ON CONFLICT (org_id, email_norm) DO NOTHING RETURNING contact_id""",
                        [c["org_id"], r["email"], r["email_norm"]] + [r[k] for k in cols] + [rel, note, c["user_id"]])
            if cur.fetchone():
                created += 1
                continue
            vals = [r[k] for k in cols]
            cur.execute(f"""UPDATE ccm.contacts SET {', '.join(f'{k} = coalesce({k}, %s)' for k in cols)},
                                   relationship = coalesce(relationship, %s), updated_at = now()
                             WHERE email_norm = %s AND ({' OR '.join(f'({k} IS NULL AND %s::text IS NOT NULL)' for k in cols)}
                                                        OR (relationship IS NULL AND %s::text IS NOT NULL))
                            RETURNING contact_id""", vals + [rel, r["email_norm"]] + vals + [rel])
            if cur.fetchone():
                updated += 1
            else:
                unchanged += 1
        audit(cur, c, "migration.contacts.imported", "contacts", None,
              {"created": created, "updated": updated, "unchanged": unchanged, "skipped": len(skipped),
               "format": "vcard" if ctype.startswith("text/") else "json"}, req)
    return {"created": created, "updated": updated, "unchanged": unchanged, "skipped": skipped[:1000],
            "skipped_count": len(skipped), "marketing_consent": "none_imported"}
