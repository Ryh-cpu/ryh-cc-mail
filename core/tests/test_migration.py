"""Strang Migrationscenter: Ordnerzuordnung (Gmail/Zoho/M365, lokalisiert), Dubletten, Wiederaufnahme nach Absturz,
UIDVALIDITY-Wechsel, Größengrenze, Abbruch/Pause, Fortschritt, Bericht ohne Inhalte, SSRF-Prüfung, Verschlüsselung und
Löschung der Zugangsdaten, vCard/CSV-Voreinstellungen, Mandantentrennung, Rollen.

ALLE IMAP-Verbindungen sind Attrappen im Speicher (FakeConn mit derselben Schnittstelle wie migrate_imap.ImapConnection),
DNS ist ersetzt. Diese Tests belegen NICHT, dass echte Server (Gmail, Exchange Online, Zoho, Dovecot) so antworten;
die echten Antwort-Parser sind nur mit aufgezeichneten Beispielantworten geprüft."""
from __future__ import annotations

import base64
import json
import os
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

import psycopg
import pytest
from psycopg.rows import dict_row

from .conftest import _dsn, connect

KEY = base64.b64encode(b"m" * 32).decode()
PUBLIC_IP = "8.8.8.8"
SECRET_SUBJECT = "Geheim-Betreff-XYZ"
SECRET_FROM = "alice@secret-sender.test"


# ===================================================================================================== Attrappen
class FakeServer:
    def __init__(self):
        self.folders: dict[str, dict] = {}

    def add_folder(self, name, flags=(), delim="/", uidvalidity=1):
        self.folders[name] = {"delim": delim, "flags": frozenset(f.lower() for f in flags), "uidvalidity": uidvalidity,
                              "next": 1, "msgs": {}}
        return self

    def add(self, name, data: bytes, flags=(), date=None) -> int:
        f = self.folders[name]
        uid = f["next"]
        f["next"] += 1
        f["msgs"][uid] = (tuple(flags), date or datetime(2024, 1, 2, 3, 4, 5, tzinfo=timezone.utc), data)
        return uid

    def all_messages(self, name):
        return list(self.folders[name]["msgs"].values())


def msg(n: int, mid: str | None = None, size_pad: int = 0, subject: str = SECRET_SUBJECT) -> bytes:
    hdr = f"From: {SECRET_FROM}\r\nTo: info@ziel.test\r\nSubject: {subject} {n}\r\nDate: Tue, 2 Jan 2024 03:04:05 +0000\r\n"
    if mid is not False:
        hdr += f"Message-ID: <{mid or f'm{n}'}@quelle.test>\r\n"
    return (hdr + "\r\nInhalt " + str(n) + " " + "x" * size_pad + "\r\n").encode()


class FakeConn:
    def __init__(self, server: FakeServer, side: str, fail: dict | None = None):
        self.s, self.side, self.sel, self.fail, self.calls = server, side, None, dict(fail or {}), {}
        self.closed = False

    def _tick(self, op):
        self.calls[op] = self.calls.get(op, 0) + 1
        lim = self.fail.get(op)
        if lim is not None and self.calls[op] > lim:
            from ccm.migrate_imap import MigrationError
            raise MigrationError(f"{self.side}_connection_lost", retry=True)

    def list_folders(self):
        from ccm.migrate_imap import Folder
        return [Folder(n, f["delim"], f["flags"]) for n, f in self.s.folders.items()]

    def status(self, name):
        f = self.s.folders[name]
        return {"messages": len(f["msgs"]), "uidvalidity": f["uidvalidity"], "uidnext": f["next"]}

    def select(self, name):
        from ccm.migrate_imap import MigrationError
        if name not in self.s.folders:
            raise MigrationError("folder_unavailable")
        self.sel = name
        f = self.s.folders[name]
        return {"uidvalidity": f["uidvalidity"], "exists": len(f["msgs"])}

    def uids_after(self, last_uid):
        return sorted(u for u in self.s.folders[self.sel]["msgs"] if u > last_uid)

    def sizes(self, uids):
        return {u: len(self.s.folders[self.sel]["msgs"][u][2]) for u in uids}

    def fetch_meta(self, uids):
        from ccm.migrate_imap import MessageMeta
        out = []
        for u in uids:
            m = self.s.folders[self.sel]["msgs"].get(u)
            if not m:
                continue
            head = m[2].split(b"\r\n\r\n", 1)[0].split(b"\r\n")
            keep = b"\r\n".join(h for h in head if h.lower().split(b":")[0] in (b"message-id", b"date", b"subject"))
            out.append(MessageMeta(uid=u, size=len(m[2]), flags=m[0], internaldate=m[1], header=keep + b"\r\n\r\n"))
        return out

    def fetch_message(self, uid):
        self._tick("fetch_message")
        m = self.s.folders[self.sel]["msgs"].get(uid)
        return m[2] if m else None

    def ensure_folder(self, name):
        if name not in self.s.folders:
            self.s.add_folder(name)

    def append(self, name, flags, internaldate, data):
        self.calls["append"] = self.calls.get("append", 0) + 1
        self.s.add(name, data, flags, internaldate)
        lim = self.fail.get("append_after_store")
        if lim is not None and self.calls["append"] > lim:
            from ccm.migrate_imap import MigrationError
            raise MigrationError("target_connection_lost", retry=True)

    def has_message_id(self, name, message_id):
        from ccm.migrate_imap import parse_message_id
        return any(parse_message_id(d) == message_id for _, _, d in self.s.folders.get(name, {"msgs": {}})["msgs"].values())

    def close(self):
        self.closed = True


class Env:
    """Quelle/Ziel-Attrappen für den Worker."""

    def __init__(self, monkeypatch):
        from ccm import w_migration
        self.src, self.tgt = FakeServer(), FakeServer()
        self.tgt.add_folder("INBOX").add_folder("Sent", ["\\Sent"]).add_folder("Drafts", ["\\Drafts"]) \
            .add_folder("Trash", ["\\Trash"]).add_folder("Junk", ["\\Junk"]).add_folder("Archive", ["\\Archive"])
        self.src_fail: dict = {}
        self.tgt_fail: dict = {}
        self.logins = []
        self.target_logins = []

        def cs(project, user, secret):
            self.logins.append((project["host"], user, secret))
            if secret == "wrong":
                from ccm.migrate_imap import MigrationError
                raise MigrationError("source_auth_failed")
            return FakeConn(self.src, "source", self.src_fail)

        def ct(address):
            self.target_logins.append(address)
            return FakeConn(self.tgt, "target", self.tgt_fail)
        monkeypatch.setattr(w_migration, "CONNECT_SOURCE", cs)
        monkeypatch.setattr(w_migration, "CONNECT_TARGET", ct)


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    from ccm import app as A
    from ccm import migrate_imap as M
    from ccm import w_migration as W
    monkeypatch.setenv("CCM_MIGRATION_KEY", KEY)
    monkeypatch.setenv("CCM_IMAP_HOST", "imap.internal.test")
    monkeypatch.setenv("CCM_IMAP_MASTER_USER", "ccm-master")
    monkeypatch.setenv("CCM_IMAP_MASTER_PASS", "master-pass-test")
    monkeypatch.setattr(M, "RESOLVE", lambda h, p: [PUBLIC_IP])
    monkeypatch.setattr(W, "MAX_MPS", 0.0)
    monkeypatch.setattr(W, "MAX_BPS", 0.0)
    monkeypatch.setattr(W, "SLICE_SECONDS", 60.0)
    monkeypatch.setattr(W, "SLEEP", lambda s: None)
    A.LIMIT.hits.clear()


@contextmanager
def as_worker():
    from psycopg_pool import ConnectionPool

    from ccm import db
    old = db._pool
    p = ConnectionPool(_dsn("ccm_worker"), min_size=1, max_size=2, kwargs={"row_factory": dict_row, "autocommit": False}, open=True)
    db._pool = p
    try:
        yield
    finally:
        db._pool = old
        p.close()


def isolate(su, org):
    su.execute("""UPDATE ccm.migration_jobs SET next_attempt_at = now() + interval '1 day',
                         preflight_state = CASE WHEN preflight_state IN ('requested','running') THEN 'failed' ELSE preflight_state END
                   WHERE org_id <> %s""", (org,))


