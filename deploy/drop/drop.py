"""Einmalige Eingabeseite für Geheimnisse (z. B. am Handy), damit nichts über Chat oder Terminal laufen muss.
Läuft nur auf Anforderung (deploy/drop/open.sh), endet nach Ablauf oder wenn alle Felder gespeichert sind.
Zugriff nur mit dem Einmal-Code im Pfad (256 Bit, nur als SHA-256 bekannt). Werte werden nie angezeigt oder protokolliert,
nur als Datei 0600 in /out abgelegt; die Weiterverarbeitung (verschlüsseln, in .env setzen) erledigen die Betriebsskripte."""
from __future__ import annotations

import hashlib
import hmac
import html
import os
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

TOKEN_HASH = bytes.fromhex(os.environ["DROP_TOKEN_HASH"])
DEADLINE = time.time() + int(os.environ.get("DROP_TTL", "1800"))
OUT = "/out"
FIELDS = {  # Name: (Beschriftung, Muster)
    "resend_send_key": ("Resend API key (sending access, domain notify.sheslays.com.vn)", r"re_[A-Za-z0-9_]{10,200}"),
    "resend_webhook_secret": ("Resend webhook signing secret", r"whsec_[A-Za-z0-9+/=]{10,200}"),
    "resend_receiving_key": ("Resend API key for receiving (optional, later)", r"re_[A-Za-z0-9_]{10,200}"),
    "openai_key": ("OpenAI API key (optional, project key for RyhCC Mail)", r"sk-[A-Za-z0-9_\-]{20,300}"),
    "resend_system_key": ("Resend API key for system mails (sending access, domain system.ccmail.beryh.com)", r"re_[A-Za-z0-9_]{10,200}"),
}
fails = 0


def saved() -> set[str]:
    return {f for f in FIELDS if os.path.exists(f"{OUT}/{f}")}


def page(msg: str = "") -> bytes:
    done = saved()
    rows = []
    for name, (label, _) in FIELDS.items():
        if name in done:
            rows.append(f"<p>✅ {html.escape(label)}: saved</p>")
        else:
            rows.append(f'<label>{html.escape(label)}<br><input name="{name}" type="password" autocomplete="off" '
                        f'autocapitalize="off" spellcheck="false"></label>')
    left = max(0, int((DEADLINE - time.time()) / 60))
    return f"""<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<meta name="referrer" content="no-referrer"><title>RyhCC Mail – secure input</title>
<style>body{{font-family:system-ui,sans-serif;margin:20px;max-width:560px;color:#1d2433}}label{{display:block;margin:18px 0}}
input{{width:100%;padding:12px;font-size:16px;box-sizing:border-box;border:1px solid #bbb;border-radius:8px}}
button{{padding:12px 20px;font-size:16px;background:#6d28d9;color:#fff;border:0;border-radius:8px}}.m{{color:#6d28d9}}</style></head>
<body><h2>RyhCC Mail – secure input</h2><p>Values are stored encrypted on the server and never shown again. Leave fields empty that you
do not have yet. This page closes in {left} min.</p><p class="m">{html.escape(msg)}</p>
<form method="post">{''.join(rows)}<button type="submit">Save</button></form></body></html>""".encode()


class H(BaseHTTPRequestHandler):
    server_version = "ccm-drop"
    sys_version = ""

    def log_message(self, *a):  # keine Pfade (Code) im Protokoll
        pass

    def _ok_path(self) -> bool:
        global fails
        m = re.fullmatch(r"/drop/([A-Za-z0-9_-]{43})", self.path.split("?")[0])
        good = bool(m) and hmac.compare_digest(hashlib.sha256(m.group(1).encode()).digest(), TOKEN_HASH)
        if not good:
            fails += 1
            if fails > 50:
                os._exit(0)
        return good and time.time() < DEADLINE

    def _send(self, code: int, body: bytes):
        self.send_response(code)
        for k, v in (("Content-Type", "text/html; charset=utf-8"), ("Cache-Control", "no-store"), ("Referrer-Policy", "no-referrer"),
                     ("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'"),
                     ("X-Content-Type-Options", "nosniff")):
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if not self._ok_path():
            return self._send(404, b"not found")
        self._send(200, page())

    def do_POST(self):
        if not self._ok_path():
            return self._send(404, b"not found")
        n = int(self.headers.get("Content-Length") or 0)
        if n > 20000:
            return self._send(413, b"too large")
        form = parse_qs(self.rfile.read(n).decode(errors="replace"))
        stored, bad = [], []
        for name, (label, pat) in FIELDS.items():
            v = (form.get(name) or [""])[0].strip()
            if not v or name in saved():
                continue
            if not re.fullmatch(pat, v):
                bad.append(label)
                continue
            fd = os.open(f"{OUT}/{name}", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w") as fh:
                fh.write(v)
            stored.append(name)
        print(f"stored={','.join(stored) or '-'} rejected={len(bad)}", flush=True)
        msg = ("Saved. " if stored else "") + (f"Not accepted (format): {', '.join(bad)}" if bad else "")
        self._send(200, page(msg or "Nothing new."))
        if saved() >= {"resend_send_key", "resend_webhook_secret", "resend_receiving_key", "resend_system_key", "openai_key"}:
            threading.Timer(2, lambda: os._exit(0)).start()


def watchdog():
    while time.time() < DEADLINE:
        time.sleep(10)
    print("expired", flush=True)
    os._exit(0)


if __name__ == "__main__":
    threading.Thread(target=watchdog, daemon=True).start()
    print(f"drop open, fields saved: {sorted(saved())}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", 8080), H).serve_forever()
    sys.exit(0)
