"""Zeichnet jede Anfrage/Antwort aller TestClients der Testsitzung auf (rein beobachtend, ändert nichts am Ablauf).
Eingebunden über conftest.py (install()); ausgewertet von tests/contract/test_runtime.py am Ende der Sitzung."""
from __future__ import annotations

import os
from dataclasses import dataclass

MAX_BODY = 1_000_000


@dataclass
class Exchange:
    test: str
    method: str
    path: str
    query: str
    req_type: str
    req_body: bytes | None
    status: int
    resp_type: str
    resp_body: bytes
    truncated: bool


EXCHANGES: list[Exchange] = []
REPORTS: dict[str, str] = {}          # Abschnitt -> Text (am Ende der Sitzung ausgegeben)
ANNOTATE: list[dict] = []             # Vorschläge für tools/apiannotate.js
ERRORS: dict = {}                     # Fehlercodes im Code -> [Status] (für tools/apierrors.js)


def _record(resp) -> None:
    try:
        req = resp.request
        try:
            rb = req.content
        except Exception:  # noqa: BLE001 – Streams (multipart) nicht lesbar: Anfrage-Body nicht prüfen
            rb = None
        try:
            body = resp.read()
        except Exception:  # noqa: BLE001
            body = b""
        test = (os.environ.get("PYTEST_CURRENT_TEST") or "?").rsplit(" (", 1)[0]
        EXCHANGES.append(Exchange(test, req.method, req.url.path, req.url.query.decode() if isinstance(req.url.query, bytes)
                                  else str(req.url.query), req.headers.get("content-type", ""), rb if rb is None or len(rb) <= MAX_BODY else None,
                                  resp.status_code, resp.headers.get("content-type", ""), body[:MAX_BODY], len(body) > MAX_BODY))
    except Exception:  # noqa: BLE001 – Aufzeichnung darf nie einen Test stören
        pass


def install() -> None:
    """Jeder starlette-/fastapi-TestClient bekommt einen zusätzlichen Antwort-Hook (auch selbst erzeugte Clients in Tests)."""
    from starlette.testclient import TestClient
    if getattr(TestClient, "_ccm_contract_recording", False):
        return
    orig = TestClient.__init__

    def init(self, *a, **kw):
        orig(self, *a, **kw)
        hooks = self.event_hooks
        self.event_hooks = {"request": list(hooks.get("request", [])), "response": [*hooks.get("response", []), _record]}

    TestClient.__init__ = init
    TestClient._ccm_contract_recording = True
