"""Strang Webmail, Worker-Runden (siehe docs/WEBMAIL.md). Ohne Mailserver-Konfiguration ruhen alle Runden.

- send_round: fällige Einträge des Postausgangs (Rückgängig-Fenster abgelaufen bzw. geplanter Zeitpunkt erreicht) über
  ccm.webmail_outbox_claim (prüft Rechte erneut, SKIP LOCKED, höchstens einmal zustellen), Submission als Postfach,
  Kopie in „Gesendet“ (APPEND, \\Seen, mit Bcc-Kopfzeile), Quelle als beantwortet/weitergeleitet markieren, Entwurf löschen.
  Vorübergehende Fehler → erneuter Versuch (höchstens 5), dauerhafte → failed. Inhalt wird danach in der DB geleert.
- snooze_round: fällige Snoozes aus „Snoozed“ zurück in den Posteingang, als ungelesen markiert.
- sieve_round: geänderte Filter/Abwesenheit/Weiterleitung/Absenderlisten → Sieve → ManageSieve (Skript ryhcc-webmail aktiv).
- poll_round: Postfächer mit aktiver Web-Sitzung (15 min) alle 30 s: STATUS je Ordner → ccm.webmail_state (Cursor für
  /api/webmail/changes). Kein IMAP IDLE (eine offene Verbindung je Postfach wäre zu teuer).
- housekeeping_round: erledigte Einträge nach 30 Tagen, alte Sitzungen.
Logs nur mit IDs und Fehlercodes – nie Adressen, Betreffs, Inhalte oder Zugangsdaten.
"""
from __future__ import annotations

import base64
import json
import time
from datetime import datetime, timedelta, timezone

from . import db, imapgw, webpush
from . import webmail_mime as M
from . import webmail_sieve as S
from .imapgw import GatewayError
from .security import unseal

BATCH = 10
POLL_FOLDERS = 60
_state = {"sieve": 0.0, "poll": 0.0, "house": 0.0, "snooze": 0.0}
RETRY = [60, 300, 900, 1800, 3600]


def log(event: str, **kw):
    print(json.dumps({"svc": "ccm-worker", "mod": "webmail", "event": event, **kw}, default=str), flush=True)


def _due(key: str, every: float, force: bool) -> bool:
    if not force and time.time() - _state[key] < every:
        return False
    _state[key] = time.time()
    return True


# ------------------------------------------------------------------ Postausgang
def _with_bcc(mime: bytes, bcc: list[str]) -> bytes:
    """Kopie für „Gesendet“: Bcc sichtbar für den Absender (nur Adressen, geprüft beim Einreihen)."""
    if not bcc:
        return mime
    return b"Bcc: " + ", ".join(bcc).encode("ascii", "ignore") + b"\r\n" + mime


def deliver(it: dict) -> tuple[str, str | None]:
    """Einen geclaimten Eintrag versenden. -> (outcome, error) mit outcome sent | retry | failed."""
    try:
        p = json.loads(unseal(base64.b64decode(it["payload"]), str(it["outbox_id"])))
        mime = base64.b64decode(p["mime"])
    except Exception:  # noqa: BLE001
        return "failed", "payload_unreadable"
    try:
        imapgw.submit(it["address"], list(p["rcpts"]), mime)
    except GatewayError as e:
        return ("failed" if e.permanent else "retry"), e.code
    note = None
    try:                                   # Nachbereitung: Fehler hier ändern nichts daran, dass die Mail versendet ist
        s = imapgw.open_store(it["address"])
        try:
            sent = s.ensure_special("sent")
            s.append(sent, _with_bcc(mime, p.get("bcc") or []), ["\\Seen"])
            ans = p.get("answered")
            if ans and ans.get("uid"):
                try:
                    s.store_flags(ans["folder"], [int(ans["uid"])], True, [ans["flag"]])
                except GatewayError:
                    pass
            if it.get("draft_uid"):
                drafts = s.special_folders().get("drafts")
                if drafts:
                    h = s.fetch_headers(drafts, [int(it["draft_uid"])])
                    if h and "\\draft" in {f.lower() for f in h[0]["flags"]}:
                        s.expunge(drafts, [int(it["draft_uid"])])
        finally:
            s.close()
    except GatewayError as e:
        note = f"sent_copy_failed:{e.code}"
    except Exception as e:  # noqa: BLE001
        note = f"sent_copy_failed:{type(e).__name__}"
    return "sent", note


