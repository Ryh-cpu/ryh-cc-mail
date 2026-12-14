"""Worker-Modul Veranstaltungen: Erinnerungen planen und beabsichtigte Mails (Einladung, Erinnerung, Absage) über den
bestehenden Weg für reguläre Nachrichten einreihen (ccm.event_process_mailing -> ccm.enqueue_message, Modus individual).
Außerdem die gemeinsame Darstellung (Mailtext, Datumsangaben en/de/vi, ICS) für API-Vorschau und Versand.

Personalisierung: content.fill kennt nur Kontaktfelder. Die veranstaltungsbezogenen Platzhalter ({{event.*}}, {{rsvp.*}})
werden deshalb hier vor dem Einreihen je Eingeladenem eingesetzt; jede Mail ist eine eigene Nachricht mit genau einem
Empfänger. Kontaktplatzhalter ({{first_name}} usw.) setzt wie gewohnt worker.build_payload ein.
Rückmeldetoken: HMAC-SHA256(CCM_UNSUB_KEY, 'ev:v1:<org>:<invitee>:<gen>'), base64url (32 Zeichen); gespeichert nur SHA-256."""
from __future__ import annotations

import base64
import hashlib
import hmac
import html
import json
import os
import re
import time
from datetime import datetime

from . import content as C
from . import db, ics

PUBLIC_URL = os.environ.get("CCM_PUBLIC_URL", "https://ccmail.beryh.com").rstrip("/")
LOCALES = ("en", "de", "vi")
STATUSES = ("invited", "accepted", "declined", "tentative", "waitlist")


def log(event: str, **kw):
    print(json.dumps({"svc": "ccm-worker", "mod": "events", "event": event, **kw}, default=str), flush=True)


# ---------------------------------------------------------------- Token
def _key() -> bytes:
    k = os.environ.get("CCM_UNSUB_KEY", "")
    if len(k) < 32:
        raise RuntimeError("CCM_UNSUB_KEY fehlt")
    return k.encode()


def rsvp_token(org_id: str, invitee_id, gen: int = 1) -> str:
    mac = hmac.new(_key(), f"ev:v1:{org_id}:{invitee_id}:{gen}".encode(), hashlib.sha256).digest()[:24]
    return base64.urlsafe_b64encode(mac).decode().rstrip("=")


def rsvp_token_hash(tok: str) -> bytes:
    return hashlib.sha256(tok.encode()).digest()


def rsvp_url(org_id: str, tok: str, choice: str | None = None) -> str:
    return f"{PUBLIC_URL}/e/{org_id}/{tok}" + (f"?r={choice}" if choice else "")


# ---------------------------------------------------------------- Texte
MONTHS = {
    "en": ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"],
    "de": ["Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August", "September", "Oktober", "November", "Dezember"],
}
WEEKDAYS = {
    "en": ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"],
    "de": ["Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag"],
    "vi": ["Thứ Hai", "Thứ Ba", "Thứ Tư", "Thứ Năm", "Thứ Sáu", "Thứ Bảy", "Chủ Nhật"],
}

