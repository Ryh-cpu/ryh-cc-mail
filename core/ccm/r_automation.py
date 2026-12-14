"""API-Modul Formulare und Automationen (Vertrag: api/fragments/automation.yaml).

Anmeldeformulare
- Verwaltung: /api/forms (Recht forms.write; lesen automation.read), Vorschau, Einbettungscode.
- Öffentlich ohne Anmeldung: GET/POST /f/{org}/{form_id} (serverseitige Seite en/de/vi, ohne externe Quellen, strenge CSP,
  Einbettung per iframe nur aus allowed_origins über frame-ancestors) und JSON: GET /f/{org}/{form_id}/token,
  POST /f/{org}/{form_id}/submit (CORS nur für allowed_origins).
- Missbrauchsschutz: Honeypot-Feld, Mindest-Ausfüllzeit (signierter Zeitstempel), IP-Begrenzung (LIMIT), Tagesgrenze je Formular,
  Syntaxprüfung. Die Antwort verrät nie, ob eine Adresse existiert oder gesperrt ist.
- Wirkung über ccm.form_submit: Kontakt (source 'form'), Einwilligung 'pending' + Double-Opt-in-Mail über den Mechanismus aus 020,
  Gruppen erst nach Bestätigung.

Automationen
- /api/automations: CRUD (automation.write), aktivieren/pausieren, Läufe und Statistik (automation.read), manuelles Einschreiben,
  Testversand an eine freigegebene Testadresse. Versand ausschließlich im Worker über ccm.automation_advance
  (regular -> ccm.enqueue_message, marketing -> Einzel-Kampagne mit den Prüfungen von enqueue_campaign)."""
from __future__ import annotations

import base64
import hashlib
import hmac
import html
import json
import os
import re
import secrets
import time
import uuid
from contextlib import contextmanager
from urllib.parse import parse_qs

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse

from . import content as C
from . import db
from .app import (PUBLIC_URL, LIMIT, RELATIONSHIPS, Fail, app, audit, body_json, client_ip, ctx, dec_cursor, enc_cursor, lim, need,
                  raw_body)
from .security import fingerprint, ip_prefix
from .w_contacts import doi_token, doi_token_hash

router = APIRouter()

LOCALES = ("en", "de", "vi")
ORG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,39}$")
ORIGIN_RE = re.compile(r"^https://[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+(:\d{1,5})?$")
FORM_FIELDS = ("first_name", "last_name", "locale")
FIELD_MODES = ("off", "optional", "required")
TEXT_KEYS = {"title": 120, "intro": 1000, "button": 40, "success": 1000}
MIN_FILL_SECONDS = 3
MAX_TOKEN_AGE = 7200
MAX_STEPS = 20
TRIGGERS = ("contact_added_to_group", "consent_granted", "birthday", "date_field", "scheduled_for_contact", "manual")
STEP_TYPES = ("send_email", "wait", "condition", "add_to_group", "remove_from_group", "end")
COND_FIELDS = ("first_name", "last_name", "salutation", "organisation", "locale", "relationship", "source")
KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
RUN_STATUSES = ("active", "blocked", "completed", "failed", "cancelled")
# Codes aus SQL, die db.STATUS nicht kennt (dort 400)
EXTRA_STATUS = {"invalid": 422, "invalid_state": 409, "conflict": 409, "feature_disabled": 403, "owner_not_permitted": 422}
AUTO_COLS = ("automation_id, name, description, trigger_type, trigger_config, steps, status, classification, owner_user_id, sender_id, "
             "version, paused_reason, activated_at, created_by, created_at, updated_at")
FORM_COLS = ("form_id, name, status, fields, group_ids, tags, relationship, consent_text, text_version, texts, default_locale, "
             "allowed_origins, daily_cap, created_at, updated_at")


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


def _text(v, mx: int, mn: int = 0) -> str | None:
    if not isinstance(v, str) or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", v):
        return None
    v = v.strip()
    return v if mn <= len(v) <= mx else None


def _groups_exist(cur, ids: list[str]) -> bool:
    if not ids:
        return True
    cur.execute("SELECT count(*) AS n FROM ccm.contact_groups WHERE group_id = ANY(%s::uuid[])", (ids,))
    return cur.fetchone()["n"] == len(set(ids))


# ================================================================= Texte der öffentlichen Seite
FORM_TEXT = {
    "en": {"lang": "English", "title": "Subscribe to our newsletter", "intro": "", "button": "Subscribe",
           "success": "Thank you! Please check your inbox and confirm your subscription with the link we sent you.",
           "email": "Email address", "first_name": "First name", "last_name": "Last name", "locale": "Preferred language",
           "required": "Required", "optional": "optional", "hp": "Leave this field empty",
           "err_email": "Please enter a valid email address.", "err_required": "Please fill in this field.",
           "err_consent": "Please confirm that you agree.", "err_invalid": "Please check this field.",
           "confirm_again": "Please check your details and press the button again to subscribe.",
           "expired": "This page was open for too long. Please press the button again.",
           "unavailable_title": "Form not available", "unavailable": "This sign-up form is currently not available.",
           "busy_title": "Please try again later", "busy": "Too many sign-ups right now. Please try again later.",
           "forbidden": "This form cannot be used from this website.",
           "version": "Consent text version: {v}"},
    "de": {"lang": "Deutsch", "title": "Newsletter abonnieren", "intro": "", "button": "Anmelden",
           "success": "Vielen Dank! Bitte sehen Sie in Ihr Postfach und bestätigen Sie die Anmeldung über den Link, den wir Ihnen gesendet haben.",
           "email": "E-Mail-Adresse", "first_name": "Vorname", "last_name": "Nachname", "locale": "Bevorzugte Sprache",
           "required": "Pflichtfeld", "optional": "optional", "hp": "Dieses Feld bitte leer lassen",
           "err_email": "Bitte geben Sie eine gültige E-Mail-Adresse ein.", "err_required": "Bitte füllen Sie dieses Feld aus.",
           "err_consent": "Bitte bestätigen Sie Ihre Einwilligung.", "err_invalid": "Bitte prüfen Sie dieses Feld.",
           "confirm_again": "Bitte prüfen Sie Ihre Angaben und drücken Sie zur Anmeldung noch einmal auf den Knopf.",
           "expired": "Die Seite war zu lange geöffnet. Bitte drücken Sie noch einmal auf den Knopf.",
           "unavailable_title": "Formular nicht verfügbar", "unavailable": "Dieses Anmeldeformular ist zurzeit nicht verfügbar.",
           "busy_title": "Bitte später erneut versuchen", "busy": "Gerade gibt es zu viele Anmeldungen. Bitte versuchen Sie es später erneut.",
           "forbidden": "Dieses Formular kann von dieser Website aus nicht verwendet werden.",
           "version": "Version des Einwilligungstextes: {v}"},
    "vi": {"lang": "Tiếng Việt", "title": "Đăng ký nhận bản tin", "intro": "", "button": "Đăng ký",
           "success": "Cảm ơn bạn! Vui lòng kiểm tra hộp thư và xác nhận đăng ký bằng liên kết chúng tôi đã gửi.",
           "email": "Địa chỉ email", "first_name": "Tên", "last_name": "Họ", "locale": "Ngôn ngữ ưa thích",
           "required": "Bắt buộc", "optional": "không bắt buộc", "hp": "Vui lòng để trống trường này",
           "err_email": "Vui lòng nhập địa chỉ email hợp lệ.", "err_required": "Vui lòng điền vào trường này.",
           "err_consent": "Vui lòng xác nhận rằng bạn đồng ý.", "err_invalid": "Vui lòng kiểm tra trường này.",
           "confirm_again": "Vui lòng kiểm tra thông tin và nhấn nút một lần nữa để đăng ký.",
           "expired": "Trang đã mở quá lâu. Vui lòng nhấn nút một lần nữa.",
           "unavailable_title": "Biểu mẫu không khả dụng", "unavailable": "Biểu mẫu đăng ký này hiện không khả dụng.",
           "busy_title": "Vui lòng thử lại sau", "busy": "Hiện có quá nhiều lượt đăng ký. Vui lòng thử lại sau.",
           "forbidden": "Không thể sử dụng biểu mẫu này từ trang web này.",
           "version": "Phiên bản nội dung đồng ý: {v}"},
}

