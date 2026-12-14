"""Webmail: Erweiterung des Mailcow-Clients (core/ccm/mailcow.py) um Quarantäne und Spam-Schwellen je Postfach.

Angenommene Endpunkte (Mailcow API v1) – GEGEN DIE FEST GEPINNTE VERSION PRÜFEN, nur mit Attrappen getestet:
  GET  /api/v1/get/quarantine/all                 → [{id, qid, sender, rcpt, subject, score, created, action, ...}]
  POST /api/v1/edit/qitem   {"items": [id], "attr": {"action": "release"}}   (Freigabe in das Postfach)
  POST /api/v1/delete/qitem [id]
  GET  /api/v1/get/spam-score/{mailbox}           → {"spam_score": "<low>,<high>"} oder Liste davon
  POST /api/v1/edit/spam-score {"items": [mailbox], "attr": {"spam_score": "<low>,<high>"}}
Spam-Lernen: Mailcow trainiert Rspamd selbst über IMAPSieve, wenn eine Mail in den Junk-Ordner bzw. aus ihm heraus verschoben
wird; RyhCC Mail verschiebt daher nur (keine eigenen Rspamd-Aufrufe).
Keine Adressen, Betreffs oder Antworttexte in Logs; Fehler nur als Code (MailcowError).
"""
from __future__ import annotations

from .mailcow import Mailcow, MailcowError

MAX_ITEMS = 500


def _f(v, default=None):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


class WebmailMailcow(Mailcow):
    def quarantine(self, address: str) -> list[dict]:
        res = self._get("/get/quarantine/all")
        out = []
        for q in res if isinstance(res, list) else []:
            if not isinstance(q, dict) or str(q.get("rcpt", "")).lower() != address.lower() or q.get("id") is None:
                continue
            out.append({"id": int(q["id"]), "sender": str(q.get("sender") or "")[:254],
                        "subject": str(q.get("subject") or "")[:500], "score": _f(q.get("score")),
                        "action": str(q.get("action") or "")[:40], "created": q.get("created"),
                        "has_virus": bool(q.get("virus_flag")) if q.get("virus_flag") is not None else None})
            if len(out) >= MAX_ITEMS:
                break
        return out

    def _own_item(self, address: str, qid: int):
        if not any(q["id"] == int(qid) for q in self.quarantine(address)):
            raise MailcowError("not_found")

    def quarantine_release(self, address: str, qid: int):
        self._own_item(address, qid)
        self._post("/edit/qitem", {"items": [int(qid)], "attr": {"action": "release"}})

    def quarantine_delete(self, address: str, qid: int):
        self._own_item(address, qid)
        self._post("/delete/qitem", [int(qid)])

    def spam_score(self, address: str) -> dict:
        res = self._obj(self._get(f"/get/spam-score/{address}")) or {}
        raw = str(res.get("spam_score") or "")
        lo, _, hi = raw.partition(",")
        lo_f, hi_f = _f(lo), _f(hi)
        if lo_f is None or hi_f is None:
            return {"low": None, "high": None, "default": True}
        return {"low": lo_f, "high": hi_f, "default": False}

    def set_spam_score(self, address: str, low: float, high: float):
        self._post("/edit/spam-score", {"items": [address], "attr": {"spam_score": f"{low:g},{high:g}"}})