T = {
    "en": {
        "inv_subject": "Invitation: {title}", "inv_intro": "You are invited to <strong>{title}</strong>.",
        "rem_subject": "Reminder: {title}", "rem_intro": "This is a reminder for <strong>{title}</strong>.",
        "can_subject": "Cancelled: {title}", "can_intro": "Unfortunately, <strong>{title}</strong> has been cancelled.",
        "reason": "Note from the organiser:", "when": "When", "where": "Where", "online": "Online", "deadline": "Please respond by {d}.",
        "accept": "Accept", "tentative": "Maybe", "decline": "Decline", "respond": "Please let us know if you can attend:",
        "change": "View or change your response", "your_response": "Your response: {s}", "plus": "Additional guests: {n}",
        "s_invited": "no response yet", "s_accepted": "attending", "s_declined": "not attending", "s_tentative": "maybe",
        "s_waitlist": "on the waiting list",
        # Seite
        "lang": "English", "page_title": "Your response", "invalid_title": "Link invalid",
        "invalid": "This link is invalid. Please check that you copied the complete link.",
        "q_status": "Will you attend?", "q_plus": "Additional guests", "q_comment": "Comment (optional)", "submit": "Send response",
        "saved": "Thank you – your response has been saved.", "unchanged": "Your response has not changed.",
        "waitlist": "The event is fully booked. You are on the waiting list; the organiser will contact you if a place becomes available.",
        "closed_deadline": "The response deadline has passed. Please contact the organiser to change your response.",
        "closed_cancelled": "This event has been cancelled.", "ics": "Add to calendar (.ics)",
        "current": "Current response: {s}", "deadline_info": "Responses possible until {d}.",
    },
    "de": {
        "inv_subject": "Einladung: {title}", "inv_intro": "Sie sind herzlich eingeladen zu <strong>{title}</strong>.",
        "rem_subject": "Erinnerung: {title}", "rem_intro": "Wir möchten Sie an <strong>{title}</strong> erinnern.",
        "can_subject": "Abgesagt: {title}", "can_intro": "Leider müssen wir <strong>{title}</strong> absagen.",
        "reason": "Hinweis der Veranstalter:", "when": "Wann", "where": "Wo", "online": "Online", "deadline": "Bitte antworten Sie bis {d}.",
        "accept": "Zusagen", "tentative": "Vielleicht", "decline": "Absagen", "respond": "Bitte geben Sie uns Bescheid, ob Sie kommen:",
        "change": "Antwort ansehen oder ändern", "your_response": "Ihre Antwort: {s}", "plus": "Begleitpersonen: {n}",
        "s_invited": "noch keine Antwort", "s_accepted": "Zusage", "s_declined": "Absage", "s_tentative": "vielleicht",
        "s_waitlist": "auf der Warteliste",
        "lang": "Deutsch", "page_title": "Ihre Rückmeldung", "invalid_title": "Link ungültig",
        "invalid": "Dieser Link ist ungültig. Bitte prüfen Sie, ob Sie den vollständigen Link kopiert haben.",
        "q_status": "Nehmen Sie teil?", "q_plus": "Begleitpersonen", "q_comment": "Kommentar (optional)", "submit": "Antwort senden",
        "saved": "Vielen Dank – Ihre Antwort wurde gespeichert.", "unchanged": "Ihre Antwort ist unverändert.",
        "waitlist": "Die Veranstaltung ist ausgebucht. Sie stehen auf der Warteliste; die Veranstalter melden sich, sobald ein Platz frei wird.",
        "closed_deadline": "Die Rückmeldefrist ist abgelaufen. Für Änderungen wenden Sie sich bitte an die Veranstalter.",
        "closed_cancelled": "Diese Veranstaltung wurde abgesagt.", "ics": "Zum Kalender hinzufügen (.ics)",
        "current": "Aktuelle Antwort: {s}", "deadline_info": "Antworten möglich bis {d}.",
    },
    "vi": {
        "inv_subject": "Thư mời: {title}", "inv_intro": "Trân trọng kính mời bạn tham dự <strong>{title}</strong>.",
        "rem_subject": "Nhắc lịch: {title}", "rem_intro": "Xin nhắc bạn về sự kiện <strong>{title}</strong>.",
        "can_subject": "Đã hủy: {title}", "can_intro": "Rất tiếc, sự kiện <strong>{title}</strong> đã bị hủy.",
        "reason": "Ghi chú của ban tổ chức:", "when": "Thời gian", "where": "Địa điểm", "online": "Trực tuyến",
        "deadline": "Vui lòng phản hồi trước {d}.",
        "accept": "Tham dự", "tentative": "Có thể", "decline": "Từ chối", "respond": "Vui lòng cho chúng tôi biết bạn có tham dự không:",
        "change": "Xem hoặc thay đổi phản hồi", "your_response": "Phản hồi của bạn: {s}", "plus": "Số khách đi cùng: {n}",
        "s_invited": "chưa phản hồi", "s_accepted": "tham dự", "s_declined": "không tham dự", "s_tentative": "có thể",
        "s_waitlist": "trong danh sách chờ",
        "lang": "Tiếng Việt", "page_title": "Phản hồi của bạn", "invalid_title": "Liên kết không hợp lệ",
        "invalid": "Liên kết này không hợp lệ. Vui lòng kiểm tra xem bạn đã sao chép đầy đủ liên kết chưa.",
        "q_status": "Bạn sẽ tham dự chứ?", "q_plus": "Số khách đi cùng", "q_comment": "Ghi chú (không bắt buộc)", "submit": "Gửi phản hồi",
        "saved": "Cảm ơn bạn – phản hồi đã được lưu.", "unchanged": "Phản hồi của bạn không thay đổi.",
        "waitlist": "Sự kiện đã đủ chỗ. Bạn đang ở trong danh sách chờ; ban tổ chức sẽ liên hệ khi có chỗ trống.",
        "closed_deadline": "Đã hết hạn phản hồi. Vui lòng liên hệ ban tổ chức nếu muốn thay đổi.",
        "closed_cancelled": "Sự kiện này đã bị hủy.", "ics": "Thêm vào lịch (.ics)",
        "current": "Phản hồi hiện tại: {s}", "deadline_info": "Có thể phản hồi đến {d}.",
    },
}