PAGE_CSS = """*{box-sizing:border-box}body{margin:0;background:#f4f6f9;color:#1d2433;font:16px/1.55 system-ui,-apple-system,"Segoe UI",Roboto,Arial,sans-serif}
main{max-width:560px;margin:4vh auto;padding:0 16px}.card{background:#fff;border-radius:10px;border-top:4px solid var(--brand);padding:24px;box-shadow:0 1px 3px rgba(0,0,0,.06)}
.org{display:flex;align-items:center;gap:12px;margin-bottom:16px;font-weight:600}.org img{max-height:48px;max-width:180px}
h1{font-size:1.35rem;margin:0 0 10px}p{margin:0 0 12px}label{display:block;font-weight:600;margin:14px 0 4px}
input[type=email],input[type=text],select{width:100%;padding:10px 12px;border:1px solid #c5ccd8;border-radius:6px;font:inherit;background:#fff;color:inherit}
input:focus-visible,select:focus-visible,button:focus-visible,a:focus-visible{outline:3px solid #1d2433;outline-offset:2px}
.consent{display:flex;gap:10px;align-items:flex-start;font-weight:400;margin-top:18px}.consent input{margin-top:5px;width:18px;height:18px;flex:none}
button{margin-top:18px;background:var(--brand);color:#fff;border:0;border-radius:6px;padding:12px 22px;font:inherit;font-weight:600;cursor:pointer;width:100%}
.err{color:#b42318;font-size:.9rem;margin:4px 0 0}.note{background:#fff7e0;border-radius:6px;padding:10px 12px}
.small{font-size:.8rem;color:#6b7385;margin-top:14px}.opt{font-weight:400;color:#6b7385;font-size:.85rem}
.hp{position:absolute!important;left:-10000px;top:auto;width:1px;height:1px;overflow:hidden}
footer{margin-top:14px;font-size:.8rem;color:#6b7385}footer a{color:#6b7385;margin-right:10px}"""


def _avail_langs(f: dict) -> list[str]:
    ct = f.get("consent_text") or {}
    return [x for x in LOCALES if isinstance(ct.get(x), str) and ct[x].strip()] or [f.get("default_locale") or "en"]


def _pick_lang(req: Request, f: dict, explicit: str | None) -> str:
    avail = _avail_langs(f)
    cand = (explicit or "").strip().lower()[:2]
    if cand in avail:
        return cand
    best = []
    for part in (req.headers.get("accept-language") or "").split(",")[:20]:
        tag, _, q = part.strip().partition(";")
        try:
            qv = float(q.strip()[2:]) if q.strip().startswith("q=") else 1.0
        except ValueError:
            qv = 0.0
        t = tag.strip().lower()[:2]
        if t in avail:
            best.append((qv, t))
    if best:
        return max(best, key=lambda x: x[0])[1]
    return f.get("default_locale") if f.get("default_locale") in avail else avail[0]


def _t(f: dict | None, lang: str, key: str) -> str:
    own = ((f or {}).get("texts") or {}).get(lang) or {}
    v = own.get(key) if isinstance(own, dict) else None
    return v if isinstance(v, str) and v.strip() else FORM_TEXT[lang][key]


def _consent(f: dict, lang: str) -> str:
    ct = f.get("consent_text") or {}
    return ct.get(lang) or ct.get(f.get("default_locale")) or next((v for v in ct.values() if v), "")


def _csp(nonce: str, origins: list[str] | None) -> str:
    anc = " ".join(["'self'"] + [o for o in (origins or []) if ORIGIN_RE.match(o)])
    return (f"default-src 'none'; style-src 'nonce-{nonce}'; img-src 'self'; form-action 'self'; frame-ancestors {anc}; "
            "base-uri 'none'")


def _page(f: dict | None, lang: str, title: str, inner: str, status: int = 200, path: str = "") -> HTMLResponse:
    e = html.escape
    nonce = secrets.token_urlsafe(16)
    color = (f or {}).get("primary_color") or "#0a7fd6"
    if not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
        color = "#0a7fd6"
    head = ""
    if f:
        logo = f'<img src="/brand/{e(f["org_id"])}/logo.png" alt="">' if f.get("has_logo") else ""
        head = f'<div class="org">{logo}<span>{e(f["org_display_name"])}</span></div>'
    legal = " · ".join(e(x) for x in ((f or {}).get("legal_name"), (f or {}).get("legal_address")) if x)
    langs = ""
    if f and path and len(_avail_langs(f)) > 1:
        langs = " ".join(f'<a href="{e(path)}?lang={k}" lang="{k}">{e(FORM_TEXT[k]["lang"])}</a>' for k in _avail_langs(f))
    doc = (f'<!doctype html><html lang="{lang}"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
           f'<meta name="robots" content="noindex,nofollow"><title>{e(title)}</title>'
           f'<style nonce="{nonce}">:root{{--brand:{color}}}{PAGE_CSS}</style></head>'
           f'<body><main><div class="card">{head}{inner}</div>'
           f'<footer>{legal}{"<br>" if legal and langs else ""}{langs}</footer></main></body></html>')
    r = HTMLResponse(doc, status_code=status)
    r.headers["X-CCM-Page-CSP"] = _csp(nonce, (f or {}).get("allowed_origins"))
    return r


def _form_html(f: dict, lang: str, values: dict, errors: dict, notice: str | None, token: str, action: str) -> str:
    e = html.escape
    t = lambda k: _t(f, lang, k)   # noqa: E731
    fields = f.get("fields") or {}

    def err(k):
        return f'<p class="err" id="err-{k}">{e(errors[k])}</p>' if k in errors else ""

    def attrs(k):
        return f' aria-invalid="true" aria-describedby="err-{k}"' if k in errors else ""

    out = [f"<h1>{e(t('title'))}</h1>"]
    if t("intro"):
        out.append(f"<p>{e(t('intro'))}</p>")
    if notice:
        out.append(f'<p class="note" role="status">{e(notice)}</p>')
    out.append(f'<form method="post" action="{e(action)}">'
               f'<input type="hidden" name="ts" value="{e(token)}"><input type="hidden" name="lang" value="{e(lang)}">'
               f'<div class="hp" aria-hidden="true"><label for="hp-website">{e(t("hp"))}</label>'
               f'<input id="hp-website" type="text" name="website" tabindex="-1" autocomplete="off" value=""></div>'
               f'<label for="f-email">{e(t("email"))} <span class="opt">({e(t("required"))})</span></label>'
               f'<input id="f-email" type="email" name="email" required maxlength="254" autocomplete="email" '
               f'value="{e(values.get("email", ""))}"{attrs("email")}>{err("email")}')
    for k, ac in (("first_name", "given-name"), ("last_name", "family-name")):
        mode = fields.get(k, "off")
        if mode in ("optional", "required"):
            req_ = " required" if mode == "required" else ""
            out.append(f'<label for="f-{k}">{e(t(k))} <span class="opt">({e(t("required") if req_ else t("optional"))})</span></label>'
                       f'<input id="f-{k}" type="text" name="{k}" maxlength="80" autocomplete="{ac}"{req_} '
                       f'value="{e(values.get(k, ""))}"{attrs(k)}>{err(k)}')
    if fields.get("locale", "off") in ("optional", "required"):
        cur = values.get("locale") or lang
        opts = "".join(f'<option value="{k}"{" selected" if k == cur else ""}>{e(FORM_TEXT[k]["lang"])}</option>' for k in LOCALES)
        out.append(f'<label for="f-locale">{e(t("locale"))}</label><select id="f-locale" name="locale">{opts}</select>{err("locale")}')
    checked = " checked" if values.get("consent") else ""
    out.append(f'<label class="consent"><input type="checkbox" name="consent" value="1" required{checked}{attrs("consent")}>'
               f'<span>{e(_consent(f, lang))}</span></label>{err("consent")}'
               f'<button type="submit">{e(t("button"))}</button></form>'
               f'<p class="small">{e(FORM_TEXT[lang]["version"].format(v=f["text_version"]))}</p>')
    return "".join(out)


# ================================================================= Zeitstempel-Token (Mindest-Ausfüllzeit)
def _ts_key() -> bytes:
    k = os.environ.get("CCM_UNSUB_KEY", "")
    if len(k) < 32:
        raise Fail(503, "unavailable")
    return hashlib.sha256(b"ccm-form-ts:v1:" + k.encode()).digest()


def form_token(org_id: str, form_id: str, ts: int | None = None) -> str:
    ts = int(time.time()) if ts is None else int(ts)
    mac = hmac.new(_ts_key(), f"{org_id}:{form_id}:{ts}".encode(), hashlib.sha256).digest()[:18]
    return f"{ts}.{base64.urlsafe_b64encode(mac).decode().rstrip('=')}"


def token_state(org_id: str, form_id: str, tok: str | None) -> str:
    """-> ok | missing | invalid | too_fast | expired"""
    if not tok:
        return "missing"
    ts_s, _, _mac = str(tok).partition(".")
    if not ts_s.isdigit() or len(ts_s) > 12:
        return "invalid"
    if not hmac.compare_digest(form_token(org_id, form_id, int(ts_s)), str(tok)):
        return "invalid"
    age = time.time() - int(ts_s)
    if age < MIN_FILL_SECONDS:
        return "too_fast"
    if age > MAX_TOKEN_AGE:
        return "expired"
    return "ok"


# ================================================================= Öffentliche Formularseiten (/f/...)
def _public_form(org_id: str, form_id: str) -> dict | None:
    if not ORG_RE.match(org_id or ""):
        return None
    try:
        fid = str(uuid.UUID(form_id))
    except ValueError:
        return None
    with db.system() as cur:
        cur.execute("SELECT * FROM ccm.form_public(%s,%s)", (org_id, fid))
        return cur.fetchone()


