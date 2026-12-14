"""Worker-Modul Kampagnen: geplante Kampagnen zum Termin starten (Einwilligung/Sperrliste/Limits werden dann ausgewertet),
Statistik-Zwischenspeicher, Abschluss. Außerdem der Aufbau einer Newsletter-Mail (von worker.build_payload für kind 'campaign'
aufgerufen): Platzhalter, Sprachfassung, Vorschauzeile, sichtbarer Abmeldelink, Impressum, List-Unsubscribe (One-Click).
Öffnungs-/Klickmessung nur als Opt-in (ccm/tracking.py, Strang Öffnungen/Klicks); Abmeldelink und Textfassung nie gemessen."""
from __future__ import annotations

import html
import json
import os

from . import content as C
from . import db, unsub
from .security import unseal

PUBLIC_URL = os.environ.get("CCM_PUBLIC_URL", "https://ccmail.beryh.com").rstrip("/")
LOCALES = ("en", "de", "vi")
# Fußzeile je Sprache: (Grund, Linktext)
FOOTER = {
    "en": ("You receive this newsletter from {org} because you agreed to receive it.", "Unsubscribe"),
    "de": ("Sie erhalten diesen Newsletter von {org}, weil Sie dem Empfang zugestimmt haben.", "Abmelden"),
    "vi": ("Bạn nhận được bản tin này từ {org} vì bạn đã đồng ý nhận.", "Hủy đăng ký"),
}
TEST_PREFIX = "[Test] "


def log(event: str, **kw):
    print(json.dumps({"svc": "ccm-worker", "mod": "campaigns", "event": event, **kw}, default=str), flush=True)


def _fmt(name: str | None, email: str) -> str:
    n = (name or "").replace('"', "").replace("<", "").replace(">", "").replace("\r", "").replace("\n", "").strip()
    return f'"{n}" <{email}>' if n else email


def pick_locale(contact_locale: str | None, org_locale: str | None) -> str:
    loc = (contact_locale or "").strip().lower()[:2]
    if loc in LOCALES:
        return loc
    return org_locale if org_locale in LOCALES else "en"


def legal_contact(org: dict) -> str:
    """Rechtsvorgabe T5 (Dekret 91/2020 Art. 19): Absenderangaben vor dem Abmeldebereich – für Organisationen mit country VN
    oder gesetztem legal_phone; sonst leer (bestehende Fußzeilen bleiben unverändert)."""
    if not (org.get("legal_phone") or org.get("country") == "VN"):
        return ""
    parts = (org.get("legal_name"), org.get("legal_address"), org.get("legal_phone"), org.get("legal_email"), org.get("legal_website"))
    return " · ".join(" ".join(str(x).split()) for x in parts if x)


def render(org: dict, camp: dict, contact: dict, locale: str, unsub_url: str, logo_url: str | None, test: bool = False,
           track=None) -> dict:
    """Eine Quelle für Vorschau (API) und Versand (Worker). -> {subject, preheader, html, text}
    track: tracking.Tracker oder None. Links werden vor dem Einsetzen der Platzhalter umgeschrieben (personalisierte Links
    bleiben unverändert), das Zählpixel folgt dem Inhalt; Fußzeile mit Abmeldelink und Textfassung bleiben ohne Messung."""
    v = (camp.get("locale_variants") or {}).get(locale) or {}
    subject = v.get("subject") or camp["subject"]
    preheader = v.get("preheader") or camp["preheader"]
    body = v.get("body_html") or camp["body_html"]
    vals = C.values_for(contact, org["display_name"])
    subject = C.fill(subject, vals, escape=False)
    preheader = C.fill(preheader or "", vals, escape=False)
    tracked = (C.fill(track.body(body), vals, escape=True) + track.pixel()) if track is not None else None
    body = C.fill(body, vals, escape=True)
    why, link = FOOTER.get(locale, FOOTER["en"])
    e = html.escape
    pre = (f'<span style="display:none!important;visibility:hidden;opacity:0;color:transparent;height:0;width:0;max-height:0;'
           f'max-width:0;overflow:hidden;mso-hide:all;font-size:1px;line-height:1px">{e(preheader)}</span>') if preheader else ""
    legal_line = legal_contact(org)
    foot = (f'<hr style="border:0;border-top:1px solid #e3e7ee;margin:24px 0 12px">'
            + (f'<p style="font-size:12px;line-height:1.5;color:#6b7385;margin:0 0 6px">{e(legal_line)}</p>' if legal_line else "")
            + f'<p style="font-size:12px;line-height:1.5;color:#6b7385;margin:0">{e(why.format(org=org["display_name"]))} '
            f'<a href="{e(unsub_url)}" style="color:#6b7385;text-decoration:underline">{e(link)}</a></p>')
    out_html = C.layout(org, pre + (tracked if tracked is not None else body) + foot, logo_url)
    text = (C.html_to_text(body) + (f"\n\n{legal_line}" if legal_line else "") + f"\n\n{why.format(org=org['display_name'])}\n{link}: {unsub_url}"
            + C.text_footer(org))
    return {"subject": (TEST_PREFIX if test else "") + subject, "preheader": preheader, "html": out_html, "text": text}


