"""System-E-Mails (Einladungen) über die eigene System-Absenderdomain – getrennt vom Kundenversand.

- Absender CCM_SYSTEM_MAIL_FROM (Standard "RyhCC Mail <noreply@system.ccmail.beryh.com>"), eigener Resend-Schlüssel
  CCM_SYSTEM_RESEND_KEY (nur Versandrecht, Domain system.ccmail.beryh.com).
- Läuft NICHT über ccm.messages/Warteschlange: zählt nicht auf Kundenkontingente, wird von Versandsperren, Aufwärmstufen
  und Notbremsen der Organisationen nicht blockiert. Missbrauchsschutz: Ratenbegrenzung beim Einladen (50/h je Person).
- Inhalt: nur Organisationsname, Rolle und Einladungslink; keine Tracking-Pixel, keine Klickmessung.
- Verifizierung, Passwortzurücksetzung und Zwei-Faktor-Mails verschickt die Anmeldung (Zitadel) selbst über dieselbe
  System-Domain (SMTP, deploy/auth/bootstrap.py).
"""
from __future__ import annotations

import html
import os

import httpx

from . import resend

LANGS = ("de", "en", "vi")
_ROLE = {
    "de": {"owner": "Inhaber", "admin": "Administrator", "sender": "Versender", "viewer": "Leser"},
    "en": {"owner": "Owner", "admin": "Admin", "sender": "Sender", "viewer": "Viewer"},
    "vi": {"owner": "Chủ sở hữu", "admin": "Quản trị viên", "sender": "Người gửi", "viewer": "Người xem"},
}
_T = {
    "de": {
        "subject": "Einladung zu {org} in RyhCC Mail",
        "hello": "Hallo,",
        "body": "Sie wurden eingeladen, {org} in RyhCC Mail als {role} beizutreten.",
        "account": "Falls Sie noch kein RyhCC-Mail-Konto haben, erhalten Sie zusätzlich eine E-Mail mit einem Bestätigungscode. "
                   "Damit legen Sie Ihr Passwort fest; danach richten Sie die Zwei-Faktor-Anmeldung ein.",
        "button": "Einladung annehmen",
        "expiry": "Der Link ist 7 Tage gültig und nur einmal verwendbar.",
        "ignore": "Wenn Sie diese Einladung nicht erwartet haben, können Sie diese E-Mail ignorieren.",
    },
    "en": {
        "subject": "Invitation to {org} on RyhCC Mail",
        "hello": "Hello,",
        "body": "You have been invited to join {org} on RyhCC Mail as {role}.",
        "account": "If you do not have a RyhCC Mail account yet, you will also receive an email with a verification code. "
                   "Use it to set your password; afterwards you will set up two-factor sign-in.",
        "button": "Accept invitation",
        "expiry": "The link is valid for 7 days and can be used once.",
        "ignore": "If you did not expect this invitation, you can ignore this email.",
    },
    "vi": {
        "subject": "Lời mời tham gia {org} trên RyhCC Mail",
        "hello": "Xin chào,",
        "body": "Bạn được mời tham gia {org} trên RyhCC Mail với vai trò {role}.",
        "account": "Nếu bạn chưa có tài khoản RyhCC Mail, bạn sẽ nhận thêm một email có mã xác minh. "
                   "Dùng mã đó để đặt mật khẩu; sau đó bạn thiết lập đăng nhập hai lớp.",
        "button": "Chấp nhận lời mời",
        "expiry": "Liên kết có hiệu lực trong 7 ngày và chỉ dùng được một lần.",
        "ignore": "Nếu bạn không mong đợi lời mời này, bạn có thể bỏ qua email này.",
    },
}
PRIMARY = os.environ.get("CCM_BRAND_PRIMARY", "#4F46E5")
_transport: httpx.BaseTransport | None = None      # nur Tests


def configured() -> bool:
    return bool(os.environ.get("CCM_SYSTEM_RESEND_KEY"))


def sender() -> str:
    return os.environ.get("CCM_SYSTEM_MAIL_FROM") or "RyhCC Mail <noreply@system.ccmail.beryh.com>"


def pick_lang(requested: str | None, org_locale: str | None) -> str:
    for x in (requested, org_locale):
        if isinstance(x, str) and x[:2].lower() in LANGS:
            return x[:2].lower()
    return "en"


def invitation_message(lang: str, org_name: str, role: str, link: str) -> dict:
    t = _T[lang]
    role_txt = _ROLE[lang].get(role, role)
    subject = t["subject"].format(org=org_name)
    text = "\n\n".join([t["hello"], t["body"].format(org=org_name, role=role_txt), f"{t['button']}: {link}", t["account"],
                        t["expiry"], t["ignore"], "RyhCC Mail"])
    e = html.escape
    body = (f"<!doctype html><html lang=\"{lang}\"><meta charset=\"utf-8\"><body style=\"margin:0;padding:24px;background:#f6f7f9;"
            f"font-family:Arial,Helvetica,sans-serif;color:#111827\"><table role=\"presentation\" width=\"100%\" style=\"max-width:560px;"
            f"margin:0 auto;background:#ffffff;border-radius:12px;padding:32px\"><tr><td>"
            f"<p style=\"font-size:18px;font-weight:bold;margin:0 0 24px\">RyhCC Mail</p>"
            f"<p>{e(t['hello'])}</p><p>{e(t['body'].format(org=org_name, role=role_txt))}</p>"
            f"<p style=\"margin:28px 0\"><a href=\"{e(link)}\" style=\"background:{e(PRIMARY)};color:#ffffff;padding:12px 20px;"
            f"border-radius:8px;text-decoration:none;display:inline-block\">{e(t['button'])}</a></p>"
            f"<p style=\"font-size:13px;color:#4b5563\">{e(t['account'])}</p>"
            f"<p style=\"font-size:13px;color:#4b5563\">{e(t['expiry'])}<br>{e(t['ignore'])}</p>"
            f"<p style=\"font-size:12px;color:#9ca3af;word-break:break-all\">{e(link)}</p></td></tr></table></body></html>")
    return {"subject": subject, "text": text, "html": body}


def send_invitation(to: str, lang: str, org_name: str, role: str, link: str, idempotency_key: str) -> str:
    """-> 'sent' | 'not_configured' | 'failed'. Wirft nie (Einladung bleibt gültig, Link steht in der Antwort)."""
    key = os.environ.get("CCM_SYSTEM_RESEND_KEY")
    if not key:
        return "not_configured"
    m = invitation_message(lang, org_name, role, link)
    payload = {"from": sender(), "to": [to], "subject": m["subject"], "text": m["text"], "html": m["html"],
               "headers": {"Auto-Submitted": "auto-generated"}, "tags": [{"name": "stream", "value": "system"}]}
    try:
        outcome, _, _ = resend.send(key, payload, idempotency_key, transport=_transport)
    except Exception:  # noqa: BLE001
        return "failed"
    return "sent" if outcome == "sent" else "failed"