def _origin(req: Request) -> str | None:
    o = req.headers.get("x-ccm-form-origin")
    return o.strip().lower().rstrip("/") if o else None


def _origin_ok(f: dict, origin: str | None, json_api: bool) -> bool:
    if origin is None or origin == "null":
        return not json_api                          # Formular der eigenen Seite (ohne bzw. mit opaker Herkunft); JSON nur mit erlaubter Herkunft
    return origin == PUBLIC_URL.lower() or origin in (f.get("allowed_origins") or [])


def _cors(resp: Response, f: dict | None, origin: str | None) -> Response:
    if f and origin and origin != "null" and origin in (f.get("allowed_origins") or []):
        resp.headers["Access-Control-Allow-Origin"] = origin
        resp.headers["Vary"] = "Origin"
    return resp


def _jerr(f, origin, status: int, code: str, details: dict | None = None) -> JSONResponse:
    body = {"error": code}
    if details:
        body["details"] = details
    return _cors(JSONResponse(body, status_code=status), f, origin)


def _unavailable(req: Request, f: dict | None) -> HTMLResponse:
    lang = _pick_lang(req, f, req.query_params.get("lang")) if f else "en"
    tx = FORM_TEXT[lang]
    return _page(f, lang, tx["unavailable_title"], f"<h1>{html.escape(tx['unavailable_title'])}</h1><p>{html.escape(tx['unavailable'])}</p>",
                 status=404 if not f else 503)


def _parse_form(raw: bytes) -> dict:
    if len(raw) > 8192:
        raise Fail(413, "too_large")
    try:
        q = parse_qs(raw.decode("utf-8", "replace"), max_num_fields=20)
    except ValueError:
        return {}
    return {k: v[0] for k, v in q.items() if v}


def _validate_submission(f: dict, d: dict, lang: str) -> tuple[dict, dict]:
    """-> (werte, fehler je Feld)"""
    errs, vals = {}, {}
    email = d.get("email")
    email = email.strip() if isinstance(email, str) else ""
    vals["email"] = email[:254]
    if not C.valid_email(email):
        errs["email"] = _t(f, lang, "err_email")
    fields = f.get("fields") or {}
    for k in ("first_name", "last_name"):
        mode = fields.get(k, "off")
        v = d.get(k)
        v = v.strip() if isinstance(v, str) and mode != "off" else ""
        vals[k] = v[:80]
        if mode == "required" and not v:
            errs[k] = _t(f, lang, "err_required")
        elif len(v) > 80 or re.search(r"[\x00-\x1f<>]", v):
            errs[k] = _t(f, lang, "err_invalid")
    loc = d.get("locale") if fields.get("locale", "off") != "off" else None
    if loc not in (None, "") and loc not in LOCALES:
        errs["locale"] = _t(f, lang, "err_invalid")
    vals["locale"] = loc if loc in LOCALES else None
    consent = d.get("consent")
    vals["consent"] = consent in (True, "1", "on", "true", 1)
    if not vals["consent"]:
        errs["consent"] = _t(f, lang, "err_consent")
    return vals, errs


def _submit(org_id: str, f: dict, vals: dict | None, req: Request, reject: str | None) -> str:
    """ccm.form_submit im Kontext des Mandanten aus der URL (Formular gehört nachweislich dazu). -> result"""
    mail_id = uuid.uuid4()
    th = doi_token_hash(doi_token(mail_id))
    vals = vals or {}
    with db.tenant(org_id) as cur:
        cur.execute("SELECT ccm.form_submit(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) AS r",
                    (org_id, f["form_id"], vals.get("email") or "", vals.get("first_name"), vals.get("last_name"), vals.get("locale"),
                     mail_id, th, ip_prefix(client_ip(req)), reject))
        return (cur.fetchone()["r"] or {}).get("result", "unavailable")


def _success_page(f: dict, lang: str, path: str) -> HTMLResponse:
    return _page(f, lang, _t(f, lang, "title"), f"<h1>{html.escape(_t(f, lang, 'title'))}</h1>"
                 f'<p role="status">{html.escape(_t(f, lang, "success"))}</p>', path=path)


def _busy_page(f: dict, lang: str) -> HTMLResponse:
    tx = FORM_TEXT[lang]
    return _page(f, lang, tx["busy_title"], f"<h1>{html.escape(tx['busy_title'])}</h1><p>{html.escape(tx['busy'])}</p>", status=429)


@router.get("/f/{org_id}/{form_id}", include_in_schema=False)
def form_page(req: Request, org_id: str, form_id: str):
    LIMIT.check(f"pub:{ip_prefix(client_ip(req))}", 60, 300)
    f = _public_form(org_id, form_id)
    if not f or not f["available"]:
        return _unavailable(req, f)
    lang = _pick_lang(req, f, req.query_params.get("lang"))
    path = f"/f/{org_id}/{f['form_id']}"
    return _page(f, lang, _t(f, lang, "title"), _form_html(f, lang, {}, {}, None, form_token(org_id, str(f["form_id"])), path), path=path)


@router.post("/f/{org_id}/{form_id}", include_in_schema=False)
def form_post(req: Request, org_id: str, form_id: str, raw: bytes = Depends(raw_body)):
    """Formular der eigenen Seite oder einfacher HTML-Code auf einer erlaubten Website. Ohne Sitzung, ohne CSRF-Header."""
    LIMIT.check(f"pub:{ip_prefix(client_ip(req))}", 60, 300)
    d = _parse_form(raw)
    f = _public_form(org_id, form_id)
    if not f or not f["available"]:
        return _unavailable(req, f)
    lang = _pick_lang(req, f, d.get("lang"))
    path = f"/f/{org_id}/{f['form_id']}"
    if not _origin_ok(f, _origin(req), json_api=False):
        _submit(org_id, f, None, req, "origin")
        tx = FORM_TEXT[lang]
        return _page(f, lang, tx["unavailable_title"], f"<p>{html.escape(tx['forbidden'])}</p>", status=403)
    if d.get("website"):                                    # Honeypot: still verwerfen, gleiche Antwort wie Erfolg
        _submit(org_id, f, None, req, "honeypot")
        return _success_page(f, lang, path)
    st = token_state(org_id, str(f["form_id"]), d.get("ts"))
    if st == "too_fast":
        _submit(org_id, f, None, req, "too_fast")
        return _success_page(f, lang, path)
    vals, errs = _validate_submission(f, d, lang)
    fresh = form_token(org_id, str(f["form_id"]))
    if st in ("missing", "invalid", "expired"):
        # z. B. einfacher HTML-Code ohne Zeitstempel: Seite mit den Angaben erneut zeigen, Person bestätigt mit einem Klick
        note = _t(f, lang, "expired" if st == "expired" else "confirm_again")
        return _page(f, lang, _t(f, lang, "title"), _form_html(f, lang, vals, errs if st != "missing" else {}, note, fresh, path), path=path)
    if errs:
        return _page(f, lang, _t(f, lang, "title"), _form_html(f, lang, vals, errs, None, fresh, path), status=422, path=path)
    try:
        LIMIT.check(f"form:{ip_prefix(client_ip(req))}", 10, 600)
    except Fail:
        return _busy_page(f, lang)
    res = _submit(org_id, f, vals, req, None)
    if res in ("capped", "unavailable", "not_found"):
        return _busy_page(f, lang) if res == "capped" else _unavailable(req, f)
    return _success_page(f, lang, path)


@router.options("/f/{org_id}/{form_id}/{action}", include_in_schema=False)
def form_preflight(req: Request, org_id: str, form_id: str, action: str):
    f = _public_form(org_id, form_id) if action in ("submit", "token") else None
    origin = _origin(req)
    if not f or not origin or origin not in (f.get("allowed_origins") or []):
        return Response(status_code=403)
    r = Response(status_code=204)
    r.headers.update({"Access-Control-Allow-Origin": origin, "Access-Control-Allow-Methods": "GET, POST",
                      "Access-Control-Allow-Headers": "Content-Type", "Access-Control-Max-Age": "600", "Vary": "Origin"})
    return r


@router.get("/f/{org_id}/{form_id}/token", include_in_schema=False)
def form_json_token(req: Request, org_id: str, form_id: str):
    origin = _origin(req)
    try:
        LIMIT.check(f"pub:{ip_prefix(client_ip(req))}", 60, 300)
    except Fail:
        return _jerr(None, origin, 429, "rate_limited")
    f = _public_form(org_id, form_id)
    if not f or not f["available"]:
        return _jerr(f, origin, 404, "not_found")
    if origin is not None and not _origin_ok(f, origin, json_api=True):
        return _jerr(None, origin, 403, "origin_not_allowed")
    return _cors(JSONResponse({"token": form_token(org_id, str(f["form_id"])), "min_fill_seconds": MIN_FILL_SECONDS,
                               "fields": f["fields"], "languages": _avail_langs(f), "text_version": f["text_version"],
                               "consent_text": f["consent_text"]}), f, origin)


