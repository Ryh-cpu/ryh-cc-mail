"""Strang Webmail-Gateway: Suche (Builder, Operatoren), Sieve (Golden, Escaping-Angriffe), MIME (Antwort/Weiterleitung/References),
Bereinigung, Rechte, Mandantentrennung, 503 ohne Mailserver, Rückgängig/geplanter Versand, Limits, Worker (Versand, Snooze,
Sieve-Abgleich, Abfrage), Quarantäne, Änderungen, Push-Abos, Cache-Header.

ALLE Mailserver-Zugriffe laufen gegen Attrappen (tests/webmail_fake.py: IMAP im Speicher, Submission-Liste, ManageSieve-Liste;
Mailcow über httpx.MockTransport). Diese Tests belegen NICHT, dass echter Dovecot/Postfix/Mailcow so antwortet.
"""
from __future__ import annotations

import base64
import email
import json
import uuid
from datetime import date, datetime, timedelta, timezone
from email import policy
from email.message import EmailMessage

import httpx
import psycopg
import pytest

from ccm import imapgw, searchq
from ccm import webmail_mime as M
from ccm import webmail_sieve as S
from ccm.imapgw import GatewayError

from .conftest import connect
from .test_domains import add_member, as_worker_pool, mailbox, new_domain, verify
from .webmail_fake import FakeServer, _arg

NOW = lambda: datetime.now(timezone.utc)  # noqa: E731