def pick_locale(contact_locale: str | None, org_locale: str | None) -> str:
    loc = (contact_locale or "").strip().lower()[:2]
    if loc in LOCALES:
        return loc
    return org_locale if org_locale in LOCALES else "en"


def fmt_date(d: datetime, loc: str) -> str:
    wd = WEEKDAYS.get(loc, WEEKDAYS["en"])[d.weekday()]
    if loc == "de":
        return f"{wd}, {d.day}. {MONTHS['de'][d.month - 1]} {d.year}"
    if loc == "vi":
        return f"{wd}, ngày {d.day} tháng {d.month} năm {d.year}"
    return f"{wd}, {d.day} {MONTHS['en'][d.month - 1]} {d.year}"


def fmt_time(d: datetime, loc: str) -> str:
    return f"{d:%H:%M}" + (" Uhr" if loc == "de" else "")


def fmt_when(start: datetime, end: datetime, tz: str, loc: str) -> str:
    """Lokale (naive) Zeiten in der Zeitzone der Veranstaltung -> lesbarer Zeitraum."""
    tzl = (tz or "UTC").replace("_", " ")
    if start.date() == end.date():
        t = f"{start:%H:%M}–{end:%H:%M}" + (" Uhr" if loc == "de" else "")
        return f"{fmt_date(start, loc)}, {t} ({tzl})"
    return f"{fmt_date(start, loc)}, {fmt_time(start, loc)} – {fmt_date(end, loc)}, {fmt_time(end, loc)} ({tzl})"


def fmt_point(d: datetime, tz: str, loc: str) -> str:
    return f"{fmt_date(d, loc)}, {fmt_time(d, loc)} ({(tz or 'UTC').replace('_', ' ')})"


# ---------------------------------------------------------------- Mail
_EVPH = re.compile(r"(?:\{\{|%7B%7B)\s*(event|rsvp)\.([a-z_]+)\s*(?:\}\}|%7D%7D)", re.I)
BTN = ("display:inline-block;padding:10px 18px;margin:0 8px 8px 0;border-radius:6px;text-decoration:none;"
       "font-weight:600;color:#ffffff;background:{c}")


def event_values(ev: dict, loc: str, tok: str | None, org_id: str) -> dict[str, str]:
    when = fmt_when(ev["starts_local"], ev["ends_local"], ev["timezone"], loc)
    vals = {"event.title": ev["title"], "event.when": when, "event.location": ev.get("location") or "",
            "event.online_url": ev.get("online_url") or ""}
    base = rsvp_url(org_id, tok) if tok else "#"
    vals.update({"rsvp.url": base, "rsvp.accept_url": base + ("?r=accepted" if tok else ""),
                 "rsvp.decline_url": base + ("?r=declined" if tok else ""),
                 "rsvp.tentative_url": base + ("?r=tentative" if tok else "")})
    return vals


def fill_event(text: str, vals: dict[str, str], escape: bool) -> str:
    def rep(m):
        v = vals.get(f"{m.group(1).lower()}.{m.group(2).lower()}", "")
        return html.escape(v) if escape else v
    return _EVPH.sub(rep, text or "")