def build_campaign_payload(cur, job: dict) -> tuple[dict, str]:
    """Mail eines Kampagnenjobs im Mandantenkontext (RLS). -> (payload, api_key). LookupError = endgültig nicht senden."""
    cur.execute("SELECT campaign_id, is_test, recipient_norm, contact_id FROM ccm.send_jobs WHERE job_id = %s", (job["job_id"],))
    sj = cur.fetchone()
    if not sj or not sj["campaign_id"]:
        raise LookupError("campaign_missing")
    cur.execute("SELECT * FROM ccm.campaigns WHERE campaign_id = %s", (sj["campaign_id"],))
    camp = cur.fetchone()
    cur.execute("SELECT o.*, (o.logo_png IS NOT NULL) AS has_logo FROM ccm.orgs o WHERE org_id = %s", (job["org_id"],))
    o = cur.fetchone()
    if not camp or not o:
        raise LookupError("campaign_missing")
    if not sj["is_test"] and not o["marketing_enabled"]:
        raise LookupError("marketing_locked")
    if not (o["legal_name"] or "").strip() or not (o["legal_address"] or "").strip():
        raise LookupError("legal_info_missing")      # Impressum ist Pflicht
    cur.execute("SELECT ccm.marketing_rules(%s) AS r", (job["org_id"],))
    rules = cur.fetchone()["r"]
    if rules["legal_phone_required"] and not rules["legal_phone_set"] and not sj["is_test"]:
        raise LookupError("legal_info_missing")      # T5: Telefon ist für VN-Organisationen Pflicht
    cur.execute("""SELECT * FROM ccm.sender_identities WHERE domain_status = 'verified' AND api_key_enc IS NOT NULL
                    AND (sender_id = %s OR (%s::uuid IS NULL AND is_default))""", (camp["sender_id"], camp["sender_id"]))
    s = cur.fetchone()
    if not s:
        raise LookupError("sender_missing")
    api_key = unseal(bytes(s["api_key_enc"]), str(s["sender_id"]))
    norm = sj["recipient_norm"]
    k = {}
    if sj["contact_id"]:
        cur.execute("""SELECT email, email_norm, first_name, last_name, salutation, locale, custom, relationship, tags,
                              coalesce(marketing_paused_until > now(), false) AS paused FROM ccm.contacts WHERE contact_id = %s""",
                    (sj["contact_id"],))
        k = cur.fetchone() or {}
        # Adresse des Kontakts seit dem Einreihen geändert: Einwilligung und Sperrliste galten der alten Adresse -> nicht senden
        if k and k["email_norm"] != norm:
            raise LookupError("recipient_changed")
        # Pause aus dem Präferenzcenter (seit dem Einreihen gesetzt): nicht senden (Testversand ausgenommen)
        if k.get("paused") and not sj["is_test"]:
            raise LookupError("recipient_paused")
    # Versand geht immer an recipient_norm; Sperrliste, Einwilligung und Abmeldelink beziehen sich auf genau diese Adresse
    email = k.get("email") or norm
    # Unmittelbar vor dem Versand erneut: Sperrliste und (außer Testversand) Einwilligung
    cur.execute("""SELECT 1 FROM ccm.suppressions WHERE email_hash = ccm.email_hash(%s, %s) AND scope = ANY(%s)""",
                (job["org_id"], norm, ["all"] if sj["is_test"] else ["all", "marketing"]))
    if cur.fetchone():
        raise LookupError("recipient_suppressed")
    # T4: Frequenzgrenze je Empfänger (Werbe-E-Mails in 24 h); überzählige Empfänger werden mit Grund übersprungen
    if not sj["is_test"] and rules.get("frequency_limit"):
        cur.execute("""SELECT count(*) AS n FROM ccm.send_jobs WHERE org_id = %s AND kind = 'campaign' AND NOT is_test
                        AND recipient_norm = %s AND job_id <> %s AND sent_at > now() - make_interval(hours => %s)""",
                    (job["org_id"], norm, job["job_id"], int(rules.get("frequency_window_hours") or 24)))
        if cur.fetchone()["n"] >= int(rules["frequency_limit"]):
            raise LookupError("frequency_limit")
    if not sj["is_test"]:
        cur.execute("""SELECT status FROM ccm.consents WHERE contact_id = %s AND purpose = 'marketing'
                        ORDER BY at DESC, (status = 'withdrawn') DESC LIMIT 1""", (sj["contact_id"],))
        row = cur.fetchone()
        if not row or row["status"] != "granted":
            raise LookupError("consent_withdrawn")
    locale = pick_locale(k.get("locale"), o["default_locale"])
    logo = f"{PUBLIC_URL}/brand/{o['org_id']}/logo.png" if o["has_logo"] else None
    from . import tracking
    tr = None if sj["is_test"] else tracking.for_job(cur, job)        # Testversand wird nie gemessen
    # Kampagnen-Ausbau (w_campaigns_plus): dynamische Inhalte/Bausteine mit Zielgruppe je Empfänger, Umfrage-Links, Präferenzlink
    from . import w_campaigns_plus as plus
    try:
        r = plus.render_plus(o, camp, {**k, "email": email}, locale, unsub.url(o["org_id"], norm, "marketing"), logo,
                             test=sj["is_test"], track=tr,
                             plus=plus.job_context(cur, o["org_id"], job["job_id"], norm, sj["is_test"], sj["contact_id"]))
    except plus.DynError:
        raise LookupError("dynamic_content_invalid") from None
    # T2: Kennzeichnung als Werbung am Betreffanfang ([QC]/[AD]), nur Kampagnen
    pfx = rules.get("subject_prefix")
    if pfx and pfx not in r["subject"]:
        r["subject"] = (TEST_PREFIX + pfx + " " + r["subject"][len(TEST_PREFIX):]) if r["subject"].startswith(TEST_PREFIX) else f"{pfx} {r['subject']}"
    try:
        subject = C.safe_header(r["subject"], 250)
    except ValueError:
        raise LookupError("subject_invalid") from None
    name = " ".join(x for x in ((k.get("first_name") or "").strip(), (k.get("last_name") or "").strip()) if x)
    payload = {"from": _fmt(s["from_name"], s["from_email"]), "to": [_fmt(name, email)], "subject": subject,
               "html": r["html"], "text": r["text"],
               "headers": {"Message-ID": f"<ccm-{job['job_id']}@{s['domain']}>", **unsub.headers(o["org_id"], norm, "marketing")},
               "tags": [{"name": "org", "value": o["org_id"].replace("-", "_")}, {"name": "job", "value": str(job["job_id"])},
                        {"name": "campaign", "value": str(camp["campaign_id"])}]}
    if s["reply_to"]:
        payload["reply_to"] = s["reply_to"]
    return payload, api_key