@router.post("/f/{org_id}/{form_id}/submit", include_in_schema=False)
def form_json_submit(req: Request, org_id: str, form_id: str, raw: bytes = Depends(raw_body)):
    """JSON-Variante für eigene Formulare auf erlaubten Websites (CORS). Antwort 202 auch bei verworfenen Einsendungen."""
    origin = _origin(req)
    try:
        LIMIT.check(f"pub:{ip_prefix(client_ip(req))}", 60, 300)
    except Fail:
        return _jerr(None, origin, 429, "rate_limited")
    f = _public_form(org_id, form_id)
    if not f or not f["available"]:
        return _jerr(f, origin, 404, "not_found")
    if not _origin_ok(f, origin, json_api=True):
        _submit(org_id, f, None, req, "origin")
        return _jerr(None, origin, 403, "origin_not_allowed")
    if not (req.headers.get("content-type") or "").lower().startswith("application/json"):
        return _jerr(f, origin, 415, "unsupported_media_type")
    try:
        d = body_json(raw, 8192)
    except Fail as e:
        return _jerr(f, origin, e.status, e.code)
    lang = _pick_lang(req, f, d.get("lang") if isinstance(d.get("lang"), str) else None)
    ok = _cors(JSONResponse({"status": "accepted", "message": _t(f, lang, "success")}, status_code=202), f, origin)
    if d.get("website"):
        _submit(org_id, f, None, req, "honeypot")
        return ok
    st = token_state(org_id, str(f["form_id"]), d.get("token") if isinstance(d.get("token"), str) else None)
    if st == "too_fast":
        _submit(org_id, f, None, req, "too_fast")
        return ok
    if st != "ok":
        return _jerr(f, origin, 422, "token_invalid", {"reason": st})
    vals, errs = _validate_submission(f, d, lang)
    if errs:
        return _jerr(f, origin, 422, "invalid", {"fields": {k: "invalid" for k in errs}})
    try:
        LIMIT.check(f"form:{ip_prefix(client_ip(req))}", 10, 600)
    except Fail:
        return _jerr(f, origin, 429, "rate_limited")
    res = _submit(org_id, f, vals, req, None)
    if res == "capped":
        return _jerr(f, origin, 429, "rate_limited")
    if res in ("unavailable", "not_found"):
        return _jerr(f, origin, 404, "not_found")
    return ok


class _FormPages:
    """/f/...: öffentliche Formulare ohne Sitzung. Die Herkunft (Origin) prüfen die Endpunkte selbst gegen allowed_origins
    (x-ccm-form-origin); Cookies werden nicht ausgewertet; der allgemeine CSRF-Schutz gilt hier nicht. Setzt die Seiten-CSP
    (frame-ancestors aus allowed_origins)."""

    def __init__(self, app):      # Starlette übergibt die innere App
        self.inner = app

    async def __call__(self, scope, receive, send):
        p = scope.get("path", "") if scope.get("type") == "http" else ""
        if not p.startswith("/f/"):
            return await self.inner(scope, receive, send)
        hdrs = scope.get("headers", [])
        origin = next((v for k, v in hdrs if k == b"origin"), None)
        hdrs = [(k, v) for k, v in hdrs if k not in (b"origin", b"x-ccm-request", b"cookie", b"x-ccm-form-origin")]
        hdrs.append((b"x-ccm-request", b"1"))
        if origin is not None:
            hdrs.append((b"x-ccm-form-origin", origin[:300]))
        scope = dict(scope, headers=hdrs)

        async def send2(msg):
            if msg.get("type") == "http.response.start":
                h = list(msg.get("headers", []))
                page = next((v for k, v in h if k.lower() == b"x-ccm-page-csp"), None)
                if page is not None:
                    h = [(k, v) for k, v in h if k.lower() not in (b"x-ccm-page-csp", b"content-security-policy")]
                    h.append((b"content-security-policy", page))
                    msg = dict(msg, headers=h)
            await send(msg)
        await self.inner(scope, receive, send2)


app.add_middleware(_FormPages)


# ================================================================= Formulare verwalten
def _form_input(cur, d: dict, partial: bool) -> dict:
    out, errs = {}, {}
    if "name" in d or not partial:
        v = _text(d.get("name"), 120, 1)
        if v is None:
            errs["name"] = "invalid"
        out["name"] = v
    if "status" in d:
        if d["status"] not in ("active", "paused"):
            errs["status"] = "invalid"
        out["status"] = d["status"]
    if "fields" in d:
        fl = d["fields"] or {}
        if not isinstance(fl, dict) or any(k not in FORM_FIELDS or v not in FIELD_MODES for k, v in fl.items()):
            errs["fields"] = "invalid"
        else:
            out["fields"] = json.dumps({k: fl.get(k, "off") for k in FORM_FIELDS})
    if "group_ids" in d:
        g = d["group_ids"] or []
        if not isinstance(g, list) or len(g) > 20:
            errs["group_ids"] = "invalid"
        else:
            out["group_ids"] = list(dict.fromkeys(_uuid(x, "group_ids") for x in g))
            if not _groups_exist(cur, out["group_ids"]):
                errs["group_ids"] = "group_not_found"
    if "tags" in d:
        t = d["tags"] or []
        if not isinstance(t, list) or len(t) > 20 or any(not isinstance(x, str) or len(x) > 40 for x in t):
            errs["tags"] = "invalid"
        else:
            out["tags"] = sorted({x.strip() for x in t if x.strip()})
    if "relationship" in d:
        if d["relationship"] is not None and d["relationship"] not in RELATIONSHIPS:
            errs["relationship"] = "invalid"
        out["relationship"] = d["relationship"]
    if "consent_text" in d or not partial:
        ct = d.get("consent_text")
        if not isinstance(ct, dict) or not ct or any(k not in LOCALES or _text(v, 2000, 10) is None for k, v in ct.items()):
            errs["consent_text"] = "invalid"
        else:
            out["consent_text"] = json.dumps({k: v.strip() for k, v in ct.items()})
    if "text_version" in d or not partial:
        v = _text(d.get("text_version"), 100, 1)
        if v is None:
            errs["text_version"] = "required"
        out["text_version"] = v
    if "texts" in d:
        tx = d["texts"] or {}
        clean = {}
        if not isinstance(tx, dict) or any(k not in LOCALES or not isinstance(v, dict) for k, v in tx.items()):
            errs["texts"] = "invalid"
        else:
            for k, v in tx.items():
                for key, val in v.items():
                    if key not in TEXT_KEYS or (val is not None and _text(val, TEXT_KEYS[key]) is None):
                        errs[f"texts.{k}.{key}"] = "invalid"
                    elif val and val.strip():
                        clean.setdefault(k, {})[key] = val.strip()
            out["texts"] = json.dumps(clean)
    if "default_locale" in d:
        if d["default_locale"] not in LOCALES:
            errs["default_locale"] = "invalid"
        out["default_locale"] = d["default_locale"]
    if "allowed_origins" in d:
        ao = d["allowed_origins"] or []
        if not isinstance(ao, list) or len(ao) > 10 or any(not isinstance(x, str) for x in ao):
            errs["allowed_origins"] = "invalid"
        else:
            norm = list(dict.fromkeys(x.strip().lower().rstrip("/") for x in ao if x.strip()))
            if any(not ORIGIN_RE.match(x) for x in norm):
                errs["allowed_origins"] = "https_origin_required"
            out["allowed_origins"] = norm
    if "daily_cap" in d:
        if not isinstance(d["daily_cap"], int) or isinstance(d["daily_cap"], bool) or not 1 <= d["daily_cap"] <= 10000:
            errs["daily_cap"] = "invalid"
        out["daily_cap"] = d["daily_cap"]
    if errs:
        raise Fail(422, "invalid", {"fields": errs})
    return out


def _form_urls(org_id: str, form_id) -> dict:
    base = f"{PUBLIC_URL}/f/{org_id}/{form_id}"
    return {"page": base, "submit_json": f"{base}/submit", "token_json": f"{base}/token"}


def _form_out(cur, org_id: str, r: dict) -> dict:
    cur.execute("""SELECT coalesce(sum(total) FILTER (WHERE day = (now() AT TIME ZONE 'UTC')::date), 0) AS today,
                          coalesce(sum(total), 0) AS total, coalesce(sum(doi_queued), 0) AS doi_queued,
                          coalesce(sum(rejected), 0) AS rejected, coalesce(sum(skipped), 0) AS skipped
                     FROM ccm.signup_form_stats WHERE form_id = %s AND day > (now() AT TIME ZONE 'UTC')::date - 30""", (r["form_id"],))
    s = cur.fetchone()
    cur.execute("""SELECT count(*) FILTER (WHERE status = 'confirmed') AS confirmed, count(*) FILTER (WHERE status = 'pending') AS pending
                     FROM ccm.form_signups WHERE form_id = %s AND created_at > now() - interval '30 days'""", (r["form_id"],))
    s2 = cur.fetchone()
    d = dict(r)
    d["group_ids"] = [str(x) for x in r["group_ids"]]
    d["double_opt_in"] = True
    d["urls"] = _form_urls(org_id, r["form_id"])
    d["stats_30_days"] = {"submissions_today": int(s["today"]), "submissions": int(s["total"]), "confirmation_sent": int(s["doi_queued"]),
                          "confirmed": s2["confirmed"], "pending": s2["pending"], "rejected": int(s["rejected"]),
                          "skipped": int(s["skipped"])}
    return d


