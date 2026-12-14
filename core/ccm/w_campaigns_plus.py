"""Worker-Modul Kampagnen-Ausbau (Migration 140). Enthält außerdem die Bausteine, die API (r_campaigns_plus) und
Newsletter-Aufbau (w_campaigns.render, Patch docs/patches/cplus-w_campaigns.patch) gemeinsam nutzen:

- clean_newsletter(): HTML-Bereinigung für Newsletter (nh3 wie content.clean_html, aber mit Tabellen-Layout, Bildern nur https
  und eingeschränktem Inline-CSS) und ein Bericht, was entfernt wurde.
- Dynamische Inhalte: {{#if feld=wert}}…{{else}}…{{/if}} – serverseitig je Empfänger, ohne Code-Ausführung, Schachtelung ≤ 3.
- Umfrage-Links: im Inhalt als {PUBLIC_URL}/p/v/{poll_id}/{n}; beim Versand je Empfänger als /p/{token} (HMAC).
- Präferenzcenter-Link (Fußzeile): /pc/{org}/{ref}/{token} mit dem Abmelde-Token (ccm.unsub).
- Runden: A/B-Tests (Gewinner, Rest) und Folgeversand.
Keine Inhalte oder Adressen in Logs."""
from __future__ import annotations

import base64
import hashlib
import hmac
import html
import json
import os
import re
import uuid
from collections import Counter
from html.parser import HTMLParser

import nh3

from . import content as C
from . import db, unsub

PUBLIC_URL = os.environ.get("CCM_PUBLIC_URL", "https://ccmail.beryh.com").rstrip("/")
LOCALES = ("en", "de", "vi")


def log(event: str, **kw):
    print(json.dumps({"svc": "ccm-worker", "mod": "campaigns_plus", "event": event, **kw}, default=str), flush=True)


# ================================================================= HTML-Bereinigung für Newsletter
NL_TAGS = C.ALLOWED_TAGS | {"div", "table", "thead", "tbody", "tfoot", "tr", "td", "th", "caption", "col", "colgroup", "img", "h1",
                            "h4", "center", "small", "sup", "sub", "pre", "code", "font"}
_GENERIC_ATTRS = {"style", "align", "dir", "lang", "title"}
NL_ATTRS = {"*": _GENERIC_ATTRS,
            "a": {"href", "title"},
            "img": {"src", "alt", "width", "height"},
            "table": {"width", "cellpadding", "cellspacing", "border", "bgcolor", "role"},
            "td": {"width", "height", "colspan", "rowspan", "valign", "bgcolor"},
            "th": {"width", "height", "colspan", "rowspan", "valign", "bgcolor"},
            "tr": {"valign", "bgcolor"}, "col": {"span", "width"}, "colgroup": {"span", "width"},
            "font": {"color", "face", "size"}}
# Inhalt wird mit entfernt (nicht nur das Tag)
DROP_WITH_CONTENT = {"script", "style", "title", "head", "noscript", "template", "iframe", "object", "embed", "svg", "math", "select",
                     "textarea", "button"}
SAFE_CSS = {"color", "background-color", "font-family", "font-size", "font-weight", "font-style", "line-height", "letter-spacing",
            "text-align", "text-decoration", "text-transform", "vertical-align", "white-space", "width", "max-width", "min-width",
            "height", "max-height", "padding", "padding-top", "padding-right", "padding-bottom", "padding-left", "margin",
            "margin-top", "margin-right", "margin-bottom", "margin-left", "border", "border-top", "border-right", "border-bottom",
            "border-left", "border-color", "border-style", "border-width", "border-radius", "border-collapse", "border-spacing",
            "display", "table-layout", "word-break", "overflow-wrap", "list-style-type", "mso-line-height-rule"}
_CSS_BAD_VALUE = re.compile(r"(?i)(url\s*\(|expression\s*\(|javascript:|vbscript:|@import|behavior\s*:|-moz-binding|\\|/\*|<|>)")
_CSS_DISPLAY_OK = {"block", "inline", "inline-block", "none", "table", "table-cell", "table-row", "list-item"}
MAX_IMPORT = 500 * 1024
MAX_BODY = 200_000


def media_prefix(org_id: str | None = None) -> str:
    return f"{PUBLIC_URL}/m/{org_id}/" if org_id else f"{PUBLIC_URL}/m/"


def _style(value: str, removed: Counter | None = None) -> str:
    """Nur erlaubte CSS-Eigenschaften mit unverdächtigen Werten (keine url(), expression(), Escapes, Kommentare)."""
    out = []
    for decl in (value or "").split(";"):
        if ":" not in decl:
            continue
        prop, _, val = decl.partition(":")
        prop, val = prop.strip().lower(), val.strip()
        ok = (prop in SAFE_CSS and val and len(val) <= 200 and not _CSS_BAD_VALUE.search(val)
              and (prop != "display" or val.lower() in _CSS_DISPLAY_OK))
        if ok:
            out.append(f"{prop}:{val}")
        elif removed is not None and prop:
            removed[prop[:40]] += 1
    return ";".join(out)


