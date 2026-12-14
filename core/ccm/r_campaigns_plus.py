"""API Kampagnen-Ausbau (Stufe 4). Vertrag: api/fragments/campaigns_plus.yaml, Migration 140, Worker w_campaigns_plus.

- HTML-Import (bereinigt, Bericht/Warnungen), Medienbibliothek (öffentlich /m/{org}/{id}/{datei}), Inhaltsblöcke
- A/B-Tests (2–4 Varianten, Testgruppe, Gewinner automatisch oder von Hand, Rest mit Gewinner)
- Dynamische Inhalte ({{#if …}}), Versand zur Ortszeit der Empfänger, Folgeversand
- Umfragen (/p/{token}: GET zeigt nur, POST zählt), Präferenzcenter (/pc/…), Archiv (/archive/…), Berichte (JSON/CSV/HTML)
Alle Versandentscheidungen (Einwilligung, Sperrliste, Pause, Limits, Impressum, Marketing-Freigabe) fallen in der Datenbank
(ccm.ab_start, ccm.cplus_enqueue, ccm.cplus_schedule_local, ccm.followup_start) und beim Aufbau jeder Mail im Worker."""
from __future__ import annotations

import csv
import hashlib
import html
import io
import json
import re
import secrets
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta
from urllib.parse import parse_qs

from fastapi import APIRouter, Depends, File, Header, Request, Response, UploadFile
from fastapi.responses import HTMLResponse

from . import content as C
from . import db, unsub
from . import w_campaigns_plus as P
from .app import (LIMIT, Fail, app, audit, body_json, client_ip, ctx, dec_cursor, enc_cursor, lim, need, quota, raw_body,
                  _logo_url, _org_row, _with_custom)
from .security import fingerprint, ip_prefix
from .w_campaigns import LOCALES, pick_locale

router = APIRouter()
EXTRA_STATUS = {"invalid": 422, "invalid_state": 409, "conflict": 409, "feature_disabled": 403}
ORG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,39}$")
MEDIA_MAX = 2 * 1024 * 1024
MEDIA_TYPES = {"png": "image/png", "jpeg": "image/jpeg", "gif": "image/gif", "webp": "image/webp"}
MEDIA_EXT = {"image/png": "png", "image/jpeg": "jpg", "image/gif": "gif", "image/webp": "webp"}
MAX_PIXELS = 40_000_000
BLOCK_KINDS = ("header", "footer", "cta", "text", "image", "social", "divider")
VAR_RE = re.compile(r"\[\[\s*([a-z][a-z0-9_]{0,29})\s*\]\]")
LABELS = ("A", "B", "C", "D")
CAMP_ROW = "SELECT * FROM ccm.campaigns WHERE campaign_id = %s"


@contextmanager
def _tenant(org_id: str):
    try:
        with db.tenant(org_id) as cur:
            yield cur
    except Fail as e:
        if e.status == 400 and e.code in EXTRA_STATUS:
            raise Fail(EXTRA_STATUS[e.code], e.code, e.details) from None
        raise


def _uuid(v, field: str) -> uuid.UUID:
    try:
        return uuid.UUID(str(v))
    except ValueError:
        raise Fail(422, "invalid", {"fields": {field: "invalid"}}) from None


def _idem(key: str) -> uuid.UUID:
    try:
        return uuid.UUID(key)
    except ValueError:
        raise Fail(422, "invalid", {"fields": {"Idempotency-Key": "uuid_required"}}) from None


def _confirm(d: dict) -> dict:
    conf = d.get("confirm") or {}
    if not isinstance(conf, dict) or not isinstance(conf.get("version"), int) or not isinstance(conf.get("recipient_count"), int):
        raise Fail(422, "invalid", {"fields": {"confirm": "required"}})
    return conf


def _unsub_ready():
    try:
        unsub.token("check", "check@example.org")
    except RuntimeError:
        raise Fail(503, "unsubscribe_unavailable") from None


def _feature(cur, org_id: str, key: str) -> bool:
    cur.execute("SELECT coalesce(ccm.org_feature(%s,%s), false) AS f", (org_id, key))
    return bool(cur.fetchone()["f"])


def _need_feature(cur, org_id: str, key: str):
    if not _feature(cur, org_id, key):
        raise Fail(403, "feature_disabled", {"feature": key})


def _camp(cur, campaign_id, lock: bool = False) -> dict:
    cur.execute(CAMP_ROW + (" FOR UPDATE" if lock else ""), (campaign_id,))
    c = cur.fetchone()
    if not c:
        raise Fail(404, "not_found")
    return c


def _draft(camp: dict):
    if camp["status"] != "draft":
        raise Fail(409, "not_a_draft", {"status": camp["status"]})


def _ip(req: Request):
    return ip_prefix(client_ip(req))


def _refresh(cur, org_id: str, camp: dict):
    if camp["status"] == "draft" and camp.get("audience_segment_ids"):
        from .r_campaigns import _refresh_segments
        _refresh_segments(cur, org_id, camp["audience_segment_ids"])


def _body_check(raw, field: str, errs: dict) -> str | None:
    if raw is None:
        return None
    s = str(raw)
    if len(s) > P.MAX_BODY:
        errs[field] = "too_long"
        return None
    out = P.clean_newsletter(s)
    if P.dyn_validate(out):
        errs[field] = "dynamic_content_invalid"
    return out


def _subject_check(raw, field: str, errs: dict, max_len: int = 250) -> str | None:
    if raw is None:
        return None
    try:
        s = C.safe_header(str(raw), max_len)
    except ValueError:
        errs[field] = "invalid"
        return None
    if P.dyn_validate(s):
        errs[field] = "dynamic_content_invalid"
    return s


# ================================================================= Freischaltung
@router.get("/api/campaigns-plus/features")
def plus_features(req: Request):
    c = ctx(req)
    need(c, "campaigns.read")
    with _tenant(c["org_id"]) as cur:
        cur.execute("SELECT ccm.org_features(%s) AS f", (c["org_id"],))
        f = cur.fetchone()["f"] or {}
        cur.execute("SELECT mode FROM ccm.tracking_settings")
        t = cur.fetchone()
        cur.execute("SELECT coalesce(sum(size), 0) AS n, count(*) AS c FROM ccm.media")
        m = cur.fetchone()
        cur.execute("SELECT ccm.quota_check(%s,'storage_bytes',0) AS q", (c["org_id"],))
        q = cur.fetchone()["q"]
        cur.execute("SELECT enabled FROM ccm.preference_settings")
        ps = cur.fetchone()
    mode = (t or {}).get("mode") or "off"
    return {"ab_tests": bool(f.get("ab_tests")), "polls": bool(f.get("polls")), "preference_center": bool(f.get("preference_center")),
            "archive": bool(f.get("archive")), "tracking_mode": mode if f.get("tracking") else "off",
            "ab_criteria": ["manual"] + (["clicks"] if mode != "off" and f.get("tracking") else [])
            + (["opens"] if mode == "per_recipient" and f.get("tracking") else []),
            "followup_audiences": ["all_received", "segment"] + (["non_clickers", "non_openers"] if mode == "per_recipient" and f.get("tracking") else []),
            "preference_center_enabled": bool(ps and ps["enabled"]),
            "media": {"used_bytes": m["n"], "count": m["c"], "max_file_bytes": MEDIA_MAX, "types": sorted(MEDIA_TYPES.values()),
                      "storage_limit": q.get("limit"), "storage_used_attachments": q.get("used")},
            "import": {"max_bytes": P.MAX_IMPORT}, "dynamic": {"fields": list(P.FIELDS), "max_nesting": P.MAX_NESTING},
            "local_time": {"max_days": 30}, "block_kinds": list(BLOCK_KINDS)}


# ================================================================= HTML-Import
@router.post("/api/campaigns-plus/import-html/check")
def import_check(req: Request, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "campaigns.write")
    d = body_json(raw, 3 * P.MAX_IMPORT)
    LIMIT.check(f"import:{c['user_id']}", 60, 3600)
    try:
        return P.import_html(str(d.get("html") or ""), c["org_id"])
    except ValueError as e:
        raise Fail(413 if str(e) == "too_large" else 422, "too_large" if str(e) == "too_large" else "invalid",
                   {"fields": {"html": str(e)}}) from None


@router.post("/api/campaigns/{campaign_id}/import-html")
def import_apply(req: Request, campaign_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    """Bereinigtes HTML als Inhalt (oder Sprachfassung) übernehmen. Nur Entwurf, Version wie PATCH."""
    c = ctx(req)
    need(c, "campaigns.write")
    d = body_json(raw, 3 * P.MAX_IMPORT)
    if not isinstance(d.get("version"), int):
        raise Fail(422, "invalid", {"fields": {"version": "required"}})
    loc = d.get("locale")
    if loc is not None and loc not in LOCALES:
        raise Fail(422, "invalid", {"fields": {"locale": "invalid"}})
    LIMIT.check(f"import:{c['user_id']}", 60, 3600)
    try:
        res = P.import_html(str(d.get("html") or ""), c["org_id"])
    except ValueError as e:
        raise Fail(413 if str(e) == "too_large" else 422, "too_large" if str(e) == "too_large" else "invalid",
                   {"fields": {"html": str(e)}}) from None
    if P.dyn_validate(res["html"]):
        res["warnings"].append("dynamic_content_invalid")
    with _tenant(c["org_id"]) as cur:
        camp = _camp(cur, campaign_id, lock=True)
        _draft(camp)
        if camp["version"] != d["version"]:
            raise Fail(409, "version_conflict")
        if loc:
            lv = dict(camp["locale_variants"] or {})
            lv[loc] = {**(lv.get(loc) or {}), "body_html": res["html"]}
            cur.execute("""UPDATE ccm.campaigns SET locale_variants = %s, version = version + 1, updated_at = now()
                            WHERE campaign_id = %s RETURNING version""", (json.dumps(lv), campaign_id))
        else:
            cur.execute("""UPDATE ccm.campaigns SET body_html = %s, version = version + 1, updated_at = now()
                            WHERE campaign_id = %s RETURNING version""", (res["html"], campaign_id))
        ver = cur.fetchone()["version"]
        audit(cur, c, "campaign.html_imported", "campaign", str(campaign_id),
              {"bytes": res["report"]["input_bytes"], "warnings": res["warnings"], "locale": loc}, req)
    return {**res, "campaign_id": campaign_id, "version": ver}


# ================================================================= Medienbibliothek
def _sniff(data: bytes) -> str | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None


def _image_info(data: bytes, kind: str) -> tuple[int, int]:
    """Bild mit Pillow prüfen (Format passt zu den Magic Bytes, Größe plausibel). ValueError = kein gültiges Bild."""
    from PIL import Image
    try:
        with Image.open(io.BytesIO(data)) as im:
            fmt = (im.format or "").lower()
            w, h = im.size
            im.verify()
    except Exception:  # noqa: BLE001 – jede Pillow-Ausnahme = ungültig
        raise ValueError("image_invalid") from None
    if fmt != kind or w <= 0 or h <= 0 or w * h > MAX_PIXELS:
        raise ValueError("image_invalid")
    return w, h


def _safe_name(name: str, ctype: str) -> str:
    base = (name or "").replace("\\", "/").rsplit("/", 1)[-1]
    stem = base.rsplit(".", 1)[0] if "." in base else base
    stem = re.sub(r"[^A-Za-z0-9._-]+", "-", stem).strip("-._")[:80] or "image"
    return f"{stem}.{MEDIA_EXT[ctype]}"


def media_url(org_id: str, media_id, filename: str) -> str:
    return f"{P.PUBLIC_URL}/m/{org_id}/{media_id}/{filename}"


def _media_out(org_id: str, m: dict) -> dict:
    return {"media_id": m["media_id"], "filename": m["filename"], "content_type": m["content_type"], "size": m["size"],
            "width": m["width"], "height": m["height"], "alt": m["alt"], "url": media_url(org_id, m["media_id"], m["filename"]),
            "created_at": m["created_at"], "updated_at": m["updated_at"]}


MEDIA_COLS = "media_id, filename, content_type, size, width, height, alt, created_at, updated_at"


@router.post("/api/media", status_code=201)
def media_upload(req: Request, response: Response, file: UploadFile = File(...), alt: str = ""):
    c = ctx(req)
    need(c, "media.write")
    LIMIT.check(f"media:{c['user_id']}", 120, 3600)
    data = file.file.read(MEDIA_MAX + 1)
    if len(data) > MEDIA_MAX:
        raise Fail(413, "file_too_large", {"max_bytes": MEDIA_MAX})
    if not data:
        raise Fail(422, "invalid", {"fields": {"file": "empty"}})
    kind = _sniff(data)
    if not kind:
        raise Fail(415, "file_type_not_allowed")
    try:
        w, h = _image_info(data, kind)
    except ValueError:
        raise Fail(415, "file_type_not_allowed", {"reason": "image_invalid"}) from None
    ctype = MEDIA_TYPES[kind]
    alt = " ".join(str(alt or "").split())[:300]
    sha = hashlib.sha256(data).digest()
    name = _safe_name(file.filename or "", ctype)
    with _tenant(c["org_id"]) as cur:
        cur.execute(f"SELECT {MEDIA_COLS} FROM ccm.media WHERE sha256 = %s", (sha,))
        dup = cur.fetchone()
        if dup:
            response.status_code = 200
            return {**_media_out(c["org_id"], dup), "duplicate": True}
        cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"ccm.quota:storage_bytes:{c['org_id']}",))
        cur.execute("SELECT coalesce(sum(size), 0) AS n FROM ccm.media")
        used = cur.fetchone()["n"]
        # Medien zählen zum Speicher-Kontingent (quota_check zählt bisher nur Anhänge): Medien + neue Datei als Zuwachs
        quota(cur, c["org_id"], "storage_bytes", int(used) + len(data), lock=False)
        cur.execute(f"""INSERT INTO ccm.media(org_id, filename, content_type, size, width, height, sha256, alt, data, created_by)
                        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING {MEDIA_COLS}""",
                    (c["org_id"], name, ctype, len(data), w, h, sha, alt, data, c["user_id"]))
        m = cur.fetchone()
        audit(cur, c, "media.uploaded", "media", str(m["media_id"]), {"size": len(data), "type": ctype}, req)
        return {**_media_out(c["org_id"], m), "duplicate": False}