def _load_form(cur, form_id) -> dict:
    cur.execute(f"SELECT {FORM_COLS} FROM ccm.signup_forms WHERE form_id = %s", (form_id,))
    r = cur.fetchone()
    if not r:
        raise Fail(404, "not_found")
    return r


@router.get("/api/forms")
def forms_list(req: Request, limit: int = 50, cursor: str | None = None):
    c = ctx(req)
    need(c, "automation.read")
    where, args = ["TRUE"], []
    cur_ = dec_cursor(cursor)
    if cur_:
        where.append("(updated_at, form_id) < (%s, %s::uuid)"); args += list(cur_)
    n = lim(limit)
    with _tenant(c["org_id"]) as cur:
        cur.execute(f"SELECT {FORM_COLS} FROM ccm.signup_forms WHERE {' AND '.join(where)} ORDER BY updated_at DESC, form_id DESC LIMIT %s",
                    args + [n + 1])
        rows = cur.fetchall()
        more = len(rows) > n
        rows = rows[:n]
        items = [_form_out(cur, c["org_id"], r) for r in rows]
    return {"items": items, "next_cursor": enc_cursor(rows[-1]["updated_at"], rows[-1]["form_id"]) if more else None}


@router.post("/api/forms", status_code=201)
def forms_create(req: Request, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "forms.write")
    d = body_json(raw, 100_000)
    with _tenant(c["org_id"]) as cur:
        cur.execute("SELECT count(*) AS n FROM ccm.signup_forms")
        if cur.fetchone()["n"] >= 50:
            raise Fail(409, "limit_reached", {"kind": "forms", "limit": 50})
        v = _form_input(cur, d, partial=False)
        cols = ["org_id", "created_by"] + list(v)
        cur.execute(f"INSERT INTO ccm.signup_forms({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))}) RETURNING {FORM_COLS}",
                    [c["org_id"], c["user_id"]] + list(v.values()))
        r = cur.fetchone()
        audit(cur, c, "form.created", "form", str(r["form_id"]), {"groups": len(r["group_ids"])}, req)
        return _form_out(cur, c["org_id"], r)


@router.get("/api/forms/{form_id}")
def forms_get(req: Request, form_id: uuid.UUID):
    c = ctx(req)
    need(c, "automation.read")
    with _tenant(c["org_id"]) as cur:
        return _form_out(cur, c["org_id"], _load_form(cur, form_id))


@router.patch("/api/forms/{form_id}")
def forms_patch(req: Request, form_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "forms.write")
    d = body_json(raw, 100_000)
    with _tenant(c["org_id"]) as cur:
        _load_form(cur, form_id)
        v = _form_input(cur, d, partial=True)
        if v:
            sets = ", ".join(f"{k} = %s" for k in v)
            cur.execute(f"UPDATE ccm.signup_forms SET {sets}, updated_at = now() WHERE form_id = %s RETURNING {FORM_COLS}",
                        list(v.values()) + [form_id])
            audit(cur, c, "form.updated", "form", str(form_id), {"fields": sorted(v)}, req)
        return _form_out(cur, c["org_id"], _load_form(cur, form_id))


@router.delete("/api/forms/{form_id}", status_code=204)
def forms_delete(req: Request, form_id: uuid.UUID):
    c = ctx(req)
    need(c, "forms.write")
    with _tenant(c["org_id"]) as cur:
        cur.execute("DELETE FROM ccm.signup_forms WHERE form_id = %s RETURNING form_id", (form_id,))
        if not cur.fetchone():
            raise Fail(404, "not_found")
        audit(cur, c, "form.deleted", "form", str(form_id), None, req)
    return Response(status_code=204)


def _embed(org_id: str, f: dict, lang: str) -> dict:
    e = html.escape
    u = _form_urls(org_id, f["form_id"])
    title = _t(f, lang, "title")
    iframe = (f'<iframe src="{e(u["page"])}?lang={lang}" title="{e(title)}" loading="lazy" '
              f'style="width:100%;max-width:560px;height:640px;border:0" referrerpolicy="no-referrer"></iframe>')
    fields = f.get("fields") or {}
    parts = [f'<form method="post" action="{e(u["page"])}" accept-charset="utf-8">',
             f'  <input type="hidden" name="lang" value="{lang}">',
             '  <div style="position:absolute;left:-10000px" aria-hidden="true"><input type="text" name="website" tabindex="-1" autocomplete="off"></div>',
             f'  <label>{e(_t(f, lang, "email"))} <input type="email" name="email" required maxlength="254" autocomplete="email"></label>']
    for k in ("first_name", "last_name"):
        if fields.get(k, "off") != "off":
            parts.append(f'  <label>{e(_t(f, lang, k))} <input type="text" name="{k}" maxlength="80"'
                         f'{" required" if fields.get(k) == "required" else ""}></label>')
    if fields.get("locale", "off") != "off":
        opts = "".join(f'<option value="{k}">{e(FORM_TEXT[k]["lang"])}</option>' for k in LOCALES)
        parts.append(f'  <label>{e(_t(f, lang, "locale"))} <select name="locale">{opts}</select></label>')
    parts += [f'  <label><input type="checkbox" name="consent" value="1" required> {e(_consent(f, lang))}</label>',
              f'  <button type="submit">{e(_t(f, lang, "button"))}</button>', "</form>"]
    return {"lang": lang, "languages": _avail_langs(f), "urls": u, "iframe_html": iframe, "html_form": "\n".join(parts),
            "allowed_origins": f.get("allowed_origins") or [],
            "notes": ["iframe: only websites in allowed_origins may embed the form (frame-ancestors).",
                      "html_form: posts directly; the visitor confirms once more on the RyhCC page (minimum fill time). "
                      "The sending website must be listed in allowed_origins.",
                      "JSON: GET token_json, wait at least min_fill_seconds, then POST submit_json (CORS only for allowed_origins)."]}


@router.get("/api/forms/{form_id}/embed")
def forms_embed(req: Request, form_id: uuid.UUID, lang: str = ""):
    c = ctx(req)
    need(c, "automation.read")
    with _tenant(c["org_id"]) as cur:
        f = _load_form(cur, form_id)
    lang = lang if lang in _avail_langs(f) else (f["default_locale"] if f["default_locale"] in _avail_langs(f) else _avail_langs(f)[0])
    return _embed(c["org_id"], f, lang)


@router.post("/api/forms/preview")
def forms_preview(req: Request, raw: bytes = Depends(raw_body)):
    """Live-Vorschau (auch ungespeichert): vollständige Seite als HTML-Text für ein sandbox-iframe (srcdoc)."""
    c = ctx(req)
    need(c, "automation.read")
    d = body_json(raw, 100_000)
    with _tenant(c["org_id"]) as cur:
        base = {"name": "Preview", "consent_text": {"en": "I agree to receive emails."}, "text_version": "preview"}
        v = _form_input(cur, {**base, **{k: x for k, x in d.items() if k != "lang"}}, partial=False)
        cur.execute("SELECT * FROM ccm.public_org(%s)", (c["org_id"],))
        o = cur.fetchone() or {}
    f = {"form_id": "00000000-0000-0000-0000-000000000000", "org_id": c["org_id"], "org_display_name": o.get("display_name") or "",
         "primary_color": o.get("primary_color"), "has_logo": o.get("has_logo"), "legal_name": o.get("legal_name"),
         "legal_address": o.get("legal_address"), "fields": json.loads(v.get("fields") or '{"first_name":"optional"}'),
         "consent_text": json.loads(v["consent_text"]), "text_version": v["text_version"], "texts": json.loads(v.get("texts") or "{}"),
         "default_locale": v.get("default_locale") or "en", "allowed_origins": []}
    lang = d.get("lang") if d.get("lang") in _avail_langs(f) else _avail_langs(f)[0]
    page = _page(f, lang, _t(f, lang, "title"), _form_html(f, lang, {}, {}, None, "preview", "#"))
    return {"lang": lang, "languages": _avail_langs(f), "html": page.body.decode()}