def work(su, org, n: int = 20) -> int:
    from ccm import w_migration as W
    isolate(su, org)
    total = 0
    with as_worker():
        for _ in range(n):
            k = W.preflight_round() + W.copy_round()
            total += k
            if not k:
                break
    return total


def mailbox(su, org: str, quota: int = 1024 * 1048576, synced: bool = True) -> str:
    dom = f"m{uuid.uuid4().hex[:10]}.vn"
    did = su.execute("""INSERT INTO ccm.mail_domains(org_id, domain, purpose, status, verify_token, verified_at, sync_state,
                                                      mailcow_synced_at)
                        VALUES (%s,%s,'business','active',%s, now(),'synced', now()) RETURNING domain_id""",
                     (org, dom, "a" * 32)).fetchone()["domain_id"]
    return str(su.execute("""INSERT INTO ccm.mailboxes(org_id, domain_id, local_part, address, kind, display_name, quota_bytes,
                                                       sync_state)
                             VALUES (%s,%s,'info','x','shared','Info',%s,%s) RETURNING mailbox_id""",
                          (org, did, quota, "synced" if synced else "pending_infrastructure")).fetchone()["mailbox_id"])


def project(c, source_type="imap_generic", host="imap.provider-example.com", **kw) -> dict:
    body = {"name": "Umzug", "source_type": source_type, **({"host": host} if host else {}), **kw}
    r = c.post("/api/migration/projects", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def job(c, pid, mb, password="app-pass-123", user="lan@old-provider.test") -> dict:
    body = {"mailbox_id": mb, "source_username": user}
    if password is not None:
        body["password"] = password
    r = c.post(f"/api/migration/projects/{pid}/jobs", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def prepared(api, su, orgs, monkeypatch, source_type="imap_generic", host="imap.provider-example.com", quota=1024 * 1048576,
             **popts):
    o = orgs[0]
    c = api(o)
    env = Env(monkeypatch)
    mb = mailbox(su, o["org"], quota)
    p = project(c, source_type, host, **popts)
    j = job(c, p["project_id"], mb)
    return c, env, o, p, j, mb


def preflight(c, su, org, jid) -> dict:
    assert c.post(f"/api/migration/jobs/{jid}/preflight").status_code == 202
    work(su, org, 2)
    j = c.get(f"/api/migration/jobs/{jid}").json()
    assert j["preflight_state"] == "ok", j
    return j


def start(c, su, org, jid) -> dict:
    r = c.post(f"/api/migration/jobs/{jid}/start")
    assert r.status_code == 200, r.text
    return r.json()


# ===================================================================================================== Ordnerzuordnung (rein)
def F(name, flags=(), delim="/"):
    from ccm.migrate_imap import Folder
    return Folder(name, delim, frozenset(f.lower() for f in flags))


def plan_map(folders, st="imap_generic", **opts):
    from ccm.migrate_imap import plan_folders
    return {p["source_name"]: p for p in plan_folders(folders, st, opts)}


def test_folder_mapping_gmail_labels_and_localised():
    p = plan_map([F("INBOX"), F("[Gmail]", ["\\Noselect"]), F("[Gmail]/Sent Mail", ["\\Sent"]), F("[Gmail]/All Mail", ["\\All"]),
                  F("[Gmail]/Spam", ["\\Junk"]), F("[Gmail]/Trash", ["\\Trash"]), F("[Gmail]/Starred", ["\\Flagged"]),
                  F("[Gmail]/Important", ["\\Important"]), F("[Gmail]/Drafts", ["\\Drafts"]), F("Kunden/Projekt A"),
                  F("[Google Mail]/Gesendet"), F("[Google Mail]/Alle Nachrichten"), F("[Google Mail]/Entwürfe"),
                  F("[Gmail]/Thư đã gửi"), F("[Gmail]/Chats")], "google")
    assert p["INBOX"]["target_name"] == "INBOX" and p["INBOX"]["position"] == 0
    assert (p["[Gmail]/Sent Mail"]["special_use"], p["[Gmail]/Sent Mail"]["target_name"]) == ("sent", "Sent")
    assert p["[Gmail]"]["exclude_reason"] == "not_selectable"
    am = p["[Gmail]/All Mail"]
    assert am["selected"] and am["target_name"] == "Archive" and am["dedupe_scope"] == "global"
    assert am["position"] > max(x["position"] for x in p.values() if x["special_use"] != "all")   # zuletzt
    assert p["[Gmail]/Spam"]["exclude_reason"] == "spam_excluded" and p["[Gmail]/Trash"]["exclude_reason"] == "trash_excluded"
    assert p["[Gmail]/Starred"]["exclude_reason"] == "virtual_folder" == p["[Gmail]/Important"]["exclude_reason"]
    assert p["Kunden/Projekt A"]["target_name"] == "Kunden/Projekt A" and p["Kunden/Projekt A"]["selected"]
    assert p["[Google Mail]/Gesendet"]["special_use"] == "sent"
    assert p["[Google Mail]/Alle Nachrichten"]["special_use"] == "all"
    assert p["[Google Mail]/Entwürfe"]["target_name"] == "Drafts"
    assert p["[Gmail]/Thư đã gửi"]["special_use"] == "sent"
    assert p["[Gmail]/Chats"]["exclude_reason"] == "non_mail_folder"
    # Optionen: All Mail ausschließen, Papierkorb/Spam mitnehmen
    q = plan_map([F("[Gmail]/All Mail", ["\\All"]), F("[Gmail]/Spam", ["\\Junk"]), F("[Gmail]/Trash", ["\\Trash"])], "google",
                 gmail_all_mail="exclude", exclude_spam=False, exclude_trash=False)
    assert q["[Gmail]/All Mail"]["exclude_reason"] == "all_mail_excluded"
    assert q["[Gmail]/Spam"]["selected"] and q["[Gmail]/Spam"]["target_name"] == "Junk"
    assert q["[Gmail]/Trash"]["selected"] and q["[Gmail]/Trash"]["target_name"] == "Trash"


def test_folder_mapping_zoho_and_m365_localised():
    z = plan_map([F("INBOX"), F("Sent"), F("Drafts"), F("Spam"), F("Trash"), F("Templates"), F("Entwürfe"), F("Outbox"),
                  F("Kunden/Sent")], "zoho")
    assert z["Sent"]["target_name"] == "Sent" and z["Drafts"]["target_name"] == "Drafts" and z["Entwürfe"]["special_use"] == "drafts"
    assert z["Spam"]["exclude_reason"] == "spam_excluded" and z["Trash"]["exclude_reason"] == "trash_excluded"
    assert z["Templates"]["selected"] and z["Templates"]["special_use"] == "none"
    assert z["Outbox"]["exclude_reason"] == "non_mail_folder"
    assert z["Kunden/Sent"]["special_use"] == "none" and z["Kunden/Sent"]["target_name"] == "Kunden/Sent"
    m = plan_map([F("INBOX"), F("Gesendete Elemente"), F("Gelöschte Elemente"), F("Junk-E-Mail"), F("Entwürfe"), F("Archiv"),
                  F("Kalender"), F("Kalender/Geburtstage"), F("Kontakte"), F("Aufgaben"), F("Synchronisierungsprobleme"),
                  F("Synchronisierungsprobleme/Konflikte"), F("Unterhaltungsverlauf"), F("Mục đã Gửi"), F("Thư Rác"),
                  F("Sent Items"), F("Deleted Items"), F("Junk Email"), F("Calendar"), F("Notes")], "microsoft")
    assert m["Gesendete Elemente"]["target_name"] == "Sent" and m["Sent Items"]["target_name"] == "Sent"
    assert m["Gelöschte Elemente"]["special_use"] == "trash" and m["Deleted Items"]["special_use"] == "trash"
    assert m["Junk-E-Mail"]["special_use"] == "junk" and m["Junk Email"]["special_use"] == "junk"
    assert m["Archiv"]["target_name"] == "Archive" and m["Archiv"]["selected"]
    assert m["Mục đã Gửi"]["special_use"] == "sent" and m["Thư Rác"]["special_use"] == "junk"
    for n in ("Kalender", "Kalender/Geburtstage", "Kontakte", "Aufgaben", "Synchronisierungsprobleme",
              "Synchronisierungsprobleme/Konflikte", "Unterhaltungsverlauf", "Calendar", "Notes"):
        assert m[n]["exclude_reason"] == "non_mail_folder", n


def test_folder_mapping_inbox_namespace_and_sanitising():
    from ccm.migrate_imap import sanitize_component
    p = plan_map([F("INBOX", delim="."), F("INBOX.Sent", delim="."), F("INBOX.Drafts", delim="."), F("INBOX.Projekte", delim="."),
                  F("INBOX.Projekte.2024", delim="."), F("INBOX.a/b*c", delim=".")])
    assert p["INBOX.Sent"]["target_name"] == "Sent" and p["INBOX.Drafts"]["special_use"] == "drafts"
    assert p["INBOX.Projekte.2024"]["target_name"] == "Projekte/2024"
    assert p["INBOX.a/b*c"]["target_name"] == "a_b_c"
    assert sanitize_component("..") == "_" and sanitize_component("\x00x%") == "_x_"


def test_mutf7_and_parsers():
    from ccm import migrate_imap as M
    assert M.mutf7_encode("Entwürfe") == "Entw&APw-rfe" and M.mutf7_decode("Entw&APw-rfe") == "Entwürfe"
    for s in ("Thư đã gửi", "A&B", "日本語", "😀 Emoji", "[Gmail]/Gesendet"):
        assert M.mutf7_decode(M.mutf7_encode(s)) == s
    assert M.quote_mailbox('a"b') == '"a\\"b"'
    fl = M.parse_list([b'(\\HasNoChildren \\Sent) "/" "[Gmail]/Sent Mail"', b'(\\Noselect \\HasChildren) "/" "[Gmail]"',
                       b'(\\HasNoChildren) "." INBOX.Entw&APw-rfe', (b'(\\HasNoChildren) "/" {11}', b'Hello World'),
                       b'(\\HasNoChildren) NIL "Flat"'])
    assert [(f.name, f.delimiter) for f in fl] == [("[Gmail]/Sent Mail", "/"), ("[Gmail]", "/"), ("INBOX.Entwürfe", "."),
                                                   ("Hello World", "/"), ("Flat", None)]
    assert "\\sent" in fl[0].flags and "\\noselect" in fl[1].flags
    assert M.parse_status([b'"INBOX" (MESSAGES 3 UIDVALIDITY 77 UIDNEXT 9)']) == {"messages": 3, "uidvalidity": 77, "uidnext": 9}
    assert M.parse_search([b"4 2 9"]) == [2, 4, 9]
    meta = M.parse_fetch_meta([
        (b'1 (UID 11 RFC822.SIZE 1200 FLAGS (\\Seen $Forwarded) INTERNALDATE "02-Jan-2024 03:04:05 +0100" '
         b'BODY[HEADER.FIELDS (MESSAGE-ID DATE SUBJECT)] {40}', b"Message-ID: <A@B>\r\nSubject: x\r\n\r\n"), b")",
        (b'2 (UID 12 RFC822.SIZE 5 BODY[HEADER.FIELDS (MESSAGE-ID DATE SUBJECT)] {2}', b"\r\n"),
        b' FLAGS (\\Answered) INTERNALDATE " 7-Feb-2024 10:00:00 +0000")'])
    assert [(m.uid, m.size) for m in meta] == [(11, 1200), (12, 5)]
    assert meta[0].flags == ("\\Seen", "$Forwarded") and meta[0].internaldate.utcoffset() == timedelta(hours=1)
    assert meta[1].flags == ("\\Answered",) and meta[1].internaldate.day == 7
    assert M.parse_message_id(meta[0].header) == "<a@b>"
    assert M.parse_fetch_body([(b"1 (UID 11 BODY[] {3}", b"abc"), b")"]) == {11: b"abc"}
    assert M.clean_flags(["\\Seen", "\\Recent", "\\Deleted", "$Label1", "bad flag", "\\Flagged"]) == ["\\Seen", "$Label1", "\\Flagged"]


def test_dedupe_key_and_hash():
    from ccm import migrate_imap as M
    d = datetime(2024, 1, 1, tzinfo=timezone.utc)
    a = M.MessageMeta(1, 100, (), d, b"Message-ID: <X@Y>\r\n")
    b = M.MessageMeta(99, 100, ("\\Seen",), d, b"Message-ID:\r\n <x@y>\r\n")       # gefaltet, andere UID/Flags
    c = M.MessageMeta(2, 101, (), d, b"Message-ID: <X@Y>\r\n")
    assert M.message_key(a) == M.message_key(b) != M.message_key(c)
    n1, n2 = M.MessageMeta(3, 50, (), d, b"Subject: a\r\n"), M.MessageMeta(4, 50, (), d, b"Subject: b\r\n")
    assert M.message_key(n1) != M.message_key(n2)
    h = M.dedupe_hash(b"s" * 32, "f:INBOX", M.message_key(a))
    assert len(h) == 32 and h != M.dedupe_hash(b"t" * 32, "f:INBOX", M.message_key(a))
    assert b"x@y" not in h


# ===================================================================================================== SSRF
def test_ssrf_host_validation(monkeypatch):
    from ccm import migrate_imap as M
    for ip in ("10.0.0.5", "127.0.0.1", "169.254.169.254", "100.100.100.200", "100.64.1.1", "172.16.3.4", "192.168.1.1",
               "0.0.0.0", "::1", "fe80::1", "fd00::1", "::ffff:10.0.0.1", "64:ff9b::a00:1", "2002:a00:1::", "224.0.0.1",
               "198.51.100.7", "168.63.129.16", "fd00:ec2::254"):
        assert not M.ip_allowed(ip), ip
    for ip in ("8.8.8.8", "2001:4860:4860::8888", "::ffff:8.8.8.8"):
        assert M.ip_allowed(ip), ip

    def code(host, port=993, sec="ssl", ips=(PUBLIC_IP,)):
        monkeypatch.setattr(M, "RESOLVE", lambda h, p: list(ips))
        try:
            M.validate_source(host, port, sec)
            return "ok"
        except M.MigrationError as e:
            return e.code
    assert code("imap.gmail.com") == "ok"
    assert code("IMAP.Gmail.com.") == "ok"
    assert code("imap.evil.test", ips=["127.0.0.1"]) == "host_blocked"
    assert code("rebind.example-dns.com", ips=[PUBLIC_IP, "10.1.2.3"]) == "host_blocked"     # gemischte Antwort
    assert code("meta.example-dns.com", ips=["169.254.169.254"]) == "host_blocked"
    assert code("v6.example-dns.com", ips=["::ffff:192.168.0.1"]) == "host_blocked"
    assert code("localhost") in ("host_invalid", "host_blocked") and code("imap.localhost") == "host_blocked"
    assert code("mail.internal") == "host_blocked"
    assert code("box.tail1234.ts.net") == "host_blocked"
    assert code("10.0.0.1") == "host_invalid" and code("[::1]") == "host_invalid" and code("http://x.com") == "host_invalid"
    assert code("imap.gmail.com", 993, "starttls") == "port_not_allowed"
    assert code("imap.gmail.com", 143, "ssl") == "port_not_allowed"
    assert code("imap.gmail.com", 25, "ssl") == "port_not_allowed"
    assert code("imap.gmail.com", 143, "starttls") == "ok"
    assert code("nx.example-dns.com", ips=[]) == "host_unresolvable"


def test_ssrf_via_api_and_presets(api, orgs, monkeypatch):
    from ccm import migrate_imap as M
    c = api(orgs[0])
    monkeypatch.setattr(M, "RESOLVE", lambda h, p: ["192.168.10.10"])
    r = c.post("/api/migration/projects", json={"name": "x", "source_type": "imap_generic", "host": "imap.intranet-co.com"})
    assert (r.status_code, r.json()["details"]["fields"]["host"]) == (422, "host_blocked")
    monkeypatch.setattr(M, "RESOLVE", lambda h, p: [PUBLIC_IP])
    r = c.post("/api/migration/projects", json={"name": "x", "source_type": "imap_generic", "host": "imap.x.com", "port": 110})
    assert r.status_code == 422
    r = c.post("/api/migration/projects", json={"name": "x", "source_type": "zoho", "host": "imap.evil-zoho.com"})
    assert (r.status_code, r.json()["details"]["fields"]["host"]) == (422, "not_allowed_for_source_type")
    r = c.post("/api/migration/projects", json={"name": "x", "source_type": "imap_generic", "host": "imap.x.com",
                                                "options": {"insecure": True}})
    assert r.status_code == 422                                                           # keine unsichere Option
    g = project(c, "google", None)
    assert (g["host"], g["port"], g["security"], g["auth_method"]) == ("imap.gmail.com", 993, "ssl", "password")
    m = project(c, "microsoft", None)
    assert m["auth_method"] == "oauth2" and m["oauth_available"] is False
    z = project(c, "zoho", "imap.zoho.eu")
    assert z["host"] == "imap.zoho.eu" and z["options"]["max_message_bytes"] == 50 * 1048576
    s = project(c, "imap_generic", "mail.provider-example.com", port=143)
    assert s["security"] == "starttls"
    src = c.get("/api/migration/sources").json()
    assert {x["source_type"] for x in src["items"]} == {"imap_generic", "zoho", "google", "microsoft"}
    assert "google_app_password_requires_2sv" in next(x for x in src["items"] if x["source_type"] == "google")["notes"]


# ===================================================================================================== Zugangsdaten
def test_credentials_encrypted_write_only_and_wiped(api, orgs, su, monkeypatch):
    from ccm import w_migration as W
    from ccm.security import unseal
    c, env, o, p, j, mb = prepared(api, su, orgs, monkeypatch)
    jid = j["job_id"]
    assert j["credentials"]["present"] is True and "app-pass-123" not in json.dumps(j)
    exp = datetime.fromisoformat(j["credentials"]["expires_at"])
    assert timedelta(days=6, hours=23) < exp - datetime.now(timezone.utc) <= timedelta(days=7)
    row = su.execute("SELECT cred_enc FROM ccm.migration_jobs WHERE job_id = %s", (jid,)).fetchone()
    blob = bytes(row["cred_enc"])
    assert b"app-pass-123" not in blob and blob[:1] == b"\x01"
    d = json.loads(unseal(blob, f"ccm-migration:{jid}", env={"CCM_SECRET_KEY": KEY}))
    assert d == {"u": "lan@old-provider.test", "p": "app-pass-123"}
    with pytest.raises(Exception):
        unseal(blob, "ccm-migration:" + str(uuid.uuid4()), env={"CCM_SECRET_KEY": KEY})      # AAD bindet an den Job
    # API-Rolle kann die Spalte nicht lesen
    with connect("ccm_app") as a:
        a.execute("SELECT set_config('ccm.org_id', %s, false)", (o["org"],))
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            a.execute("SELECT cred_enc FROM ccm.migration_jobs WHERE job_id = %s", (jid,))
    # Neue Zugangsdaten: Antwort ohne Werte; Protokoll ohne Passwort
    r = c.put(f"/api/migration/jobs/{jid}/credentials", json={"password": "neues-geheimnis-77"})
    assert r.status_code == 200 and "neues-geheimnis-77" not in r.text and r.json()["present"] is True
    aud = su.execute("SELECT action, details::text AS d FROM ccm.audit WHERE org_id = %s", (o["org"],)).fetchall()
    assert any(a["action"] == "migration.job.credentials_set" for a in aud)
    assert not any("geheimnis" in a["d"] or "app-pass" in a["d"] for a in aud)
    assert c.put(f"/api/migration/jobs/{jid}/credentials", json={"password": ""}).status_code == 422
    # Ablauf nach 7 Tagen: Housekeeping löscht
    su.execute("UPDATE ccm.migration_jobs SET cred_expires_at = now() - interval '1 minute' WHERE job_id = %s", (jid,))
    with as_worker():
        W.housekeeping_round(force=True)
    r = su.execute("SELECT cred_enc, cred_wiped_at FROM ccm.migration_jobs WHERE job_id = %s", (jid,)).fetchone()
    assert r["cred_enc"] is None and r["cred_wiped_at"] is not None
    assert c.get(f"/api/migration/jobs/{jid}").json()["credentials"]["present"] is False
    assert c.post(f"/api/migration/jobs/{jid}/preflight").status_code == 409             # credentials_required
    # ohne Schlüssel kein Speichern
    monkeypatch.delenv("CCM_MIGRATION_KEY")
    r = c.put(f"/api/migration/jobs/{jid}/credentials", json={"password": "x"})
    assert (r.status_code, r.json()["error"]) == (503, "migration_key_missing")


# ===================================================================================================== Kopieren
def seed_basic(env):
    s = env.src
    s.add_folder("INBOX").add_folder("Sent", ["\\Sent"]).add_folder("Spam", ["\\Junk"]).add_folder("Kunden/Projekt A")
    d1 = datetime(2023, 5, 6, 7, 8, 9, tzinfo=timezone(timedelta(hours=7)))
    s.add("INBOX", msg(1), ["\\Seen", "\\Flagged", "\\Recent"], d1)
    s.add("INBOX", msg(2), [])
    s.add("INBOX", msg(2), [])                                             # Dublette im selben Ordner
    s.add("INBOX", msg(3), ["\\Deleted"])                                  # zum Löschen markiert → übersprungen
    s.add("INBOX", msg(4, size_pad=3 * 1048576))                           # zu groß bei 1 MB Grenze
    s.add("Sent", msg(5), ["\\Seen"])
    s.add("Spam", msg(6))
    s.add("Kunden/Projekt A", msg(7, mid=False), ["$Label1"])
    return d1


def test_copy_full_run_flags_dedupe_sizes_progress_report(api, orgs, su, monkeypatch):
    c, env, o, p, j, mb = prepared(api, su, orgs, monkeypatch, options={"max_message_bytes": 1048576})
    d1 = seed_basic(env)
    jid = j["job_id"]
    pf = preflight(c, su, o["org"], jid)["preflight"]
    assert pf["selected_messages"] == 7 and pf["too_large_messages"] == 1 and "messages_too_large" in pf["warnings"]
    folders = {f["source_name"]: f for f in c.get(f"/api/migration/jobs/{jid}/folders").json()["items"]}
    assert folders["Spam"]["selected"] is False and folders["Spam"]["exclude_reason"] == "spam_excluded"
    assert start(c, su, o["org"], jid)["status"] == "queued"
    work(su, o["org"])
    j = c.get(f"/api/migration/jobs/{jid}").json()
    assert j["status"] == "completed", j
    assert (j["messages_done"], j["messages_duplicate"], j["messages_skipped"], j["messages_failed"]) == (4, 1, 2, 0)
    assert j["progress"] == 100.0 and j["id"] == jid and j["provider"] == "imap" and j["duplicates_skipped"] == 1
    assert j["credentials"]["present"] is False                                          # nach Abschluss gelöscht
    inbox = env.tgt.all_messages("INBOX")
    assert len(inbox) == 2
    first = next(m for m in inbox if b"Inhalt 1 " in m[2])
    assert set(first[0]) == {"\\Seen", "\\Flagged"} and first[1] == d1                  # Flags und INTERNALDATE
    assert len(env.tgt.all_messages("Sent")) == 1 and len(env.tgt.all_messages("Kunden/Projekt A")) == 1
    assert env.tgt.all_messages("Kunden/Projekt A")[0][0] == ("$Label1",)
    assert len(env.tgt.all_messages("Junk")) == 0
    assert env.target_logins and all(a.endswith(".vn") for a in env.target_logins)
    # Bericht: Zahlen, Gründe, keine Inhalte/fremden Adressen
    rep = c.get(f"/api/migration/jobs/{jid}/report").json()
    assert rep["totals"]["messages_copied"] == 4 and rep["issues_by_reason"] == {"marked_deleted": 1, "too_large": 1}
    assert {i["reason"] for i in rep["issues"]} == {"marked_deleted", "too_large"}
    assert rep["job"]["target_mailbox"].startswith("info@") and rep["job"]["source_account"] == "lan@old-provider.test"
    csv_ = c.get(f"/api/migration/jobs/{jid}/report?format=csv")
    assert csv_.status_code == 200 and csv_.headers["content-type"].startswith("text/csv")
    for text in (json.dumps(rep), csv_.text):
        assert SECRET_SUBJECT not in text and SECRET_FROM not in text and "quelle.test" not in text and "Inhalt" not in text
    dd = su.execute("SELECT count(*) AS n FROM ccm.migration_dedupe WHERE job_id = %s", (jid,)).fetchone()["n"]
    assert dd == 8                                                                        # je Nachricht Ordner- + Global-Hash
    prog = c.get(f"/api/migration/jobs/{jid}/progress").json()
    assert prog["percent"] == 100.0 and prog["folders_done"] == prog["folders_total"] == 3
    aud = su.execute("SELECT string_agg(details::text, ' ') AS d FROM ccm.audit WHERE org_id = %s", (o["org"],)).fetchone()["d"]
    assert SECRET_SUBJECT not in aud and "app-pass" not in aud


def test_gmail_labels_and_all_mail_archive(api, orgs, su, monkeypatch):
    c, env, o, p, j, mb = prepared(api, su, orgs, monkeypatch, "google", None)
    s = env.src
    s.add_folder("INBOX").add_folder("[Gmail]", ["\\Noselect"]).add_folder("[Gmail]/All Mail", ["\\All"]) \
        .add_folder("[Gmail]/Sent Mail", ["\\Sent"]).add_folder("Projekte").add_folder("[Gmail]/Starred", ["\\Flagged"])
    for name, n in (("INBOX", 1), ("Projekte", 1), ("[Gmail]/All Mail", 1), ("[Gmail]/Sent Mail", 2), ("[Gmail]/All Mail", 2),
                    ("[Gmail]/All Mail", 3), ("[Gmail]/Starred", 1)):
        s.add(name, msg(n))
    jid = j["job_id"]
    preflight(c, su, o["org"], jid)
    start(c, su, o["org"], jid)
    work(su, o["org"])
    assert c.get(f"/api/migration/jobs/{jid}").json()["status"] == "completed"
    assert len(env.tgt.all_messages("INBOX")) == 1 and len(env.tgt.all_messages("Projekte")) == 1    # Label → Ordner
    assert len(env.tgt.all_messages("Sent")) == 1
    arch = env.tgt.all_messages("Archive")
    assert len(arch) == 1 and b"Inhalt 3 " in arch[0][2]                    # nur Nachricht ohne anderes Label
    assert "[Gmail]/Starred" not in env.tgt.folders


def test_resume_after_crash_mid_folder(api, orgs, su, monkeypatch):
    c, env, o, p, j, mb = prepared(api, su, orgs, monkeypatch)
    env.src.add_folder("INBOX")
    for n in range(1, 11):
        env.src.add("INBOX", msg(n))
    jid = j["job_id"]
    preflight(c, su, o["org"], jid)
    start(c, su, o["org"], jid)
    env.src_fail["fetch_message"] = 4                       # Verbindung bricht nach 4 Nachrichten ab
    work(su, o["org"], 1)
    row = su.execute("SELECT * FROM ccm.migration_jobs WHERE job_id = %s", (jid,)).fetchone()
    assert row["status"] == "queued" and row["wait_reason"] == "retry_backoff" and row["last_error"] == "source_connection_lost"
    assert row["attempts"] == 1 and row["next_attempt_at"] > datetime.now(timezone.utc) + timedelta(seconds=30)
    f = su.execute("SELECT last_uid, uidvalidity FROM ccm.migration_folders WHERE job_id = %s AND source_name = 'INBOX'",
                   (jid,)).fetchone()
    assert f["last_uid"] == 4 and f["uidvalidity"] == 1
    assert len(env.tgt.all_messages("INBOX")) == 4
    env.src_fail.clear()
    su.execute("UPDATE ccm.migration_jobs SET next_attempt_at = now() WHERE job_id = %s", (jid,))
    work(su, o["org"])
    assert c.get(f"/api/migration/jobs/{jid}").json()["status"] == "completed"
    assert len(env.tgt.all_messages("INBOX")) == 10                         # keine Duplikate, nichts fehlt


def test_crash_after_append_before_checkpoint(api, orgs, su, monkeypatch):
    """APPEND gelang, dann Verbindungsabbruch vor dem Festschreiben: Wiederaufnahme erkennt die Nachricht im Ziel."""
    c, env, o, p, j, mb = prepared(api, su, orgs, monkeypatch)
    env.src.add_folder("INBOX")
    for n in range(1, 6):
        env.src.add("INBOX", msg(n))
    jid = j["job_id"]
    preflight(c, su, o["org"], jid)
    start(c, su, o["org"], jid)
    env.tgt_fail["append_after_store"] = 2                  # 3. APPEND speichert, meldet dann Fehler
    work(su, o["org"], 1)
    f = su.execute("SELECT last_uid, inflight_uid FROM ccm.migration_folders WHERE job_id = %s", (jid,)).fetchone()
    assert (f["last_uid"], f["inflight_uid"]) == (2, 3)
    assert len(env.tgt.all_messages("INBOX")) == 3
    env.tgt_fail.clear()
    su.execute("UPDATE ccm.migration_jobs SET next_attempt_at = now() WHERE job_id = %s", (jid,))
    work(su, o["org"])
    assert c.get(f"/api/migration/jobs/{jid}").json()["messages_done"] == 5
    assert len(env.tgt.all_messages("INBOX")) == 5                          # Nachricht 3 nicht doppelt


def test_uidvalidity_change_refetch_with_dedupe(api, orgs, su, monkeypatch):
    c, env, o, p, j, mb = prepared(api, su, orgs, monkeypatch)
    env.src.add_folder("INBOX", uidvalidity=5)
    for n in range(1, 7):
        env.src.add("INBOX", msg(n))
    jid = j["job_id"]
    preflight(c, su, o["org"], jid)
    start(c, su, o["org"], jid)
    env.src_fail["fetch_message"] = 3
    work(su, o["org"], 1)
    assert len(env.tgt.all_messages("INBOX")) == 3
    # Server baut den Ordner neu auf: neue UIDVALIDITY, neue UIDs, zusätzlich eine neue Nachricht
    old = env.src.all_messages("INBOX")
    env.src.add_folder("INBOX", uidvalidity=6)
    for fl, dt, data in old:
        env.src.add("INBOX", data, fl, dt)
    env.src.add("INBOX", msg(7))
    env.src_fail.clear()
    su.execute("UPDATE ccm.migration_jobs SET next_attempt_at = now() WHERE job_id = %s", (jid,))
    work(su, o["org"])
    j = c.get(f"/api/migration/jobs/{jid}").json()
    assert j["status"] == "completed" and len(env.tgt.all_messages("INBOX")) == 7
    assert j["messages_duplicate"] == 3
    f = c.get(f"/api/migration/jobs/{jid}/folders").json()["items"][0]
    assert f["uidvalidity_resets"] == 1


def test_pause_resume_cancel_and_waiting_states(api, orgs, su, monkeypatch):
    from ccm import w_migration as W
    c, env, o, p, j, mb = prepared(api, su, orgs, monkeypatch)
    env.src.add_folder("INBOX")
    for n in range(1, 9):
        env.src.add("INBOX", msg(n))
    jid = j["job_id"]
    preflight(c, su, o["org"], jid)
    # Ziel-Infrastruktur fehlt → wartet
    monkeypatch.delenv("CCM_IMAP_HOST")
    j = start(c, su, o["org"], jid)
    assert j["status"] == "target_pending_infrastructure" and j["target"]["infrastructure_ready"] is False
    work(su, o["org"], 2)
    assert su.execute("SELECT status FROM ccm.migration_jobs WHERE job_id = %s", (jid,)).fetchone()["status"] == \
        "target_pending_infrastructure"
    assert not env.tgt.all_messages("INBOX")
    monkeypatch.setenv("CCM_IMAP_HOST", "imap.internal.test")
    # Pause mitten im Lauf (Zeitscheibe erlaubt nur 3 Nachrichten über die Throttle-Attrappe)
    calls = {"n": 0}

    def sleep_then_pause(_s):
        calls["n"] += 1
        if calls["n"] == 2:
            su.execute("UPDATE ccm.migration_jobs SET status = 'paused' WHERE job_id = %s", (jid,))
    monkeypatch.setattr(W, "MAX_MPS", 1e9)
    monkeypatch.setattr(W, "SLEEP", sleep_then_pause)
    monkeypatch.setattr(W, "_throttle", lambda sent, deadline: sleep_then_pause(0))
    su.execute("UPDATE ccm.migration_jobs SET next_attempt_at = now() WHERE job_id = %s", (jid,))
    work(su, o["org"], 1)
    j = c.get(f"/api/migration/jobs/{jid}").json()
    assert j["status"] == "paused" and j["messages_done"] == 3 and j["worker_active"] is False
    assert 0 < j["progress"] < 100
    assert c.post(f"/api/migration/jobs/{jid}/pause").status_code == 409
    assert c.post(f"/api/migration/jobs/{jid}/resume").json()["status"] == "queued"
    # Abbruch, während der Worker den Job hält → cancelling → cancelled, Zugangsdaten gelöscht
    su.execute("UPDATE ccm.migration_jobs SET lease_until = now() + interval '1 minute' WHERE job_id = %s", (jid,))
    assert c.post(f"/api/migration/jobs/{jid}/cancel").json()["status"] == "cancelling"
    assert c.delete(f"/api/migration/jobs/{jid}").status_code == 409
    su.execute("UPDATE ccm.migration_jobs SET lease_until = NULL WHERE job_id = %s", (jid,))
    work(su, o["org"], 2)
    r = su.execute("SELECT status, cred_enc FROM ccm.migration_jobs WHERE job_id = %s", (jid,)).fetchone()
    assert r["status"] == "cancelled" and r["cred_enc"] is None
    assert len(env.tgt.all_messages("INBOX")) == 3                         # bereits Kopiertes bleibt
    assert c.post(f"/api/migration/jobs/{jid}/resume").status_code == 409
    assert c.delete(f"/api/migration/jobs/{jid}").status_code == 204


def test_start_checks_quota_oauth_auth_failure(api, orgs, su, monkeypatch):
    c, env, o, p, j, mb = prepared(api, su, orgs, monkeypatch, quota=52428800)
    env.src.add_folder("INBOX")
    for n in range(1, 4):
        env.src.add("INBOX", msg(n, size_pad=20 * 1048576))
    jid = j["job_id"]
    assert c.post(f"/api/migration/jobs/{jid}/start").json()["error"] == "preflight_required"
    pf = preflight(c, su, o["org"], jid)
    assert "quota_insufficient" in pf["preflight"]["warnings"] and pf["target"]["fits"] is False
    r = c.post(f"/api/migration/jobs/{jid}/start")
    assert (r.status_code, r.json()["error"]) == (409, "quota_insufficient")
    # Ordner abwählen → passt
    f = c.get(f"/api/migration/jobs/{jid}/folders").json()["items"][0]
    assert c.patch(f"/api/migration/jobs/{jid}/folders", json={"folders": [{"folder_id": f["folder_id"], "selected": False}]}) \
        .status_code == 200
    assert c.post(f"/api/migration/jobs/{jid}/start").json()["error"] == "no_folders_selected"
    # Zielname prüfen
    bad = c.patch(f"/api/migration/jobs/{jid}/folders", json={"folders": [{"folder_id": f["folder_id"], "target_name": "a/*/b"}]})
    assert bad.status_code == 422
    ok = c.patch(f"/api/migration/jobs/{jid}/folders", json={"folders": [{"folder_id": f["folder_id"], "selected": True,
                                                                            "target_name": "Alt/Posteingang"}]}).json()
    assert ok["items"][0]["target_name"] == "Alt/Posteingang" and ok["items"][0]["user_set"] is True
    # OAuth2 (Microsoft) vorbereitet, aber nicht angebunden
    m = project(c, "microsoft", None)
    mj = job(c, m["project_id"], mailbox(su, o["org"]))
    for path in ("preflight", "start", "oauth/start"):
        r = c.post(f"/api/migration/jobs/{mj['job_id']}/{path}")
        assert (r.status_code, r.json()["error"]) == (409, "oauth_not_configured"), path
    # falsches Passwort → Vorabprüfung scheitert mit Grundcode
    j2 = job(c, project(c)["project_id"], mailbox(su, o["org"]), password="wrong")
    c.post(f"/api/migration/jobs/{j2['job_id']}/preflight")
    work(su, o["org"], 2)
    j2 = c.get(f"/api/migration/jobs/{j2['job_id']}").json()
    assert (j2["preflight_state"], j2["preflight_error"]) == ("failed", "source_auth_failed")


def test_one_active_job_per_mailbox_and_lovable_create(api, orgs, su, monkeypatch):
    c, env, o, p, j, mb = prepared(api, su, orgs, monkeypatch)
    env.src.add_folder("INBOX")
    env.src.add("INBOX", msg(1))
    preflight(c, su, o["org"], j["job_id"])
    start(c, su, o["org"], j["job_id"])
    r = c.post("/api/migration/jobs", json={"provider": "zoho", "scope": "mail", "mailbox_id": mb,
                                            "source": {"username": "a@zoho-kunde.test", "password": "pw-1",
                                                       "host": "imap.zoho.eu"}})
    assert r.status_code == 201, r.text
    nj = r.json()
    assert nj["provider"] == "zoho" and nj["status"] == "draft" and nj["progress"] == 0 and nj["messages"] == 0
    assert nj["source"]["host"] == "imap.zoho.eu" and nj["credentials"]["present"] and "pw-1" not in r.text
    again = c.post("/api/migration/jobs", json={"provider": "zoho", "mailbox_id": mb, "source": {"username": "b@z.test",
                                                                                                  "host": "imap.zoho.eu"}})
    assert again.json()["project_id"] == nj["project_id"]                    # Projekt wiederverwendet
    assert c.post("/api/migration/jobs", json={"provider": "google", "scope": "calendar", "mailbox_id": mb,
                                               "source": {"username": "x@y.test"}}).json()["details"]["fields"]["scope"] == \
        "calendar_not_supported"
    assert c.post("/api/migration/jobs", json={"provider": "aol", "mailbox_id": mb, "source": {"username": "x"}}).status_code == 422
    # zweiter Job auf dasselbe Postfach darf nicht gleichzeitig laufen
    preflight_ok = su.execute("UPDATE ccm.migration_jobs SET preflight_state = 'ok' WHERE job_id = %s", (nj["job_id"],))
    su.execute("INSERT INTO ccm.migration_folders(org_id, job_id, source_name, target_name) VALUES (%s,%s,'INBOX','INBOX')",
               (o["org"], nj["job_id"]))
    r = c.post(f"/api/migration/jobs/{nj['job_id']}/start")
    assert (r.status_code, r.json()["error"]) == (409, "mailbox_busy")
    lst = c.get("/api/migration/jobs").json()
    assert set(lst) == {"items", "next_cursor"} and len(lst["items"]) == 3
    assert len(c.get("/api/migration/jobs?status=active").json()["items"]) == 1
    del preflight_ok


# ===================================================================================================== Mandanten, Rollen
def test_tenant_isolation(api, orgs, su, monkeypatch):
    c, env, o, p, j, mb = prepared(api, su, orgs, monkeypatch)
    other = api(orgs[1])
    jid, pid = j["job_id"], p["project_id"]
    for path in (f"/api/migration/jobs/{jid}", f"/api/migration/jobs/{jid}/folders", f"/api/migration/jobs/{jid}/report",
                 f"/api/migration/jobs/{jid}/progress", f"/api/migration/projects/{pid}"):
        assert other.get(path).status_code == 404, path
    for path in ("preflight", "start", "pause", "resume", "cancel"):
        assert other.post(f"/api/migration/jobs/{jid}/{path}").status_code == 404, path
    assert other.put(f"/api/migration/jobs/{jid}/credentials", json={"password": "x"}).status_code == 404
    assert other.delete(f"/api/migration/jobs/{jid}").status_code == 404
    assert other.delete(f"/api/migration/projects/{pid}").status_code == 404
    assert other.get("/api/migration/jobs").json()["items"] == []
    # fremdes Postfach als Ziel
    op = project(other)
    r = other.post(f"/api/migration/projects/{op['project_id']}/jobs", json={"mailbox_id": mb, "source_username": "x@y.test"})
    assert (r.status_code, r.json()["details"]["fields"]["mailbox_id"]) == (422, "unknown_mailbox")
    assert other.post(f"/api/migration/projects/{pid}/jobs", json={"mailbox_id": mb, "source_username": "x@y.test"}) \
        .status_code == 404
    with connect("ccm_app") as a:
        a.execute("SELECT set_config('ccm.org_id', %s, false)", (orgs[1]["org"],))
        assert a.execute("SELECT count(*) AS n FROM ccm.migration_jobs WHERE job_id = %s", (jid,)).fetchone()["n"] == 0
        assert a.execute("SELECT count(*) AS n FROM ccm.migration_folders").fetchone()["n"] == 0


def test_roles_and_feature_gate(api, orgs, su, monkeypatch):
    o = orgs[0]
    owner = api(o)
    p = project(owner)
    for role in ("sender", "viewer"):
        c = api(o, role)
        assert c.get("/api/migration/projects").status_code == 403
        assert c.get("/api/migration/sources").status_code == 403
        assert c.post("/api/migration/projects", json={"name": "x", "source_type": "google"}).status_code == 403
        assert c.get(f"/api/migration/jobs/{uuid.uuid4()}").status_code == 403
        assert c.post(f"/api/migration/projects/{p['project_id']}/jobs", json={}).status_code in (403, 422)
    admin = api(o, "admin")
    assert admin.get("/api/migration/projects").status_code == 200
    has_overrides = su.execute("SELECT to_regclass('ccm.org_feature_overrides') IS NOT NULL AS x").fetchone()["x"]
    if has_overrides:
        su.execute("""INSERT INTO ccm.org_feature_overrides(org_id, feature, enabled, set_by) VALUES (%s,'migration',false,'test')""",
                   (o["org"],))
        r = admin.get("/api/migration/projects")
        assert (r.status_code, r.json()["error"]) == (403, "feature_disabled")
        su.execute("DELETE FROM ccm.org_feature_overrides WHERE org_id = %s", (o["org"],))
    assert su.execute("SELECT features->'migration' AS f FROM ccm.plans WHERE plan_id = 'pilot'").fetchone()["f"] is True


# ===================================================================================================== vCard / CSV
VCF = (
    "BEGIN:VCARD\r\nVERSION:3.0\r\nN:Nguyễn;Lan;Thị;Frau;\r\nFN:Lan Nguyễn\r\nEMAIL;TYPE=INTERNET,WORK:lan.work@kunde.test\r\n"
    "EMAIL;TYPE=INTERNET,pref:Lan@Kunde.test\r\nTEL;TYPE=CELL:+84 90 123 4567\r\nORG:Kunde GmbH;Vertrieb\r\n"
    "TITLE:Leiterin\r\n Vertrieb\r\nBDAY:1990-05-17\r\nCATEGORIES:VIP,Partner\r\nNOTE:geheime Notiz\r\nEND:VCARD\r\n"
    "BEGIN:VCARD\r\nVERSION:4.0\r\nFN:=cmd|' /C calc'!A0\r\nEMAIL;PREF=1:bob@kunde.test\r\nBDAY:--0517\r\nLANG:de-DE\r\n"
    "ORG:@SUM(1+1)\r\nEND:VCARD\r\n"
    "BEGIN:VCARD\r\nVERSION:2.1\r\nN;CHARSET=UTF-8;ENCODING=QUOTED-PRINTABLE:M=C3=BCller;J=C3=B6rg\r\n"
    "EMAIL;INTERNET:joerg@kunde.test\r\nBDAY:19801231\r\nEND:VCARD\r\n"
    "BEGIN:VCARD\r\nVERSION:3.0\r\nFN:Kaputt ohne Ende\r\nEMAIL:kaputt@kunde.test\r\n"
    "BEGIN:VCARD\r\nVERSION:3.0\r\nFN:Ohne Mail\r\nEMAIL:keine-adresse\r\nEND:VCARD\r\n"
    "END:VCARD\r\n"
    "BEGIN:VCARD\r\nN:Ctrl\x07Zeichen;A\\, B\\nC\r\nEMAIL:ctrl@kunde.test\r\nEND:VCARD\r\n")


def test_vcard_parsing_and_injection():
    from ccm import vcard
    rows, st = vcard.parse_vcards(VCF.encode())
    by = {r["email"].lower(): r for r in rows}
    lan = by["lan@kunde.test"]
    assert (lan["first_name"], lan["last_name"], lan["salutation"]) == ("Lan Thị", "Nguyễn", "Frau")
    assert lan["organisation"] == "Kunde GmbH" and lan["job_title"] == "LeiterinVertrieb"
    assert lan["phone"] == "0084 90 123 4567" and lan["birthday"] == "1990-05-17" and lan["tags"] == "Partner|VIP"
    assert "geheime" not in json.dumps(rows)
    bob = by["bob@kunde.test"]
    assert not bob["first_name"].startswith("=") and not bob["organisation"].startswith("@")
    assert bob["birthday"] == "" and bob["locale"] == "de"
    assert by["joerg@kunde.test"]["last_name"] == "Müller" and by["joerg@kunde.test"]["first_name"] == "Jörg"
    assert by["joerg@kunde.test"]["birthday"] == "1980-12-31"
    assert "kaputt@kunde.test" not in by and st["malformed"] >= 1
    assert by["keine-adresse"]["email"] == "keine-adresse"                    # wird beim Übernehmen als email_invalid gemeldet
    ctrl = by["ctrl@kunde.test"]
    assert "\x07" not in ctrl["last_name"] and "\n" not in ctrl["first_name"]
    assert st["secondary_emails_ignored"] == 1 and st["birthdays_skipped"] == 1
    out = vcard.to_csv(rows).decode()
    assert out.splitlines()[0] == '"' + '","'.join(vcard.COLUMNS) + '"'
    from ccm.security import Fail
    for bad in (b"", b"no cards here", b"BEGIN:VCARD\r\nFN:x\r\n", b"x" * (vcard.MAX_BYTES + 1)):
        with pytest.raises(Fail):
            vcard.parse_vcards(bad)
    many = ("BEGIN:VCARD\r\n" + "EMAIL:a@b.test\r\n" * (vcard.MAX_PROPS + 5) + "END:VCARD\r\n").encode()
    with pytest.raises(Fail):                                                  # einzige Karte kaputt → keine Karten
        vcard.parse_vcards(many)
    assert vcard.norm_birthday("5/17/1990", us_order=True) == "1990-05-17"
    assert vcard.norm_birthday("17/5/1990") == "1990-05-17" and vcard.norm_birthday("17.05.1990") == "1990-05-17"
    assert vcard.norm_birthday("0/0/00") == "" and vcard.norm_birthday("2024-02-30") == ""


GOOGLE_CSV = ("Name,Given Name,Family Name,Name Prefix,Birthday,Group Membership,E-mail 1 - Type,E-mail 1 - Value,"
              "Phone 1 - Value,Organization 1 - Name,Organization 1 - Title\r\n"
              "Lan N,Lan,Nguyen,,1990-05-17,* myContacts ::: Kunden ::: VIP,* Work,lan@g.test ::: lan2@g.test,+49 30 1,Firma,Chefin\r\n"
              "Nur Name,,,,--05-17,* starred,,,,,\r\n"
              "=HYPERLINK(1),=HYPERLINK(1),,,,,,evil@g.test,,=1+1,\r\n")
OUTLOOK_CSV = ("First Name,Middle Name,Last Name,Title,Company,Job Title,E-mail Address,E-mail 2 Address,Birthday,Categories,"
               "Mobile Phone\r\n"
               "Bob,,Smith,Mr.,ACME,CEO,bob@o.test,bob2@o.test,5/7/1985,Kunden;VIP,+1 555 1234\r\n"
               "Carl,,Doe,,,,carl@o.test,,0/0/00,,\r\n")
ZOHO_CSV = ("First Name;Last Name;Email Address;Company;Job Title;Mobile Phone;Category;Birthday\r\n"
            "Mai;Tran;mai@z.test;VN Co;Dev;0901234567;Team A;17.05.1992\r\n")


def test_csv_presets():
    from ccm import vcard
    rows, st = vcard.parse_csv_preset(GOOGLE_CSV.encode(), "google_csv")
    assert rows[0]["email"] == "lan@g.test" and rows[0]["tags"] == "Kunden|VIP" and rows[0]["phone"] == "0049 30 1"
    assert rows[0]["organisation"] == "Firma" and rows[0]["job_title"] == "Chefin" and st["secondary_emails_ignored"] == 1
    assert rows[1]["first_name"] == "Nur Name" and rows[1]["email"] == "" and rows[1]["birthday"] == ""
    assert not rows[2]["first_name"].startswith("=") and not rows[2]["organisation"].startswith("=")
    o, st = vcard.parse_csv_preset(OUTLOOK_CSV.encode("utf-16"), "outlook_csv")       # Outlook „Unicode“-Export
    assert o[0]["birthday"] == "1985-05-07" and o[0]["tags"] == "Kunden|VIP" and o[0]["salutation"] == "Mr."
    assert o[1]["birthday"] == "" and st["secondary_emails_ignored"] == 1
    z, _ = vcard.parse_csv_preset(ZOHO_CSV.encode("cp1252"), "zoho_csv")
    assert z[0]["email"] == "mai@z.test" and z[0]["birthday"] == "1992-05-17" and z[0]["tags"] == "Team A"
    from ccm.security import Fail
    with pytest.raises(Fail):
        vcard.parse_csv_preset(b"Foo,Bar\r\n1,2\r\n", "google_csv")


def test_contacts_import_via_existing_pipeline_no_consent(api, orgs, su):
    o = orgs[0]
    c = api(o)
    r = c.post("/api/migration/contacts/imports", data={"preset": "vcard"},
               files={"file": ("export.vcf", VCF.encode(), "text/vcard")})
    assert r.status_code == 201, r.text
    imp = r.json()
    assert imp["preset"] == "vcard" and imp["marketing_consent"] == "none_imported" and imp["suggested_mapping"]["email"] == "email"
    r = c.post(f"/api/contacts/imports/{imp['import_id']}/commit",
               json={"mapping": imp["suggested_mapping"], "relationship": "partner", "source_note": "Umzug aus Google"})
    assert r.status_code == 200, r.text
    res = r.json()["result"]
    assert res["created"] == 4 and any(e["code"] == "email_invalid" for e in res["errors"])
    rows = su.execute("SELECT contact_id, first_name, birthday, tags, source FROM ccm.contacts WHERE org_id = %s ORDER BY email_norm",
                      (o["org"],)).fetchall()
    assert all(x["source"] == "import" for x in rows)
    assert su.execute("SELECT count(*) AS n FROM ccm.consents WHERE org_id = %s", (o["org"],)).fetchone()["n"] == 0
    assert all(not (x["first_name"] or "").startswith("=") for x in rows)
    r = c.post("/api/migration/contacts/imports", data={"preset": "outlook_csv"},
               files={"file": ("c.csv", OUTLOOK_CSV.encode(), "text/csv")})
    assert r.status_code == 201 and r.json()["row_count"] == 2
    assert c.post("/api/migration/contacts/imports", data={"preset": "pst"},
                  files={"file": ("c.csv", b"x", "text/csv")}).status_code == 422
    assert api(o, "viewer").post("/api/migration/contacts/imports", data={"preset": "vcard"},
                                 files={"file": ("e.vcf", VCF.encode(), "text/vcard")}).status_code == 403


def test_contacts_direct_json_and_vcf_import(api, orgs, su):
    o = orgs[0]
    c = api(o)
    su.execute("INSERT INTO ccm.contacts(org_id, email, email_norm, first_name) VALUES (%s,'old@k.test','old@k.test','Alt')",
               (o["org"],))
    body = {"contacts": [
        {"email": "a@k.test", "first_name": "Anna", "last_name": "A", "organisation": "K", "title": "CTO", "phone": "+84 1",
         "salutation": "Frau"},
        {"email": "A@k.test", "first_name": "Dup"},
        {"email": "kaputt", "first_name": "X"},
        {"email": "old@k.test", "first_name": "Neu", "title": "Lead"},
        {"email": "old@k.test"},
        {"email": "b@k.test", "first_name": 5},
        {"email": "c@k.test", "first_name": "=cmd()"},
        "nope"]}
    r = c.post("/api/migration/contacts/import", json=body)
    assert r.status_code == 200, r.text
    rep = r.json()
    assert (rep["created"], rep["updated"], rep["unchanged"]) == (2, 1, 0)
    assert {(s["index"], s["reason"]) for s in rep["skipped"]} == {(1, "duplicate_in_file"), (2, "email_invalid"),
                                                                   (4, "duplicate_in_file"), (5, "value_invalid"),
                                                                   (7, "invalid")}
    a = su.execute("SELECT * FROM ccm.contacts WHERE org_id = %s AND email_norm = 'a@k.test'", (o["org"],)).fetchone()
    assert (a["position"], a["phone"], a["salutation"]) == ("CTO", "0084 1", "Frau")
    old = su.execute("SELECT first_name, position FROM ccm.contacts WHERE org_id = %s AND email_norm = 'old@k.test'",
                     (o["org"],)).fetchone()
    assert (old["first_name"], old["position"]) == ("Alt", "Lead")                      # nur leere Felder ergänzt
    cc = su.execute("SELECT first_name FROM ccm.contacts WHERE org_id = %s AND email_norm = 'c@k.test'", (o["org"],)).fetchone()
    assert cc["first_name"] == "cmd()"
    assert su.execute("SELECT count(*) AS n FROM ccm.consents WHERE org_id = %s", (o["org"],)).fetchone()["n"] == 0
    again = c.post("/api/migration/contacts/import", json={"contacts": body["contacts"][:1]}).json()
    assert (again["created"], again["updated"], again["unchanged"]) == (0, 0, 1)
    r = c.post("/api/migration/contacts/import", content=VCF.encode(), headers={"Content-Type": "text/vcard"})
    assert r.status_code == 200 and r.json()["created"] == 4
    assert c.post("/api/migration/contacts/import", json={"contacts": []}).status_code == 422
    assert api(o, "viewer").post("/api/migration/contacts/import", json=body).status_code == 403
    with pytest.raises(psycopg.errors.CheckViolation):
        su.execute("UPDATE ccm.contacts SET phone = 'abc' WHERE org_id = %s AND email_norm = 'a@k.test'", (o["org"],))


def test_contact_fields_patch_if_applied(api, orgs, su):
    """Nur wirksam mit docs/patches/migration-contact-fields.patch (app.py/csvimport.py); sonst übersprungen."""
    from ccm import csvimport
    if "position" not in csvimport.FIELDS:
        pytest.skip("Patch migration-contact-fields nicht eingespielt")
    o = orgs[0]
    c = api(o)
    r = c.post("/api/contacts", json={"email": "p@k.test", "position": "CTO", "department": "IT", "phone": "+84 90 1"})
    assert r.status_code == 201, r.text
    k = r.json()
    assert (k["position"], k["department"], k["phone"]) == ("CTO", "IT", "+84 90 1")
    r = c.patch(f"/api/contacts/{k['contact_id']}", json={"position": None, "phone": "030 / 123-4"})
    assert r.status_code == 200 and r.json()["position"] is None and r.json()["phone"] == "030 / 123-4"
    for bad in ({"phone": "abc"}, {"position": "x" * 121}, {"department": "a\nb"}, {"phone": 5}):
        assert c.patch(f"/api/contacts/{k['contact_id']}", json=bad).status_code == 422, bad
    rows = csvimport.records([{"E-Mail": "q@k.test", "Telefon": "+49 (30) 12 =x", "Job Title": "=Chefin"}],
                             {"E-Mail": "email", "Telefon": "phone", "Job Title": "position"})[0]
    assert rows[0]["phone"] == "0049 (30) 12" and rows[0]["position"] == "Chefin"