def render_mail(kind: str, org: dict, ev: dict, inv: dict, loc: str, tok: str | None) -> tuple[str, str]:
    """-> (Betreff, HTML-Text). Eine Quelle für Vorschau (API) und Versand (Worker)."""
    t, e = T[loc], html.escape
    vals = event_values(ev, loc, tok, org["org_id"])
    color = org.get("primary_color") or "#0a7fd6"
    if not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
        color = "#0a7fd6"
    title = e(ev["title"])
    if kind == "invitation":
        custom_subj = (ev.get("invitation_subject") or "").strip()
        subject = fill_event(custom_subj, vals, escape=False) if custom_subj else t["inv_subject"].format(title=ev["title"])
        custom = (ev.get("invitation_html") or "").strip()
        intro = fill_event(custom, vals, escape=True) if custom else f"<p>{t['inv_intro'].format(title=title)}</p>"
    elif kind == "reminder":
        subject, intro = t["rem_subject"].format(title=ev["title"]), f"<p>{t['rem_intro'].format(title=title)}</p>"
    else:
        subject, intro = t["can_subject"].format(title=ev["title"]), f"<p>{t['can_intro'].format(title=title)}</p>"
        if ev.get("cancel_reason"):
            intro += f"<p>{e(t['reason'])} {e(ev['cancel_reason'])}</p>"
    subject = re.sub(r"[\r\n]+", " ", subject)[:250]
    rows = [f"<strong>{e(t['when'])}:</strong> {e(vals['event.when'])}"]
    if ev.get("location"):
        rows.append(f"<strong>{e(t['where'])}:</strong> {e(ev['location'])}")
    if ev.get("online_url") and kind != "cancellation":
        u = e(ev["online_url"])
        rows.append(f'<strong>{e(t["online"])}:</strong> <a href="{u}">{u}</a>')
    body = intro + "<p>" + "<br>".join(rows) + "</p>"
    if kind == "invitation" and ev.get("description_html"):
        body += ev["description_html"]            # beim Speichern bereinigt (nh3)
    if kind == "invitation":
        if ev.get("deadline_local") is not None and ev.get("rsvp_deadline") is not None:
            body += f"<p>{e(t['deadline'].format(d=fmt_point(ev['deadline_local'], ev['timezone'], loc)))}</p>"
        btn = BTN.format(c=color)
        body += (f"<p>{e(t['respond'])}</p><p>"
                 f'<a href="{e(vals["rsvp.accept_url"])}" style="{btn}">{e(t["accept"])}</a>'
                 f'<a href="{e(vals["rsvp.tentative_url"])}" style="{btn}">{e(t["tentative"])}</a>'
                 f'<a href="{e(vals["rsvp.decline_url"])}" style="{btn}">{e(t["decline"])}</a></p>')
    elif kind == "reminder":
        st = t.get(f"s_{inv.get('status') or 'invited'}", "")
        body += f"<p>{e(t['your_response'].format(s=st))}"
        if inv.get("plus_ones"):
            body += f"<br>{e(t['plus'].format(n=inv['plus_ones']))}"
        body += "</p>"
    if kind != "cancellation":
        body += f'<p><a href="{e(vals["rsvp.url"])}">{e(t["change"])}</a></p>'
    return subject, body


def event_ics(ev: dict, org: dict, host: str | None = None) -> bytes:
    h = host or re.sub(r"^https?://", "", PUBLIC_URL).split("/")[0] or "ccmail"
    desc = C.html_to_text(ev.get("description_html") or "")
    return ics.event_ics(uid=f"{ev['event_id']}@{h}", start=ev["starts_at"], end=ev["ends_at"], summary=ev["title"],
                         description=desc, location=ev.get("location") or "", url=ev.get("online_url"),
                         tzid=ev.get("timezone"), organizer_name=org.get("display_name") or "",
                         cancelled=ev.get("status") == "cancelled", sequence=ev.get("version") or 0)


def ics_filename(title: str) -> str:
    base = re.sub(r"[^A-Za-z0-9._-]+", "-", title or "").strip("-.")[:60] or "event"
    return f"{base}.ics"