def send_round(force: bool = False) -> int:
    if not imapgw.available():
        return 0
    try:
        with db.system() as cur:
            cur.execute("SELECT ccm.webmail_outbox_claim(%s) AS j", (BATCH,))
            items = [r["j"] for r in cur.fetchall()]
    except Exception as e:  # noqa: BLE001
        log("claim_error", kind="outbox", error=type(e).__name__)
        return 0
    for it in items:
        try:
            outcome, err = deliver(it)
        except Exception as e:  # noqa: BLE001
            outcome, err = "retry", f"internal_{type(e).__name__}"
        retry_at = datetime.now(timezone.utc) + timedelta(seconds=RETRY[min(int(it.get("attempts") or 1) - 1, len(RETRY) - 1)])
        try:
            with db.system() as cur:
                cur.execute("SELECT ccm.webmail_outbox_done(%s, %s, %s, %s)", (it["outbox_id"], outcome, err, retry_at))
        except Exception as e:  # noqa: BLE001
            log("done_error", kind="outbox", id=it["outbox_id"], error=type(e).__name__)
        log("send", id=it["outbox_id"], outcome=outcome, error=err, attempt=it.get("attempts"))
    return len(items)


# ------------------------------------------------------------------ Snooze
def wake(it: dict) -> tuple[bool, str | None]:
    s = imapgw.open_store(it["address"])
    try:
        snoozed = s.special_folders().get("snoozed")
        if not snoozed:
            return False, "message_gone"
        uids: list[int] = []
        meta = s.folder_meta(snoozed)
        if it.get("snoozed_uid") and it.get("uidvalidity") == meta.get("uidvalidity"):
            if s.fetch_headers(snoozed, [int(it["snoozed_uid"])]):
                uids = [int(it["snoozed_uid"])]
        if not uids and it.get("message_id_hdr"):
            uids = s.search(snoozed, [b"HEADER", b'"Message-ID"', imapgw.imap_string(it["message_id_hdr"])])[:1]
        if not uids:
            return False, "message_gone"
        mapping = s.move(snoozed, uids, "INBOX")
        new = [mapping[u] for u in uids if u in mapping]
        if not new and it.get("message_id_hdr"):
            new = s.search("INBOX", [b"HEADER", b'"Message-ID"', imapgw.imap_string(it["message_id_hdr"])])[-1:]
        if new:
            s.store_flags("INBOX", new, False, ["\\Seen"])
        return True, None
    finally:
        s.close()


def snooze_round(force: bool = False) -> int:
    if not imapgw.available() or not _due("snooze", 15, force):
        return 0
    try:
        with db.system() as cur:
            cur.execute("SELECT ccm.webmail_snooze_claim(%s) AS j", (50,))
            items = [r["j"] for r in cur.fetchall()]
    except Exception as e:  # noqa: BLE001
        log("claim_error", kind="snooze", error=type(e).__name__)
        return 0
    for it in items:
        try:
            ok, err = wake(it)
        except GatewayError as e:
            ok, err = False, e.code
        except Exception as e:  # noqa: BLE001
            ok, err = False, f"internal_{type(e).__name__}"
        try:
            with db.system() as cur:
                cur.execute("SELECT ccm.webmail_snooze_done(%s, %s, %s)", (it["snooze_id"], ok, err))
        except Exception as e:  # noqa: BLE001
            log("done_error", kind="snooze", id=it["snooze_id"], error=type(e).__name__)
        log("snooze", id=it["snooze_id"], ok=ok, error=err)
    return len(items)


# ------------------------------------------------------------------ Sieve
def sieve_round(force: bool = False) -> int:
    if not S.available() or not _due("sieve", 20, force):
        return 0
    try:
        with db.system() as cur:
            cur.execute("SELECT ccm.webmail_sieve_claim(%s) AS j", (25,))
            items = [r["j"] for r in cur.fetchall()]
    except Exception as e:  # noqa: BLE001
        log("claim_error", kind="sieve", error=type(e).__name__)
        return 0
    for it in items:
        ok, err = True, None
        try:
            script = S.compile_script(it)
            cl = S.open_client(it["address"])
            try:
                cl.put_active(S.SCRIPT_NAME, script)
            finally:
                cl.close()
        except S.SieveError as e:
            ok, err = False, e.code
        except Exception as e:  # noqa: BLE001
            ok, err = False, f"internal_{type(e).__name__}"
        try:
            with db.system() as cur:
                cur.execute("SELECT ccm.webmail_sieve_done(%s, %s, %s, %s)", (it["mailbox_id"], it["version"], ok, err))
        except Exception as e:  # noqa: BLE001
            log("done_error", kind="sieve", id=it["mailbox_id"], error=type(e).__name__)
        log("sieve", id=it["mailbox_id"], ok=ok, error=err)
    return len(items)