@router.get("/api/media")
def media_list(req: Request, q: str = "", type: str = "", limit: int = 50, cursor: str | None = None):
    c = ctx(req)
    need(c, "media.read")
    where, args = ["true"], []
    if q:
        where.append("(lower(filename) LIKE %s OR lower(alt) LIKE %s)")
        p = "%" + q.lower().replace("%", "").replace("_", "")[:100] + "%"
        args += [p, p]
    if type:
        if type not in MEDIA_TYPES.values():
            raise Fail(422, "invalid", {"fields": {"type": "invalid"}})
        where.append("content_type = %s"); args.append(type)
    cur_ = dec_cursor(cursor)
    if cur_:
        where.append("(created_at, media_id) < (%s, %s::uuid)"); args += list(cur_)
    n = lim(limit)
    with _tenant(c["org_id"]) as cur:
        cur.execute(f"SELECT {MEDIA_COLS} FROM ccm.media WHERE {' AND '.join(where)} ORDER BY created_at DESC, media_id DESC LIMIT %s",
                    args + [n + 1])
        rows = cur.fetchall()
    more = len(rows) > n
    rows = rows[:n]
    return {"items": [_media_out(c["org_id"], r) for r in rows],
            "next_cursor": enc_cursor(rows[-1]["created_at"], rows[-1]["media_id"]) if more else None}


def _media(cur, media_id) -> dict:
    cur.execute(f"SELECT {MEDIA_COLS} FROM ccm.media WHERE media_id = %s", (media_id,))
    m = cur.fetchone()
    if not m:
        raise Fail(404, "not_found")
    return m


def _media_usage(cur, org_id: str, media_id) -> dict:
    pat = f"%/m/{org_id}/{media_id}/%"
    cur.execute("""SELECT (SELECT count(*) FROM ccm.campaigns WHERE body_html LIKE %s OR locale_variants::text LIKE %s) AS campaigns,
                          (SELECT count(*) FROM ccm.campaign_variants WHERE body_html LIKE %s) AS variants,
                          (SELECT count(*) FROM ccm.content_blocks WHERE html LIKE %s OR variables::text LIKE %s) AS blocks""",
                (pat, pat, pat, pat, pat))
    u = dict(cur.fetchone())
    try:
        with cur.connection.transaction():
            cur.execute("SELECT count(*) AS n FROM ccm.mail_templates WHERE body_html LIKE %s", (pat,))
            u["templates"] = cur.fetchone()["n"]
    except Exception:  # noqa: BLE001 – Strang Postfach nicht vorhanden
        u["templates"] = 0
    return u


@router.get("/api/media/{media_id}")
def media_get(req: Request, media_id: uuid.UUID):
    c = ctx(req)
    need(c, "media.read")
    with _tenant(c["org_id"]) as cur:
        m = _media(cur, media_id)
        return {**_media_out(c["org_id"], m), "usage": _media_usage(cur, c["org_id"], media_id)}


@router.patch("/api/media/{media_id}")
def media_patch(req: Request, media_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    """Nur Alternativtext. Der Dateiname ist Teil der öffentlichen URL und bleibt unverändert (versandte Mails verweisen darauf)."""
    c = ctx(req)
    need(c, "media.write")
    d = body_json(raw)
    if not isinstance(d.get("alt"), str):
        raise Fail(422, "invalid", {"fields": {"alt": "required"}})
    with _tenant(c["org_id"]) as cur:
        _media(cur, media_id)
        cur.execute(f"UPDATE ccm.media SET alt = %s, updated_at = now() WHERE media_id = %s RETURNING {MEDIA_COLS}",
                    (" ".join(d["alt"].split())[:300], media_id))
        return _media_out(c["org_id"], cur.fetchone())


@router.delete("/api/media/{media_id}", status_code=204)
def media_delete(req: Request, media_id: uuid.UUID):
    c = ctx(req)
    need(c, "media.write")
    with _tenant(c["org_id"]) as cur:
        _media(cur, media_id)
        u = _media_usage(cur, c["org_id"], media_id)
        if any(u.values()):
            raise Fail(409, "media_in_use", {"usage": u})
        cur.execute("DELETE FROM ccm.media WHERE media_id = %s", (media_id,))
        audit(cur, c, "media.deleted", "media", str(media_id), None, req)
    return Response(status_code=204)


@router.get("/m/{org_id}/{media_id}/{name}", include_in_schema=False)
def media_public(req: Request, org_id: str, media_id: str, name: str):
    """Öffentlich (E-Mail-Programme laden Bilder ohne Anmeldung). Zufällige ID; Dateiname muss passen."""
    LIMIT.check(f"mpub:{client_ip(req)}", 600, 60)
    try:
        mid = uuid.UUID(media_id)
    except ValueError:
        return Response(status_code=404, headers={"X-CCM-Cache": "no-store"})
    if not ORG_RE.match(org_id) or len(name) > 120:
        return Response(status_code=404, headers={"X-CCM-Cache": "no-store"})
    with db.system() as cur:
        cur.execute("SELECT * FROM ccm.media_public(%s,%s)", (org_id, mid))
        m = cur.fetchone()
    if not m or m["filename"] != name:
        return Response(status_code=404, headers={"X-CCM-Cache": "no-store"})
    etag = '"' + bytes(m["sha256"]).hex()[:32] + '"'
    hdrs = {"X-CCM-Cache": "public, max-age=31536000, immutable", "ETag": etag,
            "Content-Disposition": f'inline; filename="{m["filename"]}"', "Cross-Origin-Resource-Policy": "cross-origin"}
    if req.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers=hdrs)
    return Response(content=bytes(m["data"]), media_type=m["content_type"], headers=hdrs)


# ================================================================= Inhaltsblöcke
BLOCK_COLS = "block_id, kind, name, html, variables, version, created_at, updated_at"


def _block_input(d: dict, partial: bool) -> dict:
    out, errs = {}, {}
    if "kind" in d or not partial:
        if d.get("kind") not in BLOCK_KINDS:
            errs["kind"] = "invalid"
        out["kind"] = d.get("kind")
    if "name" in d or not partial:
        n = " ".join(str(d.get("name") or "").split())
        if not 1 <= len(n) <= 80:
            errs["name"] = "invalid"
        out["name"] = n
    variables = None
    if "variables" in d or not partial:
        v = d.get("variables") or {}
        if not isinstance(v, dict) or len(v) > 20 or any(not re.fullmatch(r"[a-z][a-z0-9_]{0,29}", str(k)) or not isinstance(x, str)
                                                         or len(x) > 500 for k, x in v.items()):
            errs["variables"] = "invalid"
        else:
            variables = v
            out["variables"] = json.dumps(v)
    if "html" in d or not partial:
        raw = str(d.get("html") or "")
        if len(raw) > 50_000:
            errs["html"] = "too_long"
        else:
            h = P.clean_newsletter(raw)
            if not h.strip() and out.get("kind") != "divider":
                errs["html"] = "required"
            if P.dyn_validate(h):
                errs["html"] = "dynamic_content_invalid"
            if variables is not None:
                undeclared = sorted({m.group(1) for m in VAR_RE.finditer(h)} - set(variables))
                if undeclared:
                    errs["html"] = "undeclared_variables"
                    errs["undeclared"] = undeclared
            out["html"] = h
    if errs:
        raise Fail(422, "invalid", {"fields": errs})
    return out


def render_block(html_: str, variables: dict, values: dict | None) -> str:
    """Variablen [[name]] einsetzen (Werte escaped), Ergebnis erneut bereinigen (z. B. href mit javascript: fällt weg)."""
    vals = {**(variables or {}), **{k: str(v)[:500] for k, v in (values or {}).items() if isinstance(v, (str, int, float))}}
    out = VAR_RE.sub(lambda m: html.escape(vals.get(m.group(1), ""), quote=True), html_ or "")
    return P.clean_newsletter(out)


@router.get("/api/content-blocks")
def blocks_list(req: Request, kind: str = "", q: str = ""):
    c = ctx(req)
    need(c, "campaigns.read")
    where, args = ["true"], []
    if kind:
        if kind not in BLOCK_KINDS:
            raise Fail(422, "invalid", {"fields": {"kind": "invalid"}})
        where.append("kind = %s"); args.append(kind)
    if q:
        where.append("lower(name) LIKE %s"); args.append("%" + q.lower().replace("%", "").replace("_", "")[:80] + "%")
    with _tenant(c["org_id"]) as cur:
        cur.execute(f"SELECT {BLOCK_COLS} FROM ccm.content_blocks WHERE {' AND '.join(where)} ORDER BY kind, name LIMIT 500", args)
        return {"items": cur.fetchall(), "next_cursor": None}


@router.post("/api/content-blocks", status_code=201)
def blocks_create(req: Request, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "campaigns.write")
    f = _block_input(body_json(raw, 200_000), partial=False)
    with _tenant(c["org_id"]) as cur:
        cur.execute("SELECT count(*) AS n FROM ccm.content_blocks")
        if cur.fetchone()["n"] >= 500:
            raise Fail(429, "limit_reached", {"kind": "content_blocks", "limit": 500})
        cur.execute(f"""INSERT INTO ccm.content_blocks(org_id, kind, name, html, variables, created_by)
                        VALUES (%s,%s,%s,%s,%s,%s) RETURNING {BLOCK_COLS}""",
                    (c["org_id"], f["kind"], f["name"], f["html"], f["variables"], c["user_id"]))
        row = cur.fetchone()
        audit(cur, c, "content_block.created", "content_block", str(row["block_id"]), {"kind": f["kind"]}, req)
        return row


def _block(cur, block_id) -> dict:
    cur.execute(f"SELECT {BLOCK_COLS} FROM ccm.content_blocks WHERE block_id = %s", (block_id,))
    b = cur.fetchone()
    if not b:
        raise Fail(404, "not_found")
    return b


@router.get("/api/content-blocks/{block_id}")
def blocks_get(req: Request, block_id: uuid.UUID):
    c = ctx(req)
    need(c, "campaigns.read")
    with _tenant(c["org_id"]) as cur:
        return _block(cur, block_id)


@router.patch("/api/content-blocks/{block_id}")
def blocks_patch(req: Request, block_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "campaigns.write")
    d = body_json(raw, 200_000)
    if not isinstance(d.get("version"), int):
        raise Fail(422, "invalid", {"fields": {"version": "required"}})
    with _tenant(c["org_id"]) as cur:
        b = _block(cur, block_id)
        if b["version"] != d["version"]:
            raise Fail(409, "version_conflict")
        merged = {"kind": b["kind"], "name": b["name"], "html": b["html"], "variables": b["variables"]}
        merged.update({k: v for k, v in d.items() if k in merged})
        f = _block_input(merged, partial=False)
        cur.execute(f"""UPDATE ccm.content_blocks SET kind = %s, name = %s, html = %s, variables = %s, version = version + 1,
                               updated_at = now() WHERE block_id = %s RETURNING {BLOCK_COLS}""",
                    (f["kind"], f["name"], f["html"], f["variables"], block_id))
        return cur.fetchone()


@router.delete("/api/content-blocks/{block_id}", status_code=204)
def blocks_delete(req: Request, block_id: uuid.UUID):
    c = ctx(req)
    need(c, "campaigns.write")
    with _tenant(c["org_id"]) as cur:
        _block(cur, block_id)
        cur.execute("DELETE FROM ccm.content_blocks WHERE block_id = %s", (block_id,))
        audit(cur, c, "content_block.deleted", "content_block", str(block_id), None, req)
    return Response(status_code=204)