# ===================================================================================================== Hilfen
@pytest.fixture(autouse=True)
def _env(monkeypatch):
    from ccm import app as A
    from ccm import w_webmail
    for k in ("CCM_IMAP_HOST", "CCM_IMAP_MASTER_USER", "CCM_IMAP_MASTER_PASS", "CCM_SIEVE_HOST", "MAILCOW_API_URL",
              "MAILCOW_API_KEY", "CCM_VAPID_PUBLIC_KEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("CCM_MAIL_HOST", "mx1.mail.test")
    monkeypatch.setenv("CCM_MAIL_SPF_INCLUDE", "spf.mail.test")
    monkeypatch.setattr(imapgw, "FACTORY", None)
    monkeypatch.setattr(imapgw, "SUBMITTER", None)
    monkeypatch.setattr(S, "CLIENT", None)
    A.LIMIT.hits.clear()
    for k in w_webmail._state:
        w_webmail._state[k] = 0.0


@pytest.fixture()
def srv(monkeypatch):
    """Mailserver 'konfiguriert' – aber nur die Attrappe im Speicher."""
    s = FakeServer()
    monkeypatch.setattr(imapgw, "FACTORY", s.store)
    monkeypatch.setattr(imapgw, "SUBMITTER", s.submit)
    monkeypatch.setattr(S, "CLIENT", s.sieve_client)
    return s


def rfc(frm: str, to: str, subject: str, text: str = "Hallo", mid: str | None = None, refs: list[str] | None = None,
        html: str | None = None, cc: str | None = None, attach: tuple[str, str, bytes] | None = None, when: datetime | None = None) -> bytes:
    m = EmailMessage()
    m["From"], m["To"], m["Subject"] = frm, to, subject
    if cc:
        m["Cc"] = cc
    m["Message-ID"] = mid or f"<{uuid.uuid4().hex}@ext.test>"
    m["Date"] = email.utils.format_datetime(when or NOW())
    if refs:
        m["References"] = " ".join(refs)
        m["In-Reply-To"] = refs[-1]
    m.set_content(text)
    if html:
        m.add_alternative(html, subtype="html")
    if attach:
        name, ctype, data = attach
        mt, st = ctype.split("/")
        m.add_attachment(data, maintype=mt, subtype=st, filename=name)
    return m.as_bytes(policy=policy.SMTP)


class Env:
    def __init__(self, api, su, o):
        self.su, self.o = su, o
        self.c = api(o)
        self.dom = new_domain(self.c)
        verify(su, self.dom["domain_id"], synced=True)
        self.personal = mailbox(self.c, self.dom["domain_id"], "anna", "personal", o["user"])
        self.shared = mailbox(self.c, self.dom["domain_id"], "office")
        su.execute("UPDATE ccm.mailboxes SET mailcow_synced_at = now(), sync_state = 'synced' WHERE org_id = %s", (o["org"],))
        self.mb = self.personal["mailbox_id"]
        self.addr = self.personal["address"]
        self.domain = self.dom["domain"]

    def url(self, path: str = "", mb: str | None = None) -> str:
        return f"/api/webmail/mailboxes/{mb or self.mb}{path}"


def fid(name: str) -> str:
    return base64.urlsafe_b64encode(name.encode()).decode().rstrip("=")


def msgs(c, e: Env, folder: str = "INBOX", **params):
    r = c.get(e.url(f"/folders/{fid(folder)}/messages"), params=params)
    assert r.status_code == 200, r.text
    return r.json()


def worker(*fns):
    from ccm import w_webmail
    with as_worker_pool():
        return [getattr(w_webmail, f)(force=True) for f in fns]


def due(su, outbox_id):
    su.execute("UPDATE ccm.webmail_outbox SET not_before = now() - interval '1 second' WHERE outbox_id = %s", (outbox_id,))


def outbox(su, outbox_id) -> dict:
    return su.execute("SELECT * FROM ccm.webmail_outbox WHERE outbox_id = %s", (outbox_id,)).fetchone()


def sent_to(srv: FakeServer, addr: str) -> list[tuple[str, list[str], bytes]]:
    return [x for x in srv.sent if x[0] == addr]


# ===================================================================================================== Reine Einheiten
def test_imap_string_and_search_builder_no_injection():
    assert imapgw.imap_string('a"b\\c') == b'"a\\"b\\\\c"'
    assert imapgw.imap_string("Kündigung") == b"{10+}\r\nK\xc3\xbcndigung"
    for bad in ("x\r\nA1 LOGOUT", "x\nDELETE INBOX", "x\x00y"):
        with pytest.raises(GatewayError):
            imapgw.imap_string(bad)
    attack = 'x" OR ALL) UID 1:* ("'
    toks, utf8 = imapgw.build_search({"subject": attack, "from": "anna@kunde.vn", "unread": True, "flagged": False,
                                      "since": date(2026, 1, 2), "keyword": ["$ccm_abcdef12"], "larger": 10})
    assert utf8 is False
    assert toks[:4] == [b"FROM", b'"anna@kunde.vn"', b"SUBJECT", b'"x\\" OR ALL) UID 1:* (\\""']
    assert _arg(toks[3]) == attack                                   # Wert bleibt EIN Argument, unverändert
    assert b"SINCE" in toks and b"2-Jan-2026" in toks and b"UNSEEN" in toks and b"UNFLAGGED" in toks
    toks, utf8 = imapgw.build_search({"body": "Hóa đơn"})
    assert utf8 is True and _arg(toks[1]) == "Hóa đơn"
    assert imapgw.build_search({}) == ([b"ALL"], False)
    for bad in ({"subject": "a\r\nb"}, {"keyword": ["\\Seen) OR ("]}, {"keyword": ["a b"]}, {"since": "2026-01-01"},
                {"larger": -1}, {"subject": "x" * 201}, {"header": ("X-A: b", "c")}):
        with pytest.raises(GatewayError):
            imapgw.build_search(bad)
    assert imapgw.uid_set([5, 1, 2, 3, 9, 10]) == b"1:3,5,9:10"
    assert imapgw.parse_uid_set("1:3,5,10:9") == [1, 2, 3, 5, 9, 10]
    with pytest.raises(GatewayError):
        imapgw.uid_set([0])
    for name in ("Projekte/Kunde Ä", "A&B", "Hóa đơn", "日本"):
        assert imapgw.mutf7_decode(imapgw.mutf7_encode(name)) == name
    assert imapgw.mutf7_encode("Ä") == "&AMQ-" and imapgw.mutf7_encode("A&B") == "A&-B"


def test_search_operators_parser():
    q = searchq.parse('from:anna@kunde.vn to:bob subject:"Angebot Q3" tag:Kunde after:2026-01-01 before:2026-02-01 '
                      'has:attachment is:starred is:unread Rechnung Re:Termin')
    assert q.from_ == ["anna@kunde.vn"] and q.to == ["bob"] and q.subject == ["Angebot Q3"] and q.tags == ["Kunde"]
    assert (q.after, q.before) == (date(2026, 1, 1), date(2026, 2, 1))
    assert q.has_attachment is True and q.starred is True and q.unread is True
    assert q.text == ["Rechnung", "Re:Termin"] and q.errors == []
    assert q.as_dict()["from"] == ["anna@kunde.vn"]
    q = searchq.parse("after:2026-13-01 is:weird is:read")
    assert q.unread is False and [e["reason"] for e in q.errors] == ["invalid_date", "unknown_value"]
    assert searchq.parse("").is_empty()
    for bad, reason in (("x" * 501, "too_long"), ("a\x00b", "control_characters"), (" ".join(["w"] * 21), "too_many_terms"),
                        ("after:2026-01-01 before:2025-01-01", "after_not_before"), ("is:nope", "unknown_value")):
        with pytest.raises(searchq.QueryError) as ei:
            searchq.parse(bad, strict=True)
        assert ei.value.reason == reason


def test_sieve_golden():
    src = {"version": 3, "rules": [{"name": "Rechnungen", "enabled": True, "match": "all",
                                    "conditions": [{"field": "subject", "op": "contains", "value": "Rechnung"}],
                                    "actions": [{"type": "move", "folder": "Finanzen/Rechnungen"}, {"type": "mark_read"}]}]}
    assert S.compile_script(src) == (
        "# RyhCC Mail – automatisch erzeugt, nicht von Hand ändern (Version 3)\r\n"
        'require ["fileinto", "imap4flags", "mailbox"];\r\n'
        '# Regel "Rechnungen"\r\n'
        'if header :contains "subject" "Rechnung" {\r\n'
        '  addflag "\\\\Seen";\r\n'
        '  fileinto :create "Finanzen/Rechnungen";\r\n'
        "}\r\n")
    full = S.compile_script({
        "version": 7, "timezone": "Asia/Ho_Chi_Minh", "org_domains": ["firma.vn"], "external_forwarding": False,
        "own_addresses": ["anna@firma.vn"], "tags": {"t1": "$ccm_abcdef12"},
        "senders": {"block": ["spam@bad.vn", "@evil.vn"], "allow": ["ok@evil.vn"]},
        "vacation": {"enabled": True, "subject": "Urlaub", "message": "Zeile 1\nZeile 2", "starts": "2026-12-20", "ends": "2026-12-31",
                     "internal_only": True, "days": 3},
        "forwarding": {"enabled": True, "target": "chef@firma.vn", "keep_copy": True, "target_status": "confirmed"},
        "rules": [{"name": "Kunde", "conditions": [{"field": "from", "op": "is", "value": "a@kunde.vn"},
                                                   {"field": "body", "op": "not_contains", "value": "Newsletter"}],
                   "match": "any", "actions": [{"type": "tag", "tag_id": "t1"}, {"type": "flag"}, {"type": "stop"}]}]})
    lines = full.split("\r\n")
    assert lines[1] == 'require ["body", "copy", "date", "fileinto", "imap4flags", "mailbox", "relational", "vacation"];'
    assert 'if allof(anyof(address :all :is "from" ["spam@bad.vn"], address :domain :is "from" ["evil.vn"]), ' \
           'not address :all :is "from" ["ok@evil.vn"]) {' in lines
    assert 'currentdate :zone "+0700" :value "ge" "date" "2026-12-20"' in full
    assert 'address :domain :is "from" ["firma.vn"]' in full
    assert '  vacation :days 3 :subject "Urlaub" :addresses ["anna@firma.vn"] "Zeile 1\r\nZeile 2";' in full
    assert '  redirect :copy "chef@firma.vn";' in lines
    assert 'if anyof(address :all :is "from" "a@kunde.vn", not body :text :contains "Newsletter") {' in lines
    assert '  addflag "$ccm_abcdef12";' in lines and lines.index('  addflag "$ccm_abcdef12";') < len(lines) - 1 - lines[::-1].index("  stop;")
    assert full.index("# Sperrliste") < full.index("# Abwesenheit") < full.index("# Weiterleitung") < full.index("# Regel")


def test_sieve_escaping_attacks_and_forward_policy():
    evil = 'x" { discard; } if true { redirect "a@evil.vn'
    out = S.compile_script({"rules": [{"name": 'n"\r\nredirect "x@evil.vn";', "conditions": [
        {"field": "subject", "op": "is", "value": evil}, {"field": "header", "header": "X-Test", "op": "contains", "value": "a\\\"b\nc"}],
        "actions": [{"type": "move", "folder": 'Inbox"; discard; #'}, {"type": "forward", "to": "boss@outside.vn", "keep": False}]}],
        "org_domains": ["firma.vn"], "external_forwarding": False})
    assert "  discard;" not in out.split("\r\n")
    assert '"x\\" { discard; } if true { redirect \\"a@evil.vn"' in out
    assert '"a\\\\\\"b c"' in out                                     # Backslash und Anführungszeichen escaped, kein Zeilenumbruch
    assert '"Inbox\\"; discard; #"' in out
    assert all(not ln.strip().startswith("redirect") for ln in out.split("\r\n"))
    with pytest.raises(S.SieveError):
        S.compile_script({"rules": [{"name": "x", "conditions": [{"field": "header", "header": "X: y", "op": "is", "value": "1"}],
                                     "actions": [{"type": "flag"}]}]})
    ext = {"org_domains": ["firma.vn"], "forwarding": {"enabled": True, "target": "boss@outside.vn", "keep_copy": False,
                                                        "target_status": "pending_confirmation"}, "external_forwarding": True}
    assert "redirect" not in S.compile_script(ext)                    # unbestätigtes Ziel nie aktiv
    ext["forwarding"]["target_status"] = "confirmed"
    assert '  redirect "boss@outside.vn";' in S.compile_script(ext)
    ext["external_forwarding"] = False
    assert "redirect" not in S.compile_script(ext)                    # Freigabe der Organisation entzogen
    assert S.q("a\x00b\x07c") == '"abc"'


def test_mime_reply_forward_references_and_sanitizing():
    raw = rfc("Lan <lan@kunde.vn>", "anna@firma.vn, Bob <bob@kunde.vn>", "Re: Angebot", cc="anna-alias@firma.vn, cc@x.vn",
              mid="<m2@kunde.vn>", refs=["<m0@kunde.vn>", "<m1@firma.vn>"],
              html='<p onclick="x()">Hi<script>alert(1)</script><img src="https://track.example/p.gif"><img src="cid:logo"></p>',
              attach=("Báo giá \"Q3\".pdf", "application/pdf", b"%PDF-1.4 test"))
    p = M.parse(raw)
    assert "<script" not in p["html"] and "onclick" not in p["html"] and "track.example" not in p["html"]
    assert p["remote_images_blocked"] == 2                     # alle Bilder (auch cid:) bis zur Freigabe gesperrt
    assert "track.example" in M.parse(raw, load_images=True)["html"]
    a = p["attachments"][0]
    assert a["filename"] == "Báo giá _Q3_.pdf" and a["content_type"] == "application/pdf" and not a["inline"]
    name, _ctype, data = M.attachment(raw, a["part_id"])
    assert data == b"%PDF-1.4 test"
    cd = M.content_disposition(name)
    assert cd.startswith('attachment; filename="') and "filename*=UTF-8''B%C3%A1o" in cd and "\r" not in cd and "\n" not in cd
    own = {"anna@firma.vn", "anna-alias@firma.vn"}
    r = M.reply_fields(p, "reply", own)
    assert [x["email"] for x in r["to"]] == ["lan@kunde.vn"] and r["cc"] == [] and r["subject"] == "Re: Angebot"
    assert r["in_reply_to"] == "<m2@kunde.vn>" and r["references"] == ["<m0@kunde.vn>", "<m1@firma.vn>", "<m2@kunde.vn>"]
    ra = M.reply_fields(p, "reply_all", own)
    assert [x["email"] for x in ra["cc"]] == ["bob@kunde.vn", "cc@x.vn"]          # eigene Adressen/Aliasse fallen weg
    f = M.reply_fields(p, "forward", own)
    assert f["subject"] == "Fwd: Angebot" and f["to"] == [] and "Forwarded message" in f["quote_html"]
    mine = M.parse(rfc("anna@firma.vn", "kunde@x.vn", "Frage", mid="<s1@firma.vn>"))
    assert [x["email"] for x in M.reply_fields(mine, "reply", own)["to"]] == ["kunde@x.vn"]   # Antwort auf eigene Mail
    out = M.build(from_addr="anna@firma.vn", from_name='Anna "A" Nguyễn', to=[{"email": "lan@kunde.vn", "name": "Lan\r\nBcc: x@y"}],
                  cc=[], bcc=[{"email": "geheim@x.vn", "name": None}], subject="Re: Angebot",
                  html_body="<p>Danke</p>", text_body="Danke", message_id="<new@firma.vn>", in_reply_to=r["in_reply_to"],
                  references=r["references"], priority="high")
    m = email.message_from_bytes(out, policy=policy.default)
    assert m["Bcc"] is None and b"geheim@x.vn" not in out
    assert m["In-Reply-To"] == "<m2@kunde.vn>" and m["References"].split() == r["references"]
    assert m["X-Priority"].startswith("1") and M.priority_of(out.split(b"\r\n\r\n")[0]) == "high"
    assert [k.lower() for k in m.keys()].count("bcc") == 0
    draft = M.build(from_addr="anna@firma.vn", from_name=None, to=[], cc=[], bcc=[{"email": "geheim@x.vn", "name": None}],
                    subject="E", html_body="", text_body="", message_id="<d@firma.vn>", include_bcc=True)
    assert b"geheim@x.vn" in draft
    fw = M.build(from_addr="anna@firma.vn", from_name=None, to=[{"email": "x@y.vn", "name": None}], cc=[], bcc=[], subject="Fwd",
                 html_body="<p>s</p>", text_body="s", message_id="<f@firma.vn>", attach_messages=[("orig.eml", raw)])
    assert b"message/rfc822" in fw


# ===================================================================================================== API ohne Mailserver
def test_infrastructure_pending_503(api, orgs, su):
    a, _ = orgs
    e = Env(api, su, a)
    c = e.c
    st = c.get("/api/webmail/status").json()
    assert st["state"] == "mail_infrastructure_pending" and st["imap"] is False
    for r in (c.get(e.url("/folders")), c.get(e.url(f"/folders/{fid('INBOX')}/messages")),
              c.post(e.url("/send"), json={"to": [{"email": "x@y.vn"}], "subject": "s", "html": "<p>x</p>"}),
              c.post(e.url("/search"), json={"q": "x"})):
        assert (r.status_code, r.json()["error"]) == (503, "mail_infrastructure_pending")
    assert c.get("/api/webmail/settings").status_code == 200
    mbs = c.get("/api/webmail/mailboxes").json()
    assert mbs["infrastructure"] == "mail_infrastructure_pending" and {m["address"] for m in mbs["items"]} == {e.addr}
    r = c.put(e.url("/vacation"), json={"enabled": True, "subject": "Weg", "message": "Bin weg"})
    assert r.status_code == 200 and r.json()["sync"]["sync_state"] == "pending_infrastructure"
    assert c.get(e.url("/quarantine")).status_code == 503


# ===================================================================================================== Lesen
def test_folders_list_read_attachments_raw_and_no_store(api, orgs, su, srv):
    a, _ = orgs
    e = Env(api, su, a)
    c = e.c
    srv.deliver(e.addr, rfc("Lan <lan@kunde.vn>", e.addr, "Eins", when=NOW() - timedelta(hours=3)))
    srv.deliver(e.addr, rfc("Bob <bob@kunde.vn>", e.addr, "Zwei", when=NOW() - timedelta(hours=2)))
    uid3 = srv.deliver(e.addr, rfc("Chi <chi@kunde.vn>", e.addr, "Drei",
                                   html='<p>Hi<script>x()</script><img src="https://t.example/a.png"></p>',
                                   attach=("Hóa đơn.pdf", "application/pdf", b"%PDF data")))
    r = c.get(e.url("/folders"))
    assert r.status_code == 200 and r.headers["cache-control"].startswith("no-store") and r.headers["pragma"] == "no-cache"
    f = {x["name"]: x for x in r.json()["items"]}
    assert f["INBOX"]["special"] == "inbox" and f["INBOX"]["unseen"] == 3 and f["Sent"]["special"] == "sent"
    assert r.json()["items"][0]["name"] == "INBOX"
    p1 = msgs(c, e, limit=2)
    assert [m["subject"] for m in p1["items"]] == ["Drei", "Zwei"] and p1["next_cursor"] and p1["total"] == 3
    p2 = msgs(c, e, limit=2, cursor=p1["next_cursor"])
    assert [m["subject"] for m in p2["items"]] == ["Eins"] and p2["next_cursor"] is None
    assert [m["subject"] for m in msgs(c, e, sort="subject", order="asc")["items"]] == ["Drei", "Eins", "Zwei"]
    assert msgs(c, e)["items"][0]["has_attachments"] is True
    r = c.get(e.url(f"/folders/{fid('INBOX')}/messages/{uid3}"))
    assert r.status_code == 200 and r.headers["cache-control"].startswith("no-store") and r.headers["pragma"] == "no-cache"
    m = r.json()
    assert "<script" not in m["html"] and "t.example" not in m["html"] and m["remote_images_blocked"] == 1
    assert m["seen"] is True and m["from"]["email"] == "chi@kunde.vn" and m["priority"] == "normal"
    assert "\\Seen" in srv.boxes[e.addr]["INBOX"].msgs[uid3]["flags"]
    att = m["attachments"][0]
    r = c.get(e.url(f"/folders/{fid('INBOX')}/messages/{uid3}/attachments/{att['part_id']}"))
    assert r.status_code == 200 and r.content == b"%PDF data"
    assert r.headers["content-type"] == "application/octet-stream" and r.headers["x-content-type-options"] == "nosniff"
    assert "filename*=UTF-8''H%C3%B3a" in r.headers["content-disposition"] and r.headers["cache-control"].startswith("no-store")
    r = c.get(e.url(f"/folders/{fid('INBOX')}/messages/{uid3}/raw"))
    assert r.status_code == 200 and r.content == srv.boxes[e.addr]["INBOX"].msgs[uid3]["raw"] and r.headers["pragma"] == "no-cache"
    assert c.get(e.url(f"/folders/{fid('INBOX')}/messages/999")).status_code == 404
    assert c.get(e.url(f"/folders/{fid('INBOX')}/messages/{uid3}/attachments/99")).status_code == 404
    assert c.get(e.url("/folders/%21%21/messages")).status_code == 404
    assert c.get(e.url(f"/folders/{fid('Gibtsnicht')}/messages")).status_code == 404


def test_threads_and_thread_view(api, orgs, su, srv):
    a, _ = orgs
    e = Env(api, su, a)
    srv.deliver(e.addr, rfc("lan@kunde.vn", e.addr, "Angebot", mid="<t1@kunde.vn>", when=NOW() - timedelta(hours=2)))
    srv.deliver(e.addr, rfc(e.addr, "lan@kunde.vn", "Re: Angebot", mid="<t2@firma.vn>", refs=["<t1@kunde.vn>"],
                            when=NOW() - timedelta(hours=1)), folder="Sent")
    u3 = srv.deliver(e.addr, rfc("lan@kunde.vn", e.addr, "Re: Angebot", mid="<t3@kunde.vn>", refs=["<t1@kunde.vn>", "<t2@firma.vn>"]))
    srv.deliver(e.addr, rfc("x@y.vn", e.addr, "Anderes"))
    items = msgs(e.c, e, threads="true")["items"]
    assert len(items) == 2 and {i["thread_count"] for i in items} == {2, 1}
    r = e.c.get(e.url(f"/folders/{fid('INBOX')}/messages/{u3}/thread")).json()
    assert [i["message_id"] for i in r["items"]] == ["<t1@kunde.vn>", "<t2@firma.vn>", "<t3@kunde.vn>"]


# ===================================================================================================== Aktionen, Etiketten, Suche
def test_actions_tags_search_and_folders(api, orgs, su, srv):
    a, _ = orgs
    e = Env(api, su, a)
    c = e.c
    u1 = srv.deliver(e.addr, rfc("lan@kunde.vn", e.addr, "Rechnung März", attach=("r.pdf", "application/pdf", b"x")))
    u2 = srv.deliver(e.addr, rfc("bob@kunde.vn", e.addr, "Hóa đơn tháng 3", text="Tổng cộng 5.000.000 đ"))
    act = e.url(f"/folders/{fid('INBOX')}/actions")
    t = c.post("/api/webmail/tags", json={"name": "Kunde", "color": "#112233"})
    assert t.status_code == 201 and t.json()["keyword"].startswith("$ccm_")
    assert c.post("/api/webmail/tags", json={"name": "kunde"}).status_code == 409
    assert api(a, "sender").post("/api/webmail/tags", json={"name": "X"}).status_code == 403
    c = api(a)
    tag = t.json()
    assert c.post(act, json={"action": "tag", "uids": [u1], "tag_id": tag["tag_id"]}).status_code == 200
    assert c.post(act, json={"action": "flag", "uids": [u1]}).status_code == 200
    assert c.post(act, json={"action": "read", "uids": [u1, u2]}).status_code == 200
    m = {x["uid"]: x for x in msgs(c, e)["items"]}
    assert m[u1]["tags"] == [tag["tag_id"]] and m[u1]["flagged"] and m[u2]["seen"]
    assert c.post(act, json={"action": "tag", "uids": [u1], "tag_id": str(uuid.uuid4())}).status_code == 422
    assert c.post(act, json={"action": "explode", "uids": [u1]}).status_code == 422
    assert c.post(act, json={"action": "read", "uids": ["1 OR 2"]}).status_code == 422
    # Suche: Felder, Operatoren, Unicode
    s = c.post(e.url("/search"), json={"q": "tag:Kunde is:starred has:attachment"}).json()
    assert [x["uid"] for x in s["items"]] == [u1] and s["items"][0]["folder_id"] == fid("INBOX")
    assert [x["uid"] for x in c.post(e.url("/search"), json={"body": "Tổng cộng"}).json()["items"]] == [u2]
    assert [x["uid"] for x in c.post(e.url("/search"), json={"q": 'subject:"Hóa đơn" from:bob'}).json()["items"]] == [u2]
    assert c.post(e.url("/search"), json={"q": 'subject:"x" OR ALL'}).json()["items"] == []
    assert c.post(e.url("/search"), json={"q": "tag:Unbekannt"}).status_code == 422
    assert c.post(e.url("/search"), json={"q": "after:2026-99-01"}).status_code == 422
    assert [x["uid"] for x in msgs(c, e, q="from:lan")["items"]] == [u1]
    # Ordner anlegen/umbenennen/löschen, verschieben, archivieren, Spam, Papierkorb
    r = c.post(e.url("/folders"), json={"name": "Kunden Ä"})
    assert r.status_code == 201 and r.json()["folder_id"] == fid("Kunden Ä")
    assert c.post(e.url("/folders"), json={"name": "Kunden Ä"}).status_code == 409
    assert c.post(e.url("/folders"), json={"name": "a/b"}).status_code == 422
    assert c.post(e.url("/folders"), json={"name": "INBOX"}).status_code == 422
    sub = c.post(e.url("/folders"), json={"name": "2026", "parent_id": fid("Kunden Ä")}).json()
    assert sub["name"] == "Kunden Ä/2026" and sub["parent_id"] == fid("Kunden Ä")
    r = c.post(act, json={"action": "move", "uids": [u2], "target_folder_id": fid("Kunden Ä")})
    assert r.status_code == 200 and list(r.json()["mapping"]) == [str(u2)]
    assert c.delete(e.url(f"/folders/{fid('Kunden Ä')}")).status_code == 409                   # nicht leer
    assert c.patch(e.url(f"/folders/{fid('Sent')}"), json={"name": "X"}).status_code == 409   # Sonderordner
    r = c.patch(e.url(f"/folders/{fid('Kunden Ä/2026')}"), json={"name": "2027"})
    assert r.status_code == 200 and r.json()["name"] == "Kunden Ä/2027"
    assert c.delete(e.url(f"/folders/{fid('Kunden Ä/2027')}")).status_code == 204
    r = c.post(act, json={"action": "archive", "uids": [u1]})
    assert r.json()["target_folder_id"] == fid("Archive") and "Archive" in srv.boxes[e.addr]
    au = int(list(r.json()["mapping"].values())[0])
    r = c.post(e.url(f"/folders/{fid('Archive')}/actions"), json={"action": "spam", "uids": [au]})
    ju = int(list(r.json()["mapping"].values())[0])
    assert len(srv.boxes[e.addr]["Junk"].msgs) == 1
    r = c.post(e.url(f"/folders/{fid('Junk')}/actions"), json={"action": "not_spam", "uids": [ju]})
    iu = int(list(r.json()["mapping"].values())[0])
    r = c.post(act, json={"action": "delete", "uids": [iu]})
    tu = int(list(r.json()["mapping"].values())[0])
    tact = e.url(f"/folders/{fid('Trash')}/actions")
    assert c.post(tact, json={"action": "delete", "uids": [tu]}).json()["error"] == "confirm_permanent"
    assert c.post(tact, json={"action": "delete", "uids": [tu], "permanent": True}).json()["permanent"] is True
    assert srv.boxes[e.addr]["Trash"].msgs == {}
    audit = [r["action"] for r in su.execute("SELECT action, details FROM ccm.audit WHERE org_id = %s", (a["org"],)).fetchall()]
    assert "webmail.messages_deleted" in audit and "webmail.folder_deleted" in audit


def test_delta_sync_and_changes(api, orgs, su, srv):
    a, _ = orgs
    e = Env(api, su, a)
    c = e.c
    u1 = srv.deliver(e.addr, rfc("x@y.vn", e.addr, "A"))
    u2 = srv.deliver(e.addr, rfc("x@y.vn", e.addr, "B"))
    s0 = c.get(e.url(f"/folders/{fid('INBOX')}/sync")).json()
    assert s0["reset"] is False and s0["uids"] == f"{u1}:{u2}" and s0["condstore"] is True
    c.post(e.url(f"/folders/{fid('INBOX')}/actions"), json={"action": "flag", "uids": [u1]})
    c.post(e.url(f"/folders/{fid('INBOX')}/actions"), json={"action": "delete", "uids": [u2]})
    s1 = c.get(e.url(f"/folders/{fid('INBOX')}/sync"), params={"uidvalidity": s0["uidvalidity"], "modseq": s0["highestmodseq"]}).json()
    assert [x["uid"] for x in s1["changed"]] == [u1] and s1["changed"][0]["flagged"] and s1["vanished"] == str(u2)
    assert c.get(e.url(f"/folders/{fid('INBOX')}/sync"), params={"uidvalidity": 1, "modseq": 0}).json()["reset"] is True
    # Änderungen über den Worker (nur Postfächer mit aktiver Sitzung)
    ch0 = c.get("/api/webmail/changes").json()
    since = ch0["cursor"]
    assert su.execute("SELECT count(*) AS n FROM ccm.webmail_watch WHERE mailbox_id = %s", (e.mb,)).fetchone()["n"] == 1
    srv.deliver(e.addr, rfc("x@y.vn", e.addr, "Neu"))
    su.execute("UPDATE ccm.webmail_poll SET next_poll_at = now() WHERE mailbox_id = %s", (e.mb,))
    su.execute("UPDATE ccm.webmail_poll SET next_poll_at = now() + interval '1 day' WHERE mailbox_id <> %s", (e.mb,))
    worker("poll_round")
    ch = c.get("/api/webmail/changes", params={"since": since}).json()
    inbox = [x for x in ch["changes"] if x["folder"] == "INBOX"]
    assert inbox and inbox[0]["unseen"] == 2 and inbox[0]["folder_id"] == fid("INBOX") and ch["cursor"] > since
    assert c.get("/api/webmail/changes", params={"since": ch["cursor"]}).json()["changes"] == []
    assert c.get("/api/webmail/changes", params={"mailbox_id": e.shared["mailbox_id"]}).status_code == 404


# ===================================================================================================== Rechte und Mandanten
def test_rights_roles_and_members(api, orgs, su, srv):
    a, _ = orgs
    e = Env(api, su, a)
    shared = e.shared["mailbox_id"]
    owner = e.c
    assert owner.get(e.url("/folders", shared)).status_code == 403          # Inhaber liest gemeinsame Postfächer nicht automatisch
    m = add_member(su, a["org"], "sender")
    mo = {"org": a["org"], "user": m}
    cm = api(mo, "sender")
    assert cm.get(e.url("/folders")).status_code == 403                     # fremdes persönliches Postfach
    assert cm.get("/api/webmail/mailboxes").json()["items"] == []
    su.execute("INSERT INTO ccm.mailbox_members(org_id, mailbox_id, user_id, can_read) VALUES (%s,%s,%s,true)", (a["org"], shared, m))
    assert cm.get(e.url("/folders", shared)).status_code == 200
    mb = cm.get("/api/webmail/mailboxes").json()["items"]
    assert [x["my_rights"] for x in mb] == [{"read": True, "send": False, "manage": False}]
    body = {"to": [{"email": "x@kunde.vn"}], "subject": "s", "html": "<p>x</p>"}
    assert cm.post(e.url("/send", shared), json=body).status_code == 403
    assert cm.put(e.url("/vacation", shared), json={"enabled": False}).status_code == 403
    su.execute("UPDATE ccm.mailbox_members SET can_send_as = true WHERE mailbox_id = %s AND user_id = %s", (shared, m))
    assert cm.post(e.url("/send", shared), json=body).status_code == 202
    cv = api(mo, "viewer")                                                    # Rolle ohne webmail.send
    assert cv.get(e.url("/folders", shared)).status_code == 200
    assert cv.post(e.url("/send", shared), json=body).status_code == 403
    assert cv.patch("/api/webmail/settings", json={"undo_seconds": 20}).status_code == 403
    assert api(a, "admin").patch("/api/webmail/settings", json={"undo_seconds": 20}).json()["undo_seconds"] == 20
    su.execute("UPDATE ccm.mailboxes SET status = 'disabled' WHERE mailbox_id = %s", (shared,))
    assert api(mo, "sender").get(e.url("/folders", shared)).json()["error"] == "mailbox_not_ready"


def test_tenant_isolation(api, orgs, su, srv):
    a, b = orgs
    e = Env(api, su, a)
    cb = api(b)
    r = e.c.post(e.url("/send"), json={"to": [{"email": "x@kunde.vn"}], "subject": "s", "html": "<p>x</p>"})
    oid = r.json()["outbox_id"]
    tag = e.c.post("/api/webmail/tags", json={"name": "Geheim"}).json()
    for r in (cb.get(e.url("/folders")), cb.get(e.url(f"/folders/{fid('INBOX')}/messages")), cb.get(e.url("/filters")),
              cb.post(f"/api/webmail/outbox/{oid}/recall"), cb.patch(f"/api/webmail/tags/{tag['tag_id']}", json={"name": "x"}),
              cb.delete(f"/api/webmail/tags/{tag['tag_id']}")):
        assert r.status_code == 404, r.text
    assert cb.get("/api/webmail/outbox").json()["items"] == [] and cb.get("/api/webmail/tags").json()["items"] == []
    assert cb.get("/api/webmail/mailboxes").json()["items"] == []
    assert set(srv.opened) == {e.addr}                                         # Mailserver nie für den fremden Mandanten geöffnet
    with connect("ccm_app") as w:
        w.execute("SELECT set_config('ccm.org_id', %s, false)", (b["org"],))
        assert w.execute("SELECT count(*) AS n FROM ccm.webmail_outbox WHERE outbox_id = %s", (oid,)).fetchone()["n"] == 0
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            w.execute("UPDATE ccm.webmail_outbox SET rcpt_count = 1")          # Spalte nicht freigegeben
    assert outbox(su, oid)["state"] == "queued"


# ===================================================================================================== Versand
def test_send_undo_recall_and_worker(api, orgs, su, srv):
    a, _ = orgs
    e = Env(api, su, a)
    c = e.c
    body = {"to": [{"email": "lan@kunde.vn", "name": "Lan"}], "cc": [{"email": "office@" + e.domain}],
            "bcc": [{"email": "geheim@x.vn"}], "subject": "Angebot", "html": "<p>Hallo <script>x</script>Lan</p>",
            "options": {"priority": "high"}}
    r = c.post(e.url("/send"), json=body)
    assert r.status_code == 202, r.text
    o = r.json()
    assert o["state"] == "queued" and o["undo_until"] and o["rcpt_count"] == 3 and o["external_count"] == 2
    row = outbox(su, o["outbox_id"])
    assert b"Angebot" not in bytes(row["payload"]) and b"lan@kunde.vn" not in bytes(row["payload"])   # verschlüsselt
    nb = datetime.fromisoformat(o["not_before"].replace("Z", "+00:00"))
    assert timedelta(seconds=8) <= nb - NOW() <= timedelta(seconds=11)
    lst = c.get("/api/webmail/outbox").json()["items"]
    assert lst[0]["subject"] == "Angebot" and lst[0]["to"][0]["email"] == "lan@kunde.vn"
    worker("send_round")
    assert sent_to(srv, e.addr) == []                                          # Rückgängig-Fenster läuft noch
    r = c.post(f"/api/webmail/outbox/{o['outbox_id']}/recall")
    assert r.status_code == 200 and r.json()["state"] == "cancelled"
    d = r.json()["draft"]
    assert d["subject"] == "Angebot" and [x["email"] for x in d["bcc"]] == ["geheim@x.vn"] and "<script" not in d["html"]
    assert outbox(su, o["outbox_id"])["payload"] is None
    assert c.post(f"/api/webmail/outbox/{o['outbox_id']}/recall").json()["error"] == "already_cancelled"
    # erneut senden, Worker liefert aus
    o = c.post(e.url("/send"), json=body, headers={"Idempotency-Key": "k-12345678"}).json()
    again = c.post(e.url("/send"), json=body, headers={"Idempotency-Key": "k-12345678"}).json()
    assert again["outbox_id"] == o["outbox_id"] and again["duplicate"] is True
    due(su, o["outbox_id"])
    worker("send_round")
    out = sent_to(srv, e.addr)
    assert len(out) == 1 and sorted(out[0][1]) == sorted(["lan@kunde.vn", "office@" + e.domain, "geheim@x.vn"])
    mm = email.message_from_bytes(out[0][2], policy=policy.default)
    assert mm["Bcc"] is None and mm["From"].addresses[0].addr_spec == e.addr and mm["X-Priority"].startswith("1")
    assert "<script" not in out[0][2].decode("utf-8", "replace")
    row = outbox(su, o["outbox_id"])
    assert row["state"] == "sent" and row["payload"] is None and row["last_error"] is None
    sent = list(srv.boxes[e.addr]["Sent"].msgs.values())
    assert len(sent) == 1 and b"geheim@x.vn" in sent[0]["raw"] and "\\Seen" in sent[0]["flags"]
    r = c.post(f"/api/webmail/outbox/{o['outbox_id']}/recall")
    assert (r.status_code, r.json()["error"]) == (409, "too_late")
    audit = su.execute("SELECT action, details::text AS d FROM ccm.audit WHERE org_id = %s AND action LIKE 'webmail.%%'",
                       (a["org"],)).fetchall()
    assert {"webmail.send_queued", "webmail.send_cancelled", "webmail.sent"} <= {x["action"] for x in audit}
    for x in audit:                                                            # nie Inhalte oder Adressen im Protokoll
        assert "@" not in x["d"] and "Angebot" not in x["d"]


def test_send_scheduled_limits_and_validation(api, orgs, su, srv):
    a, _ = orgs
    e = Env(api, su, a)
    c = e.c
    base = {"to": [{"email": "lan@kunde.vn"}], "subject": "S", "html": "<p>x</p>"}
    when = (NOW() + timedelta(hours=2)).isoformat()
    r = c.post(e.url("/send"), json={**base, "options": {"send_at": when}})
    assert r.status_code == 202 and r.json()["scheduled"] is True and r.json()["undo_until"] is None
    worker("send_round")
    assert sent_to(srv, e.addr) == []
    for opts in ({"send_at": (NOW() + timedelta(seconds=10)).isoformat()}, {"send_at": (NOW() + timedelta(days=40)).isoformat()},
                 {"send_at": "2026-12-24T10:00:00"}, {"priority": "urgent"}):
        assert c.post(e.url("/send"), json={**base, "options": opts}).status_code == 422
    assert c.post(e.url("/send"), json={**base, "undo_seconds": 2}).status_code == 422
    assert c.post(e.url("/send"), json={**base, "to": []}).status_code == 422
    assert c.post(e.url("/send"), json={**base, "subject": "a\r\nBcc: x@y.vn"}).status_code == 422
    assert c.post(e.url("/send"), json={**base, "to": [{"email": "not-an-address"}]}).status_code == 422
    adm = api(a, "admin")
    assert adm.patch("/api/webmail/settings", json={"max_recipients": 2, "max_external_recipients": 1}).status_code == 200
    r = c.post(e.url("/send"), json={**base, "to": [{"email": f"x{i}@" + e.domain} for i in range(3)]})
    assert (r.status_code, r.json()["error"]) == (422, "too_many_recipients")
    r = c.post(e.url("/send"), json={**base, "to": [{"email": "a@kunde.vn"}, {"email": "b@kunde.vn"}]})
    assert (r.status_code, r.json()["error"]) == (422, "too_many_external_recipients")
    assert adm.put("/api/webmail/sending-policy", json={"undo_seconds": 30, "mailbox_hourly_limit": 2,
                                                         "mailbox_daily_limit": 2}).json()["undo_seconds"] == 30
    assert adm.patch("/api/webmail/settings", json={"mailbox_daily_limit": 1}).status_code == 422
    assert c.get("/api/webmail/sending-policy").json()["undo_max_seconds"] == 30
    assert c.post(e.url("/send"), json=base).status_code == 202               # 2. Mail dieser Stunde (1. = geplant)
    r = c.post(e.url("/send"), json=base)
    assert (r.status_code, r.json()["error"]) == (429, "limit_reached") and r.json()["details"]["kind"] == "mailbox_hourly"


def test_attachments_drafts_reply_forward(api, orgs, su, srv):
    a, _ = orgs
    e = Env(api, su, a)
    c = e.c
    src = srv.deliver(e.addr, rfc("Lan <lan@kunde.vn>", f"{e.addr}, bob@kunde.vn", "Angebot", mid="<o1@kunde.vn>",
                                  attach=("orig.pdf", "application/pdf", b"%PDF original")))
    pre = c.get(e.url(f"/folders/{fid('INBOX')}/messages/{src}/compose"), params={"mode": "reply_all"}).json()
    assert [x["email"] for x in pre["to"]] == ["lan@kunde.vn"] and [x["email"] for x in pre["cc"]] == ["bob@kunde.vn"]
    assert pre["subject"] == "Re: Angebot" and pre["in_reply_to"] == "<o1@kunde.vn>" and pre["attachments"] == []
    att = su.execute("""INSERT INTO ccm.attachments(org_id, direction, created_by, filename, content_type, size, sha256, data)
                        VALUES (%s,'out',%s,'Preise.xlsx','application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                                4,'\\x00','\\x504b0304') RETURNING attachment_id""", (a["org"], a["user"])).fetchone()["attachment_id"]
    body = {"to": pre["to"], "cc": pre["cc"], "subject": pre["subject"], "html": "<p>Gern</p>" + pre["quote_html"],
            "attachment_ids": [str(att)], "source": {"folder_id": fid("INBOX"), "uid": src, "mode": "reply_all"}}
    assert c.post(e.url("/send"), json=body).json()["error"] == "attachment_scan_pending"
    su.execute("UPDATE ccm.attachments SET scan_status = 'infected' WHERE attachment_id = %s", (att,))
    assert c.post(e.url("/send"), json=body).json()["error"] == "attachment_not_clean"
    su.execute("UPDATE ccm.attachments SET scan_status = 'clean' WHERE attachment_id = %s", (att,))
    other = add_member(su, a["org"], "sender")
    assert api({"org": a["org"], "user": other}, "sender").post(e.url("/send"), json=body).status_code == 403
    c = api(a)
    # Entwurf speichern und ersetzen
    d1 = c.post(e.url("/drafts"), json={**body, "attachment_ids": []})
    assert d1.status_code == 201
    d2 = c.post(e.url("/drafts"), json={**body, "attachment_ids": [], "replace_uid": d1.json()["uid"]}).json()
    drafts = srv.boxes[e.addr]["Drafts"].msgs
    assert list(drafts) == [d2["uid"]] and "\\Draft" in drafts[d2["uid"]]["flags"]
    pre_d = c.get(e.url(f"/folders/{fid('Drafts')}/messages/{d2['uid']}/compose"), params={"mode": "draft"}).json()
    assert pre_d["subject"] == "Re: Angebot" and pre_d["in_reply_to"] == "<o1@kunde.vn>"
    o = c.post(e.url("/send"), json={**body, "draft_uid": d2["uid"]}).json()
    due(su, o["outbox_id"])
    worker("send_round")
    raw = sent_to(srv, e.addr)[-1][2]
    m = email.message_from_bytes(raw, policy=policy.default)
    assert m["In-Reply-To"] == "<o1@kunde.vn>" and "<o1@kunde.vn>" in m["References"]
    assert [p.get_filename() for p in m.iter_attachments()] == ["Preise.xlsx"]
    assert "\\Answered" in srv.boxes[e.addr]["INBOX"].msgs[src]["flags"]
    assert srv.boxes[e.addr]["Drafts"].msgs == {}                              # Entwurf nach Versand gelöscht
    # Weiterleiten als Anhang und mit Originalanhängen
    pre = c.get(e.url(f"/folders/{fid('INBOX')}/messages/{src}/compose"), params={"mode": "forward"}).json()
    assert pre["subject"] == "Fwd: Angebot" and [x["filename"] for x in pre["attachments"]] == ["orig.pdf"]
    for extra, check in (({"forward_as_attachment": True}, b"message/rfc822"), ({"include_original_attachments": True}, b"orig.pdf")):
        o = c.post(e.url("/send"), json={"to": [{"email": "chef@" + e.domain}], "subject": pre["subject"], "html": pre["quote_html"],
                                         "source": {"folder_id": fid("INBOX"), "uid": src, "mode": "forward"}, **extra}).json()
        due(su, o["outbox_id"])
        worker("send_round")
        assert check in sent_to(srv, e.addr)[-1][2]
    assert "$Forwarded" in srv.boxes[e.addr]["INBOX"].msgs[src]["flags"]


def test_worker_failures_revalidation_and_retry(api, orgs, su, srv, capsys):
    a, _ = orgs
    e = Env(api, su, a)
    c = e.c
    base = {"to": [{"email": "lan@kunde.vn"}], "subject": "Vertraulich", "html": "<p>x</p>"}
    o1 = c.post(e.url("/send"), json=base).json()
    due(su, o1["outbox_id"])
    srv.submit_error = GatewayError("smtp_unreachable", permanent=False)
    worker("send_round")
    r = outbox(su, o1["outbox_id"])
    assert r["state"] == "queued" and r["attempts"] == 1 and r["last_error"] == "smtp_unreachable" and r["not_before"] > NOW()
    due(su, o1["outbox_id"])
    srv.submit_error = GatewayError("smtp_550", permanent=True)
    worker("send_round")
    r = outbox(su, o1["outbox_id"])
    assert r["state"] == "failed" and r["payload"] is None and r["last_error"] == "smtp_550"
    srv.submit_error = None
    o2 = c.post(e.url("/send"), json=base).json()
    su.execute("UPDATE ccm.memberships SET role = 'viewer' WHERE org_id = %s AND user_id = %s", (a["org"], a["user"]))
    due(su, o2["outbox_id"])
    worker("send_round")
    r = outbox(su, o2["outbox_id"])
    assert (r["state"], r["last_error"], r["payload"]) == ("failed", "revalidation_failed", None)
    su.execute("UPDATE ccm.memberships SET role = 'owner' WHERE org_id = %s AND user_id = %s", (a["org"], a["user"]))
    o3 = c.post(e.url("/send"), json=base).json()
    su.execute("""UPDATE ccm.webmail_outbox SET state = 'sending', lease_until = now() - interval '1 minute' WHERE outbox_id = %s""",
               (o3["outbox_id"],))
    worker("send_round")
    assert outbox(su, o3["outbox_id"])["last_error"] == "interrupted"          # höchstens einmal: kein zweiter Versuch
    assert sent_to(srv, e.addr) == []
    logs = capsys.readouterr().out
    assert "lan@kunde.vn" not in logs and "Vertraulich" not in logs and e.addr not in logs


# ===================================================================================================== Snooze
def test_snooze_and_worker(api, orgs, su, srv):
    a, _ = orgs
    e = Env(api, su, a)
    c = e.c
    u = srv.deliver(e.addr, rfc("lan@kunde.vn", e.addr, "Später", mid="<sz@kunde.vn>"), flags={"\\Seen"})
    act = e.url(f"/folders/{fid('INBOX')}/actions")
    assert c.post(act, json={"action": "snooze", "uids": [u], "until": (NOW() + timedelta(seconds=5)).isoformat()}).status_code == 422
    r = c.post(act, json={"action": "snooze", "uids": [u], "until": (NOW() + timedelta(hours=1)).isoformat()})
    assert r.status_code == 200 and r.json()["target_folder_id"] == fid("Snoozed")
    sid = r.json()["snooze_ids"][0]
    assert srv.boxes[e.addr]["INBOX"].msgs == {} and len(srv.boxes[e.addr]["Snoozed"].msgs) == 1
    assert [x["snooze_id"] for x in c.get(e.url("/snoozed")).json()["items"]] == [sid]
    worker("snooze_round")
    assert len(srv.boxes[e.addr]["Snoozed"].msgs) == 1                        # noch nicht fällig
    assert c.delete(f"/api/webmail/snoozes/{sid}").status_code == 204          # „jetzt aufwecken“
    worker("snooze_round")
    inbox = list(srv.boxes[e.addr]["INBOX"].msgs.values())
    assert len(inbox) == 1 and "\\Seen" not in inbox[0]["flags"] and srv.boxes[e.addr]["Snoozed"].msgs == {}
    assert su.execute("SELECT state FROM ccm.webmail_snoozes WHERE snooze_id = %s", (sid,)).fetchone()["state"] == "woken"
    # Mail inzwischen gelöscht → failed (message_gone), keine Endlosschleife
    u = srv.deliver(e.addr, rfc("lan@kunde.vn", e.addr, "Weg", mid="<gone@kunde.vn>"))
    sid = c.post(act, json={"action": "snooze", "uids": [u], "until": (NOW() + timedelta(hours=1)).isoformat()}).json()["snooze_ids"][0]
    srv.boxes[e.addr]["Snoozed"].msgs.clear()
    su.execute("UPDATE ccm.webmail_snoozes SET wake_at = now() WHERE snooze_id = %s", (sid,))
    worker("snooze_round")
    r = su.execute("SELECT state, last_error FROM ccm.webmail_snoozes WHERE snooze_id = %s", (sid,)).fetchone()
    assert (r["state"], r["last_error"]) == ("failed", "message_gone")


# ===================================================================================================== Sieve-Einstellungen
def test_filters_vacation_forwarding_senders_and_sieve_sync(api, orgs, su, srv):
    a, _ = orgs
    e = Env(api, su, a)
    c = e.c
    tag = c.post("/api/webmail/tags", json={"name": "Kunde"}).json()
    rules = [{"name": "Kunde", "conditions": [{"field": "from", "op": "contains", "value": "@kunde.vn"}],
              "actions": [{"type": "tag", "tag_id": tag["tag_id"]}, {"type": "move", "folder": "Kunden"}]}]
    r = c.put(e.url("/filters"), json={"rules": rules})
    assert r.status_code == 200 and r.json()["rules"][0]["id"] and r.json()["sync"]["sync_state"] == "pending"
    bad = [{**rules[0], "actions": [{"type": "forward", "to": "boss@outside.vn"}]}]
    assert c.put(e.url("/filters"), json={"rules": bad}).json()["details"]["fields"]["rules[0].actions"] == \
        "external_target_requires_confirmation"
    for broken in ([{**rules[0], "conditions": [{"field": "header", "header": "X: y", "op": "is", "value": "1"}]}],
                   [{**rules[0], "conditions": [{"field": "subject", "op": "matches", "value": "*"}]}],
                   [{**rules[0], "conditions": [{"field": "subject", "op": "is", "value": "a\nb"}]}], "x"):
        assert c.put(e.url("/filters"), json={"rules": broken}).status_code == 422
    v = {"enabled": True, "starts": "2026-12-20", "ends": "2027-01-05", "subject": "Urlaub", "message": "Bin weg.\nGrüße",
         "internal_only": False}
    r = c.put(e.url("/vacation"), json=v)
    assert r.status_code == 200 and {k: r.json()["vacation"][k] for k in v} == v
    assert c.put(e.url("/vacation"), json={**v, "ends": "2026-12-01"}).status_code == 422
    tpl = c.get("/api/webmail/vacation/templates").json()["items"]
    assert {t["locale"] for t in tpl} == {"en", "de", "vi"} and all("{end_date}" in t["message"] for t in tpl)
    r = c.put(e.url("/forwarding"), json={"enabled": True, "target": "boss@outside.vn", "keep_copy": True})
    assert (r.status_code, r.json()["error"]) == (403, "external_forwarding_disabled")
    assert api(a, "admin").patch("/api/mail/settings", json={"external_forwarding": True}).status_code == 200
    c = api(a)
    r = c.put(e.url("/forwarding"), json={"enabled": True, "target": "boss@outside.vn", "keep_copy": True}).json()
    assert r["forwarding"]["target_status"] == "pending_confirmation" and r["effective"] is False
    assert "redirect" not in c.get(e.url("/sieve")).json()["script"]
    r = c.put(e.url("/forwarding"), json={"enabled": True, "target": "office@" + e.domain, "keep_copy": False}).json()
    assert r["forwarding"]["target_status"] == "confirmed" and r["effective"] is True
    assert c.put(e.url("/forwarding"), json={"enabled": True, "target": e.addr}).status_code == 422
    assert c.put(e.url("/senders"), json={"block": ["a@b.vn"], "allow": ["a@b.vn"]}).status_code == 422
    assert c.put(e.url("/senders"), json={"block": ["spam@bad.vn", "@evil.vn"], "allow": []}).status_code == 200
    assert c.put(e.url("/senders"), json={"block": ['x"@bad.vn']}).status_code == 422
    script = c.get(e.url("/sieve")).json()["script"]
    assert f'redirect "office@{e.domain}";' in script and "vacation" in script and tag["keyword"] in script
    su.execute("UPDATE ccm.webmail_sieve SET next_attempt_at = now() + interval '1 day' WHERE mailbox_id <> %s", (e.mb,))
    worker("sieve_round")
    assert srv.sieve_active[e.addr] == S.SCRIPT_NAME and srv.sieve[e.addr][S.SCRIPT_NAME] == script
    st = c.get(e.url("/filters")).json()["sync"]
    assert st["sync_state"] == "synced" and st["synced_version"] == st["version"]
    m = add_member(su, a["org"], "sender")
    su.execute("INSERT INTO ccm.mailbox_members(org_id, mailbox_id, user_id, can_read, can_send_as) VALUES (%s,%s,%s,true,true)",
               (a["org"], e.shared["mailbox_id"], m))
    assert api({"org": a["org"], "user": m}, "sender").put(e.url("/filters", e.shared["mailbox_id"]),
                                                           json={"rules": []}).status_code == 403   # ohne manage


# ===================================================================================================== Quarantäne / Spam (Mailcow-Attrappe)
def test_quarantine_and_spam_score(api, orgs, su, srv, monkeypatch):
    from ccm import mailcow
    a, _ = orgs
    e = Env(api, su, a)
    calls = []
    score = {"v": None}

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append((req.method, req.url.path, req.content))
        p = req.url.path.removeprefix("/api/v1")
        if p == "/get/quarantine/all":
            return httpx.Response(200, json=[{"id": 7, "rcpt": e.addr, "sender": "x@spam.vn", "subject": "Gewinn", "score": "15.2"},
                                             {"id": 8, "rcpt": "other@fremd.vn", "sender": "y@spam.vn", "subject": "z"}])
        if p in ("/edit/qitem", "/delete/qitem"):
            return httpx.Response(200, json=[{"type": "success", "msg": "ok"}])
        if p.startswith("/get/spam-score/"):
            return httpx.Response(200, json={"spam_score": score["v"]} if score["v"] else {})
        if p == "/edit/spam-score":
            score["v"] = json.loads(req.content)["attr"]["spam_score"]
            return httpx.Response(200, json=[{"type": "success", "msg": "ok"}])
        return httpx.Response(404)
    monkeypatch.setenv("MAILCOW_API_URL", "http://mailcow.internal.test")
    monkeypatch.setenv("MAILCOW_API_KEY", "test-key-1234")
    monkeypatch.setattr(mailcow, "TRANSPORT", httpx.MockTransport(handler))
    c = e.c
    q = c.get(e.url("/quarantine")).json()["items"]
    assert [x["id"] for x in q] == [7] and q[0]["score"] == 15.2
    assert c.post(e.url("/quarantine/8/release")).status_code == 404          # fremdes Postfach
    assert c.post(e.url("/quarantine/7/release")).json() == {"ok": True}
    assert c.delete(e.url("/quarantine/7")).status_code == 204
    assert [json.loads(b) for _m, p, b in calls if p == "/api/v1/edit/qitem"] == [{"items": [7], "attr": {"action": "release"}}]
    assert [json.loads(b) for _m, p, b in calls if p == "/api/v1/delete/qitem"] == [[7]]
    assert c.get(e.url("/spam-settings")).json() == {"low": None, "high": None, "default": True}
    assert c.put(e.url("/spam-settings"), json={"low": 9, "high": 5}).status_code == 422
    assert c.put(e.url("/spam-settings"), json={"low": 5, "high": 12.5}).json() == {"low": 5.0, "high": 12.5, "default": False}
    audit = su.execute("SELECT details::text AS d FROM ccm.audit WHERE org_id = %s AND action LIKE 'webmail.quarantine%%'",
                       (a["org"],)).fetchall()
    assert len(audit) == 2 and all("Gewinn" not in x["d"] and "@" not in x["d"] for x in audit)


# ===================================================================================================== Push, Benachrichtigungen, Signaturen
def test_push_notifications_and_signature_defaults(api, orgs, su, monkeypatch):
    a, b = orgs
    e = Env(api, su, a)
    c = e.c
    assert c.get("/api/webmail/push/config").json() == {"enabled": False, "vapid_public_key": None, "sending": False}
    monkeypatch.setenv("CCM_VAPID_PUBLIC_KEY", "BPub-Key_123")
    assert c.get("/api/webmail/push/config").json()["vapid_public_key"] == "BPub-Key_123"
    keys = {"p256dh": "B" + "a" * 86, "auth": "c" * 22}
    for ep in ("http://fcm.googleapis.com/fcm/send/x", "https://evil.example/push", "https://fcm.googleapis.com:8443/x",
               "https://user@fcm.googleapis.com/x"):
        assert c.post("/api/webmail/push/subscriptions", json={"endpoint": ep, "keys": keys}).status_code == 422
    assert c.post("/api/webmail/push/subscriptions", json={"endpoint": "https://fcm.googleapis.com/fcm/send/abc",
                                                           "keys": {"p256dh": "x", "auth": "y"}}).status_code == 422
    r = c.post("/api/webmail/push/subscriptions", json={"endpoint": "https://fcm.googleapis.com/fcm/send/abc", "keys": keys})
    assert r.status_code == 201
    sid = r.json()["subscription_id"]
    lst = c.get("/api/webmail/push/subscriptions").json()["items"]
    assert [x["endpoint_host"] for x in lst] == ["fcm.googleapis.com"] and "endpoint" not in lst[0]
    assert api(b).delete(f"/api/webmail/push/subscriptions/{sid}").status_code == 404
    assert c.delete(f"/api/webmail/push/subscriptions/{sid}").status_code == 204
    n = c.get("/api/webmail/notification-settings").json()
    assert n["new_mail"] is True and n["digest"] == "off"
    n = c.put("/api/webmail/notification-settings", json={"mentions": False, "digest": "daily"}).json()
    assert (n["mentions"], n["digest"], n["campaign_done"]) == (False, "daily", True)
    assert c.put("/api/webmail/notification-settings", json={"digest": "hourly"}).status_code == 422
    assert c.put("/api/webmail/notification-settings", json={"new_mail": "yes"}).status_code == 422
    sig = su.execute("""INSERT INTO ccm.signatures(org_id, user_id, name, body_html) VALUES (%s,%s,'Kurz','<p>Anna</p>')
                        RETURNING signature_id""", (a["org"], a["user"])).fetchone()["signature_id"]
    r = c.put(e.url("/signature-default"), json={"signature_id": str(sig)})
    assert r.status_code == 200 and r.json()["signature"]["name"] == "Kurz"
    assert c.get("/api/webmail/mailboxes").json()["items"][0]["default_signature_id"] == str(sig)
    assert c.put(e.url("/signature-default"), json={"signature_id": str(uuid.uuid4())}).status_code == 422
