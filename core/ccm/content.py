"""Inhalte: HTML bereinigen, Platzhalter sicher einsetzen, Textfassung, Mail-Layout je Mandant, Kopfzeilen prüfen.
Der Renderer folgt dem Prinzip aus MemoRyhs (communication/render.ts): eine Quelle für Vorschau und Versand,
Branding und Fußzeile kommen hier aber aus dem Mandanten statt fest verdrahtet."""
from __future__ import annotations

import html
import re

import nh3

ALLOWED_TAGS = {"p", "br", "strong", "b", "em", "i", "u", "s", "h2", "h3", "ul", "ol", "li", "blockquote", "a", "hr", "span"}
ALLOWED_ATTRS = {"a": {"href", "title"}}
PLACEHOLDERS = ("first_name", "last_name", "full_name", "salutation", "email", "org_name")
# {{custom.<key>}}: Werte der benutzerdefinierten Kontaktfelder (Strang Segmente, contacts.custom)
CUSTOM_PREFIX = "custom."
_PH = re.compile(r"\{\{\s*([a-z_]+|custom\.[a-z][a-z0-9_]{1,39})\s*\}\}")
EMAIL = re.compile(r"^[^@\s<>\"',;()\[\]\\]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")
PROMO = re.compile(r"(?i)\b(sale|discount|% off|buy now|limited offer|promo(code|tion)?|coupon|shop now|"
                   r"giảm giá|khuyến mãi|ưu đãi|mua ngay|đặt hàng ngay)\b")


def clean_html(raw: str) -> str:
    return nh3.clean(raw or "", tags=ALLOWED_TAGS, attributes=ALLOWED_ATTRS, url_schemes={"https", "http", "mailto"},
                     link_rel="noopener noreferrer", strip_comments=True)


def valid_email(addr: str) -> bool:
    return bool(addr) and len(addr) <= 254 and bool(EMAIL.match(addr.strip()))


def safe_header(value: str, max_len: int = 250) -> str:
    v = (value or "").strip()
    if "\r" in v or "\n" in v or len(v) > max_len:
        raise ValueError("header")
    return v


def placeholders_used(*texts: str) -> set[str]:
    return {m.group(1) for t in texts for m in _PH.finditer(t or "")}


def is_placeholder(name: str) -> bool:
    """Bekannter Platzhalter: Standardfeld oder custom.<key> (ob das Feld existiert, prüft die Vorschau über missing_values)."""
    return name in PLACEHOLDERS or name.startswith(CUSTOM_PREFIX)


def _custom_text(v) -> str:
    """Feldwert als einzeiliger Text: Liste mit Komma, Ja/Nein als yes/no, Zahlen ohne .0, Zeilenumbrüche entfernt."""
    if isinstance(v, bool):
        s = "yes" if v else "no"
    elif isinstance(v, list):
        s = ", ".join(str(x) for x in v)
    elif isinstance(v, float) and v.is_integer():
        s = str(int(v))
    else:
        s = "" if v is None else str(v)
    return " ".join(s.split())


def values_for(r: dict, org_name: str) -> dict[str, str]:
    first, last = (r.get("first_name") or "").strip(), (r.get("last_name") or "").strip()
    full = " ".join(x for x in (first, last) if x)
    return {"first_name": first, "last_name": last, "full_name": full, "email": r.get("email") or "",
            "salutation": (r.get("salutation") or "").strip() or ("Hello " + first if first else "Hello"),
            "org_name": org_name, **{CUSTOM_PREFIX + k: _custom_text(v) for k, v in (r.get("custom") or {}).items()}}


def fill(text: str, values: dict[str, str], escape: bool = True) -> str:
    def rep(m):
        v = values.get(m.group(1), "")
        return html.escape(v) if escape else v
    return _PH.sub(rep, text or "")


def missing_values(text_fields: list[str], values: dict[str, str]) -> list[str]:
    return sorted(k for k in placeholders_used(*text_fields) if is_placeholder(k) and not values.get(k))


def html_to_text(h: str) -> str:
    t = re.sub(r"(?i)<br\s*/?>", "\n", h)
    t = re.sub(r"(?i)</(p|h2|h3|li|blockquote)>", "\n", t)
    t = re.sub(r"(?i)<li>", "- ", t)
    t = re.sub(r'(?i)<a [^>]*href="([^"]+)"[^>]*>(.*?)</a>', r"\2 (\1)", t)
    t = re.sub(r"<[^>]+>", "", t)
    t = html.unescape(t)
    return re.sub(r"\n{3,}", "\n\n", t).strip()