@router.post("/api/content-blocks/{block_id}/render")
def blocks_render(req: Request, block_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    """Block mit Variablenwerten als bereinigtes HTML (zum Einfügen in den Inhalt); Prüfung wie beim Speichern."""
    c = ctx(req)
    need(c, "campaigns.read")
    d = body_json(raw, 50_000)
    vals = d.get("values") or {}
    if not isinstance(vals, dict) or len(vals) > 20:
        raise Fail(422, "invalid", {"fields": {"values": "invalid"}})
    with _tenant(c["org_id"]) as cur:
        b = _block(cur, block_id)
    out = render_block(b["html"], b["variables"], vals)
    return {"html": out, "dynamic_errors": P.dyn_validate(out),
            "unknown_values": sorted(k for k in vals if k not in (b["variables"] or {}))}


# ================================================================= Dynamische Inhalte
@router.post("/api/campaigns-plus/dynamic/check")
def dynamic_check(req: Request, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "campaigns.read")
    d = body_json(raw, 900_000)
    out = {}
    for k in ("subject", "preheader", "body_html"):
        if k in d:
            out[k] = P.dyn_validate(str(d[k] or ""))
    sample = d.get("sample")
    rendered = None
    if isinstance(sample, dict) and not any(out.values()) and "body_html" in d:
        ctx_ = P.dyn_context({"relationship": sample.get("relationship"), "tags": sample.get("tags") if isinstance(sample.get("tags"), list) else [],
                              "custom": sample.get("custom") if isinstance(sample.get("custom"), dict) else {}},
                             sample.get("locale") if sample.get("locale") in LOCALES else "en")
        rendered = P.dyn_body(P.clean_newsletter(str(d["body_html"] or "")), ctx_)
    return {"valid": not any(out.values()), "errors": out, "rendered": rendered}


@router.get("/api/campaigns-plus/dynamic/fields")
def dynamic_fields(req: Request):
    c = ctx(req)
    need(c, "campaigns.read")
    with _tenant(c["org_id"]) as cur:
        cur.execute("SELECT key, type, label, options FROM ccm.contact_fields WHERE NOT archived ORDER BY position, key")
        custom = cur.fetchall()
    from .app import RELATIONSHIPS
    return {"fields": [{"field": "locale", "values": list(LOCALES)}, {"field": "relationship", "values": sorted(RELATIONSHIPS)},
                       {"field": "tags", "values": None}]
            + [{"field": f"custom.{r['key']}", "type": r["type"], "label": r["label"],
                "values": [o.get("value") for o in (r["options"] or []) if isinstance(o, dict)] or None} for r in custom],
            "operators": ["=", "!=", "~"], "max_nesting": P.MAX_NESTING,
            "syntax": "{{#if field=value1,value2}}…{{else}}…{{/if}}"}


@router.post("/api/campaigns/{campaign_id}/preview-plus")
def preview_plus(req: Request, campaign_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    """Vorschau mit dynamischen Inhalten, Umfragelinks (zählen nicht) und Präferenzlink für einen Empfänger der Zielgruppe
    (recipient_index) oder einen Kontakt (contact_id)."""
    c = ctx(req)
    need(c, "campaigns.read")
    d = body_json(raw)
    with _tenant(c["org_id"]) as cur:
        camp = _camp(cur, campaign_id)
        o = _org_row(cur, c["org_id"])
        r = {}
        if d.get("contact_id"):
            cur.execute("""SELECT contact_id, email, email_norm, first_name, last_name, salutation, locale FROM ccm.contacts
                            WHERE contact_id = %s""", (_uuid(d["contact_id"], "contact_id"),))
            r = cur.fetchone() or {}
        else:
            idx = d.get("recipient_index", 0)
            idx = max(0, min(idx, 10_000)) if isinstance(idx, int) else 0
            cur.execute("SELECT * FROM ccm.campaign_recipients(%s,%s) OFFSET %s LIMIT 1", (c["org_id"], campaign_id, idx))
            r = cur.fetchone() or {}
        if r:
            r = P.with_profile(cur, _with_custom(cur, [r])[0])
        cur.execute("SELECT s.enabled FROM ccm.preference_settings s")
        ps = cur.fetchone()
        pref_on = bool(ps and ps["enabled"]) and _feature(cur, c["org_id"], "preference_center")
    loc = d.get("locale") if d.get("locale") in LOCALES else pick_locale(r.get("locale"), o["default_locale"])
    plus = {"test": True, "pref_url": f"{P.PUBLIC_URL}/pc/preview" if pref_on else None}
    try:
        out = P.render_plus(o, camp, r, loc, f"{unsub.PUBLIC_URL}/u/preview", _logo_url(o), plus=plus)
    except P.DynError as e:
        raise Fail(422, "invalid", {"fields": {"body_html": "dynamic_content_invalid", "reason": str(e)}}) from None
    return {**out, "locale": loc, "recipient": r.get("email")}


# ================================================================= A/B-Tests
def _ab(cur, campaign_id) -> dict | None:
    cur.execute("SELECT * FROM ccm.ab_tests WHERE campaign_id = %s", (campaign_id,))
    return cur.fetchone()


def _ab_out(cur, org_id: str, camp: dict) -> dict:
    a = _ab(cur, camp["campaign_id"])
    if not a:
        raise Fail(404, "not_found")
    cur.execute("""SELECT variant_id, label, subject, preheader, body_html, child_campaign_id FROM ccm.campaign_variants
                    WHERE campaign_id = %s ORDER BY label""", (camp["campaign_id"],))
    variants = cur.fetchall()
    stats = None
    if a["state"] != "draft":
        cur.execute("SELECT ccm.ab_variant_stats(%s,%s) AS s", (org_id, camp["campaign_id"]))
        stats = cur.fetchone()["s"]
    winner = next((v["label"] for v in variants if v["variant_id"] == a["winner_variant_id"]), None)
    return {"campaign_id": camp["campaign_id"], "campaign_status": camp["status"], "campaign_version": camp["version"],
            "state": a["state"], "test_share": a["test_share"], "criterion": a["criterion"], "wait_hours": a["wait_hours"],
            "started_at": a["started_at"], "decide_at": a["decide_at"], "test_count": a["test_count"],
            "remainder_count": a["remainder_count"], "remainder_sent": a["remainder_sent"], "winner": winner,
            "winner_variant_id": a["winner_variant_id"], "winner_reason": a["winner_reason"], "decided_at": a["decided_at"],
            "next_try_at": a["next_try_at"], "last_error": a["last_error"], "variants": variants, "results": stats}


@router.get("/api/campaigns/{campaign_id}/ab")
def ab_get(req: Request, campaign_id: uuid.UUID):
    c = ctx(req)
    need(c, "campaigns.read")
    with _tenant(c["org_id"]) as cur:
        return _ab_out(cur, c["org_id"], _camp(cur, campaign_id))


@router.put("/api/campaigns/{campaign_id}/ab")
def ab_put(req: Request, campaign_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    """A/B-Test anlegen/ändern (nur Entwurf). variants: 2–4 Einträge, je Überschreibung von Betreff/Vorschauzeile/Inhalt
    (fehlend oder null = wie Kampagne). Kampagnen mit A/B-Test starten nur über /ab/start."""
    c = ctx(req)
    need(c, "campaigns.write")
    d = body_json(raw, 900_000)
    errs = {}
    share, crit, wait = d.get("test_share", 20), d.get("criterion", "manual"), d.get("wait_hours", 4)
    if not isinstance(share, int) or not 5 <= share <= 50:
        errs["test_share"] = "invalid"
    if crit not in ("clicks", "opens", "manual"):
        errs["criterion"] = "invalid"
    if not isinstance(wait, int) or not 1 <= wait <= 168:
        errs["wait_hours"] = "invalid"
    vs = d.get("variants")
    if not isinstance(vs, list) or not 2 <= len(vs) <= 4 or any(not isinstance(v, dict) for v in vs):
        errs["variants"] = "two_to_four_required"
        vs = []
    clean = []
    for i, v in enumerate(vs):
        f = {"label": LABELS[i],
             "subject": _subject_check(v.get("subject"), f"variants.{i}.subject", errs),
             "preheader": None, "body_html": _body_check(v.get("body_html"), f"variants.{i}.body_html", errs)}
        if v.get("preheader") is not None:
            p = str(v["preheader"]).strip()
            if len(p) > 200 or "\r" in p or "\n" in p:
                errs[f"variants.{i}.preheader"] = "invalid"
            f["preheader"] = p
        if f["subject"] is None and f["body_html"] is None and f["preheader"] is None and i > 0:
            errs[f"variants.{i}"] = "no_difference"
        clean.append(f)
    if errs:
        raise Fail(422, "invalid", {"fields": errs})
    with _tenant(c["org_id"]) as cur:
        _need_feature(cur, c["org_id"], "ab_tests")
        camp = _camp(cur, campaign_id, lock=True)
        _draft(camp)
        if camp["ab_parent_id"] or camp["automation_id"]:
            raise Fail(409, "invalid_state", {"reason": "not_supported"})
        cur.execute("SELECT 1 FROM ccm.campaign_followups WHERE campaign_id = %s", (campaign_id,))
        if cur.fetchone():
            raise Fail(409, "invalid_state", {"reason": "followup_campaign"})
        a = _ab(cur, campaign_id)
        if a and a["state"] != "draft":
            raise Fail(409, "invalid_state", {"state": a["state"]})
        if a:
            cur.execute("""UPDATE ccm.ab_tests SET test_share = %s, criterion = %s, wait_hours = %s, updated_at = now()
                            WHERE campaign_id = %s""", (share, crit, wait, campaign_id))
        else:
            cur.execute("""INSERT INTO ccm.ab_tests(campaign_id, org_id, test_share, criterion, wait_hours, created_by)
                           VALUES (%s,%s,%s,%s,%s,%s)""", (campaign_id, c["org_id"], share, crit, wait, c["user_id"]))
        cur.execute("DELETE FROM ccm.campaign_variants WHERE campaign_id = %s", (campaign_id,))
        for f in clean:
            cur.execute("""INSERT INTO ccm.campaign_variants(org_id, campaign_id, label, subject, preheader, body_html)
                           VALUES (%s,%s,%s,%s,%s,%s)""", (c["org_id"], campaign_id, f["label"], f["subject"], f["preheader"], f["body_html"]))
        audit(cur, c, "campaign.ab_configured", "campaign", str(campaign_id),
              {"variants": len(clean), "criterion": crit, "test_share": share, "wait_hours": wait}, req)
        return _ab_out(cur, c["org_id"], camp)


@router.delete("/api/campaigns/{campaign_id}/ab", status_code=204)
def ab_delete(req: Request, campaign_id: uuid.UUID):
    c = ctx(req)
    need(c, "campaigns.write")
    with _tenant(c["org_id"]) as cur:
        _camp(cur, campaign_id, lock=True)
        a = _ab(cur, campaign_id)
        if not a:
            raise Fail(404, "not_found")
        if a["state"] != "draft":
            raise Fail(409, "invalid_state", {"state": a["state"]})
        cur.execute("DELETE FROM ccm.campaign_variants WHERE campaign_id = %s", (campaign_id,))
        cur.execute("DELETE FROM ccm.ab_tests WHERE campaign_id = %s", (campaign_id,))
        audit(cur, c, "campaign.ab_removed", "campaign", str(campaign_id), None, req)
    return Response(status_code=204)


@router.post("/api/campaigns/{campaign_id}/ab/check")
def ab_check(req: Request, campaign_id: uuid.UUID):
    c = ctx(req)
    need(c, "campaigns.read")
    with _tenant(c["org_id"]) as cur:
        _refresh(cur, c["org_id"], _camp(cur, campaign_id))
        cur.execute("SELECT ccm.ab_check(%s,%s,%s) AS r", (c["org_id"], c["user_id"], campaign_id))
        return cur.fetchone()["r"]


@router.post("/api/campaigns/{campaign_id}/ab/start", status_code=202)
def ab_start(req: Request, campaign_id: uuid.UUID, idempotency_key: str = Header(..., alias="Idempotency-Key"),
             raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "campaigns.send")
    idem = _idem(idempotency_key)
    conf = _confirm(body_json(raw))
    _unsub_ready()
    fp = fingerprint("campaign-ab-start", str(campaign_id), conf["version"], conf["recipient_count"])
    with _tenant(c["org_id"]) as cur:
        camp = _camp(cur, campaign_id)
        _refresh(cur, c["org_id"], camp)
        cur.execute("SELECT ccm.ab_start(%s,%s,%s,%s,%s,%s,%s,%s) AS r",
                    (c["org_id"], c["user_id"], campaign_id, idem, conf["version"], conf["recipient_count"], fp, _ip(req)))
        r = cur.fetchone()["r"]
        return {**_ab_out(cur, c["org_id"], _camp(cur, campaign_id)), "replay": r.get("replay", False)}


@router.post("/api/campaigns/{campaign_id}/ab/winner")
def ab_winner(req: Request, campaign_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    """Gewinner von Hand (Kriterium manual nach der Wartezeit oder vorzeitig). Der Rest wird vom Worker eingereiht."""
    c = ctx(req)
    need(c, "campaigns.send")
    d = body_json(raw)
    vid = _uuid(d.get("variant_id"), "variant_id")
    with _tenant(c["org_id"]) as cur:
        _camp(cur, campaign_id)
        cur.execute("SELECT ccm.ab_choose(%s,%s,%s,%s,%s) AS r", (c["org_id"], c["user_id"], campaign_id, vid, _ip(req)))
        cur.fetchone()
        return _ab_out(cur, c["org_id"], _camp(cur, campaign_id))


# ================================================================= Zeitzonen
@router.put("/api/contacts/{contact_id}/timezone")
def contact_timezone(req: Request, contact_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "contacts.write")
    d = body_json(raw)
    tz = d.get("timezone")
    if tz is not None and (not isinstance(tz, str) or len(tz) > 64):
        raise Fail(422, "invalid", {"fields": {"timezone": "invalid"}})
    with _tenant(c["org_id"]) as cur:
        if tz:
            cur.execute("SELECT ccm.cplus_valid_tz(%s) AS ok", (tz,))
            if not cur.fetchone()["ok"]:
                raise Fail(422, "invalid", {"fields": {"timezone": "unknown"}})
        cur.execute("UPDATE ccm.contacts SET timezone = %s, updated_at = now() WHERE contact_id = %s RETURNING contact_id, timezone",
                    (tz or None, contact_id))
        row = cur.fetchone()
        if not row:
            raise Fail(404, "not_found")
        return row


def _local(v) -> datetime:
    try:
        t = datetime.fromisoformat(str(v))
    except (TypeError, ValueError):
        raise Fail(422, "invalid", {"fields": {"local_time": "invalid"}}) from None
    if t.tzinfo is not None:
        raise Fail(422, "invalid", {"fields": {"local_time": "must_be_local_without_offset"}})
    return t.replace(second=0, microsecond=0)


@router.post("/api/campaigns/{campaign_id}/local-time/preview")
def local_preview(req: Request, campaign_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "campaigns.read")
    t = _local(body_json(raw).get("local_time"))
    with _tenant(c["org_id"]) as cur:
        _refresh(cur, c["org_id"], _camp(cur, campaign_id))
        cur.execute("SELECT tz, recipients, send_at FROM ccm.cplus_local_plan(%s,%s,%s)", (c["org_id"], campaign_id, t))
        rows = cur.fetchall()
        cur.execute("SELECT now() AS n")
        now = cur.fetchone()["n"]
    return {"local_time": t, "by_timezone": [{"timezone": r["tz"], "recipients": r["recipients"], "send_at": r["send_at"],
                                               "immediate": r["send_at"] <= now} for r in rows],
            "first_at": min((r["send_at"] for r in rows), default=None), "last_at": max((r["send_at"] for r in rows), default=None),
            "within_window": all(r["send_at"] <= now + timedelta(days=30) for r in rows)}


@router.post("/api/campaigns/{campaign_id}/schedule-local", status_code=202)
def schedule_local(req: Request, campaign_id: uuid.UUID, idempotency_key: str = Header(..., alias="Idempotency-Key"),
                   raw: bytes = Depends(raw_body)):
    """Versand zur Ortszeit je Empfänger (Kontakt-Zeitzone, sonst Zeitzone der Organisation). Jobs und Reservierung entstehen
    sofort (Limits heute), versandt wird je Empfänger ab send_jobs.not_before (spätestens 30 Tage)."""
    c = ctx(req)
    need(c, "campaigns.send")
    idem = _idem(idempotency_key)
    d = body_json(raw)
    conf = _confirm(d)
    t = _local(d.get("local_time"))
    _unsub_ready()
    fp = fingerprint("campaign-schedule-local", str(campaign_id), conf["version"], conf["recipient_count"], t.isoformat())
    with _tenant(c["org_id"]) as cur:
        camp = _camp(cur, campaign_id)
        _refresh(cur, c["org_id"], camp)
        cur.execute("SELECT ccm.cplus_schedule_local(%s,%s,%s,%s,%s,%s,%s,%s,%s) AS r",
                    (c["org_id"], c["user_id"], campaign_id, idem, conf["version"], conf["recipient_count"], fp, t, _ip(req)))
        return cur.fetchone()["r"]


@router.get("/api/campaigns/{campaign_id}/local-time")
def local_get(req: Request, campaign_id: uuid.UUID):
    c = ctx(req)
    need(c, "campaigns.read")
    with _tenant(c["org_id"]) as cur:
        _camp(cur, campaign_id)
        cur.execute("""SELECT local_time, fallback_tz, first_at, last_at, by_timezone, created_at FROM ccm.campaign_local_send
                        WHERE campaign_id = %s""", (campaign_id,))
        row = cur.fetchone()
        if not row:
            raise Fail(404, "not_found")
        cur.execute("""SELECT count(*) FILTER (WHERE status = 'queued' AND not_before > now()) AS waiting,
                              count(*) FILTER (WHERE status = 'sent') AS sent FROM ccm.send_jobs
                        WHERE campaign_id = %s AND NOT is_test""", (campaign_id,))
        return {**row, **cur.fetchone()}


# ================================================================= Folgeversand
FU_AUD = ("non_clickers", "non_openers", "all_received", "segment")


def _fu_input(d: dict, partial: bool) -> dict:
    out, errs = {}, {}
    if "audience" in d or not partial:
        if d.get("audience") not in FU_AUD:
            errs["audience"] = "invalid"
        out["audience"] = d.get("audience")
    if "delay_days" in d or not partial:
        if not isinstance(d.get("delay_days"), int) or not 1 <= d["delay_days"] <= 30:
            errs["delay_days"] = "invalid"
        out["delay_days"] = d.get("delay_days")
    if errs:
        raise Fail(422, "invalid", {"fields": errs})
    return out


def _fu_out(cur, org_id: str, child_id) -> dict:
    cur.execute("""SELECT f.*, c.name, c.status AS campaign_status, c.version, p.started_at AS parent_started_at, p.status AS parent_status
                     FROM ccm.campaign_followups f JOIN ccm.campaigns c ON c.campaign_id = f.campaign_id
                     JOIN ccm.campaigns p ON p.campaign_id = f.parent_id WHERE f.campaign_id = %s""", (child_id,))
    f = cur.fetchone()
    if not f:
        raise Fail(404, "not_found")
    due = f["parent_started_at"] + timedelta(days=f["delay_days"]) if f["parent_started_at"] else None
    return {"campaign_id": f["campaign_id"], "parent_id": f["parent_id"], "name": f["name"], "audience": f["audience"],
            "delay_days": f["delay_days"], "state": f["state"], "campaign_status": f["campaign_status"], "version": f["version"],
            "parent_status": f["parent_status"], "due_at": due, "armed_at": f["armed_at"], "started_at": f["started_at"],
            "recipients": f["recipients"], "next_try_at": f["next_try_at"], "last_error": f["last_error"]}


@router.post("/api/campaigns/{campaign_id}/followups", status_code=201)
def followup_create(req: Request, campaign_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    """Folgekampagne als Entwurf (Inhalt/Zielgruppe zunächst wie die Elternkampagne; Bearbeitung über PATCH /api/campaigns/{id})."""
    c = ctx(req)
    need(c, "campaigns.write")
    d = body_json(raw)
    f = _fu_input(d, partial=False)
    with _tenant(c["org_id"]) as cur:
        p = _camp(cur, campaign_id)
        if p["ab_parent_id"] or p["automation_id"] or p["status"] == "cancelled":
            raise Fail(409, "invalid_state", {"reason": "not_supported"})
        cur.execute("SELECT count(*) AS n FROM ccm.campaign_followups WHERE parent_id = %s", (campaign_id,))
        if cur.fetchone()["n"] >= 5:
            raise Fail(429, "limit_reached", {"kind": "followups", "limit": 5})
        name = " ".join(str(d.get("name") or "").split())[:120] or (p["name"][:108] + " – Follow-up")
        cur.execute("""INSERT INTO ccm.campaigns(org_id, created_by, name, subject, preheader, body_html, locale_variants, sender_id,
                                                 audience_group_ids, audience_tags, audience_segment_ids, template_id, tracking, followup_of)
                       SELECT org_id, %s, %s, subject, preheader, body_html, locale_variants, sender_id, audience_group_ids, audience_tags,
                              audience_segment_ids, template_id, tracking, campaign_id FROM ccm.campaigns WHERE campaign_id = %s
                       RETURNING campaign_id""", (c["user_id"], name, campaign_id))
        child = cur.fetchone()["campaign_id"]
        cur.execute("""INSERT INTO ccm.campaign_followups(campaign_id, org_id, parent_id, audience, delay_days, created_by)
                       VALUES (%s,%s,%s,%s,%s,%s)""", (child, c["org_id"], campaign_id, f["audience"], f["delay_days"], c["user_id"]))
        audit(cur, c, "campaign.followup_created", "campaign", str(child),
              {"parent": str(campaign_id), "audience": f["audience"], "delay_days": f["delay_days"]}, req)
        return _fu_out(cur, c["org_id"], child)


@router.get("/api/campaigns/{campaign_id}/followups")
def followup_list(req: Request, campaign_id: uuid.UUID):
    c = ctx(req)
    need(c, "campaigns.read")
    with _tenant(c["org_id"]) as cur:
        _camp(cur, campaign_id)
        cur.execute("SELECT campaign_id FROM ccm.campaign_followups WHERE parent_id = %s ORDER BY created_at", (campaign_id,))
        return {"items": [_fu_out(cur, c["org_id"], r["campaign_id"]) for r in cur.fetchall()], "next_cursor": None}


@router.get("/api/campaigns/{campaign_id}/followup")
def followup_get(req: Request, campaign_id: uuid.UUID):
    c = ctx(req)
    need(c, "campaigns.read")
    with _tenant(c["org_id"]) as cur:
        out = _fu_out(cur, c["org_id"], campaign_id)
        _refresh(cur, c["org_id"], _camp(cur, campaign_id))
        cur.execute("SELECT ccm.followup_estimate(%s,%s) AS e", (c["org_id"], campaign_id))
        return {**out, "estimate": cur.fetchone()["e"]}


@router.patch("/api/campaigns/{campaign_id}/followup")
def followup_patch(req: Request, campaign_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "campaigns.write")
    f = _fu_input(body_json(raw), partial=True)
    with _tenant(c["org_id"]) as cur:
        cur.execute("SELECT state FROM ccm.campaign_followups WHERE campaign_id = %s FOR UPDATE", (campaign_id,))
        row = cur.fetchone()
        if not row:
            raise Fail(404, "not_found")
        if row["state"] != "draft":
            raise Fail(409, "invalid_state", {"state": row["state"]})
        if f:
            assign = ", ".join(f"{k} = %s" for k in f)
            cur.execute(f"UPDATE ccm.campaign_followups SET {assign}, updated_at = now() WHERE campaign_id = %s",
                        list(f.values()) + [campaign_id])
        return _fu_out(cur, c["org_id"], campaign_id)


def _fu_arm(req: Request, campaign_id, arm: bool):
    c = ctx(req)
    need(c, "campaigns.send")
    d = body_json(req.state.raw) if hasattr(req.state, "raw") else {}
    with _tenant(c["org_id"]) as cur:
        camp = _camp(cur, campaign_id)
        ver = d.get("version", camp["version"]) if isinstance(d.get("version", camp["version"]), int) else -1
        if arm:
            _unsub_ready()
        cur.execute("SELECT ccm.followup_arm(%s,%s,%s,%s,%s,%s) AS r", (c["org_id"], c["user_id"], campaign_id, ver, arm, _ip(req)))
        cur.fetchone()
        return _fu_out(cur, c["org_id"], campaign_id)


@router.post("/api/campaigns/{campaign_id}/followup/arm")
def followup_arm(req: Request, campaign_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    """Folgeversand scharf schalten: der Worker startet ihn delay_days nach dem Start der Elternkampagne (Einwilligung,
    Sperrliste, Limits und Rechte des Scharfschaltenden werden dann geprüft)."""
    d = body_json(raw)
    if not isinstance(d.get("version"), int):
        raise Fail(422, "invalid", {"fields": {"version": "required"}})
    req.state.raw = raw
    return _fu_arm(req, campaign_id, True)


@router.post("/api/campaigns/{campaign_id}/followup/disarm")
def followup_disarm(req: Request, campaign_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    req.state.raw = raw
    return _fu_arm(req, campaign_id, False)


# ================================================================= Umfragen
def _poll_input(d: dict, partial: bool) -> dict:
    out, errs = {}, {}
    if "question" in d or not partial:
        q = " ".join(str(d.get("question") or "").split())
        if not 1 <= len(q) <= 300:
            errs["question"] = "invalid"
        out["question"] = q
    if "options" in d or not partial:
        o = d.get("options")
        if not isinstance(o, list) or not 2 <= len(o) <= 6 or any(not isinstance(x, str) or not 1 <= len(" ".join(x.split())) <= 120
                                                                  for x in o):
            errs["options"] = "two_to_six_required"
        else:
            out["options"] = json.dumps([" ".join(x.split()) for x in o])
    if "status" in d:
        if d["status"] not in ("open", "closed"):
            errs["status"] = "invalid"
        out["status"] = d["status"]
    if errs:
        raise Fail(422, "invalid", {"fields": errs})
    return out


def poll_snippet(poll: dict) -> str:
    """Fertiges HTML zum Einfügen: Frage und je Antwort ein Link (Umfrage-Links werden beim Versand je Empfänger signiert)."""
    e = html.escape
    btn = ("display:inline-block;margin:4px 6px 4px 0;padding:10px 16px;border:1px solid #0a7fd6;border-radius:6px;"
           "color:#0a7fd6;text-decoration:none")
    links = "".join(f'<a href="{e(P.poll_template_url(poll["poll_id"], i))}" style="{btn}">{e(o)}</a>'
                    for i, o in enumerate(poll["options"]))
    return f'<p><strong>{e(poll["question"])}</strong></p><p>{links}</p>'


def _poll_out(p: dict) -> dict:
    return {"poll_id": p["poll_id"], "campaign_id": p["campaign_id"], "question": p["question"], "options": p["options"],
            "status": p["status"], "links": [P.poll_template_url(p["poll_id"], i) for i in range(len(p["options"]))],
            "snippet_html": poll_snippet(p), "created_at": p["created_at"], "updated_at": p["updated_at"]}


POLL_COLS = "poll_id, campaign_id, question, options, status, created_at, updated_at"


@router.post("/api/campaigns/{campaign_id}/polls", status_code=201)
def polls_create(req: Request, campaign_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "campaigns.write")
    f = _poll_input(body_json(raw), partial=False)
    with _tenant(c["org_id"]) as cur:
        _need_feature(cur, c["org_id"], "polls")
        camp = _camp(cur, campaign_id)
        _draft(camp)
        cur.execute("SELECT count(*) AS n FROM ccm.polls WHERE campaign_id = %s", (campaign_id,))
        if cur.fetchone()["n"] >= 5:
            raise Fail(429, "limit_reached", {"kind": "polls", "limit": 5})
        cur.execute(f"""INSERT INTO ccm.polls(org_id, campaign_id, question, options, created_by) VALUES (%s,%s,%s,%s,%s)
                        RETURNING {POLL_COLS}""", (c["org_id"], campaign_id, f["question"], f["options"], c["user_id"]))
        p = cur.fetchone()
        audit(cur, c, "poll.created", "campaign", str(campaign_id), {"poll": str(p["poll_id"])}, req)
        return _poll_out(p)


@router.get("/api/campaigns/{campaign_id}/polls")
def polls_list(req: Request, campaign_id: uuid.UUID):
    c = ctx(req)
    need(c, "campaigns.read")
    with _tenant(c["org_id"]) as cur:
        camp = _camp(cur, campaign_id)
        cur.execute(f"SELECT {POLL_COLS} FROM ccm.polls WHERE campaign_id = %s ORDER BY created_at", (campaign_id,))
        rows = cur.fetchall()
        used = P.poll_ids_in(camp["body_html"] + json.dumps(camp["locale_variants"] or {}))
        return {"items": [{**_poll_out(p), "in_content": str(p["poll_id"]) in used} for p in rows], "next_cursor": None}


def _poll(cur, poll_id) -> dict:
    cur.execute(f"SELECT {POLL_COLS} FROM ccm.polls WHERE poll_id = %s", (poll_id,))
    p = cur.fetchone()
    if not p:
        raise Fail(404, "not_found")
    return p


@router.patch("/api/polls/{poll_id}")
def polls_patch(req: Request, poll_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "campaigns.write")
    f = _poll_input(body_json(raw), partial=True)
    with _tenant(c["org_id"]) as cur:
        p = _poll(cur, poll_id)
        camp = _camp(cur, p["campaign_id"])
        if ("question" in f or "options" in f) and camp["status"] != "draft":
            raise Fail(409, "not_a_draft", {"status": camp["status"]})
        if f:
            assign = ", ".join(f"{k} = %s" for k in f)
            cur.execute(f"UPDATE ccm.polls SET {assign}, updated_at = now() WHERE poll_id = %s RETURNING {POLL_COLS}",
                        list(f.values()) + [poll_id])
            p = cur.fetchone()
        return _poll_out(p)


@router.delete("/api/polls/{poll_id}", status_code=204)
def polls_delete(req: Request, poll_id: uuid.UUID):
    c = ctx(req)
    need(c, "campaigns.write")
    with _tenant(c["org_id"]) as cur:
        p = _poll(cur, poll_id)
        _draft(_camp(cur, p["campaign_id"]))
        cur.execute("DELETE FROM ccm.polls WHERE poll_id = %s", (poll_id,))
    return Response(status_code=204)


@router.get("/api/polls/{poll_id}/results")
def polls_results(req: Request, poll_id: uuid.UUID):
    c = ctx(req)
    need(c, "campaigns.read")
    with _tenant(c["org_id"]) as cur:
        cur.execute("SELECT ccm.poll_results(%s,%s) AS r", (c["org_id"], poll_id))
        return cur.fetchone()["r"]


POLL_TEXT = {
    "en": {"confirm": "Submit answer", "your": "Your answer:", "thanks_t": "Thank you!", "thanks": "Your answer has been recorded.",
           "closed_t": "Poll closed", "closed": "This poll is no longer accepting answers.",
           "preview": "Preview or test email: answers are not counted."},
    "de": {"confirm": "Antwort senden", "your": "Ihre Antwort:", "thanks_t": "Vielen Dank!", "thanks": "Ihre Antwort wurde gespeichert.",
           "closed_t": "Umfrage beendet", "closed": "Diese Umfrage nimmt keine Antworten mehr an.",
           "preview": "Vorschau oder Test-E-Mail: Antworten werden nicht gezählt."},
    "vi": {"confirm": "Gửi câu trả lời", "your": "Câu trả lời của bạn:", "thanks_t": "Cảm ơn bạn!", "thanks": "Câu trả lời của bạn đã được ghi nhận.",
           "closed_t": "Khảo sát đã kết thúc", "closed": "Khảo sát này không còn nhận câu trả lời.",
           "preview": "Bản xem trước hoặc email thử: câu trả lời không được tính."},
}


def _pub_ip(req: Request):
    return ip_prefix(client_ip(req))


def _poll_page(req: Request, tok: str, post: bool, raw: bytes = b""):
    from .r_contacts import _invalid, _page, _pick_lang, _public_org
    LIMIT.check(f"pub:{client_ip(req)}", 60, 300)
    t = P.parse_poll_token(tok)
    if not t:
        return _invalid(req)
    with db.system() as cur:
        cur.execute("SELECT * FROM ccm.poll_public(%s)", (t["poll_id"],))
        p = cur.fetchone()
    if not p or t["option"] >= len(p["options"]):
        return _invalid(req)
    o = _public_org(p["org_id"])
    if not o:
        return _invalid(req)
    form = _form_multi(raw) if post else {}
    lang = _pick_lang(req, (form.get("lang") or [None])[0] if post else req.query_params.get("lang"), None, o)
    tx = POLL_TEXT[lang]
    answer = p["options"][t["option"]]
    path = req.url.path
    if t["kind"] == "T":
        small = tx["preview"]
        if post:
            return _page(o, lang, tx["thanks_t"], [p["question"], f'{tx["your"]} {answer}'], small=small, path=path)
        return _page(o, lang, p["question"], [f'{tx["your"]} {answer}'], button=tx["confirm"], small=small, path=path)
    if p["status"] != "open":
        return _page(o, lang, tx["closed_t"], [tx["closed"]], path=path)
    if not post:
        # GET zählt nie (Link-Scanner); erst der Klick auf „Antwort senden“
        return _page(o, lang, p["question"], [f'{tx["your"]} {answer}'], button=tx["confirm"], path=path)
    with db.system() as cur:
        cur.execute("SELECT ccm.poll_record(%s,%s,%s) AS r", (t["poll_id"], t["option"], t["job_id"]))
        res = cur.fetchone()["r"]
    if res == "closed":
        return _page(o, lang, tx["closed_t"], [tx["closed"]], path=path)
    if res != "recorded":
        return _invalid(req)
    return _page(o, lang, tx["thanks_t"], [p["question"], f'{tx["your"]} {answer}', tx["thanks"]], path=path)


@router.get("/p/{tok}", include_in_schema=False)
def poll_get(req: Request, tok: str):
    return _poll_page(req, tok, False)


@router.post("/p/{tok}", include_in_schema=False)
def poll_post(req: Request, tok: str, raw: bytes = Depends(raw_body)):
    return _poll_page(req, tok, True, raw)


# ================================================================= Präferenzcenter
def _form_multi(raw: bytes) -> dict[str, list[str]]:
    if len(raw) > 8192:
        raise Fail(413, "too_large")
    try:
        return parse_qs(raw.decode("utf-8", "replace"), max_num_fields=80)
    except ValueError:
        return {}


@router.get("/api/preference-center/settings")
def pc_settings_get(req: Request):
    c = ctx(req)
    need(c, "campaigns.read")
    with _tenant(c["org_id"]) as cur:
        cur.execute("SELECT enabled, allow_pause, allow_language, intro, updated_at FROM ccm.preference_settings")
        s = cur.fetchone() or {"enabled": False, "allow_pause": True, "allow_language": True, "intro": {}, "updated_at": None}
        return {**s, "feature": _feature(cur, c["org_id"], "preference_center")}


@router.put("/api/preference-center/settings")
def pc_settings_put(req: Request, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "org.settings")
    d = body_json(raw)
    errs = {}
    vals = {}
    for k in ("enabled", "allow_pause", "allow_language"):
        if k in d:
            if not isinstance(d[k], bool):
                errs[k] = "invalid"
            vals[k] = d[k]
    if "intro" in d:
        it = d["intro"] or {}
        if not isinstance(it, dict) or any(k not in LOCALES or not isinstance(v, str) or len(v) > 800 for k, v in it.items()):
            errs["intro"] = "invalid"
        else:
            vals["intro"] = json.dumps({k: " ".join(v.split()) for k, v in it.items() if v.strip()})
    if errs:
        raise Fail(422, "invalid", {"fields": errs})
    with _tenant(c["org_id"]) as cur:
        if vals.get("enabled"):
            _need_feature(cur, c["org_id"], "preference_center")
        cur.execute("""INSERT INTO ccm.preference_settings(org_id, updated_by) VALUES (%s,%s) ON CONFLICT (org_id) DO NOTHING""",
                    (c["org_id"], c["user_id"]))
        if vals:
            assign = ", ".join(f"{k} = %s" for k in vals)
            cur.execute(f"UPDATE ccm.preference_settings SET {assign}, updated_by = %s, updated_at = now()",
                        list(vals.values()) + [c["user_id"]])
        audit(cur, c, "preference_center.updated", "org", c["org_id"], {k: v for k, v in vals.items() if k != "intro"}, req)
        cur.execute("SELECT enabled, allow_pause, allow_language, intro, updated_at FROM ccm.preference_settings")
        return cur.fetchone()


@router.get("/api/preference-center/topics")
def pc_topics(req: Request):
    c = ctx(req)
    need(c, "campaigns.read")
    with _tenant(c["org_id"]) as cur:
        cur.execute("""SELECT group_id, name, public_topic, topic_label, topic_description,
                              (SELECT count(*) FROM ccm.contact_group_members m WHERE m.group_id = g.group_id) AS members
                         FROM ccm.contact_groups g ORDER BY public_topic DESC, name LIMIT 500""")
        return {"items": cur.fetchall(), "next_cursor": None}


@router.put("/api/preference-center/topics/{group_id}")
def pc_topic_put(req: Request, group_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "org.settings")
    d = body_json(raw)
    errs = {}
    if not isinstance(d.get("public_topic"), bool):
        errs["public_topic"] = "required"

    def loc_map(v, mx):
        return isinstance(v, dict) and all(k in LOCALES and isinstance(x, str) and len(x) <= mx for k, x in v.items())
    label, desc = d.get("label") or {}, d.get("description") or {}
    if not loc_map(label, 80):
        errs["label"] = "invalid"
    if not loc_map(desc, 300):
        errs["description"] = "invalid"
    if errs:
        raise Fail(422, "invalid", {"fields": errs})
    with _tenant(c["org_id"]) as cur:
        cur.execute("""UPDATE ccm.contact_groups SET public_topic = %s, topic_label = %s, topic_description = %s, updated_at = now()
                        WHERE group_id = %s RETURNING group_id, name, public_topic, topic_label, topic_description""",
                    (d["public_topic"], json.dumps({k: v.strip() for k, v in label.items() if v.strip()}),
                     json.dumps({k: v.strip() for k, v in desc.items() if v.strip()}), group_id))
        row = cur.fetchone()
        if not row:
            raise Fail(404, "not_found")
        audit(cur, c, "preference_center.topic", "contact_group", str(group_id), {"public_topic": d["public_topic"]}, req)
        return row


PC_TEXT = {
    "en": {"title": "Email preferences", "intro": "Choose which newsletters from {org} you want to receive at {email}.",
           "topics": "Topics", "language": "Language", "pause": "Take a break", "pause_none": "No break",
           "pause_30": "Pause newsletters for 30 days", "pause_90": "Pause newsletters for 90 days",
           "paused_until": "Newsletters are paused until {d}.", "save": "Save preferences", "unsub": "Unsubscribe from all newsletters",
           "saved_t": "Preferences saved", "saved": "Your preferences have been saved.",
           "unknown": "We have no newsletter profile for this address. You can still unsubscribe.",
           "unsubscribed": "This address is unsubscribed from newsletters of {org}.",
           "note": "Your preferences do not replace your consent: to stop all newsletters, use “Unsubscribe”.",
           "lang_en": "English", "lang_de": "Deutsch", "lang_vi": "Tiếng Việt"},
    "de": {"title": "E-Mail-Einstellungen", "intro": "Wählen Sie, welche Newsletter von {org} Sie unter {email} erhalten möchten.",
           "topics": "Themen", "language": "Sprache", "pause": "Pause", "pause_none": "Keine Pause",
           "pause_30": "Newsletter 30 Tage pausieren", "pause_90": "Newsletter 90 Tage pausieren",
           "paused_until": "Newsletter sind bis {d} pausiert.", "save": "Einstellungen speichern", "unsub": "Von allen Newslettern abmelden",
           "saved_t": "Einstellungen gespeichert", "saved": "Ihre Einstellungen wurden gespeichert.",
           "unknown": "Zu dieser Adresse gibt es kein Newsletter-Profil. Sie können sich trotzdem abmelden.",
           "unsubscribed": "Diese Adresse ist von den Newslettern von {org} abgemeldet.",
           "note": "Ihre Einstellungen ersetzen nicht Ihre Einwilligung: Um keine Newsletter mehr zu erhalten, nutzen Sie „Abmelden“.",
           "lang_en": "English", "lang_de": "Deutsch", "lang_vi": "Tiếng Việt"},
    "vi": {"title": "Tùy chọn email", "intro": "Chọn các bản tin từ {org} mà bạn muốn nhận tại {email}.",
           "topics": "Chủ đề", "language": "Ngôn ngữ", "pause": "Tạm dừng", "pause_none": "Không tạm dừng",
           "pause_30": "Tạm dừng bản tin 30 ngày", "pause_90": "Tạm dừng bản tin 90 ngày",
           "paused_until": "Bản tin được tạm dừng đến {d}.", "save": "Lưu tùy chọn", "unsub": "Hủy đăng ký tất cả bản tin",
           "saved_t": "Đã lưu tùy chọn", "saved": "Tùy chọn của bạn đã được lưu.",
           "unknown": "Không có hồ sơ bản tin cho địa chỉ này. Bạn vẫn có thể hủy đăng ký.",
           "unsubscribed": "Địa chỉ này đã hủy đăng ký bản tin của {org}.",
           "note": "Tùy chọn không thay thế sự đồng ý của bạn: để ngừng nhận mọi bản tin, hãy chọn “Hủy đăng ký”.",
           "lang_en": "English", "lang_de": "Deutsch", "lang_vi": "Tiếng Việt"},
}


def _pc_form(st: dict, lang: str, path: str) -> str:
    e = html.escape
    t = PC_TEXT[lang]
    parts = [f'<form method="post" action="{e(path)}"><input type="hidden" name="lang" value="{e(lang)}">']
    if st["topics"]:
        parts.append(f'<fieldset><legend>{e(t["topics"])}</legend>')
        for tp in st["topics"]:
            label = (tp["label"] or {}).get(lang) or tp["name"]
            desc = (tp["description"] or {}).get(lang) or ""
            chk = " checked" if tp["member"] else ""
            parts.append(f'<p><label><input type="checkbox" name="topic" value="{e(str(tp["group_id"]))}"{chk}> {e(label)}</label>'
                         + (f'<br><span class="small">{e(desc)}</span>' if desc else "") + "</p>")
        parts.append("</fieldset>")
    if st["allow_language"]:
        opts = "".join(f'<option value="{k}"{" selected" if (st.get("locale") or lang) == k else ""}>{e(t["lang_" + k])}</option>'
                       for k in LOCALES)
        parts.append(f'<p><label>{e(t["language"])} <select name="locale">{opts}</select></label></p>')
    if st["allow_pause"]:
        parts.append(f'<fieldset><legend>{e(t["pause"])}</legend>')
        for v, k in (("0", "pause_none"), ("30", "pause_30"), ("90", "pause_90")):
            chk = " checked" if v == "0" and not st.get("paused_until") else ""
            parts.append(f'<p><label><input type="radio" name="pause" value="{v}"{chk}> {e(t[k])}</label></p>')
        parts.append("</fieldset>")
    parts.append(f'<p><button type="submit" name="action" value="save">{e(t["save"])}</button></p>')
    parts.append(f'<p><button type="submit" name="action" value="unsubscribe">{e(t["unsub"])}</button></p></form>')
    parts.append(f'<p class="small">{e(t["note"])}</p>')
    return "".join(parts)


def _pc(req: Request, org_id: str, ref: str, tok: str):
    from .r_contacts import _invalid, _mask, _public_org, _unsub_email
    LIMIT.check(f"pub:{client_ip(req)}", 60, 300)
    email = _unsub_email(org_id, "marketing", ref, tok)
    o = _public_org(org_id) if email else None
    if not o:
        return None, None, None, _invalid(req)
    with db.system() as cur:
        cur.execute("SELECT ccm.pc_state(%s,%s) AS s", (org_id, email))
        st = cur.fetchone()["s"]
    if not st.get("enabled"):
        return None, None, None, _invalid(req)
    return o, email, st, None


def _pc_render(req: Request, o: dict, email: str, st: dict, lang: str, title: str | None = None, lead: list[str] | None = None):
    from .r_contacts import _mask, _page
    t = PC_TEXT[lang]
    v = {"org": o["display_name"], "email": _mask(email)}
    paras = list(lead or [])
    intro = (st.get("intro") or {}).get(lang)
    paras.append(intro or t["intro"].format(**v))
    if st.get("suppressed") or st.get("consent") == "withdrawn":
        paras.append(t["unsubscribed"].format(**v))
        return _page(o, lang, title or t["title"], paras, path=req.url.path)
    if not st.get("contact_known"):
        paras.append(t["unknown"])
    if st.get("paused_until"):
        paras.append(t["paused_until"].format(d=str(st["paused_until"])[:10]))
    return _page(o, lang, title or t["title"], paras, path=req.url.path, extra=_pc_form(st, lang, req.url.path))


@router.get("/pc/{org_id}/{ref}/{tok}", include_in_schema=False)
def pc_page(req: Request, org_id: str, ref: str, tok: str):
    from .r_contacts import _pick_lang
    o, email, st, bad = _pc(req, org_id, ref, tok)
    if bad:
        return bad
    lang = _pick_lang(req, req.query_params.get("lang"), st.get("locale"), o)
    return _pc_render(req, o, email, st, lang)


@router.post("/pc/{org_id}/{ref}/{tok}", include_in_schema=False)
def pc_post(req: Request, org_id: str, ref: str, tok: str, raw: bytes = Depends(raw_body)):
    """Speichern (Themen, Sprache, Pause) oder „alles abbestellen“ (= Abmeldung wie /u, Einwilligung widerrufen)."""
    from .r_contacts import PAGE_TEXT, _mask, _page, _pick_lang
    form = _form_multi(raw)
    o, email, st, bad = _pc(req, org_id, ref, tok)
    if bad:
        return bad
    first = {k: v[0] for k, v in form.items() if v}
    lang = _pick_lang(req, first.get("lang"), st.get("locale"), o)
    action = first.get("action")
    if action == "unsubscribe":
        with db.system() as cur:
            cur.execute("SELECT ccm.unsubscribe_apply(%s,%s,'marketing',%s) AS r", (org_id, email, _pub_ip(req)))
            cur.fetchone()
        t = PAGE_TEXT[lang]
        v = {"org": o["display_name"], "email": _mask(email)}
        return _page(o, lang, t["unsub_done_title"], [t["unsub_done_marketing"].format(**v), t["unsub_mistake"].format(**v)],
                     path=req.url.path)
    if action != "save":
        return _pc_render(req, o, email, st, lang)
    topics = []
    for x in form.get("topic", [])[:50]:
        try:
            topics.append(str(uuid.UUID(x)))
        except ValueError:
            continue
    loc = first.get("locale") if first.get("locale") in LOCALES else None
    pause = first.get("pause")
    pause_days = int(pause) if pause in ("0", "30", "90") else None
    with db.system() as cur:
        cur.execute("SELECT ccm.pc_apply(%s,%s,%s::uuid[],%s,%s,%s) AS r", (org_id, email, topics, loc, pause_days, _pub_ip(req)))
        cur.fetchone()
        cur.execute("SELECT ccm.pc_state(%s,%s) AS s", (org_id, email))
        st = cur.fetchone()["s"]
    lang = loc if loc and st.get("allow_language") else lang
    t = PC_TEXT[lang]
    return _pc_render(req, o, email, st, lang, title=t["saved_t"], lead=[t["saved"]])


# ================================================================= Archiv
def _slugify(name: str) -> str:
    import unicodedata
    s = unicodedata.normalize("NFKD", name.replace("đ", "d").replace("Đ", "D")).encode("ascii", "ignore").decode().lower()
    s = re.sub(r"[^a-z0-9]+", "-", s).strip("-")[:60].strip("-")
    return s if len(s) >= 3 else "newsletter"


@router.get("/api/campaigns/{campaign_id}/archive")
def archive_get(req: Request, campaign_id: uuid.UUID):
    c = ctx(req)
    need(c, "campaigns.read")
    with _tenant(c["org_id"]) as cur:
        _camp(cur, campaign_id)
        cur.execute("SELECT slug, published, published_at, updated_at FROM ccm.campaign_archive WHERE campaign_id = %s", (campaign_id,))
        a = cur.fetchone()
    if not a:
        return {"published": False, "slug": None, "url": None}
    return {**a, "url": f"{P.PUBLIC_URL}/archive/{c['org_id']}/{a['slug']}"}


@router.put("/api/campaigns/{campaign_id}/archive")
def archive_put(req: Request, campaign_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    """Webversion im öffentlichen Archiv (Opt-in je Kampagne). Sichtbar erst nach dem Versand; ohne personenbezogene Daten."""
    c = ctx(req)
    need(c, "campaigns.write")
    d = body_json(raw)
    if not isinstance(d.get("published"), bool):
        raise Fail(422, "invalid", {"fields": {"published": "required"}})
    slug = d.get("slug")
    if slug is not None and (not isinstance(slug, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,78}[a-z0-9]", slug)):
        raise Fail(422, "invalid", {"fields": {"slug": "invalid"}})
    with _tenant(c["org_id"]) as cur:
        _need_feature(cur, c["org_id"], "archive")
        camp = _camp(cur, campaign_id)
        if camp["ab_parent_id"] or camp["automation_id"]:
            raise Fail(409, "invalid_state", {"reason": "not_supported"})
        cur.execute("SELECT slug FROM ccm.campaign_archive WHERE campaign_id = %s", (campaign_id,))
        cur_row = cur.fetchone()
        slug = slug or (cur_row and cur_row["slug"]) or f"{_slugify(camp['name'])}-{secrets.token_hex(3)}"
        cur.execute("SELECT 1 FROM ccm.campaign_archive WHERE slug = %s AND campaign_id <> %s", (slug, campaign_id))
        if cur.fetchone():
            raise Fail(409, "conflict", {"fields": {"slug": "taken"}})
        cur.execute("""INSERT INTO ccm.campaign_archive(campaign_id, org_id, slug, published, published_at, published_by)
                       VALUES (%s,%s,%s,%s,CASE WHEN %s THEN now() END,%s)
                       ON CONFLICT (campaign_id) DO UPDATE SET slug = EXCLUDED.slug, published = EXCLUDED.published,
                              published_at = CASE WHEN EXCLUDED.published THEN coalesce(ccm.campaign_archive.published_at, now()) END,
                              published_by = EXCLUDED.published_by, updated_at = now()
                       RETURNING slug, published, published_at, updated_at""",
                    (campaign_id, c["org_id"], slug, d["published"], d["published"], c["user_id"]))
        a = cur.fetchone()
        audit(cur, c, "campaign.archive", "campaign", str(campaign_id), {"published": d["published"], "slug": slug}, req)
    return {**a, "url": f"{P.PUBLIC_URL}/archive/{c['org_id']}/{a['slug']}",
            "visible": a["published"] and camp["status"] in ("sending", "sent")}


ARCH_TEXT = {"en": ("Newsletter archive", "No newsletters published yet.", "Archive"),
             "de": ("Newsletter-Archiv", "Noch keine Newsletter veröffentlicht.", "Archiv"),
             "vi": ("Lưu trữ bản tin", "Chưa có bản tin nào được công bố.", "Lưu trữ")}


def _archive_csp(nonce: str) -> str:
    # Newsletter-Inhalte nutzen Inline-Stile (bereinigt); keine Skripte, Bilder nur https und eigene Medien
    return (f"default-src 'none'; style-src 'nonce-{nonce}'; style-src-attr 'unsafe-inline'; img-src 'self' https:; "
            "frame-ancestors 'none'; base-uri 'none'; form-action 'none'")


@router.get("/archive/{org_id}", include_in_schema=False)
def archive_list(req: Request, org_id: str):
    from .r_contacts import _invalid, _page, _pick_lang, _public_org
    LIMIT.check(f"pub:{client_ip(req)}", 120, 300)
    o = _public_org(org_id)
    if not o:
        return _invalid(req)
    with db.system() as cur:
        # Funktion im Tarif aus → wie unbekannt (404, x-plan-gate not_found), statt einer leeren Archivseite
        cur.execute("SELECT ccm.archive_public_enabled(%s) AS f", (org_id,))
        if not cur.fetchone()["f"]:
            return _invalid(req)
        cur.execute("SELECT * FROM ccm.archive_public_list(%s)", (org_id,))
        rows = cur.fetchall()
    lang = _pick_lang(req, req.query_params.get("lang"), None, o)
    title, empty, _ = ARCH_TEXT[lang]
    e = html.escape
    items = "".join(
        f'<p><a href="/archive/{e(org_id)}/{e(r["slug"])}">{e(((r["locale_variants"] or {}).get(lang) or {}).get("subject") or r["subject"])}</a>'
        f'<br><span class="small">{e(str(r["sent_at"] or r["published_at"])[:10])}</span></p>' for r in rows)
    resp = _page(o, lang, title, [] if rows else [empty], path=req.url.path, extra=items)
    resp.headers["X-CCM-Cache"] = "public, max-age=300"
    return resp


@router.get("/archive/{org_id}/{slug}", include_in_schema=False)
def archive_page(req: Request, org_id: str, slug: str):
    from .r_contacts import _invalid, _pick_lang, _public_org
    LIMIT.check(f"pub:{client_ip(req)}", 120, 300)
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,78}[a-z0-9]", slug or ""):
        return _invalid(req)
    o = _public_org(org_id)
    if not o:
        return _invalid(req)
    with db.system() as cur:
        cur.execute("SELECT * FROM ccm.archive_public_get(%s,%s)", (org_id, slug))
        camp = cur.fetchone()
    if not camp:
        return _invalid(req)
    lang = _pick_lang(req, req.query_params.get("lang"), None, o)
    if lang not in (camp["locale_variants"] or {}) and lang != (o.get("default_locale") or "en"):
        lang = req.query_params.get("lang") if req.query_params.get("lang") in LOCALES else (o.get("default_locale") or lang)
    full = dict(o)
    r = P.archive_render(full, camp, lang)
    logo = f"{P.PUBLIC_URL}/brand/{org_id}/logo.png" if full["has_logo"] else None
    doc = C.layout(full, r["html"], logo)
    nonce = secrets.token_urlsafe(16)
    e = html.escape
    back = (f'<p style="text-align:center;font-size:12px"><a href="/archive/{e(org_id)}" style="color:#6b7385">'
            f'{e(ARCH_TEXT[lang][2])}</a></p>')
    doc = doc.replace("<head>", f'<head><title>{e(r["subject"])}</title><meta name="robots" content="noindex">'
                                f'<style nonce="{nonce}">a{{color:inherit}}</style>', 1).replace("</body>", back + "</body>", 1)
    doc = doc.replace("<html>", f'<html lang="{e(lang)}">', 1)
    return HTMLResponse(doc, headers={"X-CCM-Page-CSP": _archive_csp(nonce), "X-CCM-Cache": "public, max-age=300"})


# ================================================================= Berichte
def _try(cur, sql: str, args: tuple):
    try:
        with cur.connection.transaction():
            cur.execute("SET LOCAL statement_timeout = '5s'")
            cur.execute(sql, args)
            return cur.fetchone()["r"]
    except Exception:  # noqa: BLE001 – Teilbericht bleibt nutzbar
        return None


def _report(cur, org_id: str, campaign_id, tz: str) -> dict:
    camp = _camp(cur, campaign_id)
    rep = {"campaign": {"campaign_id": camp["campaign_id"], "name": camp["name"], "subject": camp["subject"], "status": camp["status"],
                        "started_at": camp["started_at"], "finished_at": camp["finished_at"], "confirmed_count": camp["confirmed_count"],
                        "tracking": camp.get("tracking")},
           "delivery": _try(cur, "SELECT ccm.campaign_stats(%s,%s,%s) AS r", (org_id, campaign_id, tz)),
           "engagement": _try(cur, "SELECT ccm.tracking_campaign_report(%s,%s,%s) AS r", (org_id, campaign_id, tz))}
    a = _ab(cur, campaign_id)
    if a:
        rep["ab_test"] = {"state": a["state"], "criterion": a["criterion"], "test_share": a["test_share"], "test_count": a["test_count"],
                          "remainder_count": a["remainder_count"], "remainder_sent": a["remainder_sent"],
                          "winner_reason": a["winner_reason"],
                          "variants": _try(cur, "SELECT ccm.ab_variant_stats(%s,%s) AS r", (org_id, campaign_id))}
    cur.execute("SELECT poll_id FROM ccm.polls WHERE campaign_id = %s ORDER BY created_at", (campaign_id,))
    rep["polls"] = [_try(cur, "SELECT ccm.poll_results(%s,%s) AS r", (org_id, p["poll_id"])) for p in cur.fetchall()]
    cur.execute("SELECT campaign_id FROM ccm.campaign_followups WHERE parent_id = %s", (campaign_id,))
    rep["followups"] = [_fu_out(cur, org_id, r["campaign_id"]) for r in cur.fetchall()]
    return rep


def _tz(tz: str) -> str:
    return tz[:64] if re.fullmatch(r"[A-Za-z_/+-]{1,64}", tz or "") else "UTC"


@router.get("/api/campaigns/{campaign_id}/report")
def report_json(req: Request, campaign_id: uuid.UUID, tz: str = "Asia/Ho_Chi_Minh"):
    c = ctx(req)
    need(c, "campaigns.read")
    LIMIT.check(f"stats:{c['user_id']}", 60, 3600)
    with _tenant(c["org_id"]) as cur:
        return _report(cur, c["org_id"], campaign_id, _tz(tz))


def _flat(prefix: str, v, out: list):
    if isinstance(v, dict):
        for k, x in v.items():
            _flat(f"{prefix}.{k}" if prefix else str(k), x, out)
    elif isinstance(v, list):
        if all(not isinstance(x, (dict, list)) for x in v):
            out.append((prefix, ", ".join(str(x) for x in v)))
        else:
            for i, x in enumerate(v[:200]):
                _flat(f"{prefix}[{i}]", x, out)
    else:
        out.append((prefix, "" if v is None else v))


def _report_rows(rep: dict) -> list[tuple[str, str, object]]:
    rows = []
    for section in ("campaign", "delivery", "engagement", "ab_test", "polls", "followups"):
        if rep.get(section) is None:
            continue
        flat = []
        _flat("", rep[section], flat)
        rows += [(section, k, v) for k, v in flat if not k.startswith("series")]
    return rows


@router.get("/api/campaigns/{campaign_id}/report.csv")
def report_csv(req: Request, campaign_id: uuid.UUID, tz: str = "Asia/Ho_Chi_Minh"):
    from .r_contacts import csv_safe
    c = ctx(req)
    need(c, "campaigns.read")
    LIMIT.check(f"stats:{c['user_id']}", 60, 3600)
    with _tenant(c["org_id"]) as cur:
        rep = _report(cur, c["org_id"], campaign_id, _tz(tz))
        audit(cur, c, "campaign.report_exported", "campaign", str(campaign_id), {"format": "csv"}, req)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["section", "metric", "value"])
    for s, k, v in _report_rows(rep):
        w.writerow([s, csv_safe(k), csv_safe(v)])
    return Response("﻿" + buf.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="campaign-{campaign_id}.csv"'})


REPORT_CSS = """body{font:14px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,Arial,sans-serif;color:#1d2433;margin:24px}
h1{font-size:20px;margin:0 0 4px}h2{font-size:16px;margin:20px 0 6px;border-bottom:1px solid #d6dbe4;padding-bottom:4px}
table{border-collapse:collapse;width:100%;margin:6px 0}td,th{border:1px solid #d6dbe4;padding:4px 8px;text-align:left;vertical-align:top}
th{background:#f4f6f9;width:40%}.muted{color:#6b7385;font-size:12px}
@media print{body{margin:0}h2{break-after:avoid}table{break-inside:auto}tr{break-inside:avoid}.noprint{display:none}}
@page{size:A4;margin:16mm}"""


@router.get("/api/campaigns/{campaign_id}/report.html")
def report_html(req: Request, campaign_id: uuid.UUID, tz: str = "Asia/Ho_Chi_Minh"):
    """Druckfassung (Browser: Drucken/als PDF speichern). Keine Skripte, keine externen Quellen."""
    c = ctx(req)
    need(c, "campaigns.read")
    LIMIT.check(f"stats:{c['user_id']}", 60, 3600)
    with _tenant(c["org_id"]) as cur:
        rep = _report(cur, c["org_id"], campaign_id, _tz(tz))
        o = _org_row(cur, c["org_id"])
    e = html.escape
    nonce = secrets.token_urlsafe(16)
    names = {"campaign": "Campaign", "delivery": "Delivery", "engagement": "Engagement", "ab_test": "A/B test", "polls": "Polls",
             "followups": "Follow-ups"}
    body = []
    rows = _report_rows(rep)
    for s in names:
        part = [(k, v) for sec, k, v in rows if sec == s]
        if part:
            body.append(f"<h2>{e(names[s])}</h2><table>" + "".join(f"<tr><th>{e(k)}</th><td>{e(str(v))}</td></tr>" for k, v in part)
                        + "</table>")
    doc = (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><title>{e(rep["campaign"]["name"])}</title>'
           f'<style nonce="{nonce}">{REPORT_CSS}</style></head><body><h1>{e(rep["campaign"]["name"])}</h1>'
           f'<p class="muted">{e(o["display_name"])} · {e(rep["campaign"]["subject"])} · {e(_tz(tz))}</p>{"".join(body)}</body></html>')
    return HTMLResponse(doc, headers={"X-CCM-Page-CSP": f"default-src 'none'; style-src 'nonce-{nonce}'; frame-ancestors 'self'; base-uri 'none'"})


# ================================================================= Duplizieren (mit Varianten, Umfragen, Messung)
def copy_plus(cur, org_id: str, user_id, src_id, new_id) -> dict:
    """Bausteine, A/B-Konfiguration (als Entwurf), Varianten und Umfragen (neue IDs, Links im Inhalt umgeschrieben) übernehmen.
    Die Messung (campaigns.tracking) setzt der Aufrufer beim INSERT (ccm_app darf die Spalte nicht ändern)."""
    copied = {"variants": 0, "polls": 0, "blocks": False}
    cur.execute("""INSERT INTO ccm.campaign_blocks(campaign_id, org_id, blocks, updated_by)
                   SELECT %s, org_id, blocks, %s FROM ccm.campaign_blocks WHERE campaign_id = %s RETURNING campaign_id""",
                (new_id, user_id, src_id))
    copied["blocks"] = cur.fetchone() is not None
    cur.execute("SELECT * FROM ccm.polls WHERE campaign_id = %s ORDER BY created_at", (src_id,))
    mapping = {}
    for p in cur.fetchall():
        cur.execute("""INSERT INTO ccm.polls(org_id, campaign_id, question, options, created_by) VALUES (%s,%s,%s,%s,%s)
                       RETURNING poll_id""", (org_id, new_id, p["question"], json.dumps(p["options"]), user_id))
        mapping[str(p["poll_id"])] = str(cur.fetchone()["poll_id"])
        copied["polls"] += 1

    def remap(s):
        for a, b in mapping.items():
            s = s.replace(f"/p/v/{a}/", f"/p/v/{b}/") if s else s
        return s
    if mapping:
        cur.execute("SELECT body_html, locale_variants FROM ccm.campaigns WHERE campaign_id = %s", (new_id,))
        n = cur.fetchone()
        cur.execute("UPDATE ccm.campaigns SET body_html = %s, locale_variants = %s WHERE campaign_id = %s",
                    (remap(n["body_html"]), remap(json.dumps(n["locale_variants"] or {})), new_id))
    cur.execute("SELECT * FROM ccm.ab_tests WHERE campaign_id = %s", (src_id,))
    a = cur.fetchone()
    if a:
        cur.execute("""INSERT INTO ccm.ab_tests(campaign_id, org_id, test_share, criterion, wait_hours, created_by)
                       VALUES (%s,%s,%s,%s,%s,%s)""", (new_id, org_id, a["test_share"], a["criterion"], a["wait_hours"], user_id))
        cur.execute("SELECT * FROM ccm.campaign_variants WHERE campaign_id = %s ORDER BY label", (src_id,))
        for v in cur.fetchall():
            cur.execute("""INSERT INTO ccm.campaign_variants(org_id, campaign_id, label, subject, preheader, body_html)
                           VALUES (%s,%s,%s,%s,%s,%s)""", (org_id, new_id, v["label"], v["subject"], v["preheader"], remap(v["body_html"])))
            copied["variants"] += 1
    return copied


@router.post("/api/campaigns/{campaign_id}/duplicate-plus", status_code=201)
def duplicate_plus(req: Request, campaign_id: uuid.UUID):
    """Wie /duplicate, zusätzlich Messung, A/B-Konfiguration mit Varianten und Umfragen (neu, ohne Antworten).
    A/B-Kind-Kampagnen werden über ihre Elternkampagne dupliziert."""
    c = ctx(req)
    need(c, "campaigns.write")
    with _tenant(c["org_id"]) as cur:
        src = _camp(cur, campaign_id)
        if src["ab_parent_id"]:
            raise Fail(409, "invalid_state", {"reason": "duplicate_parent_instead", "parent_id": str(src["ab_parent_id"])})
        cur.execute("""INSERT INTO ccm.campaigns(org_id, created_by, name, subject, preheader, body_html, locale_variants, sender_id,
                                                 audience_group_ids, audience_tags, audience_segment_ids, template_id, tracking)
                       SELECT org_id, %s, left(name || ' (copy)', 120), subject, preheader, body_html, locale_variants, sender_id,
                              audience_group_ids, audience_tags, audience_segment_ids, template_id, tracking FROM ccm.campaigns
                        WHERE campaign_id = %s RETURNING campaign_id""", (c["user_id"], campaign_id))
        new_id = cur.fetchone()["campaign_id"]
        copied = copy_plus(cur, c["org_id"], c["user_id"], campaign_id, new_id)
        audit(cur, c, "campaign.created", "campaign", str(new_id), {"duplicate_of": str(campaign_id), **copied}, req)
        n = _camp(cur, new_id)
    return {"campaign_id": new_id, "name": n["name"], "status": n["status"], "version": n["version"], "copied": copied}


# ================================================================= Visueller Editor (Bausteine)
def _blocks_fail(e: P.BlockError):
    raise Fail(422, "invalid", {"fields": {e.path: e.code}})


@router.post("/api/campaigns-plus/blocks/render")
def blocks_preview(req: Request, raw: bytes = Depends(raw_body)):
    """Bausteine prüfen und rendern, ohne zu speichern (Vorschau im Editor)."""
    c = ctx(req)
    need(c, "campaigns.read")
    d = body_json(raw, 900_000)
    try:
        blocks = P.validate_blocks(d.get("blocks"))
        with _tenant(c["org_id"]) as cur:
            o = _org_row(cur, c["org_id"])
        return {"html": P.render_blocks(blocks, o), "blocks": blocks}
    except P.BlockError as e:
        _blocks_fail(e)


@router.get("/api/campaigns/{campaign_id}/blocks")
def blocks_get_campaign(req: Request, campaign_id: uuid.UUID):
    c = ctx(req)
    need(c, "campaigns.read")
    with _tenant(c["org_id"]) as cur:
        camp = _camp(cur, campaign_id)
        cur.execute("SELECT blocks, updated_at FROM ccm.campaign_blocks WHERE campaign_id = %s", (campaign_id,))
        row = cur.fetchone()
    b = (row or {}).get("blocks") or {}
    return {"campaign_id": campaign_id, "version": camp["version"], "blocks": b.get("default") or [],
            "locale_blocks": {k: v for k, v in b.items() if k != "default"}, "updated_at": (row or {}).get("updated_at")}


@router.put("/api/campaigns/{campaign_id}/blocks")
def blocks_put_campaign(req: Request, campaign_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    """Bausteine speichern und serverseitig in body_html (bzw. die Sprachfassung `locale`) rendern. Nur Entwurf, Version wie PATCH.
    Bausteine mit audience {group_id|segment_id} gehen nur an Empfänger dieser Gruppe/dieses Segments (je Empfänger beim Versand)."""
    c = ctx(req)
    need(c, "campaigns.write")
    d = body_json(raw, 900_000)
    if not isinstance(d.get("version"), int):
        raise Fail(422, "invalid", {"fields": {"version": "required"}})
    loc = d.get("locale")
    if loc is not None and loc not in LOCALES:
        raise Fail(422, "invalid", {"fields": {"locale": "invalid"}})
    try:
        blocks = P.validate_blocks(d.get("blocks"))
    except P.BlockError as e:
        _blocks_fail(e)
    with _tenant(c["org_id"]) as cur:
        camp = _camp(cur, campaign_id, lock=True)
        _draft(camp)
        if camp["version"] != d["version"]:
            raise Fail(409, "version_conflict")
        o = _org_row(cur, c["org_id"])
        try:
            body = P.render_blocks(blocks, o)
        except P.BlockError as e:
            _blocks_fail(e)
        ids = {(b.get("audience") or {}).get("group_id") for b in blocks} - {None}
        sids = {(b.get("audience") or {}).get("segment_id") for b in blocks} - {None}
        if ids:
            cur.execute("SELECT count(*) AS n FROM ccm.contact_groups WHERE group_id = ANY(%s::uuid[])", (list(ids),))
            if cur.fetchone()["n"] != len(ids):
                raise Fail(422, "invalid", {"fields": {"audience": "group_not_found"}})
        if sids:
            cur.execute("SELECT count(*) AS n FROM ccm.segments WHERE segment_id = ANY(%s::uuid[])", (list(sids),))
            if cur.fetchone()["n"] != len(sids):
                raise Fail(422, "invalid", {"fields": {"audience": "segment_not_found"}})
        key = loc or "default"
        cur.execute("""INSERT INTO ccm.campaign_blocks(campaign_id, org_id, blocks, updated_by) VALUES (%s,%s,%s,%s)
                       ON CONFLICT (campaign_id) DO UPDATE SET blocks = ccm.campaign_blocks.blocks || EXCLUDED.blocks,
                              updated_by = EXCLUDED.updated_by, updated_at = now()""",
                    (campaign_id, c["org_id"], json.dumps({key: blocks}), c["user_id"]))
        if loc:
            lv = dict(camp["locale_variants"] or {})
            lv[loc] = {**(lv.get(loc) or {}), "body_html": body}
            cur.execute("""UPDATE ccm.campaigns SET locale_variants = %s, version = version + 1, updated_at = now()
                            WHERE campaign_id = %s RETURNING version""", (json.dumps(lv), campaign_id))
        else:
            cur.execute("""UPDATE ccm.campaigns SET body_html = %s, version = version + 1, updated_at = now()
                            WHERE campaign_id = %s RETURNING version""", (body, campaign_id))
        ver = cur.fetchone()["version"]
        audit(cur, c, "campaign.blocks_saved", "campaign", str(campaign_id), {"blocks": len(blocks), "locale": loc}, req)
    return {"campaign_id": campaign_id, "version": ver, "html": body, "blocks": blocks}


# ================================================================= Kampagnenliste (Empfänger, Öffnungsrate)
def list_extras(cur, org_id: str, rows: list[dict]) -> list[dict]:
    """recipients und open_rate je Kampagne (open_rate nur mit empfängerbezogener Messung und ≥ 5 erreichten Empfängern)."""
    if not rows:
        return rows
    cur.execute("SELECT * FROM ccm.cplus_campaign_rows(%s,%s::uuid[])", (org_id, [r["campaign_id"] for r in rows]))
    ext = {r["campaign_id"]: r for r in cur.fetchall()}
    return [{**r, "recipients": (ext.get(r["campaign_id"]) or {}).get("recipients"),
             "open_rate": float(ext[r["campaign_id"]]["open_rate"]) if ext.get(r["campaign_id"]) and ext[r["campaign_id"]]["open_rate"] is not None
             else None} for r in rows]


@router.get("/api/campaigns-plus/campaigns")
def campaigns_list_plus(req: Request, status: str = "", q: str = "", limit: int = 50, cursor: str | None = None):
    """Wie GET /api/campaigns (ohne A/B-Varianten und Automations-Einzelkampagnen), zusätzlich recipients, open_rate, ab_state,
    followup_of. Form {items, next_cursor}."""
    c = ctx(req)
    need(c, "campaigns.read")
    where, args = ["c.automation_id IS NULL", "c.ab_parent_id IS NULL"], []
    if status:
        sts = [s_ for s_ in status.split(",") if s_]
        if any(s_ not in ("draft", "scheduled", "sending", "sent", "cancelled", "paused") for s_ in sts):
            raise Fail(422, "invalid", {"fields": {"status": "invalid"}})
        where.append("c.status = ANY(%s)"); args.append(sts)
    if q:
        p = "%" + q.lower().replace("%", "").replace("_", "")[:100] + "%"
        where.append("(lower(c.name) LIKE %s OR lower(c.subject) LIKE %s)"); args += [p, p]
    cur_ = dec_cursor(cursor)
    if cur_:
        where.append("(c.updated_at, c.campaign_id) < (%s, %s::uuid)"); args += list(cur_)
    n = lim(limit)
    with _tenant(c["org_id"]) as cur:
        cur.execute(f"""SELECT c.campaign_id, c.name, c.status, c.subject, c.scheduled_at, c.started_at, c.finished_at, c.tracking,
                               c.followup_of, a.state AS ab_state, c.updated_at
                          FROM ccm.campaigns c LEFT JOIN ccm.ab_tests a ON a.campaign_id = c.campaign_id
                         WHERE {' AND '.join(where)} ORDER BY c.updated_at DESC, c.campaign_id DESC LIMIT %s""", args + [n + 1])
        rows = cur.fetchall()
        more = len(rows) > n
        rows = list_extras(cur, c["org_id"], rows[:n])
    return {"items": rows, "next_cursor": enc_cursor(rows[-1]["updated_at"], rows[-1]["campaign_id"]) if more else None}


# ================================================================= Testversand {to}
@router.post("/api/campaigns/{campaign_id}/test-plus", status_code=202)
def test_plus(req: Request, campaign_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    """Testversand mit Body {to: [..] | "adresse"}. Erlaubt sind wie bei /test nur freigegebene Testadressen der Organisation
    (ccm.test_recipients); geprüft in ccm.campaign_test_send. Testmails tragen [Test], werden nie gemessen."""
    c = ctx(req)
    need(c, "campaigns.write")
    d = body_json(raw)
    to = d.get("to")
    if isinstance(to, str):
        to = [to]
    if not isinstance(to, list) or not 1 <= len(to) <= 10 or any(not isinstance(x, str) or not C.valid_email(x) for x in to):
        raise Fail(422, "invalid", {"fields": {"to": "invalid"}})
    _unsub_ready()
    LIMIT.check(f"ctest:{c['user_id']}", 20, 3600)
    with _tenant(c["org_id"]) as cur:
        _camp(cur, campaign_id)
        cur.execute("SELECT ccm.campaign_test_send(%s,%s,%s,%s::text[],%s) AS r",
                    (c["org_id"], c["user_id"], campaign_id, [x.strip() for x in to], _ip(req)))
        return cur.fetchone()["r"]


# ================================================================= Planen {send_at, recipient_timezone, follow_up}
FU_CONDITION = {"not_opened": "non_openers", "not_clicked": "non_clickers", "all": "all_received"}


@router.post("/api/campaigns/{campaign_id}/schedule-plus", status_code=202)
def schedule_plus(req: Request, campaign_id: uuid.UUID, idempotency_key: str = Header(..., alias="Idempotency-Key"),
                  raw: bytes = Depends(raw_body)):
    """Body {send_at, recipient_timezone: bool, follow_up: {days, condition: not_opened|not_clicked|all, subject} | null,
    confirm: {version, recipient_count}}. recipient_timezone: die Uhrzeit von send_at (Ortszeit der Organisation) gilt je
    Empfänger in seiner Zeitzone. follow_up legt eine Folgekampagne an und schaltet sie scharf (gleiche Transaktion)."""
    from zoneinfo import ZoneInfo
    from .r_campaigns import _send_at
    c = ctx(req)
    need(c, "campaigns.send")
    idem = _idem(idempotency_key)
    d = body_json(raw)
    conf = _confirm(d)
    rtz = d.get("recipient_timezone", False)
    if not isinstance(rtz, bool):
        raise Fail(422, "invalid", {"fields": {"recipient_timezone": "invalid"}})
    when = _send_at(d.get("send_at"))
    fu = d.get("follow_up")
    if fu is not None:
        errs = {}
        if not isinstance(fu, dict):
            raise Fail(422, "invalid", {"fields": {"follow_up": "invalid"}})
        if not isinstance(fu.get("days"), int) or not 1 <= fu["days"] <= 30:
            errs["follow_up.days"] = "invalid"
        if fu.get("condition") not in FU_CONDITION:
            errs["follow_up.condition"] = "invalid"
        subj = _subject_check(fu.get("subject"), "follow_up.subject", errs) if fu.get("subject") else None
        if errs:
            raise Fail(422, "invalid", {"fields": errs})
    _unsub_ready()
    fp = fingerprint("campaign-schedule-plus", str(campaign_id), conf["version"], conf["recipient_count"], when.isoformat(), rtz,
                     json.dumps(fu, sort_keys=True) if fu else "")
    with _tenant(c["org_id"]) as cur:
        camp = _camp(cur, campaign_id)
        _refresh(cur, c["org_id"], camp)
        cur.execute("SELECT campaign_id FROM ccm.campaigns WHERE idempotency_key = %s", (idem,))
        prev = cur.fetchone()
        child = None
        if fu is not None and not prev:
            if camp["ab_parent_id"] or camp["automation_id"]:
                raise Fail(409, "invalid_state", {"reason": "not_supported"})
            name = camp["name"][:108] + " – Follow-up"
            cur.execute("""INSERT INTO ccm.campaigns(org_id, created_by, name, subject, preheader, body_html, locale_variants, sender_id,
                                                     audience_group_ids, audience_tags, audience_segment_ids, template_id, tracking, followup_of)
                           SELECT org_id, %s, %s, coalesce(%s, subject), preheader, body_html,
                                  CASE WHEN %s::text IS NULL THEN locale_variants
                                       ELSE (SELECT coalesce(jsonb_object_agg(e.key, e.value - 'subject'), '{}'::jsonb)
                                               FROM jsonb_each(locale_variants) e) END,
                                  sender_id, audience_group_ids, audience_tags, audience_segment_ids, template_id, tracking, campaign_id
                             FROM ccm.campaigns WHERE campaign_id = %s RETURNING campaign_id, version""",
                        (c["user_id"], name, subj, subj, campaign_id))
            row = cur.fetchone()
            child = row["campaign_id"]
            cur.execute("""INSERT INTO ccm.campaign_followups(campaign_id, org_id, parent_id, audience, delay_days, created_by)
                           VALUES (%s,%s,%s,%s,%s,%s)""",
                        (child, c["org_id"], campaign_id, FU_CONDITION[fu["condition"]], fu["days"], c["user_id"]))
            cur.execute("SELECT ccm.followup_arm(%s,%s,%s,%s,true,%s) AS r", (c["org_id"], c["user_id"], child, row["version"], _ip(req)))
            cur.fetchone()
        if rtz:
            tzname = _org_row(cur, c["org_id"]).get("timezone") or "Asia/Ho_Chi_Minh"
            local = when.astimezone(ZoneInfo(tzname)).replace(tzinfo=None)
            cur.execute("SELECT ccm.cplus_schedule_local(%s,%s,%s,%s,%s,%s,%s,%s,%s) AS r",
                        (c["org_id"], c["user_id"], campaign_id, idem, conf["version"], conf["recipient_count"], fp, local, _ip(req)))
        else:
            cur.execute("SELECT ccm.schedule_campaign(%s,%s,%s,%s,%s,%s,%s,%s,%s) AS r",
                        (c["org_id"], c["user_id"], campaign_id, idem, conf["version"], conf["recipient_count"], fp, when, _ip(req)))
        r = cur.fetchone()["r"]
        cur.execute("SELECT campaign_id FROM ccm.campaign_followups WHERE parent_id = %s ORDER BY created_at", (campaign_id,))
        fus = [_fu_out(cur, c["org_id"], x["campaign_id"]) for x in cur.fetchall()]
        cs = _camp(cur, campaign_id)
    return {"campaign_id": campaign_id, "status": cs["status"], "scheduled_at": cs["scheduled_at"], "recipient_timezone": rtz,
            "replay": r.get("replay", False), "result": r, "follow_ups": fus, "created_follow_up": child}


# ================================================================= Middleware für /m, /p, /pc, /archive
PUBLIC_PREFIXES = ("/m/", "/p/", "/pc/", "/archive/")


class _PlusPages:
    """Öffentliche Seiten dieses Moduls: ohne Sitzung, ohne CSRF-Header (Token in der URL bzw. öffentliche Inhalte); Cookies
    werden nicht ausgewertet. Für jede Antwort: X-CCM-Page-CSP -> Content-Security-Policy, X-CCM-Cache -> Cache-Control."""

    def __init__(self, app):
        self.inner = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            return await self.inner(scope, receive, send)
        p = scope.get("path", "")
        if p.startswith(PUBLIC_PREFIXES) or p == "/archive":
            hdrs = [(k, v) for k, v in scope.get("headers", []) if k not in (b"origin", b"x-ccm-request", b"cookie")]
            scope = dict(scope, headers=hdrs + [(b"x-ccm-request", b"1")])

        async def send2(msg):
            if msg.get("type") == "http.response.start":
                h = list(msg.get("headers", []))
                names = {k.lower() for k, _ in h}
                if b"x-ccm-page-csp" in names or b"x-ccm-cache" in names:
                    csp = next((v for k, v in h if k.lower() == b"x-ccm-page-csp"), None)
                    cache = next((v for k, v in h if k.lower() == b"x-ccm-cache"), None)
                    drop = {b"x-ccm-page-csp", b"x-ccm-cache"} | ({b"content-security-policy"} if csp else set()) \
                        | ({b"cache-control"} if cache else set())
                    h = [(k, v) for k, v in h if k.lower() not in drop]
                    if csp:
                        h.append((b"content-security-policy", csp))
                    if cache:
                        h.append((b"cache-control", cache))
                    msg = dict(msg, headers=h)
            await send(msg)
        await self.inner(scope, receive, send2)


app.add_middleware(_PlusPages)