# ================================================================= Automationen
TEMPLATES = {
    "welcome": {"trigger_type": "contact_added_to_group", "classification": "regular", "trigger_config": {"group_id": None},
                "name": {"en": "Welcome", "de": "Willkommen", "vi": "Chào mừng"},
                "steps": [{"type": "send_email",
                           "subject": "Welcome, {{first_name}}!",
                           "body_html": "<p>Hello {{first_name}},</p><p>welcome to {{org_name}}. We are glad you are here.</p>",
                           "locale_variants": {
                               "de": {"subject": "Willkommen, {{first_name}}!",
                                      "body_html": "<p>Hallo {{first_name}},</p><p>willkommen bei {{org_name}}. Schön, dass Sie da sind.</p>"},
                               "vi": {"subject": "Chào mừng {{first_name}}!",
                                      "body_html": "<p>Xin chào {{first_name}},</p><p>chào mừng bạn đến với {{org_name}}.</p>"}}},
                          {"type": "end"}]},
    "birthday": {"trigger_type": "birthday", "classification": "regular", "trigger_config": {"send_hour": 9},
                 "name": {"en": "Birthday greetings", "de": "Geburtstagsgruß", "vi": "Chúc mừng sinh nhật"},
                 "steps": [{"type": "send_email",
                            "subject": "Happy birthday, {{first_name}}!",
                            "body_html": "<p>Dear {{first_name}},</p><p>all of us at {{org_name}} wish you a happy birthday!</p>",
                            "locale_variants": {
                                "de": {"subject": "Alles Gute zum Geburtstag, {{first_name}}!",
                                       "body_html": "<p>Liebe/r {{first_name}},</p><p>das ganze Team von {{org_name}} wünscht Ihnen alles Gute zum Geburtstag!</p>"},
                                "vi": {"subject": "Chúc mừng sinh nhật {{first_name}}!",
                                       "body_html": "<p>{{first_name}} thân mến,</p><p>{{org_name}} chúc bạn sinh nhật vui vẻ!</p>"}}},
                           {"type": "end"}]},
    "reminder": {"trigger_type": "scheduled_for_contact", "classification": "regular", "trigger_config": {},
                 "name": {"en": "Reminder", "de": "Erinnerung", "vi": "Nhắc nhở"},
                 "steps": [{"type": "send_email",
                            "subject": "Reminder: {{ctx.title}}",
                            "body_html": "<p>Hello {{first_name}},</p><p>this is a friendly reminder: {{ctx.title}} on {{ctx.date}}.</p>",
                            "locale_variants": {
                                "de": {"subject": "Erinnerung: {{ctx.title}}",
                                       "body_html": "<p>Hallo {{first_name}},</p><p>eine kurze Erinnerung: {{ctx.title}} am {{ctx.date}}.</p>"},
                                "vi": {"subject": "Nhắc nhở: {{ctx.title}}",
                                       "body_html": "<p>Xin chào {{first_name}},</p><p>xin nhắc bạn: {{ctx.title}} vào {{ctx.date}}.</p>"}}},
                           {"type": "end"}]},
}


def _custom_fields_available(cur) -> bool:
    cur.execute("""SELECT 1 FROM pg_catalog.pg_attribute WHERE attrelid = 'ccm.contacts'::regclass AND attname = 'custom'
                    AND NOT attisdropped""")
    return cur.fetchone() is not None


def _content(st: dict, idx: int, errs: dict, prefix: str) -> dict:
    out = {}
    try:
        s = C.safe_header(str(st.get("subject") or ""), 250)
        if not s:
            raise ValueError
        out["subject"] = s
    except ValueError:
        errs[f"{prefix}subject"] = "invalid"
    b = st.get("body_html")
    if b is not None and (not isinstance(b, str) or len(b) > 200_000):
        errs[f"{prefix}body_html"] = "invalid"
    else:
        out["body_html"] = C.clean_html(b or "")
    return out


def _steps(cur, steps) -> list[dict]:
    if not isinstance(steps, list) or len(steps) > MAX_STEPS:
        raise Fail(422, "invalid", {"fields": {"steps": f"max_{MAX_STEPS}"}})
    errs: dict = {}
    out = []
    groups: list[str] = []
    for i, st in enumerate(steps):
        p = f"steps.{i}."
        if not isinstance(st, dict) or st.get("type") not in STEP_TYPES:
            errs[f"{p}type"] = "invalid"
            continue
        typ = st["type"]
        o: dict = {"type": typ}
        if typ == "send_email":
            o.update(_content(st, i, errs, p))
            lv = st.get("locale_variants") or {}
            if not isinstance(lv, dict) or any(k not in LOCALES or not isinstance(v, dict) for k, v in lv.items()):
                errs[f"{p}locale_variants"] = "invalid"
            else:
                clean = {}
                for k, v in lv.items():
                    if not (v.get("subject") or v.get("body_html")):
                        continue
                    sub = _content({"subject": v.get("subject") or o.get("subject", ""), "body_html": v.get("body_html")}, i, errs,
                                   f"{p}locale_variants.{k}.")
                    clean[k] = {x: y for x, y in sub.items() if y}
                o["locale_variants"] = clean
            if "label" in st and _text(st["label"], 80) is not None:
                o["label"] = st["label"].strip()
        elif typ == "wait":
            dur, until = st.get("duration"), st.get("until")
            if isinstance(dur, dict):
                try:
                    dd, hh, mm = (int(dur.get(x) or 0) for x in ("days", "hours", "minutes"))
                except (TypeError, ValueError):
                    dd, hh, mm = -1, 0, 0
                if not (0 <= dd <= 365 and 0 <= hh <= 23 and 0 <= mm <= 59) or dd + hh + mm == 0:
                    errs[f"{p}duration"] = "invalid"
                o["duration"] = {"days": dd, "hours": hh, "minutes": mm}
            elif isinstance(until, dict):
                wd, tm = until.get("weekdays") or [], str(until.get("time") or "")
                if not isinstance(wd, list) or any(not isinstance(x, int) or not 1 <= x <= 7 for x in wd) \
                        or not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", tm):
                    errs[f"{p}until"] = "invalid"
                o["until"] = {"weekdays": sorted(set(wd)) if isinstance(wd, list) else [], "time": tm}
            else:
                errs[f"{p}duration"] = "required"
        elif typ == "condition":
            ch = st.get("check") or {}
            kind = ch.get("kind") if isinstance(ch, dict) else None
            if kind == "consent_granted":
                o["check"] = {"kind": kind}
            elif kind == "in_group":
                gid = _uuid(ch.get("group_id"), f"{p}check.group_id")
                groups.append(gid)
                o["check"] = {"kind": kind, "group_id": str(gid)}
            elif kind == "field_equals":
                fld = str(ch.get("field") or "")
                ok = fld in COND_FIELDS or (fld.startswith("custom.") and KEY_RE.match(fld[7:]))
                val = _text(ch.get("value") if ch.get("value") is not None else "", 200)
                if not ok or val is None:
                    errs[f"{p}check"] = "invalid"
                o["check"] = {"kind": kind, "field": fld, "value": val or ""}
            else:
                errs[f"{p}check"] = "invalid"
            of = st.get("on_false", "end")
            if of == "end":
                o["on_false"] = "end"
            elif isinstance(of, dict) and isinstance(of.get("goto"), int) and i < of["goto"] <= len(steps):
                o["on_false"] = {"goto": of["goto"]}
            else:
                errs[f"{p}on_false"] = "invalid"
        elif typ in ("add_to_group", "remove_from_group"):
            gid = _uuid(st.get("group_id"), f"{p}group_id")
            groups.append(gid)
            o["group_id"] = str(gid)
        out.append(o)
    if groups and not _groups_exist(cur, list(dict.fromkeys(groups))):
        errs["steps"] = "group_not_found"
    if errs:
        raise Fail(422, "invalid", {"fields": errs})
    return out


def _trigger(cur, typ, cfg) -> dict:
    if typ not in TRIGGERS:
        raise Fail(422, "invalid", {"fields": {"trigger_type": "invalid"}})
    cfg = cfg or {}
    if not isinstance(cfg, dict):
        raise Fail(422, "invalid", {"fields": {"trigger_config": "invalid"}})
    out: dict = {}

    def hour():
        h = cfg.get("send_hour", 9)
        if not isinstance(h, int) or isinstance(h, bool) or not 0 <= h <= 23:
            raise Fail(422, "invalid", {"fields": {"trigger_config.send_hour": "invalid"}})
        return h
    if typ == "contact_added_to_group":
        gid = _uuid(cfg.get("group_id"), "trigger_config.group_id")
        if not _groups_exist(cur, [gid]):
            raise Fail(422, "invalid", {"fields": {"trigger_config.group_id": "group_not_found"}})
        out["group_id"] = str(gid)
    elif typ == "birthday":
        out["send_hour"] = hour()
    elif typ == "date_field":
        if not _custom_fields_available(cur):
            raise Fail(422, "invalid", {"fields": {"trigger_type": "custom_fields_not_available"}})
        fld = str(cfg.get("field") or "")
        off = cfg.get("offset_days", 0)
        if not KEY_RE.match(fld) or not isinstance(off, int) or isinstance(off, bool) or not -365 <= off <= 365:
            raise Fail(422, "invalid", {"fields": {"trigger_config": "invalid"}})
        out.update({"field": fld, "offset_days": off, "send_hour": hour()})
    return out