EVENT_SQL = """SELECT e.*, e.starts_at AT TIME ZONE e.timezone AS starts_local, e.ends_at AT TIME ZONE e.timezone AS ends_local,
                      coalesce(e.rsvp_deadline, e.starts_at) AT TIME ZONE e.timezone AS deadline_local
                 FROM ccm.events e WHERE e.event_id = %s"""


def load_mailing(cur, mailing_id) -> dict | None:
    """Im Mandantenkontext (RLS): alles für Betreff, Text und ICS einer beabsichtigten Mail."""
    cur.execute("SELECT * FROM ccm.event_mailings WHERE mailing_id = %s", (mailing_id,))
    mg = cur.fetchone()
    if not mg:
        return None
    cur.execute(EVENT_SQL, (mg["event_id"],))
    ev = cur.fetchone()
    cur.execute("""SELECT i.*, k.locale AS contact_locale FROM ccm.event_invitees i
                     LEFT JOIN ccm.contacts k ON k.contact_id = i.contact_id WHERE i.invitee_id = %s""", (mg["invitee_id"],))
    inv = cur.fetchone()
    cur.execute("SELECT org_id, display_name, primary_color, default_locale FROM ccm.orgs WHERE org_id = %s", (mg["org_id"],))
    org = cur.fetchone()
    if not ev or not inv or not org:
        return None
    return {"mailing": mg, "event": ev, "invitee": inv, "org": org}


def build_mailing(d: dict) -> tuple[str, str, bytes, str]:
    mg, ev, inv, org = d["mailing"], d["event"], d["invitee"], d["org"]
    loc = pick_locale(inv.get("contact_locale"), org.get("default_locale"))
    tok = rsvp_token(org["org_id"], inv["invitee_id"], inv["token_gen"])
    subject, body = render_mail(mg["kind"], org, ev, inv, loc, tok)
    return subject, body, event_ics(ev, org), ics_filename(ev["title"])


# ---------------------------------------------------------------- Runden
_last_schedule = 0.0


def reminder_round() -> int:
    """Höchstens einmal pro Minute fällige Erinnerungen anlegen (idempotent)."""
    global _last_schedule
    if time.time() - _last_schedule < 60:
        return 0
    _last_schedule = time.time()
    try:
        with db.system() as cur:
            cur.execute("SELECT ccm.event_schedule_reminders() AS n")
            n = cur.fetchone()["n"]
        if n:
            log("reminders_planned", count=n)
        return n
    except Exception as e:  # noqa: BLE001 – keine Details (können Adressen enthalten)
        log("reminder_error", error=type(e).__name__)
        return 0


def process_mailing(mailing_id, org_id: str) -> str:
    with db.tenant(org_id) as cur:
        d = load_mailing(cur, mailing_id)
    if d is None:
        with db.system() as cur:
            cur.execute("SELECT ccm.event_mailing_done(%s,'failed','missing')", (mailing_id,))
        return "failed:missing"
    subject, body, data, fname = build_mailing(d)
    with db.system() as cur:
        cur.execute("SELECT ccm.event_process_mailing(%s,%s,%s,%s,%s) AS r", (mailing_id, subject, body, data, fname))
        return cur.fetchone()["r"]


def mailing_round() -> int:
    try:
        with db.system() as cur:
            cur.execute("SELECT * FROM ccm.event_due_mailings(%s)", (20,))
            due = cur.fetchall()
    except Exception as e:  # noqa: BLE001
        log("mailing_error", error=type(e).__name__)
        return 0
    for m in due:
        try:
            r = process_mailing(m["mailing_id"], m["org_id"])
        except Exception as e:  # noqa: BLE001 – Eintrag bleibt 'pending' (15 min Pause); nach 24 h 'failed'
            r = f"error:{type(e).__name__}"
            try:
                with db.system() as cur:
                    cur.execute("SELECT ccm.event_mailing_done(%s,'pending',%s)", (m["mailing_id"], r[:100]))
            except Exception:  # noqa: BLE001
                pass
        log("mailing", mailing=m["mailing_id"], org=m["org_id"], kind=m["kind"], outcome=r)
    return len(due)


ROUNDS = [reminder_round, mailing_round]
