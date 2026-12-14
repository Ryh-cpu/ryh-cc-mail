"""Öffnungs-/Klickmessung (Opt-in je Organisation und Kampagne, Standard aus). Entscheidung: docs/ENTSCHEIDUNGEN.md.

Tokens: base64url(Version | Art | IDs | HMAC-SHA256(CCM_TRACK_KEY, "ccm-track:" + Nutzlast)[:16]).
  c = Klick ohne Empfängerbezug (link_id)            C = Klick je Empfänger (link_id, job_id)
  o = Öffnung ohne Empfängerbezug (campaign_id)       O = Öffnung je Empfänger (campaign_id, job_id)
Ein Token mit Art c/o enthält nie einen Job. Ziel-URLs stehen nur in ccm.tracked_links (kein offener Redirect).

Umschreiben (rewrite_html) mit dem HTML-Parser der Standardbibliothek: nur <a href> mit http(s) (mailto nur auf Wunsch);
nie Abmelde-, Bestätigungs- oder Veranstaltungslinks (/u/, /c/, /e/), nie eigene Messlinks, nie Links mit Platzhaltern."""
from __future__ import annotations

import base64
import hashlib
import hmac
import html
import ipaddress
import json
import os
import re
import uuid
from html.parser import HTMLParser
from typing import Callable
from urllib.parse import urlsplit

PUBLIC_URL = os.environ.get("CCM_PUBLIC_URL", "https://ccmail.beryh.com").rstrip("/")
MODES = ("off", "aggregate", "per_recipient")
VERSION = 1
TAG_LEN = 16
_KINDS = {b"c": 1, b"C": 2, b"o": 1, b"O": 2}          # Anzahl UUIDs je Art
_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{30,120}$")
_SKIP_PATHS = ("/u/", "/c/", "/e/", "/t/", "/o/")    # Abmeldung, DOI, Veranstaltung (RSVP), eigene Messung
_SKIP_WORDS = re.compile(r"(?i)(unsubscribe|abmeld|opt-?out|rsvp|huy-dang-ky|list-manage)")
MAX_URL = 2048
MAX_LINKS = 500


def log(event: str, **kw):
    print(json.dumps({"svc": "ccm", "mod": "tracking", "event": event, **kw}, default=str), flush=True)


# ---------------------------------------------------------------- Schlüssel und Tokens
def _key() -> bytes:
    k = os.environ.get("CCM_TRACK_KEY", "")
    if len(k) < 32:
        raise RuntimeError("CCM_TRACK_KEY fehlt")
    return k.encode()


def enabled() -> bool:
    """Ohne Schlüssel wird nie gemessen (Versand läuft unverändert)."""
    return len(os.environ.get("CCM_TRACK_KEY", "")) >= 32


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _tag(payload: bytes) -> bytes:
    return hmac.new(_key(), b"ccm-track:" + payload, hashlib.sha256).digest()[:TAG_LEN]


def make_token(kind: str, *ids) -> str:
    k = kind.encode()
    if k not in _KINDS or len(ids) != _KINDS[k]:
        raise ValueError("token kind")
    payload = bytes([VERSION]) + k + b"".join(uuid.UUID(str(i)).bytes for i in ids)
    return _b64(payload + _tag(payload))


def parse_token(tok: str | None) -> dict | None:
    """Geprüfter Inhalt oder None (falsches Format, falsche Signatur, fehlender Schlüssel)."""
    if not tok or not _TOKEN_RE.match(tok):
        return None
    try:
        raw = _unb64(tok)
    except (ValueError, TypeError):
        return None
    if len(raw) < 2 or raw[0] != VERSION:
        return None
    k = raw[1:2]
    n = _KINDS.get(k)
    if not n or len(raw) != 2 + 16 * n + TAG_LEN:
        return None
    payload, tag = raw[:-TAG_LEN], raw[-TAG_LEN:]
    try:
        if not hmac.compare_digest(tag, _tag(payload)):
            return None
    except RuntimeError:
        return None
    ids = [uuid.UUID(bytes=payload[2 + 16 * i:2 + 16 * (i + 1)]) for i in range(n)]
    if k in (b"c", b"C"):
        return {"kind": "click", "link_id": ids[0], "job_id": ids[1] if n == 2 else None}
    return {"kind": "open", "campaign_id": ids[0], "job_id": ids[1] if n == 2 else None}


def click_url(link_id, job_id=None) -> str:
    tok = make_token("C", link_id, job_id) if job_id else make_token("c", link_id)
    return f"{PUBLIC_URL}/t/{tok}"


def open_url(campaign_id, job_id=None) -> str:
    tok = make_token("O", campaign_id, job_id) if job_id else make_token("o", campaign_id)
    return f"{PUBLIC_URL}/o/{tok}.gif"


def safe_target(url: str | None) -> bool:
    """Weiterleitung nur zu http(s)/mailto ohne Steuerzeichen (zusätzlich zur Prüfung in der Datenbank)."""
    if not url or len(url) > MAX_URL or any(ch.isspace() or ord(ch) < 32 for ch in url) or any(ch in url for ch in '<>"\\'):
        return False
    try:
        p = urlsplit(url)
    except ValueError:
        return False
    if p.scheme.lower() in ("http", "https"):
        return bool(p.netloc)
    return p.scheme.lower() == "mailto" and len(url) > 7