def _owner_check(cur, org_id: str, user_id: str, classification: str):
    cur.execute("SELECT ccm.automation_owner_problem(%s,%s,%s) AS p", (org_id, user_id, classification))
    p = cur.fetchone()["p"]
    if p:
        raise Fail(422, "owner_not_permitted", {"reason": p})


def _sender_check(cur, sid):
    if sid is None:
        return None
    sid = _uuid(sid, "sender_id")
    cur.execute("SELECT 1 FROM ccm.sender_identities WHERE sender_id = %s AND domain_status = 'verified'", (sid,))
    if not cur.fetchone():
        raise Fail(422, "invalid", {"fields": {"sender_id": "not_found"}})
    return sid


def _auto_input(cur, c: dict, d: dict, cur_row: dict | None) -> dict:
    out = {}
    errs = {}
    if "name" in d or cur_row is None:
        v = _text(d.get("name"), 120, 1)
        if v is None:
            errs["name"] = "invalid"
        out["name"] = v
    if "description" in d:
        v = _text(d.get("description") or "", 500)
        if v is None:
            errs["description"] = "invalid"
        out["description"] = v or None
    if "classification" in d or cur_row is None:
        if d.get("classification") not in ("regular", "marketing"):
            errs["classification"] = "invalid"
        out["classification"] = d.get("classification")
    if errs:
        raise Fail(422, "invalid", {"fields": errs})
    if "trigger_type" in d or "trigger_config" in d or cur_row is None:
        typ = d.get("trigger_type", (cur_row or {}).get("trigger_type"))
        out["trigger_type"] = typ
        out["trigger_config"] = json.dumps(_trigger(cur, typ, d.get("trigger_config", (cur_row or {}).get("trigger_config"))))
    if "steps" in d or cur_row is None:
        out["steps"] = json.dumps(_steps(cur, d.get("steps") or []))
    if "sender_id" in d:
        out["sender_id"] = _sender_check(cur, d.get("sender_id"))
    owner = d.get("owner_user_id", (cur_row or {}).get("owner_user_id") or c["user_id"])
    owner = _uuid(owner, "owner_user_id")
    if "owner_user_id" in d or cur_row is None or "classification" in d:
        _owner_check(cur, c["org_id"], owner, out.get("classification") or cur_row["classification"])
        out["owner_user_id"] = owner
    return out


def _auto_out(cur, org_id: str, a: dict, stats: bool = True) -> dict:
    d = dict(a)
    d["owner_user_id"] = str(a["owner_user_id"])
    d["created_by"] = str(a["created_by"])
    cur.execute("SELECT ccm.automation_owner_problem(%s,%s,%s) AS p", (org_id, a["owner_user_id"], a["classification"]))
    d["owner_problem"] = cur.fetchone()["p"]
    if stats:
        cur.execute("SELECT ccm.automation_stats(%s,%s) AS s", (org_id, a["automation_id"]))
        d["stats"] = cur.fetchone()["s"]
    return d


def _load_auto(cur, aid, lock: bool = False) -> dict:
    cur.execute(f"SELECT {AUTO_COLS} FROM ccm.automations WHERE automation_id = %s{' FOR UPDATE' if lock else ''}", (aid,))
    a = cur.fetchone()
    if not a:
        raise Fail(404, "not_found")
    return a


@router.get("/api/automations/features")
def automations_features(req: Request):
    c = ctx(req)
    need(c, "automation.read")
    with _tenant(c["org_id"]) as cur:
        cur.execute("SELECT ccm.org_feature(%s,'automation') AS f", (c["org_id"],))
        feat = cur.fetchone()["f"]
        cur.execute("SELECT o.*, (to_jsonb(o)->>'timezone') AS tz FROM ccm.orgs o WHERE org_id = %s", (c["org_id"],))
        o = cur.fetchone()
        custom = _custom_fields_available(cur)
    return {"enabled": bool(feat), "reason": None if feat else "plan_feature_missing",
            "marketing_enabled": o["marketing_enabled"], "sending_mode": o["sending_mode"], "timezone": o["tz"] or "Asia/Ho_Chi_Minh",
            "max_steps": MAX_STEPS, "locales": list(LOCALES),
            "triggers": [{"type": t, "available": t != "date_field" or custom} for t in TRIGGERS],
            "step_types": list(STEP_TYPES), "placeholders": list(C.PLACEHOLDERS), "context_placeholder": "{{ctx.<key>}}",
            "condition_fields": list(COND_FIELDS) + (["custom.<key>"] if custom else []),
            "can_write": "automation.write" in c["permissions"], "can_manage_forms": "forms.write" in c["permissions"]}


@router.get("/api/automations/templates")
def automations_templates(req: Request):
    c = ctx(req)
    need(c, "automation.read")
    return {"items": [{"key": k, **v} for k, v in TEMPLATES.items()]}


@router.get("/api/automations")
def automations_list(req: Request, status: str = "", limit: int = 50, cursor: str | None = None):
    c = ctx(req)
    need(c, "automation.read")
    where, args = ["TRUE"], []
    if status:
        sts = [s for s in status.split(",") if s]
        if any(s not in ("draft", "active", "paused") for s in sts):
            raise Fail(422, "invalid", {"fields": {"status": "invalid"}})
        where.append("status = ANY(%s)"); args.append(sts)
    cur_ = dec_cursor(cursor)
    if cur_:
        where.append("(updated_at, automation_id) < (%s, %s::uuid)"); args += list(cur_)
    n = lim(limit)
    with _tenant(c["org_id"]) as cur:
        cur.execute(f"SELECT {AUTO_COLS} FROM ccm.automations WHERE {' AND '.join(where)} ORDER BY updated_at DESC, automation_id DESC LIMIT %s",
                    args + [n + 1])
        rows = cur.fetchall()
        more = len(rows) > n
        rows = rows[:n]
        items = [_auto_out(cur, c["org_id"], r) for r in rows]
    return {"items": items, "next_cursor": enc_cursor(rows[-1]["updated_at"], rows[-1]["automation_id"]) if more else None}


@router.post("/api/automations", status_code=201)
def automations_create(req: Request, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "automation.write")
    d = body_json(raw)
    with _tenant(c["org_id"]) as cur:
        cur.execute("SELECT count(*) AS n FROM ccm.automations")
        if cur.fetchone()["n"] >= 100:
            raise Fail(409, "limit_reached", {"kind": "automations", "limit": 100})
        v = _auto_input(cur, c, d, None)
        cols = ["org_id", "created_by"] + list(v)
        cur.execute(f"INSERT INTO ccm.automations({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))}) RETURNING {AUTO_COLS}",
                    [c["org_id"], c["user_id"]] + list(v.values()))
        a = cur.fetchone()
        audit(cur, c, "automation.created", "automation", str(a["automation_id"]),
              {"trigger": a["trigger_type"], "classification": a["classification"], "steps": len(a["steps"])}, req)
        return _auto_out(cur, c["org_id"], a)


@router.get("/api/automations/{automation_id}")
def automations_get(req: Request, automation_id: uuid.UUID):
    c = ctx(req)
    need(c, "automation.read")
    with _tenant(c["org_id"]) as cur:
        return _auto_out(cur, c["org_id"], _load_auto(cur, automation_id))