def _attr_filter(tag: str, attr: str, value: str):
    if attr == "style":
        v = _style(value)
        return v or None
    if tag == "img" and attr == "src":
        v = (value or "").strip()
        return v if v.lower().startswith("https://") and len(v) <= 2048 and not any(ch.isspace() for ch in v) else None
    if attr in ("width", "height") and not re.fullmatch(r"\d{1,4}%?", (value or "").strip()):
        return None
    return value


class _Scan(HTMLParser):
    """Vorab-Durchlauf für den Bericht (was entfernt wird); die eigentliche Bereinigung macht nh3."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tags: Counter = Counter()
        self.attrs: Counter = Counter()
        self.css: Counter = Counter()
        self.images: list[str] = []
        self.blocked_images: list[str] = []
        self.comments = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("html", "body", "meta", "link", "base"):
            if tag in ("link", "base", "meta"):
                self.tags[tag] += 1
            return
        if tag not in NL_TAGS:
            self.tags[tag] += 1
            return
        allowed = NL_ATTRS.get(tag, set()) | _GENERIC_ATTRS
        for k, v in attrs:
            k = k.lower()
            if k.startswith("on"):
                self.attrs["on*"] += 1
            elif k not in allowed:
                self.attrs[k[:40]] += 1
            elif k == "style":
                _style(v or "", self.css)
        if tag == "img":
            src = (dict(attrs).get("src") or "").strip()
            if src.lower().startswith("https://"):
                self.images.append(src[:2048])
            else:
                self.blocked_images.append(src[:200])

    def handle_comment(self, data):
        self.comments += 1


def _body_part(raw: str) -> str:
    m = re.search(r"(?is)<body\b[^>]*>(.*)</body\s*>", raw)
    return m.group(1) if m else raw


def clean_newsletter(raw: str) -> str:
    return nh3.clean(raw or "", tags=NL_TAGS, clean_content_tags=DROP_WITH_CONTENT, attributes=NL_ATTRS,
                     attribute_filter=_attr_filter, url_schemes={"https", "http", "mailto"}, link_rel="noopener noreferrer",
                     strip_comments=True)


def import_html(raw: str, org_id: str | None = None) -> dict:
    """HTML-Import: bereinigen, Bericht und Warnungen. -> {html, warnings, report}. ValueError('too_large'|'too_long')."""
    if len((raw or "").encode("utf-8", "replace")) > MAX_IMPORT:
        raise ValueError("too_large")
    src = _body_part(raw or "")
    scan = _Scan()
    try:
        scan.feed(raw or "")
        scan.close()
    except Exception:  # noqa: BLE001 – Bericht ist Hilfe, Bereinigung erfolgt trotzdem
        pass
    out = clean_newsletter(src)
    if len(out) > MAX_BODY:
        raise ValueError("too_long")
    own = media_prefix(org_id) if org_id else media_prefix()
    external = sorted({u for u in scan.images if not u.startswith(own)})
    warnings = []
    t = scan.tags
    if t.get("script"):
        warnings.append("scripts_removed")
    if t.get("style"):
        warnings.append("style_blocks_removed")          # nur Inline-CSS bleibt erhalten
    if any(t.get(x) for x in ("form", "input", "button", "select", "textarea")):
        warnings.append("forms_removed")
    if any(t.get(x) for x in ("iframe", "object", "embed", "video", "audio")):
        warnings.append("embeds_removed")
    if scan.attrs.get("on*"):
        warnings.append("event_handlers_removed")
    if scan.css:
        warnings.append("css_properties_removed")
    if scan.blocked_images:
        warnings.append("insecure_images_removed")
    if external:
        warnings.append("external_images")
    if scan.comments:
        warnings.append("comments_removed")
    if not C.html_to_text(out).strip():
        warnings.append("empty_after_cleaning")
    return {"html": out, "warnings": warnings,
            "report": {"removed_tags": dict(t.most_common(30)), "removed_attributes": dict(scan.attrs.most_common(30)),
                       "removed_css_properties": dict(scan.css.most_common(30)), "external_images": external[:200],
                       "blocked_images": scan.blocked_images[:50], "own_media_images": len(scan.images) - len(external),
                       "comments_removed": scan.comments, "input_bytes": len((raw or "").encode()), "output_bytes": len(out.encode())}}


# ================================================================= Dynamische Inhalte
class DynError(ValueError):
    pass


MAX_NESTING = 3
_DTAG = re.compile(r"\{\{\s*(#if\s+[^{}]{1,200}?|else|/if)\s*\}\}")
_COND = re.compile(r"^(!?)\s*(locale|relationship|tags|group|segment|custom\.[a-z][a-z0-9_]{1,39})\s*(?:(!=|=|~)\s*(.{0,200}))?$")
_VALUE = re.compile(r"^[\w .@:+/-]{0,80}$", re.UNICODE)
FIELDS = ("locale", "relationship", "tags", "group", "segment", "custom.<key>")


def _parse_cond(expr: str) -> tuple:
    e = html.unescape(expr).strip()
    m = _COND.match(e)
    if not m:
        raise DynError("condition_invalid")
    neg, field, op, raw = m.group(1) == "!", m.group(2), m.group(3), (m.group(4) or "").strip()
    if op and len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "\"'":
        raw = raw[1:-1]
    values = [v.strip().lower() for v in raw.split(",")] if op else []
    if op and (not values or any(not _VALUE.match(v) for v in values)):
        raise DynError("value_invalid")
    if neg and op:
        raise DynError("condition_invalid")
    return neg, field, op, values


def _parse(text: str):
    """-> Baum: Liste aus str | ('if', cond, then_list, else_list). DynError bei Fehlern."""
    root: list = []
    stack: list[tuple] = []          # (node, current_list)
    cur = root
    pos = 0
    for m in _DTAG.finditer(text):
        cur.append(text[pos:m.start()])
        pos = m.end()
        tok = m.group(1).strip()
        if tok.startswith("#if"):
            if len(stack) >= MAX_NESTING:
                raise DynError("nesting_too_deep")
            node = ["if", _parse_cond(tok[3:]), [], None]
            cur.append(node)
            stack.append((node, cur))
            cur = node[2]
        elif tok == "else":
            if not stack or stack[-1][0][3] is not None:
                raise DynError("unexpected_else")
            stack[-1][0][3] = []
            cur = stack[-1][0][3]
        else:
            if not stack:
                raise DynError("unexpected_endif")
            _, cur = stack.pop()
    cur.append(text[pos:])
    if stack:
        raise DynError("unclosed_if")
    # Reste wie „{{#each}}“, „{{#if ohne Ende“ oder „{{ else“ ohne Abschluss: Syntaxfehler statt stiller Ausgabe
    for piece in _pieces(root):
        if _LEFTOVER.search(piece):
            raise DynError("syntax_invalid")
    return root


_LEFTOVER = re.compile(r"\{\{\s*(#|/|else\b)")


def _pieces(nodes: list):
    for n in nodes:
        if isinstance(n, str):
            yield n
        else:
            yield from _pieces(n[2])
            yield from _pieces(n[3] or [])


def has_dynamic(text: str | None) -> bool:
    return bool(text) and bool(_DTAG.search(text))


def dyn_validate(text: str | None) -> list[str]:
    if not has_dynamic(text) and not re.search(r"\{\{\s*#", text or ""):
        return []
    try:
        _parse(text or "")
    except DynError as e:
        return [str(e)]
    return []


def dyn_context(contact: dict | None, locale: str | None) -> dict:
    k = contact or {}
    custom = k.get("custom") or {}
    return {"locale": (locale or "").lower(), "relationship": (k.get("relationship") or "").lower(),
            "tags": [str(t).strip().lower() for t in (k.get("tags") or [])],
            "group": [str(g).lower() for g in (k.get("groups") or [])],
            "segment": [str(g).lower() for g in (k.get("segments") or [])],
            "custom": {str(a): b for a, b in custom.items()} if isinstance(custom, dict) else {}}


def _field(ctx: dict, field: str):
    if field.startswith("custom."):
        v = ctx["custom"].get(field[7:])
        if isinstance(v, list):
            return [str(x).strip().lower() for x in v]
        if isinstance(v, bool):
            return "yes" if v else ""
        if isinstance(v, float) and v.is_integer():
            v = int(v)
        return "" if v is None else str(v).strip().lower()
    return ctx.get(field)


def _test(cond: tuple, ctx: dict) -> bool:
    neg, field, op, values = cond
    v = _field(ctx, field)
    if not op:
        truthy = bool(v)
        return not truthy if neg else truthy
    if isinstance(v, list):
        hit = any(x in v for x in values) if op in ("=", "!=") else any(any(val in x for x in v) for val in values)
    else:
        s = v or ""
        hit = s in values if op in ("=", "!=") else any(val and val in s for val in values)
    return not hit if op == "!=" else hit


def _render(nodes: list, ctx: dict) -> str:
    out = []
    for n in nodes:
        if isinstance(n, str):
            out.append(n)
        else:
            out.append(_render(n[2] if _test(n[1], ctx) else (n[3] or []), ctx))
    return "".join(out)


def dyn_apply(text: str | None, ctx: dict) -> str:
    """Bedingte Blöcke auswerten. Kontaktdaten werden nie als Vorlage gelesen (Platzhalter folgen danach, escaped)."""
    if not text or not re.search(r"\{\{\s*[#/]|\{\{\s*else\s*\}\}", text):
        return text or ""
    return _render(_parse(text), ctx)


def dyn_body(body: str | None, ctx: dict) -> str:
    """Wie dyn_apply, danach erneut bereinigt: entfernte Teile können kein unausgeglichenes oder unsicheres HTML erzeugen."""
    if not has_dynamic(body) and not re.search(r"\{\{\s*[#/]", body or ""):
        return body or ""
    return clean_newsletter(dyn_apply(body, ctx))


# ================================================================= Umfrage-Links und Präferenzcenter
_POLL_URL = re.compile(re.escape(PUBLIC_URL) + r"/p/v/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})/([0-5])\b")
_POLL_MARK = re.compile(r"\{\{ccmpoll:([0-9a-f-]{36}):([0-5])\}\}")
_PTOK_RE = re.compile(r"^[A-Za-z0-9_-]{30,90}$")
_PKINDS = {b"A": 0, b"R": 1, b"T": 0}          # anonym, je Empfänger (mit Job), Test/Vorschau (zählt nie)


def poll_template_url(poll_id, option: int) -> str:
    return f"{PUBLIC_URL}/p/v/{poll_id}/{int(option)}"


def poll_ids_in(text: str | None) -> set[str]:
    return {m.group(1) for m in _POLL_URL.finditer(text or "")}


def _pkey() -> bytes:
    k = os.environ.get("CCM_UNSUB_KEY", "")
    if len(k) < 32:
        raise RuntimeError("CCM_UNSUB_KEY fehlt")
    return hashlib.sha256(b"ccm-poll-key:" + k.encode()).digest()


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def poll_token(poll_id, option: int, kind: str = "A", job_id=None) -> str:
    k = kind.encode()
    if k not in _PKINDS or (k == b"R") != (job_id is not None) or not 0 <= int(option) <= 5:
        raise ValueError("poll token")
    payload = b"\x01" + k + uuid.UUID(str(poll_id)).bytes + bytes([int(option)]) + (uuid.UUID(str(job_id)).bytes if job_id else b"")
    return _b64(payload + hmac.new(_pkey(), b"ccm-poll:" + payload, hashlib.sha256).digest()[:16])


def parse_poll_token(tok: str | None) -> dict | None:
    if not tok or not _PTOK_RE.match(tok):
        return None
    try:
        raw = base64.urlsafe_b64decode(tok + "=" * (-len(tok) % 4))
    except (ValueError, TypeError):
        return None
    if len(raw) < 2 or raw[0] != 1 or raw[1:2] not in _PKINDS:
        return None
    k = raw[1:2]
    size = 2 + 16 + 1 + 16 * _PKINDS[k] + 16
    if len(raw) != size:
        return None
    payload, tag = raw[:-16], raw[-16:]
    try:
        if not hmac.compare_digest(tag, hmac.new(_pkey(), b"ccm-poll:" + payload, hashlib.sha256).digest()[:16]):
            return None
    except RuntimeError:
        return None
    job = uuid.UUID(bytes=payload[19:35]) if k == b"R" else None
    return {"poll_id": uuid.UUID(bytes=payload[2:18]), "option": payload[18], "kind": k.decode(), "job_id": job}


def mark_polls(body: str) -> str:
    """Umfrage-Links vor der Klickmessung in Marker umwandeln (Marker mit {{ }} werden nie umgeschrieben)."""
    return _POLL_URL.sub(lambda m: "{{ccmpoll:%s:%s}}" % (m.group(1), m.group(2)), body or "")


def finish_polls(text: str, plus: dict | None) -> str:
    """Marker durch Links ersetzen. plus: {"job_id", "per_recipient", "test", "archive"}; ohne plus = Vorschau (zählt nicht)."""
    if "{{ccmpoll:" not in (text or ""):
        return text or ""
    p = plus or {}

    def rep(m):
        if p.get("archive"):
            return "#"
        try:
            if p.get("test") or not p.get("job_id") and not p.get("anonymous"):
                tok = poll_token(m.group(1), int(m.group(2)), "T")
            elif p.get("per_recipient") and p.get("job_id"):
                tok = poll_token(m.group(1), int(m.group(2)), "R", p["job_id"])
            else:
                tok = poll_token(m.group(1), int(m.group(2)), "A")
        except RuntimeError:
            return "#"
        return f"{PUBLIC_URL}/p/{tok}"
    return _POLL_MARK.sub(rep, text)


PREF_LINK = {"en": "Manage preferences", "de": "Einstellungen verwalten", "vi": "Quản lý tùy chọn"}


def pref_url(org_id: str, email_norm: str) -> str:
    return f"{PUBLIC_URL}/pc/{org_id}/{unsub.email_ref(email_norm)}/{unsub.token(org_id, email_norm, 'marketing')}"


def pref_link_html(plus: dict | None, locale: str) -> str:
    if not plus or not plus.get("pref_url"):
        return ""
    return (f' · <a href="{html.escape(plus["pref_url"])}" style="color:#6b7385;text-decoration:underline">'
            f'{html.escape(PREF_LINK.get(locale, PREF_LINK["en"]))}</a>')


def pref_link_text(plus: dict | None, locale: str) -> str:
    if not plus or not plus.get("pref_url"):
        return ""
    return f"\n{PREF_LINK.get(locale, PREF_LINK['en'])}: {plus['pref_url']}"


def with_profile(cur, r: dict) -> dict:
    """Vorschau: Felder für dynamische Inhalte ergänzen (Beziehung, Tags, eigene Felder)."""
    if not r or not r.get("contact_id"):
        return r
    cur.execute("SELECT relationship, tags, custom FROM ccm.contacts WHERE contact_id = %s", (r["contact_id"],))
    k = cur.fetchone() or {}
    return {**r, "relationship": k.get("relationship"), "tags": k.get("tags") or [], "custom": r.get("custom") or k.get("custom") or {},
            **memberships(cur, r["contact_id"])}


def memberships(cur, contact_id) -> dict:
    """Gruppen und Segmente (aktueller Stand von ccm.segment_snapshots) eines Kontakts – für Bausteine mit Zielgruppe."""
    if not contact_id:
        return {"groups": [], "segments": []}
    cur.execute("""SELECT array(SELECT group_id::text FROM ccm.contact_group_members WHERE contact_id = %s) AS g,
                          array(SELECT segment_id::text FROM ccm.segment_snapshots WHERE contact_id = %s) AS s""",
                (contact_id, contact_id))
    row = cur.fetchone() or {}
    return {"groups": row.get("g") or [], "segments": row.get("s") or []}


def job_context(cur, org_id: str, job_id, email_norm: str, is_test: bool, contact_id=None) -> dict:
    """Für build_campaign_payload: Umfrage-Token je Empfänger nur mit Rechtsgrundlage per_recipient; Präferenzlink wenn aktiv."""
    per = False
    pref = None
    if not is_test:
        try:
            with cur.connection.transaction():
                cur.execute("SELECT ccm.tracking_job_mode(%s)->>'mode' AS m", (job_id,))
                per = (cur.fetchone() or {}).get("m") == "per_recipient"
        except Exception as e:  # noqa: BLE001 – ohne Messung: anonyme Umfrage
            log("job_mode_failed", error=type(e).__name__)
        try:
            with cur.connection.transaction():
                cur.execute("""SELECT s.enabled AND coalesce(ccm.org_feature(%s, 'preference_center'), false) AS on_
                                 FROM ccm.preference_settings s WHERE s.org_id = %s""", (org_id, org_id))
                row = cur.fetchone()
            if row and row["on_"]:
                pref = pref_url(org_id, email_norm)
        except Exception as e:  # noqa: BLE001
            log("pref_state_failed", error=type(e).__name__)
    return {"job_id": str(job_id), "per_recipient": per, "test": is_test, "pref_url": pref, "anonymous": True,
            "profile": memberships(cur, contact_id)}


# ================================================================= Aufbau einer Newsletter-Mail mit den Erweiterungen
def prepare_campaign(camp: dict, contact: dict | None, locale: str) -> dict:
    """Sprachfassung wählen, dynamische Inhalte für diesen Empfänger auswerten, Umfrage-Links markieren. DynError bei Syntaxfehler."""
    ctx = dyn_context(contact, locale)
    v = (camp.get("locale_variants") or {}).get(locale) or {}
    c2 = dict(camp)
    c2["subject"] = " ".join(dyn_apply(v.get("subject") or camp["subject"], ctx).split())
    c2["preheader"] = " ".join(dyn_apply(v.get("preheader") or camp.get("preheader") or "", ctx).split())
    c2["body_html"] = mark_polls(dyn_body(v.get("body_html") or camp["body_html"], ctx))
    c2["locale_variants"] = {}
    return c2


def render_plus(org: dict, camp: dict, contact: dict, locale: str, unsub_url: str, logo_url: str | None, test: bool = False,
                track=None, plus: dict | None = None) -> dict:
    """w_campaigns.render mit dynamischen Inhalten, Bausteinen mit Zielgruppe, Umfrage-Links und Präferenzlink.
    Abmeldelink, Impressum und Textfassung kommen unverändert aus render (nicht entfernbar)."""
    from .w_campaigns import render
    p = plus or {}
    who = {**(contact or {}), **(p.get("profile") or {})}
    c2 = prepare_campaign(camp, who, locale)
    r = render(org, c2, contact or {}, locale, unsub_url, logo_url, test=test, track=track)
    r["html"] = finish_polls(r["html"], plus)
    r["text"] = finish_polls(r["text"], plus)
    if p.get("pref_url"):
        anchor = f'href="{html.escape(unsub_url)}"'
        i = r["html"].find(anchor)
        j = r["html"].find("</a>", i) if i >= 0 else -1
        if j >= 0:
            r["html"] = r["html"][:j + 4] + pref_link_html(p, locale) + r["html"][j + 4:]
        k = r["text"].find(unsub_url)
        if k >= 0:
            r["text"] = r["text"][:k + len(unsub_url)] + pref_link_text(p, locale) + r["text"][k + len(unsub_url):]
    return r


# ================================================================= Visueller Editor: Bausteine -> E-Mail-HTML
BLOCK_TYPES = ("heading", "text", "image", "button", "greeting", "divider", "spacer", "columns", "quote", "event", "social", "footer")
SOCIAL = {"facebook": "Facebook", "instagram": "Instagram", "linkedin": "LinkedIn", "x": "X", "youtube": "YouTube", "tiktok": "TikTok",
          "zalo": "Zalo", "website": "Website"}
MAX_BLOCKS = 100
_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


class BlockError(ValueError):
    def __init__(self, path: str, code: str):
        super().__init__(f"{path}:{code}")
        self.path, self.code = path, code


def _https(u, path: str, mailto: bool = False) -> str:
    from urllib.parse import urlsplit
    s = str(u or "").strip()
    if not s or len(s) > 2048 or any(ord(ch) < 33 or ch in "\"'<>\\`" for ch in s):
        raise BlockError(path, "url_invalid")
    if mailto and s.lower().startswith("mailto:"):
        if not C.valid_email(s[7:].split("?", 1)[0]):
            raise BlockError(path, "url_invalid")
        return s
    try:
        p = urlsplit(s)
    except ValueError:
        raise BlockError(path, "url_invalid") from None
    if p.scheme.lower() != "https" or not p.netloc or "@" in p.netloc:
        raise BlockError(path, "https_required")
    return s


def _txt(v, path: str, mx: int, required: bool = False) -> str:
    if v is None:
        v = ""
    if not isinstance(v, str):
        raise BlockError(path, "invalid")
    s = v.replace("\r\n", "\n").strip()
    if len(s) > mx:
        raise BlockError(path, "too_long")
    if required and not s:
        raise BlockError(path, "required")
    if dyn_validate(s):
        raise BlockError(path, "dynamic_content_invalid")
    return s


def validate_blocks(blocks, path: str = "blocks", nested: bool = False) -> list[dict]:
    """Bausteine prüfen und normalisieren (nur bekannte Felder). BlockError(path, code) bei Fehlern."""
    if not isinstance(blocks, list) or len(blocks) > (10 if nested else MAX_BLOCKS):
        raise BlockError(path, "invalid")
    out = []
    for i, b in enumerate(blocks):
        p = f"{path}.{i}"
        if not isinstance(b, dict) or b.get("type") not in BLOCK_TYPES:
            raise BlockError(p + ".type", "invalid")
        t = b["type"]
        if nested and t in ("columns", "footer"):
            raise BlockError(p + ".type", "not_allowed_in_columns")
        n = {"type": t, "align": b.get("align") or "left", "tone": b.get("tone") or "plain"}
        if n["align"] not in ("left", "center"):
            raise BlockError(p + ".align", "invalid")
        if n["tone"] not in ("plain", "soft", "brand"):
            raise BlockError(p + ".tone", "invalid")
        aud = b.get("audience")
        if aud:
            if not isinstance(aud, dict) or len([k for k in ("group_id", "segment_id") if aud.get(k)]) != 1:
                raise BlockError(p + ".audience", "invalid")
            k = "group_id" if aud.get("group_id") else "segment_id"
            if not _UUID.match(str(aud[k]).lower()):
                raise BlockError(p + ".audience", "invalid")
            if nested:
                raise BlockError(p + ".audience", "not_allowed_in_columns")
            n["audience"] = {k: str(aud[k]).lower()}
        if t == "heading":
            n["text"] = _txt(b.get("text"), p + ".text", 200, True)
            n["level"] = b.get("level") if b.get("level") in (1, 2, 3) else 2
        elif t == "text":
            if b.get("html") is not None:
                h = _txt(b.get("html"), p + ".html", 20000)
                n["html"] = C.clean_html(h)
            else:
                n["text"] = _txt(b.get("text"), p + ".text", 5000, True)
        elif t == "image":
            n["src"] = _https(b.get("src"), p + ".src")
            n["alt"] = _txt(b.get("alt"), p + ".alt", 300)
            if b.get("href"):
                n["href"] = _https(b["href"], p + ".href", mailto=True)
            w = b.get("width")
            if w is not None and (not isinstance(w, int) or not 16 <= w <= 600):
                raise BlockError(p + ".width", "invalid")
            n["width"] = w
        elif t == "button":
            n["text"] = _txt(b.get("text"), p + ".text", 80, True)
            n["href"] = _https(b.get("href"), p + ".href", mailto=True)
        elif t == "greeting":
            n["text"] = _txt(b.get("text"), p + ".text", 200) or "{{salutation}},"
        elif t == "spacer":
            h = b.get("height", 24)
            if not isinstance(h, int) or not 4 <= h <= 96:
                raise BlockError(p + ".height", "invalid")
            n["height"] = h
        elif t == "columns":
            cols = b.get("columns")
            if not isinstance(cols, list) or not 2 <= len(cols) <= 3:
                raise BlockError(p + ".columns", "two_or_three_required")
            n["columns"] = [{"blocks": validate_blocks((c or {}).get("blocks") if isinstance(c, dict) else None, f"{p}.columns.{j}.blocks",
                                                       nested=True)} for j, c in enumerate(cols)]
        elif t == "quote":
            n["text"] = _txt(b.get("text"), p + ".text", 1000, True)
            n["author"] = _txt(b.get("author"), p + ".author", 120)
        elif t == "event":
            n["title"] = _txt(b.get("title"), p + ".title", 200, True)
            n["date"] = _txt(b.get("date"), p + ".date", 100)
            n["location"] = _txt(b.get("location"), p + ".location", 200)
            n["description"] = _txt(b.get("description"), p + ".description", 1000)
            if b.get("href"):
                n["href"] = _https(b["href"], p + ".href")
                n["button_text"] = _txt(b.get("button_text"), p + ".button_text", 80) or "Details"
        elif t == "social":
            links = b.get("links")
            if not isinstance(links, list) or not 1 <= len(links) <= 8:
                raise BlockError(p + ".links", "invalid")
            n["links"] = []
            for j, ln in enumerate(links):
                if not isinstance(ln, dict) or ln.get("network") not in SOCIAL:
                    raise BlockError(f"{p}.links.{j}.network", "invalid")
                n["links"].append({"network": ln["network"], "url": _https(ln.get("url"), f"{p}.links.{j}.url")})
        elif t == "footer":
            n["text"] = _txt(b.get("text"), p + ".text", 1000)
        out.append(n)
    return out


def _brand(org: dict) -> str:
    c = (org or {}).get("primary_color") or "#0a7fd6"
    return c if re.fullmatch(r"#[0-9a-fA-F]{6}", c) else "#0a7fd6"


def _para(s: str) -> str:
    return "<br>".join(html.escape(x) for x in s.split("\n"))


def _block_inner(b: dict, brand: str) -> str:
    e = html.escape
    t = b["type"]
    fg = "#ffffff" if b["tone"] == "brand" else "#1d2433"
    if t == "heading":
        size = {1: 26, 2: 21, 3: 18}[b["level"]]
        lv = b["level"]
        return f'<h{lv} style="margin:0;font-size:{size}px;line-height:1.3;color:{fg}">{e(b["text"])}</h{lv}>'
    if t == "text":
        return b["html"] if "html" in b else f'<p style="margin:0;color:{fg}">{_para(b["text"])}</p>'
    if t == "greeting":
        return f'<p style="margin:0;color:{fg}">{e(b["text"])}</p>'
    if t == "image":
        w = b.get("width") or 600
        img = (f'<img src="{e(b["src"])}" alt="{e(b["alt"])}" width="{w}" '
               f'style="display:block;max-width:100%;height:auto;border:0{";margin:0 auto" if b["align"] == "center" else ""}">')
        return f'<a href="{e(b["href"])}">{img}</a>' if b.get("href") else img
    if t == "button":
        bg, col = ("#ffffff", brand) if b["tone"] == "brand" else (brand, "#ffffff")
        return (f'<a href="{e(b["href"])}" style="display:inline-block;padding:12px 22px;background-color:{bg};color:{col};'
                f'border-radius:6px;text-decoration:none;font-weight:600">{e(b["text"])}</a>')
    if t == "divider":
        return f'<hr style="border:0;border-top:1px solid {"#ffffff" if b["tone"] == "brand" else "#e3e7ee"};margin:0">'
    if t == "spacer":
        return f'<div style="height:{b["height"]}px;line-height:{b["height"]}px;font-size:1px">&nbsp;</div>'
    if t == "quote":
        who = f'<br><span style="font-size:13px">– {e(b["author"])}</span>' if b["author"] else ""
        return (f'<blockquote style="margin:0;padding:0 0 0 14px;border-left:3px solid {brand};color:{fg};font-style:italic">'
                f'{_para(b["text"])}{who}</blockquote>')
    if t == "event":
        lines = [f'<p style="margin:0 0 6px;font-size:18px;font-weight:600;color:{fg}">{e(b["title"])}</p>']
        meta = " · ".join(x for x in (b["date"], b["location"]) if x)
        if meta:
            lines.append(f'<p style="margin:0 0 6px;font-size:14px;color:{fg}">{e(meta)}</p>')
        if b["description"]:
            lines.append(f'<p style="margin:0 0 10px;color:{fg}">{_para(b["description"])}</p>')
        if b.get("href"):
            lines.append(_block_inner({"type": "button", "text": b["button_text"], "href": b["href"], "tone": b["tone"]}, brand))
        return "".join(lines)
    if t == "social":
        col = "#ffffff" if b["tone"] == "brand" else brand
        return " · ".join(f'<a href="{e(x["url"])}" style="color:{col};text-decoration:none;font-weight:600">{e(SOCIAL[x["network"]])}</a>'
                          for x in b["links"])
    if t == "footer":
        return f'<p style="margin:0;font-size:12px;color:{"#ffffff" if b["tone"] == "brand" else "#6b7385"}">{_para(b["text"])}</p>' \
            if b["text"] else ""
    if t == "columns":
        w = 100 // len(b["columns"])
        cells = "".join(f'<td width="{w}%" valign="top" style="padding:0 6px">{"".join(_block_html(x, brand) for x in col["blocks"])}</td>'
                        for col in b["columns"])
        return f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse"><tr>{cells}</tr></table>'
    return ""


def _block_html(b: dict, brand: str) -> str:
    bg = {"plain": "", "soft": "background-color:#f4f6f9;", "brand": f"background-color:{brand};color:#ffffff;"}[b["tone"]]
    pad = "0" if b["type"] == "spacer" else ("12px 16px" if b["tone"] != "plain" else "8px 0")
    out = (f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse">'
           f'<tr><td align="{b["align"]}" style="padding:{pad};text-align:{b["align"]};{bg}">{_block_inner(b, brand)}</td></tr></table>')
    aud = b.get("audience")
    if aud:
        # Zielgruppe je Baustein: beim Versand je Empfänger ausgewertet (dynamische Inhalte, Felder group/segment)
        k, v = ("group", aud["group_id"]) if "group_id" in aud else ("segment", aud["segment_id"])
        out = "{{#if %s=%s}}%s{{/if}}" % (k, v, out)
    return out


def render_blocks(blocks: list[dict], org: dict) -> str:
    """Validierte Bausteine -> bereinigtes, e-mail-taugliches HTML (Tabellen, Inline-Stile, Markenfarbe).
    Abmeldelink und Impressum hängt render() beim Versand immer an (nicht entfernbar)."""
    brand = _brand(org)
    out = clean_newsletter("".join(_block_html(b, brand) for b in blocks))
    if len(out) > MAX_BODY:
        raise BlockError("blocks", "too_long")
    return out


# ================================================================= Archiv (Webversion ohne personenbezogene Daten)
NEUTRAL = {"first_name": "", "last_name": "", "full_name": "", "email": "", "salutation": ""}
SALUTATION = {"en": "Hello", "de": "Hallo", "vi": "Xin chào"}


def archive_render(org: dict, camp: dict, locale: str) -> dict:
    """Platzhalter neutral, keine Messung, keine Abmelde-/Umfrage-Links, dynamische Inhalte ohne Empfängerdaten."""
    v = (camp.get("locale_variants") or {}).get(locale) or {}
    subject = v.get("subject") or camp["subject"]
    body = v.get("body_html") or camp["body_html"]
    ctx = dyn_context({}, locale)
    vals = {**NEUTRAL, "salutation": SALUTATION.get(locale, "Hello"), "org_name": org["display_name"]}
    try:
        subject = dyn_apply(subject, ctx)
        body = dyn_body(body, ctx)
    except DynError:
        body = clean_newsletter(re.sub(r"\{\{\s*(#if[^{}]*|else|/if)\s*\}\}", "", body or ""))
    vals_any = _NeutralDict(vals)
    subject = C._PH.sub(lambda m: vals_any[m.group(1)], subject or "")
    body = C._PH.sub(lambda m: html.escape(vals_any[m.group(1)]), finish_polls(mark_polls(body), {"archive": True}))
    return {"subject": " ".join(subject.split()), "html": body}


class _NeutralDict(dict):
    def __missing__(self, key):
        return ""                 # custom.<key> und Unbekanntes: leer


# ================================================================= Runden
def ab_round() -> int:
    """A/B-Tests: Gewinner nach Wartezeit bestimmen, Rest mit dem Gewinner einreihen, Storno an Varianten weitergeben."""
    try:
        with db.system() as cur:
            cur.execute("SELECT campaign_id, org_id FROM ccm.ab_due(%s)", (10,))
            due = cur.fetchall()
        for d in due:
            with db.system() as cur:
                cur.execute("SELECT ccm.ab_process(%s) AS r", (d["campaign_id"],))
                r = cur.fetchone()["r"] or {}
            log("ab_step", campaign=d["campaign_id"], org=d["org_id"], state=r.get("state"), error=r.get("error"),
                remainder=r.get("remainder"))
        return len(due)
    except Exception as e:  # noqa: BLE001
        log("ab_round_error", error=type(e).__name__)
        return 0


def followup_round() -> int:
    try:
        with db.system() as cur:
            cur.execute("SELECT campaign_id, org_id FROM ccm.followup_due(%s)", (10,))
            due = cur.fetchall()
        for d in due:
            with db.system() as cur:
                cur.execute("SELECT ccm.followup_start(%s) AS r", (d["campaign_id"],))
                r = cur.fetchone()["r"] or {}
            log("followup_step", campaign=d["campaign_id"], org=d["org_id"], state=r.get("state"), error=r.get("error"),
                recipients=r.get("recipients"))
        return len(due)
    except Exception as e:  # noqa: BLE001
        log("followup_round_error", error=type(e).__name__)
        return 0


ROUNDS = [ab_round, followup_round]