def layout(org: dict, body_html: str, logo_url: str | None) -> str:
    e = html.escape
    color = org.get("primary_color") or "#0a7fd6"
    footer = " · ".join(e(x) for x in (org.get("legal_name"), org.get("legal_address")) if x)
    extra = e(org.get("footer_text") or "").replace("\n", "<br>")
    logo = (f'<tr><td style="padding:0 0 18px"><img src="{e(logo_url)}" alt="{e(org["display_name"])}" '
            f'style="max-height:56px;max-width:220px;border:0"></td></tr>') if logo_url else ""
    return f"""<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width"></head>
<body style="margin:0;background:#f4f6f9;font-family:Segoe UI,Roboto,Arial,sans-serif;color:#1d2433">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#f4f6f9;padding:24px 10px"><tr><td align="center">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="max-width:600px;background:#ffffff;border-radius:10px;border-top:4px solid {e(color)};padding:24px">
{logo}<tr><td style="font-size:15px;line-height:1.6">{body_html}</td></tr>
</table>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="max-width:600px"><tr><td style="padding:14px 8px;font-size:12px;line-height:1.5;color:#6b7385">
{extra}{'<br>' if extra and footer else ''}{footer}</td></tr></table>
</td></tr></table></body></html>"""


def text_footer(org: dict) -> str:
    parts = [org.get("footer_text") or "", " · ".join(x for x in (org.get("legal_name"), org.get("legal_address")) if x)]
    f = "\n".join(p for p in parts if p)
    return f"\n\n--\n{f}" if f else ""


# ---------------------------------------------------------------- Eingehende Mails
IN_TAGS = ALLOWED_TAGS | {"div", "table", "thead", "tbody", "tr", "td", "th", "img", "h1", "h4", "pre", "code", "small", "font", "center"}
IN_ATTRS = {"a": {"href", "title"}, "img": {"src", "alt", "width", "height"}, "td": {"colspan", "rowspan", "align"},
            "th": {"colspan", "rowspan", "align"}, "table": {"width"}}
_IMG = re.compile(r"<img\b[^>]*>", re.I)
_SUBJ_PREFIX = re.compile(r"^\s*((re|aw|fw|fwd|wg|tr|sv)\s*(\[\d+\])?\s*:\s*)+", re.I)


def clean_inbound_html(raw: str) -> str:
    """Fremdes HTML: ohne Skripte, Styles, Formulare, Ereignisse; Bilder nur https (werden bei der Ausgabe blockiert)."""
    return nh3.clean(raw or "", tags=IN_TAGS, attributes=IN_ATTRS, url_schemes={"https", "mailto"},
                     link_rel="noopener noreferrer nofollow", strip_comments=True)


def block_images(h: str) -> tuple[str, int]:
    n = len(_IMG.findall(h or ""))
    return _IMG.sub('<span class="ccm-img-blocked">[image]</span>', h or ""), n


def subject_key(s: str) -> str:
    return re.sub(r"\s+", " ", _SUBJ_PREFIX.sub("", s or "")).strip().lower()[:250]


def reply_subject(s: str) -> str:
    base = _SUBJ_PREFIX.sub("", s or "").strip()
    return ("Re: " + base)[:250]


def snippet(text: str, n: int = 200) -> str:
    return re.sub(r"\s+", " ", text or "").strip()[:n]


def parse_addr(v: str) -> tuple[str | None, str]:
    """'Name <a@b>' -> (Name, a@b)"""
    v = (v or "").strip()
    m = re.match(r'^\s*"?([^"<]*?)"?\s*<([^>]+)>\s*$', v)
    if m:
        return (m.group(1).strip() or None), m.group(2).strip().lower()
    return None, v.lower()


_MSGID = re.compile(r"<[^<>\s\r\n]{1,490}>")


def msgids(v: str | None) -> list[str]:
    """Nur gültige Message-IDs (<…>), ohne Zeilenumbrüche – für In-Reply-To/References."""
    return _MSGID.findall(v or "")