# ------------------------------------------------------------------ Neue Mails (Abfrage)
def poll_one(it: dict) -> dict:
    s = imapgw.open_store(it["address"])
    try:
        states = {}
        folders = s.list_folders()
        for f in folders[:POLL_FOLDERS]:
            try:
                states[f["name"]] = s.status(f["name"])
            except GatewayError as e:
                if e.code != "folder_not_found":
                    raise
        return {"states": states, "complete": len(folders) <= POLL_FOLDERS}
    finally:
        s.close()


def _new_in_inbox(before: dict | None, states: dict) -> int:
    """Neue Nachrichten = Anstieg von UIDNEXT in INBOX bei gleicher UIDVALIDITY. Erster Abgleich (before leer) zählt nicht."""
    now = next((v for k, v in states.items() if k.upper() == "INBOX"), None)
    if not before or not now or before["uidnext"] is None or now.get("uidnext") is None:
        return 0
    if int(now.get("uidvalidity") or 0) != int(before["uidvalidity"] or 0):
        return 0
    return max(0, int(now["uidnext"]) - int(before["uidnext"]))


def push_new_mail(mailbox_id, before: dict | None, states: dict) -> int:
    """Browser-Push an berechtigte Personen (ohne Inhalte). Fehler beim Push beeinflussen den Abgleich nie."""
    n = _new_in_inbox(before, states)
    if not n or not webpush.configured():
        return 0
    sent = 0
    try:
        with db.system() as cur:
            cur.execute("SELECT * FROM ccm.webmail_push_targets(%s)", (mailbox_id,))
            subs = cur.fetchall()
        for s in subs:
            r = webpush.send(s, {"t": "mail", "n": min(n, 999), "mb": str(mailbox_id)})
            with db.system() as cur:
                cur.execute("SELECT ccm.webmail_push_result(%s, %s)", (s["subscription_id"], r))
            sent += r == "ok"
    except Exception as e:  # noqa: BLE001
        log("push_error", id=str(mailbox_id), error=type(e).__name__)
    return sent


def poll_round(force: bool = False) -> int:
    if not imapgw.available() or not _due("poll", 10, force):
        return 0
    try:
        with db.system() as cur:
            cur.execute("SELECT ccm.webmail_poll_claim(%s) AS j", (20,))
            items = [r["j"] for r in cur.fetchall()]
    except Exception as e:  # noqa: BLE001
        log("claim_error", kind="poll", error=type(e).__name__)
        return 0
    changed = 0
    for it in items:
        try:
            res = poll_one(it)
            with db.system() as cur:
                cur.execute("SELECT * FROM ccm.webmail_inbox_state(%s)", (it["mailbox_id"],))
                before = cur.fetchone()
                cur.execute("SELECT ccm.webmail_state_update(%s, %s, %s, NULL) AS n",
                            (it["mailbox_id"], json.dumps(res["states"], default=str), res["complete"]))
                changed += cur.fetchone()["n"] or 0
            push_new_mail(it["mailbox_id"], before, res["states"])
        except GatewayError as e:
            with db.system() as cur:
                cur.execute("SELECT ccm.webmail_state_update(%s, NULL, false, %s)", (it["mailbox_id"], e.code))
            log("poll_error", id=it["mailbox_id"], error=e.code)
        except Exception as e:  # noqa: BLE001
            log("poll_error", id=it["mailbox_id"], error=type(e).__name__)
    if changed:
        log("poll", mailboxes=len(items), changed=changed)
    return 0          # Abfragen halten die Hauptschleife nicht wach


def housekeeping_round(force: bool = False) -> int:
    if not _due("house", 3600, force):
        return 0
    try:
        with db.system() as cur:
            cur.execute("SELECT ccm.webmail_housekeeping() AS n")
            n = cur.fetchone()["n"]
    except Exception as e:  # noqa: BLE001
        log("housekeeping_error", error=type(e).__name__)
        return 0
    if n:
        log("housekeeping", removed=n)
    return 0


ROUNDS = [send_round, snooze_round, sieve_round, poll_round, housekeeping_round]
