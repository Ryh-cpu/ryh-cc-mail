"""API-Modul Öffnungen/Klicks und Statistik (Vertrag: api/fragments/tracking.yaml).
- Einstellungen der Organisation (Recht org.settings zum Ändern, stats.read zum Lesen); Messung je Kampagne (campaigns.write)
- Berichte je Kampagne und Organisation (stats.read), CSV-Export (Formeln entschärft), Zeitlimit 5 s je Auswertung
- Öffentlich ohne Anmeldung: GET/HEAD /t/{token} (302 nur zur gespeicherten URL), GET /o/{token}.gif (1x1, no-store),
  Widerspruch des Empfängers /u/{org}/{scope}/{ref}/{token}/no-tracking (Token der Abmeldeseite).
  Keine Cookies, keine Protokollierung je Abruf, IP nur im Speicher für Begrenzung und Apple-Erkennung."""
from __future__ import annotations

import base64
import csv
import io
import re
import uuid
from contextlib import contextmanager

from fastapi import APIRouter, Depends, Request, Response

from . import db
from . import tracking as T
from .app import LIMIT, Fail, audit, body_json, client_ip, ctx, need, raw_body
from .security import ip_prefix

router = APIRouter()

GIF = base64.b64decode("R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7")
DAYS = (7, 30, 90, 365)
DEFAULT_TZ = "Asia/Ho_Chi_Minh"
_TZ_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_+\-]*(/[A-Za-z0-9_+\-]+){0,2}$")


# ---------------------------------------------------------------- Hilfen
EXTRA_STATUS = {"invalid": 422, "invalid_state": 409}       # wie r_campaigns


@contextmanager
def _tenant(org_id: str):
    try:
        with db.tenant(org_id) as cur:
            yield cur
    except Fail as e:
        if e.status == 400 and e.code in EXTRA_STATUS:
            raise Fail(EXTRA_STATUS[e.code], e.code, e.details) from None
        raise


def _ipkey(req: Request) -> str:
    return ip_prefix(client_ip(req)) or "-"


def _record_allowed(req: Request) -> bool:
    """Weiche Grenze: darüber wird weitergeleitet bzw. das Bild geliefert, aber nicht mehr gezählt."""
    try:
        LIMIT.check(f"trkrec:{_ipkey(req)}", 120, 60)
        return True
    except Fail:
        return False


def _not_found() -> Response:
    return Response("Not found", status_code=404, media_type="text/plain")


def _tz(cur, org_id: str, tz: str | None) -> str:
    if tz:
        if len(tz) > 64 or not _TZ_RE.match(tz):
            raise Fail(422, "invalid", {"fields": {"tz": "invalid"}})
        cur.execute("SELECT EXISTS (SELECT 1 FROM pg_catalog.pg_timezone_names WHERE name = %s) AS ok", (tz,))
        if not cur.fetchone()["ok"]:
            raise Fail(422, "invalid", {"fields": {"tz": "invalid"}})
        return tz
    cur.execute("SELECT to_jsonb(o)->>'timezone' AS tz FROM ccm.orgs o WHERE org_id = %s", (org_id,))
    row = cur.fetchone()
    return (row and row["tz"]) or DEFAULT_TZ


def _timeout(cur):
    cur.execute("SET LOCAL statement_timeout = '5s'")


def csv_safe(v) -> str:
    s = "" if v is None else str(v)
    return "'" + s if s[:1] in ("=", "+", "-", "@", "\t", "\r") else s


