"""Worker-Modul Kontakte/Einwilligung: Systemmails (Double-Opt-in-Bestätigung) aus ccm.system_mails versenden, Aufräumen.
Läuft mit der Rolle ccm_worker. Versand nur über die Standard-Absenderidentität des Mandanten, Idempotency-Key 'ccm-sys-<mail_id>'.
Versandmodus: locked -> 'blocked'; internal_only -> nur an ccm.test_recipients, sonst 'blocked'. Gesperrte Adressen -> 'blocked'.
Protokolle ohne Adressen und ohne Inhalte."""
from __future__ import annotations

import base64
import hashlib
import hmac
import html
import json
import os
import time
from datetime import datetime, timedelta, timezone

from . import content as C
from . import db, resend
from .security import unseal

PUBLIC_URL = os.environ.get("CCM_PUBLIC_URL", "https://ccmail.beryh.com").rstrip("/")
LEASE = "3 minutes"
BACKOFF = [60, 300, 900, 1800, 3600, 7200]
LOCALES = ("en", "de", "vi")
DOI_DAYS = 7


def log(event: str, **kw):
    print(json.dumps({"svc": "ccm-worker", "mod": "contacts", "event": event, **kw}, default=str), flush=True)


# ---------------------------------------------------------------- Token (gemeinsam mit r_contacts)
def doi_token(mail_id) -> str:
    """Bestätigungs-Token einer DOI-Mail. Deterministisch je mail_id (gleiche Mail bei Wiederholung -> gleicher Resend-Payload),
    nicht erratbar ohne CCM_UNSUB_KEY. In der DB liegt nur sha256(token)."""
    k = os.environ.get("CCM_UNSUB_KEY", "")
    if len(k) < 32:
        raise RuntimeError("CCM_UNSUB_KEY fehlt")
    mac = hmac.new(k.encode(), f"doi:v1:{mail_id}".encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(mac).decode().rstrip("=")


def doi_token_hash(tok: str) -> bytes:
    return hashlib.sha256(tok.encode()).digest()


def confirm_url(org_id: str, tok: str) -> str:
    return f"{PUBLIC_URL}/c/{org_id}/{tok}"


# ---------------------------------------------------------------- Texte (en/de/vi)
DOI_TEXT = {
    "en": {
        "subject": "Please confirm: emails from {org}",
        "hello": "Hello {name},", "hello_anon": "Hello,",
        "intro": "{org} would like to send you news and information by email (newsletter). We only do this with your consent.",
        "button": "Yes, I want to receive emails",
        "expiry": "This link is valid for {days} days. If you do not confirm, you will not receive newsletters and you do not need to do anything.",
        "withdraw": "You can withdraw your consent at any time using the unsubscribe link in every newsletter.",
        "why": "You are receiving this email because this address was registered with {org}. If you did not expect it, simply ignore it.",
    },
    "de": {
        "subject": "Bitte bestätigen: E-Mails von {org}",
        "hello": "Hallo {name},", "hello_anon": "Hallo,",
        "intro": "{org} möchte Ihnen Neuigkeiten und Informationen per E-Mail (Newsletter) senden. Das tun wir nur mit Ihrer Einwilligung.",
        "button": "Ja, ich möchte E-Mails erhalten",
        "expiry": "Der Link ist {days} Tage gültig. Wenn Sie nicht bestätigen, erhalten Sie keinen Newsletter und müssen nichts weiter tun.",
        "withdraw": "Sie können Ihre Einwilligung jederzeit über den Abmeldelink in jedem Newsletter widerrufen.",
        "why": "Sie erhalten diese E-Mail, weil diese Adresse bei {org} eingetragen wurde. Wenn Sie das nicht erwartet haben, ignorieren Sie sie einfach.",
    },
    "vi": {
        "subject": "Vui lòng xác nhận: nhận email từ {org}",
        "hello": "Xin chào {name},", "hello_anon": "Xin chào,",
        "intro": "{org} muốn gửi cho bạn tin tức và thông tin qua email (bản tin). Chúng tôi chỉ làm điều này khi có sự đồng ý của bạn.",
        "button": "Có, tôi muốn nhận email",
        "expiry": "Liên kết có hiệu lực trong {days} ngày. Nếu bạn không xác nhận, bạn sẽ không nhận được bản tin và không cần làm gì thêm.",
        "withdraw": "Bạn có thể rút lại sự đồng ý bất cứ lúc nào bằng liên kết hủy đăng ký trong mỗi bản tin.",
        "why": "Bạn nhận được email này vì địa chỉ này đã được đăng ký với {org}. Nếu bạn không mong đợi email này, hãy bỏ qua.",
    },
}


def doi_mail(org: dict, locale: str, first_name: str | None, url: str, logo_url: str | None) -> dict:
    """-> {subject, html, text} der Bestätigungsmail (Layout und Fußzeile des Mandanten = Absenderangabe)."""
    t = DOI_TEXT.get(locale) or DOI_TEXT["en"]
    e = html.escape
    org_name = org["display_name"]
    hello = t["hello"].format(name=first_name.strip()) if (first_name or "").strip() else t["hello_anon"]
    color = org.get("primary_color") or "#0a7fd6"
    body = (f"<p>{e(hello)}</p><p>{e(t['intro'].format(org=org_name))}</p>"
            f'<p style="margin:22px 0"><a href="{e(url)}" style="display:inline-block;background:{e(color)};color:#ffffff;'
            f'text-decoration:none;padding:12px 20px;border-radius:6px;font-weight:600">{e(t["button"])}</a></p>'
            f"<p>{e(t['expiry'].format(days=DOI_DAYS))}</p><p>{e(t['withdraw'])}</p>"
            f'<p style="color:#6b7385;font-size:13px">{e(t["why"].format(org=org_name))}</p>')
    text = "\n\n".join([hello, t["intro"].format(org=org_name), f"{t['button']}:\n{url}", t["expiry"].format(days=DOI_DAYS),
                        t["withdraw"], t["why"].format(org=org_name)]) + C.text_footer(org)
    return {"subject": C.safe_header(t["subject"].format(org=org_name.replace("\r", " ").replace("\n", " ")), 250),
            "html": C.layout(org, body, logo_url), "text": text}


def _fmt(name: str | None, email: str) -> str:
    n = (name or "").replace('"', "").replace("<", "").replace(">", "").replace("\r", "").replace("\n", "").strip()
    return f'"{n}" <{email}>' if n else email


# ---------------------------------------------------------------- Aufbau im Mandantenkontext
def build_system_mail(cur, mail: dict) -> tuple[str, dict | None, str | None, str | None]:
    """-> (outcome, payload, api_key, reason). outcome 'send' oder 'blocked'."""
    cur.execute("SELECT * FROM ccm.system_mails WHERE mail_id = %s", (mail["mail_id"],))
    m = cur.fetchone()
    if not m:
        return "blocked", None, None, "missing"
    cur.execute("SELECT o.*, (o.logo_png IS NOT NULL) AS has_logo FROM ccm.orgs o WHERE org_id = %s", (m["org_id"],))
    o = cur.fetchone()
    to = (m["to_email"] or "").strip()
    norm = to.lower()
    if not C.valid_email(to) or norm.endswith("@invalid"):
        return "blocked", None, None, "recipient_invalid"
    if o["sending_mode"] == "locked":
        return "blocked", None, None, "sending_locked"
    if o["sending_mode"] == "internal_only":
        cur.execute("SELECT 1 FROM ccm.test_recipients WHERE email_norm = %s", (norm,))
        if not cur.fetchone():
            return "blocked", None, None, "recipient_not_allowed_in_test_mode"
    # Abmeldesperre gilt nicht für die Bestätigungsanfrage selbst (Wiederanmeldung nur per Double-Opt-in)
    cur.execute("SELECT 1 FROM ccm.suppressions WHERE email_hash = %s AND reason <> 'unsubscribed'",
                (hashlib.sha256(f"{m['org_id']}:{norm}".encode()).digest(),))
    if cur.fetchone():
        return "blocked", None, None, "suppressed"
    if m["kind"] != "doi_confirm":
        return "blocked", None, None, "unknown_kind"
    p = m["payload"] or {}
    tok = doi_token(m["mail_id"])
    cur.execute("SELECT used_at, expires_at > now() AS valid FROM ccm.consent_tokens WHERE token_hash = %s", (doi_token_hash(tok),))
    t = cur.fetchone()
    if not t:
        return "blocked", None, None, "contact_missing"
    if t["used_at"] is not None or not t["valid"]:
        return "blocked", None, None, "token_inactive"
    cur.execute("SELECT first_name FROM ccm.contacts WHERE contact_id = %s", (p.get("contact_id"),))
    k = cur.fetchone()
    if not k:
        return "blocked", None, None, "contact_missing"
    cur.execute("""SELECT * FROM ccm.sender_identities WHERE is_default AND domain_status = 'verified' AND api_key_enc IS NOT NULL""")
    s = cur.fetchone()
    if not s:
        return "blocked", None, None, "no_sender"
    api_key = unseal(bytes(s["api_key_enc"]), str(s["sender_id"]))
    logo = f"{PUBLIC_URL}/brand/{o['org_id']}/logo.png" if o["has_logo"] else None
    mail_ = doi_mail(o, m["locale"], k["first_name"], confirm_url(o["org_id"], tok), logo)
    payload = {"from": _fmt(s["from_name"], s["from_email"]), "to": [to], "subject": mail_["subject"], "html": mail_["html"],
               "text": mail_["text"],
               "tags": [{"name": "org", "value": o["org_id"].replace("-", "_")}, {"name": "sys", "value": str(m["mail_id"])}],
               "headers": {"Message-ID": f"<ccm-sys-{m['mail_id']}@{s['domain']}>"}}
    if s["reply_to"]:
        payload["reply_to"] = s["reply_to"]
    return "send", payload, api_key, None


# ---------------------------------------------------------------- Runden
def system_mail_round() -> int:
    try:
        with db.system() as cur:
            cur.execute("SELECT * FROM ccm.claim_system_mails(%s, %s::interval)", (10, LEASE))
            todo = cur.fetchall()
    except Exception as e:  # noqa: BLE001
        log("claim_error", error=type(e).__name__)
        return 0
    for item in todo:
        outcome, pid, err = "retry", None, None
        try:
            with db.tenant(item["org_id"]) as cur:
                what, payload, key, reason = build_system_mail(cur, item)
            if what == "blocked":
                outcome, err = "blocked", reason
            else:
                outcome, pid, err = resend.send(key, payload, f"ccm-sys-{item['mail_id']}")
        except Exception as e:  # noqa: BLE001 – Mail nicht verlieren, später erneut versuchen
            outcome, err = "retry", f"internal:{type(e).__name__}"
        retry_at = datetime.now(timezone.utc) + timedelta(seconds=BACKOFF[min(item["attempts"] - 1, len(BACKOFF) - 1)])
        try:
            with db.system() as cur:
                cur.execute("SELECT ccm.system_mail_result(%s,%s,%s,%s,%s)", (item["mail_id"], outcome, pid, err, retry_at))
        except Exception as e:  # noqa: BLE001
            log("result_error", mail=item["mail_id"], error=type(e).__name__)
        log("system_mail", mail=item["mail_id"], org=item["org_id"], kind=item["kind"], outcome=outcome, error=err,
            attempt=item["attempts"])
    return len(todo)


_last_cleanup = 0.0


def cleanup_round() -> int:
    global _last_cleanup
    if time.time() - _last_cleanup < 3600:
        return 0
    _last_cleanup = time.time()
    try:
        with db.system() as cur:
            cur.execute("SELECT ccm.contacts_cleanup()")
    except Exception as e:  # noqa: BLE001
        log("cleanup_error", error=type(e).__name__)
    return 0


ROUNDS = [system_mail_round, cleanup_round]