# ---------------------------------------------------------------- Einordnung des Abrufs (nur Klasse wird gespeichert)
_BOT = re.compile(r"(?i)(bot\b|bot/|crawl|spider|slurp|preview|scanner|scan/|curl|wget|python|httpclient|http-client|okhttp|java/|"
                  r"go-http|libwww|headless|phantomjs|barracuda|proofpoint|mimecast|safelinks|symantec|trendmicro|forti|"
                  r"zgrab|nessus|facebookexternalhit|linkcheck|validator)")
_APPLE_NET = ipaddress.ip_network("17.0.0.0/8")


def classify_ua(ua: str | None, ip: str | None = None) -> str:
    """'bot' | 'apple_mpp' | 'other'. IP und User-Agent werden nur hier im Speicher ausgewertet, nie gespeichert."""
    u = (ua or "").strip()
    try:
        if ip and ipaddress.ip_address(ip.strip()) in _APPLE_NET:
            return "apple_mpp"             # Apple Mail Privacy Protection lädt über Apple-Netz vor
    except ValueError:
        pass
    if u == "Mozilla/5.0":
        return "apple_mpp"                 # typischer Vorab-Abruf von Apple MPP (UA ohne Details)
    if not u or len(u) < 8 or _BOT.search(u):
        return "bot"
    return "other"