def _csv(rows: list[list], filename: str) -> Response:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    for r in rows:
        w.writerow([csv_safe(x) for x in r])
    return Response("﻿" + buf.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{filename}"'})


def _bool(d: dict, f: str, errs: dict):
    v = d.get(f)
    if v is not None and not isinstance(v, bool):
        errs[f] = "invalid"
    return v


# ---------------------------------------------------------------- Öffentlich: Klick und Öffnung
@router.api_route("/t/{tok}", methods=["GET", "HEAD"], include_in_schema=False)
def track_click(req: Request, tok: str):
    LIMIT.check(f"trk:{_ipkey(req)}", 600, 60)
    p = T.parse_token(tok)
    if not p or p["kind"] != "click":
        return _not_found()
    ua = T.classify_ua(req.headers.get("user-agent"), client_ip(req))
    with db.system() as cur:
        cur.execute("SELECT ccm.track_event('click', %s, NULL, %s, %s, %s, %s) AS url",
                    (p["link_id"], p["job_id"], ua, req.method == "HEAD", _record_allowed(req)))
        url = cur.fetchone()["url"]
    if not T.safe_target(url):
        return _not_found()
    return Response(status_code=302, headers={"Location": url})


@router.get("/o/{tok}.gif", include_in_schema=False)
def track_open(req: Request, tok: str):
    LIMIT.check(f"trk:{_ipkey(req)}", 600, 60)
    p = T.parse_token(tok)
    if not p or p["kind"] != "open":
        return _not_found()
    ua = T.classify_ua(req.headers.get("user-agent"), client_ip(req))
    with db.system() as cur:
        cur.execute("SELECT ccm.track_event('open', NULL, %s, %s, %s, false, %s) AS r",
                    (p["campaign_id"], p["job_id"], ua, _record_allowed(req)))
        ok = cur.fetchone()["r"]
    if not ok:
        return _not_found()
    return Response(GIF, media_type="image/gif", headers={"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
                                                          "Pragma": "no-cache", "Expires": "0"})


# ---------------------------------------------------------------- Öffentlich: Widerspruch (Abmeldeseite)
def _optout_page(req: Request, org_id: str, scope: str, ref: str, tok: str, post: bool, form_lang: str | None = None):
    from . import r_contacts as RC          # gemeinsame Seitenbausteine und Tokenprüfung der Abmeldeseite
    LIMIT.check(f"pub:{_ipkey(req)}", 60, 300)
    email = RC._unsub_email(org_id, scope, ref, tok)
    o = RC._public_org(org_id) if email else None
    if not o:
        return RC._invalid(req)
    with db.system() as cur:
        if post:
            cur.execute("SELECT ccm.tracking_optout(%s,%s) AS r", (org_id, email))
            cur.fetchone()
        cur.execute("SELECT ccm.tracking_optout_state(%s,%s) AS s", (org_id, email))
        st = cur.fetchone()["s"]
        cur.execute("SELECT * FROM ccm.unsub_state(%s,%s,%s)", (org_id, email, scope))
        us = cur.fetchone()
    lang = RC._pick_lang(req, form_lang or req.query_params.get("lang"), us["contact_locale"] if us else None, o)
    t = T.OPTOUT_TEXT[lang]
    v = {"org": o["display_name"], "email": RC._mask(email)}
    path = req.url.path
    if st["opted_out"]:
        return RC._page(o, lang, t["done_title"] if post else t["title"], [t["done" if post else "already"].format(**v)], path=path)
    return RC._page(o, lang, t["title"], [t["q"].format(**v)], button=t["btn"], path=path)


@router.get("/u/{org_id}/{scope}/{ref}/{tok}/no-tracking", include_in_schema=False)
def optout_page(req: Request, org_id: str, scope: str, ref: str, tok: str):
    """Nur Anzeige; der Widerspruch wirkt erst per POST (Link-Scanner rufen GET auf)."""
    return _optout_page(req, org_id, scope, ref, tok, post=False)


@router.post("/u/{org_id}/{scope}/{ref}/{tok}/no-tracking", include_in_schema=False)
def optout_post(req: Request, org_id: str, scope: str, ref: str, tok: str, raw: bytes = Depends(raw_body)):
    from . import r_contacts as RC
    form = RC._form(raw)
    return _optout_page(req, org_id, scope, ref, tok, post=True, form_lang=form.get("lang"))


# ---------------------------------------------------------------- Einstellungen der Organisation
@router.get("/api/tracking/settings")
def settings_get(req: Request):
    c = ctx(req)
    need(c, "stats.read")
    with _tenant(c["org_id"]) as cur:
        cur.execute("SELECT ccm.tracking_settings_view(%s) AS r", (c["org_id"],))
        r = cur.fetchone()["r"]
    return {**r, "key_configured": T.enabled(), "can_edit": "org.settings" in c["permissions"]}


@router.put("/api/tracking/settings")
def settings_put(req: Request, raw: bytes = Depends(raw_body)):
    """Felder optional; fehlende behalten den bisherigen Wert. per_recipient verlangt legal_basis (20–2000 Zeichen) und
    confirm_legal_basis = true (Bestätigung gilt für genau diesen Text)."""
    c = ctx(req)
    need(c, "org.settings")
    LIMIT.check(f"trkset:{c['user_id']}", 30, 3600)
    d = body_json(raw, 20_000)
    errs: dict = {}
    allowed = {"mode", "track_opens", "regular_clicks", "track_mailto", "legal_basis", "confirm_legal_basis", "consent_versions"}
    for k in d:
        if k not in allowed:
            errs[k] = "unknown_field"
    if "mode" in d and d["mode"] not in T.MODES:
        errs["mode"] = "invalid"
    for f in ("track_opens", "regular_clicks", "track_mailto", "confirm_legal_basis"):
        _bool(d, f, errs)
    if "legal_basis" in d and d["legal_basis"] is not None and (not isinstance(d["legal_basis"], str) or len(d["legal_basis"]) > 2000):
        errs["legal_basis"] = "invalid"
    cv = d.get("consent_versions")
    if cv is not None and (not isinstance(cv, list) or len(cv) > 20
                           or any(not isinstance(x, str) or not 1 <= len(x.strip()) <= 100 for x in cv)):
        errs["consent_versions"] = "invalid"
    if errs:
        raise Fail(422, "invalid", {"fields": errs})
    with _tenant(c["org_id"]) as cur:
        cur.execute("SELECT ccm.tracking_settings_view(%s) AS r", (c["org_id"],))
        cur_s = cur.fetchone()["r"]
        g = lambda k: d[k] if k in d else cur_s[k]  # noqa: E731
        cur.execute("SELECT ccm.tracking_settings_set(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) AS r",
                    (c["org_id"], c["user_id"], g("mode"), g("track_opens"), g("regular_clicks"), g("track_mailto"),
                     g("legal_basis"), bool(d.get("confirm_legal_basis")), list(g("consent_versions") or []),
                     ip_prefix(client_ip(req))))
        r = cur.fetchone()["r"]
    return {**r, "key_configured": T.enabled(), "can_edit": True}


# ---------------------------------------------------------------- Messung je Kampagne
@router.get("/api/tracking/campaigns/{campaign_id}")
def campaign_mode_get(req: Request, campaign_id: uuid.UUID):
    c = ctx(req)
    need(c, "campaigns.read")
    with _tenant(c["org_id"]) as cur:
        cur.execute("SELECT ccm.campaign_tracking_view(%s,%s) AS r", (c["org_id"], campaign_id))
        return cur.fetchone()["r"]


@router.put("/api/tracking/campaigns/{campaign_id}")
def campaign_mode_put(req: Request, campaign_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "campaigns.write")
    d = body_json(raw, 2_000)
    if d.get("mode") not in T.MODES or set(d) - {"mode"}:
        raise Fail(422, "invalid", {"fields": {"mode": "invalid"}})
    with _tenant(c["org_id"]) as cur:
        cur.execute("SELECT ccm.campaign_tracking_set(%s,%s,%s,%s,%s) AS r",
                    (c["org_id"], c["user_id"], campaign_id, d["mode"], ip_prefix(client_ip(req))))
        return cur.fetchone()["r"]


# ---------------------------------------------------------------- Berichte
def _campaign_report(req: Request, campaign_id, tz: str | None) -> tuple[dict, dict, str]:
    c = ctx(req)
    need(c, "stats.read")
    LIMIT.check(f"stats:{c['user_id']}", 60, 60)
    with _tenant(c["org_id"]) as cur:
        z = _tz(cur, c["org_id"], tz)
        _timeout(cur)
        cur.execute("SELECT ccm.tracking_campaign_report(%s,%s,%s) AS r", (c["org_id"], campaign_id, z))
        r = cur.fetchone()["r"]
        cur.execute("SELECT name FROM ccm.campaigns WHERE campaign_id = %s", (campaign_id,))
        row = cur.fetchone()
    return c, r, (row["name"] if row else "")


@router.get("/api/tracking/campaigns/{campaign_id}/report")
def campaign_report(req: Request, campaign_id: uuid.UUID, tz: str | None = None):
    _, r, _name = _campaign_report(req, campaign_id, tz)
    return r


@router.get("/api/tracking/campaigns/{campaign_id}/report.csv")
def campaign_report_csv(req: Request, campaign_id: uuid.UUID, tz: str | None = None):
    c, r, name = _campaign_report(req, campaign_id, tz)
    LIMIT.check(f"statscsv:{c['user_id']}", 20, 3600)
    rows: list[list] = [["section", "item", "metric", "value"], ["campaign", name, "campaign_id", r.get("campaign_id")],
                        ["campaign", name, "tz", r.get("tz")]]
    for k, v in (r.get("totals") or {}).items():
        rows.append(["delivery", "", k, v])
    for sec in ("tracking", "opens", "clicks", "rates"):
        for k, v in (r.get(sec) or {}).items():
            rows.append([sec, "", k, v])
    for lk in r.get("links") or []:
        item = f"{lk['position']} {lk['url']}"
        for k in ("clicks", "human_clicks", "flagged_clicks", "share"):
            rows.append(["links", item, k, lk.get(k)])
    for g in r.get("by_domain") or []:
        for k, v in g.items():
            if k != "group":
                rows.append(["by_domain", g["group"], k, v])
    for g in r.get("by_locale") or []:
        for k, v in g.items():
            if k != "locale":
                rows.append(["by_locale", g["locale"], k, v])
    for b in r.get("time_to_open") or []:
        rows.append(["time_to_open", b["label"], "opens", b["opens"]])
    for d in r.get("series") or []:
        for k, v in d.items():
            if k != "date":
                rows.append(["series", d["date"], k, v])
    with _tenant(c["org_id"]) as cur:
        audit(cur, c, "stats.exported", "campaign", str(campaign_id), {"kind": "campaign_report", "rows": len(rows) - 1}, req)
    return _csv(rows, f"campaign-{campaign_id}.csv")


def _org_report(req: Request, days: int, tz: str | None) -> tuple[dict, dict]:
    c = ctx(req)
    need(c, "stats.read")
    LIMIT.check(f"stats:{c['user_id']}", 60, 60)
    if days not in DAYS:
        raise Fail(422, "invalid", {"fields": {"days": "invalid"}})
    with _tenant(c["org_id"]) as cur:
        z = _tz(cur, c["org_id"], tz)
        _timeout(cur)
        cur.execute("SELECT ccm.tracking_org_report(%s,%s,%s) AS r", (c["org_id"], days, z))
        return c, cur.fetchone()["r"]


@router.get("/api/tracking/report")
def org_report(req: Request, days: int = 30, tz: str | None = None):
    return _org_report(req, days, tz)[1]


@router.get("/api/tracking/report.csv")
def org_report_csv(req: Request, days: int = 30, tz: str | None = None):
    c, r = _org_report(req, days, tz)
    LIMIT.check(f"statscsv:{c['user_id']}", 20, 3600)
    cols = ["date", "sent", "sent_campaigns", "delivered", "bounced", "complained", "opens_human", "opens_machine", "clicks_human",
            "clicks_flagged"]
    rows = [cols] + [[d.get(k) for k in cols] for d in r.get("series") or []]
    t = r.get("totals") or {}
    rows.append(["total"] + [t.get(k) for k in cols[1:]])
    with _tenant(c["org_id"]) as cur:
        audit(cur, c, "stats.exported", "org", c["org_id"], {"kind": "org_report", "days": days, "rows": len(rows) - 1}, req)
    return _csv(rows, f"statistics-{r.get('from')}-{r.get('to')}.csv")