@router.patch("/api/automations/{automation_id}")
def automations_patch(req: Request, automation_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    """Nur im Status draft oder paused (laufende Automation zuerst pausieren). Optional `version` gegen gleichzeitige Änderungen."""
    c = ctx(req)
    need(c, "automation.write")
    d = body_json(raw)
    with _tenant(c["org_id"]) as cur:
        a = _load_auto(cur, automation_id, lock=True)
        if a["status"] == "active":
            raise Fail(409, "automation_active")
        if "version" in d and d["version"] != a["version"]:
            raise Fail(409, "version_conflict")
        v = _auto_input(cur, c, {k: x for k, x in d.items() if k != "version"}, a)
        if v:
            sets = ", ".join(f"{k} = %s" for k in v)
            cur.execute(f"UPDATE ccm.automations SET {sets}, version = version + 1, updated_at = now() WHERE automation_id = %s",
                        list(v.values()) + [automation_id])
            audit(cur, c, "automation.updated", "automation", str(automation_id), {"fields": sorted(v)}, req)
        return _auto_out(cur, c["org_id"], _load_auto(cur, automation_id))


@router.delete("/api/automations/{automation_id}", status_code=204)
def automations_delete(req: Request, automation_id: uuid.UUID):
    c = ctx(req)
    need(c, "automation.write")
    with _tenant(c["org_id"]) as cur:
        a = _load_auto(cur, automation_id, lock=True)
        if a["status"] == "active":
            raise Fail(409, "automation_active")
        cur.execute("DELETE FROM ccm.automations WHERE automation_id = %s", (automation_id,))
        audit(cur, c, "automation.deleted", "automation", str(automation_id), None, req)
    return Response(status_code=204)


def _status(req: Request, automation_id, action: str):
    c = ctx(req)
    need(c, "automation.write")
    with _tenant(c["org_id"]) as cur:
        cur.execute("SELECT ccm.automation_set_status(%s,%s,%s,%s) AS r", (c["org_id"], c["user_id"], automation_id, action))
        cur.fetchone()
        return _auto_out(cur, c["org_id"], _load_auto(cur, automation_id))


@router.post("/api/automations/{automation_id}/activate")
def automations_activate(req: Request, automation_id: uuid.UUID):
    return _status(req, automation_id, "activate")


@router.post("/api/automations/{automation_id}/pause")
def automations_pause(req: Request, automation_id: uuid.UUID):
    return _status(req, automation_id, "pause")


@router.get("/api/automations/{automation_id}/stats")
def automations_stats(req: Request, automation_id: uuid.UUID):
    c = ctx(req)
    need(c, "automation.read")
    with _tenant(c["org_id"]) as cur:
        cur.execute("SELECT ccm.automation_stats(%s,%s) AS s", (c["org_id"], automation_id))
        return cur.fetchone()["s"]


@router.get("/api/automations/{automation_id}/runs")
def automations_runs(req: Request, automation_id: uuid.UUID, status: str = "", limit: int = 50, cursor: str | None = None):
    c = ctx(req)
    need(c, "automation.read")
    where, args = ["r.automation_id = %s"], [automation_id]
    if status:
        sts = [s for s in status.split(",") if s]
        if any(s not in RUN_STATUSES for s in sts):
            raise Fail(422, "invalid", {"fields": {"status": "invalid"}})
        where.append("r.status = ANY(%s)"); args.append(sts)
    cur_ = dec_cursor(cursor)
    if cur_:
        where.append("(r.enrolled_at, r.run_id) < (%s, %s::uuid)"); args += list(cur_)
    n = lim(limit)
    with _tenant(c["org_id"]) as cur:
        _load_auto(cur, automation_id)
        cur.execute(f"""SELECT r.run_id, r.contact_id, k.email, nullif(btrim(concat_ws(' ', k.first_name, k.last_name)), '') AS name,
                               r.instance_key, r.status, r.step_index, r.next_at, r.attempt, r.last_reason, r.context, r.history,
                               r.enrolled_at, r.updated_at, r.finished_at
                          FROM ccm.automation_runs r LEFT JOIN ccm.contacts k ON k.contact_id = r.contact_id
                         WHERE {' AND '.join(where)} ORDER BY r.enrolled_at DESC, r.run_id DESC LIMIT %s""", args + [n + 1])
        rows = cur.fetchall()
    more = len(rows) > n
    rows = rows[:n]
    return {"items": rows, "next_cursor": enc_cursor(rows[-1]["enrolled_at"], rows[-1]["run_id"]) if more else None}


@router.post("/api/automations/{automation_id}/runs/{run_id}/cancel")
def automations_run_cancel(req: Request, automation_id: uuid.UUID, run_id: uuid.UUID):
    c = ctx(req)
    need(c, "automation.write")
    with _tenant(c["org_id"]) as cur:
        cur.execute("SELECT 1 FROM ccm.automation_runs WHERE run_id = %s AND automation_id = %s", (run_id, automation_id))
        if not cur.fetchone():
            raise Fail(404, "not_found")
        cur.execute("SELECT ccm.automation_cancel_run(%s,%s,%s) AS r", (c["org_id"], c["user_id"], run_id))
        return cur.fetchone()["r"]


@router.post("/api/automations/{automation_id}/enroll")
def automations_enroll(req: Request, automation_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    """Manuelles Einschreiben (Auslöser 'manual'). Gleicher Schlüssel (Standard: heutiges Datum) schreibt niemanden doppelt ein."""
    c = ctx(req)
    need(c, "automation.write")
    d = body_json(raw)
    ids = d.get("contact_ids")
    if not isinstance(ids, list) or not 1 <= len(ids) <= 1000:
        raise Fail(422, "invalid", {"fields": {"contact_ids": "1_to_1000_ids"}})
    ids = list(dict.fromkeys(_uuid(x, "contact_ids") for x in ids))
    key = d.get("key")
    if key is not None and (not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,60}", key)):
        raise Fail(422, "invalid", {"fields": {"key": "invalid"}})
    with _tenant(c["org_id"]) as cur:
        cur.execute("SELECT ccm.automation_enrol_manual(%s,%s,%s,%s::uuid[],%s) AS r", (c["org_id"], c["user_id"], automation_id, ids, key))
        return cur.fetchone()["r"]


@router.post("/api/automations/{automation_id}/test", status_code=202)
def automations_test(req: Request, automation_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    """Testversand eines Versandschritts an eine freigegebene Testadresse der Organisation (ccm.test_recipients).
    regular: Nachricht (Unterhaltung, Betreff „[Test] …“) über ccm.enqueue_message im Namen der aufrufenden Person;
    marketing: Test-Kampagne über ccm.campaign_test_send (Abmeldelink, Impressum wie im echten Versand)."""
    c = ctx(req)
    need(c, "automation.write")
    d = body_json(raw)
    email = str(d.get("email") or "").strip().lower()
    if not C.valid_email(email):
        raise Fail(422, "invalid", {"fields": {"email": "invalid"}})
    LIMIT.check(f"autotest:{c['user_id']}", 20, 3600)
    org = c["org_id"]
    with _tenant(org) as cur:
        a = _load_auto(cur, automation_id)
        sends = [(i, s) for i, s in enumerate(a["steps"]) if s.get("type") == "send_email"]
        idx = d.get("step_index")
        pick = [x for x in sends if x[0] == idx] if idx is not None else sends[:1]
        if not pick:
            raise Fail(422, "invalid", {"fields": {"step_index": "no_send_step"}})
        i, st = pick[0]
        cur.execute("SELECT 1 FROM ccm.test_recipients WHERE email_norm = %s", (email,))
        if not cur.fetchone():
            raise Fail(422, "send_blocked", {"blockers": [{"code": "recipient_not_allowed_in_test_mode", "count": 1}]})
        cur.execute("SELECT * FROM ccm.contacts WHERE email_norm = %s", (email,))
        k = cur.fetchone() or {}
        cur.execute("SELECT display_name, default_locale FROM ccm.orgs WHERE org_id = %s", (org,))
        o = cur.fetchone()
        loc = (k.get("locale") or "")[:2].lower()
        loc = loc if loc in LOCALES else o["default_locale"]
        v = (st.get("locale_variants") or {}).get(loc) or {}
        subj, body = v.get("subject") or st["subject"], v.get("body_html") or st.get("body_html") or ""
        ctxv = lambda s: re.sub(r"\{\{ctx\.([a-z][a-z0-9_]{0,39})\}\}", lambda m: f"[{m.group(1)}]", s)   # noqa: E731
        subj, body = ctxv(subj), ctxv(body)
        if a["classification"] == "regular":
            need(c, "messages.send")
            vals = C.values_for({**k, "email": k.get("email") or email} if k else {"first_name": "Test", "email": email}, o["display_name"])
            try:
                subject = C.safe_header("[Test] " + C.fill(subj, vals, escape=False), 250)
            except ValueError:
                subject = "[Test]"
            cur.execute("""INSERT INTO ccm.messages(org_id, created_by, mode, classification, subject, body_html, to_addrs, automation_id)
                           VALUES (%s,%s,'conversation','regular',%s,%s,%s,%s) RETURNING message_id""",
                        (org, c["user_id"], subject, C.fill(body, vals, escape=True), json.dumps([{"email": email}]), automation_id))
            mid = cur.fetchone()["message_id"]
            fp = fingerprint(str(mid), 1, 1, "regular", ["automation_test"])
            cur.execute("SELECT ccm.enqueue_message(%s,%s,%s,%s,1,1,'regular',%s,%s) AS r",
                        (org, c["user_id"], mid, uuid.uuid4(), fp, ip_prefix(client_ip(req))))
            cur.fetchone()
            audit(cur, c, "automation.test_sent", "automation", str(automation_id), {"step": i, "message_id": str(mid)}, req)
            return {"queued": 1, "step_index": i, "message_id": mid, "campaign_id": None}
        need(c, "campaigns.write")
        cur.execute("""INSERT INTO ccm.campaigns(org_id, name, subject, body_html, locale_variants, sender_id, created_by, automation_id)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s) RETURNING campaign_id""",
                    (org, ("Test: " + a["name"])[:120], subj[:250], body,
                     json.dumps({lk: {x: ctxv(y) for x, y in lv.items()} for lk, lv in (st.get("locale_variants") or {}).items()}),
                     a["sender_id"], c["user_id"], automation_id))
        cid = cur.fetchone()["campaign_id"]
        cur.execute("SELECT ccm.campaign_test_send(%s,%s,%s,%s,%s) AS r", (org, c["user_id"], cid, [email], ip_prefix(client_ip(req))))
        r = cur.fetchone()["r"]
        audit(cur, c, "automation.test_sent", "automation", str(automation_id), {"step": i, "campaign_id": str(cid)}, req)
        return {"queued": r.get("queued", 0), "step_index": i, "message_id": None, "campaign_id": cid}