# ---------------------------------------------------------------- Runden
def start_due_round() -> int:
    """Geplante Kampagnen zum Termin starten (je Kampagne eigene Transaktion)."""
    try:
        with db.system() as cur:
            cur.execute("SELECT campaign_id, org_id FROM ccm.due_campaigns(%s)", (5,))
            due = cur.fetchall()
        for d in due:
            with db.system() as cur:
                cur.execute("SELECT ccm.start_scheduled_campaign(%s) AS r", (d["campaign_id"],))
                r = cur.fetchone()["r"] or {}
            log("campaign_start", campaign=d["campaign_id"], org=d["org_id"], status=r.get("status"), error=r.get("error"),
                recipients=r.get("recipients"))
        return len(due)
    except Exception as e:  # noqa: BLE001 – keine Details (können Adressen enthalten)
        log("campaign_start_error", error=type(e).__name__)
        return 0


def refresh_round() -> int:
    """Statistik-Zwischenspeicher je Kampagne höchstens einmal pro Minute; Abschluss, wenn nichts mehr offen ist."""
    try:
        with db.system() as cur:
            cur.execute("SELECT campaign_id, org_id FROM ccm.campaigns_to_refresh(%s)", (20,))
            todo = cur.fetchall()
        for t in todo:
            with db.system() as cur:
                cur.execute("SELECT ccm.refresh_campaign(%s) AS done", (t["campaign_id"],))
                if cur.fetchone()["done"]:
                    log("campaign_sent", campaign=t["campaign_id"], org=t["org_id"])
        return len(todo)
    except Exception as e:  # noqa: BLE001
        log("campaign_refresh_error", error=type(e).__name__)
        return 0


ROUNDS = [start_due_round, refresh_round]