# ---------------------------------------------------------------- Links umschreiben
class _Anchors(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.found: list[tuple[tuple[int, int], str, list]] = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.found.append((self.getpos(), self.get_starttag_text() or "", attrs))


def _trackable(href: str | None, track_mailto: bool) -> bool:
    if not href:
        return False
    h = href.strip()
    if h != href or not h or len(h) > MAX_URL or "{{" in h or "}}" in h or any(ch.isspace() for ch in h):
        return False
    try:
        p = urlsplit(h)
    except ValueError:
        return False
    scheme = p.scheme.lower()
    if scheme == "mailto":
        return track_mailto and safe_target(h)
    if scheme not in ("http", "https") or not p.netloc or not safe_target(h):
        return False
    own = urlsplit(PUBLIC_URL)
    if p.netloc.lower() == own.netloc.lower() and any(p.path.startswith(x) for x in _SKIP_PATHS):
        return False
    return not _SKIP_WORDS.search(h)


def rewrite_html(html_: str, mode: str, *, register: Callable[[int, str], object], org_id: str | None = None,
                 campaign_id=None, message_id=None, job_id=None, track_mailto: bool = False) -> str:
    """Ersetzt href geeigneter Links durch Messlinks. mode 'off' (oder unbekannt): unverändert zurück.
    register(position, url) -> link_id (oder None = Link nicht umschreiben). Der Job geht nur bei per_recipient in den Token."""
    if mode not in ("aggregate", "per_recipient") or not html_:
        return html_
    pj = job_id if mode == "per_recipient" else None
    p = _Anchors()
    try:
        p.feed(html_)
        p.close()
    except Exception:  # noqa: BLE001 – kaputtes HTML: lieber nicht messen als die Mail verändern
        return html_
    starts = [0]
    for i, ch in enumerate(html_):
        if ch == "\n":
            starts.append(i + 1)
    edits: list[tuple[int, int, str]] = []
    pos = 0
    for (line, col), text, attrs in p.found:
        if pos >= MAX_LINKS:
            break
        if line - 1 >= len(starts):
            continue
        off = starts[line - 1] + col
        if not text or html_[off:off + len(text)] != text:
            continue
        hrefs = [v for k, v in attrs if k == "href"]
        if len(hrefs) != 1 or not _trackable(hrefs[0], track_mailto):
            continue
        pos += 1
        try:
            link_id = register(pos, hrefs[0])
        except Exception:  # noqa: BLE001
            link_id = None
        if not link_id:
            continue
        new = click_url(link_id, pj)
        parts = []
        for k, v in attrs:
            if v is None:
                parts.append(f" {k}")
            else:
                parts.append(f' {k}="{html.escape(new if k == "href" else v, quote=True)}"')
        edits.append((off, off + len(text), "<a" + "".join(parts) + ">"))
    out = html_
    for a, b, rep in reversed(edits):
        out = out[:a] + rep + out[b:]
    return out


def pixel_html(campaign_id, job_id=None) -> str:
    return (f'<img src="{html.escape(open_url(campaign_id, job_id))}" width="1" height="1" alt="" '
            f'style="display:block;width:1px;height:1px;border:0;margin:0;padding:0">')


# ---------------------------------------------------------------- Worker: Messung je Job
class Tracker:
    """Wird von worker.build_payload / w_campaigns.render benutzt. body() vor dem Einsetzen der Platzhalter aufrufen."""

    def __init__(self, cur, info: dict, job_id):
        self.cur, self.info, self.job_id = cur, info, job_id
        self.mode = info.get("mode", "off")
        self.opens = bool(info.get("opens")) and bool(info.get("campaign_id"))
        self.mailto = bool(info.get("mailto"))

    def _register(self, position: int, url: str):
        try:
            with self.cur.connection.transaction():          # Sicherungspunkt: Fehler bricht den Versand nicht ab
                self.cur.execute("SELECT ccm.track_link_id(%s,%s,%s,%s,%s) AS id",
                                 (self.info["org_id"], self.info.get("campaign_id"), self.info.get("message_id"), position, url))
                row = self.cur.fetchone()
            return row["id"] if row else None
        except Exception as e:  # noqa: BLE001
            log("link_register_failed", error=type(e).__name__)
            return None

    def body(self, html_: str) -> str:
        return rewrite_html(html_, self.mode, register=self._register, org_id=self.info.get("org_id"),
                            campaign_id=self.info.get("campaign_id"), message_id=self.info.get("message_id"),
                            job_id=self.job_id, track_mailto=self.mailto)

    def pixel(self) -> str:
        # Rechtsvorgabe T1 (docs/legal/MARKETING-PRUEFUNG.md, § 25 TDDDG): Zählpixel nur mit messungsdeckender Einwilligung
        # (Modus per_recipient); im Modus aggregate nur Klickzählung, kein Pixel.
        if not self.opens or self.mode != "per_recipient":
            return ""
        return pixel_html(self.info["campaign_id"], self.job_id if self.mode == "per_recipient" else None)


def for_job(cur, job: dict) -> Tracker | None:
    """Wirksamer Modus des Jobs aus der Datenbank (ccm.tracking_job_mode). None = keine Messung."""
    if not enabled():
        return None
    try:
        with cur.connection.transaction():
            cur.execute("SELECT ccm.tracking_job_mode(%s) AS m", (job["job_id"],))
            row = cur.fetchone()
    except Exception as e:  # noqa: BLE001 – Messung darf den Versand nie verhindern
        log("job_mode_failed", error=type(e).__name__)
        return None
    m = (row or {}).get("m") or {}
    if m.get("mode") not in ("aggregate", "per_recipient"):
        return None
    return Tracker(cur, m, job["job_id"])


# ---------------------------------------------------------------- Abmeldeseite: Widerspruch gegen die Messung
OPTOUT_TEXT = {
    "en": {"q": "{org} measures whether its newsletters are opened and which links are clicked. You can stop this measurement for {email}.",
           "btn": "Stop measuring opens and clicks",
           "done_title": "Measurement stopped",
           "done": "{org} no longer measures opens or clicks for {email}. Links in emails you already received keep working.",
           "already": "Opens and clicks are not measured for {email}.",
           "title": "Opens and clicks"},
    "de": {"q": "{org} misst, ob Newsletter geöffnet und welche Links angeklickt werden. Sie können diese Messung für {email} beenden.",
           "btn": "Messung von Öffnungen und Klicks beenden",
           "done_title": "Messung beendet",
           "done": "{org} misst für {email} keine Öffnungen und Klicks mehr. Links in bereits erhaltenen E-Mails funktionieren weiter.",
           "already": "Für {email} werden keine Öffnungen und Klicks gemessen.",
           "title": "Öffnungen und Klicks"},
    "vi": {"q": "{org} đo lường việc bản tin có được mở hay không và liên kết nào được nhấp. Bạn có thể dừng việc đo lường này cho {email}.",
           "btn": "Dừng đo lường lượt mở và lượt nhấp",
           "done_title": "Đã dừng đo lường",
           "done": "{org} không còn đo lường lượt mở hoặc lượt nhấp đối với {email}. Các liên kết trong email bạn đã nhận vẫn hoạt động.",
           "already": "Lượt mở và lượt nhấp không được đo lường đối với {email}.",
           "title": "Lượt mở và lượt nhấp"},
}


def optout_html(org_id: str, email_norm: str, unsub_path: str, lang: str, org_name: str, masked_email: str) -> str:
    """Zusatz für die Abmeldeseite (Patch r_contacts): Hinweis und Formular, nur wenn die Organisation misst.
    Fehler hier dürfen die Abmeldeseite nie beeinträchtigen -> leerer Text."""
    try:
        from . import db
        with db.system() as cur:
            cur.execute("SELECT ccm.tracking_optout_state(%s,%s) AS s", (org_id, email_norm))
            st = cur.fetchone()["s"]
    except Exception as e:  # noqa: BLE001
        log("optout_state_failed", error=type(e).__name__)
        return ""
    t = OPTOUT_TEXT.get(lang, OPTOUT_TEXT["en"])
    e = html.escape
    v = {"org": org_name, "email": masked_email}
    if st.get("opted_out"):
        return f'<hr><p class="small">{e(t["already"].format(**v))}</p>'
    if not st.get("tracking_on"):
        return ""
    return (f'<hr><p class="small">{e(t["q"].format(**v))}</p>'
            f'<form method="post" action="{e(unsub_path.rstrip("/") + "/no-tracking")}"><input type="hidden" name="lang" value="{e(lang)}">'
            f'<button type="submit">{e(t["btn"])}</button></form>')
