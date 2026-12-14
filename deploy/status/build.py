#!/usr/bin/env python3
"""Unabhängige Statusseite RyhCC Mail (status.ccmail.beryh.com) – erzeugt ein statisches Bündel (index.html, status.json,
style.css) ohne Skripte, ohne externe Quellen, ohne Tracker. Nur Python-Standardbibliothek.

  python3 build.py fetch --base https://ccmail.beryh.com --out work/          externer Abruf + Health-Check (läuft NICHT auf
                                                                              ryh-ccmail-01, sondern im GitHub-Action-Cron
                                                                              bzw. auf dem zweiten Host)
  python3 build.py build --status work/status.json [--health work/health.json] --out site/

Eingabe status.json = Antwort von GET /api/public/status (Schema 1). Ausgegeben wird nur, was die Positivliste unten erlaubt:
Bereichszustände (sending, mailboxes, webmail, api), öffentliche Titel/Texte von Störungen und Wartungen, Zeiten. Keine IPs,
Hostnamen, Versionen, Fehlertexte oder Organisationen – auch wenn die Eingabe mehr enthielte.
Ist der Dienst nicht erreichbar (health.json) oder sind die Daten älter als 15 Minuten, zeigt die Seite das selbst an."""
from __future__ import annotations

import argparse
import datetime as dt
import html
import json
import pathlib
import sys
import time
import urllib.error
import urllib.request

COMPONENTS = [("api", "Web-App & API", "Web app & API"), ("sending", "Versand", "Sending"),
              ("mailboxes", "Postfächer (Empfang)", "Mailboxes (receiving)"), ("webmail", "Webmail", "Webmail")]
STATUS = {
    "operational": ("Betriebsbereit", "Operational", "ok"),
    "degraded": ("Eingeschränkt", "Degraded", "warn"),
    "partial_outage": ("Teilweise gestört", "Partial outage", "bad"),
    "major_outage": ("Gestört", "Major outage", "bad"),
    "maintenance": ("Wartung", "Maintenance", "maint"),
    "not_available": ("Noch nicht verfügbar", "Not available yet", "na"),
    "unknown": ("Unbekannt", "Unknown", "na"),
}
RANK = {"major_outage": 5, "partial_outage": 4, "degraded": 3, "maintenance": 2, "operational": 1}
INC_STATUS = {"investigating": ("Wird untersucht", "Investigating"), "identified": ("Ursache erkannt", "Identified"),
              "monitoring": ("Wird beobachtet", "Monitoring"), "resolved": ("Behoben", "Resolved")}
MAINT_STATUS = {"scheduled": ("Geplant", "Scheduled"), "in_progress": ("Läuft", "In progress"),
                "completed": ("Abgeschlossen", "Completed"), "cancelled": ("Abgesagt", "Cancelled")}
STALE_S = 900
UA = "ryhcc-status/1"


def _ts(v) -> dt.datetime | None:
    if not isinstance(v, str):
        return None
    try:
        t = dt.datetime.fromisoformat(v.replace("Z", "+00:00"))
        return t if t.tzinfo else t.replace(tzinfo=dt.timezone.utc)
    except ValueError:
        return None


def _txt(v, n: int) -> str:
    return v.strip()[:n] if isinstance(v, str) else ""


def sanitize(raw: dict | None) -> dict:
    """Positivliste: alles andere aus der Eingabe wird verworfen."""
    raw = raw if isinstance(raw, dict) else {}
    comps = raw.get("components") if isinstance(raw.get("components"), dict) else {}
    out = {"schema": 1, "generated_at": None, "status": "unknown",
           "components": {k: (comps.get(k) if comps.get(k) in STATUS else "unknown") for k, _, _ in COMPONENTS},
           "incidents": [], "maintenance": []}
    g = _ts(raw.get("generated_at"))
    out["generated_at"] = g.strftime("%Y-%m-%dT%H:%M:%SZ") if g else None
    if raw.get("status") in STATUS:
        out["status"] = raw["status"]
    for i in (raw.get("incidents") or [])[:20]:
        if not isinstance(i, dict) or i.get("status") not in INC_STATUS:
            continue
        out["incidents"].append({
            "title": _txt(i.get("title"), 120), "message": _txt(i.get("message"), 2000), "status": i["status"],
            "components": [c for c in (i.get("components") or []) if c in dict((k, 1) for k, _, _ in COMPONENTS)],
            "started_at": i.get("started_at") if _ts(i.get("started_at")) else None,
            "resolved_at": i.get("resolved_at") if _ts(i.get("resolved_at")) else None,
            "updates": [{"at": u.get("at"), "status": u.get("status") if u.get("status") in INC_STATUS else None,
                         "message": _txt(u.get("message"), 2000)}
                        for u in (i.get("updates") or [])[:10] if isinstance(u, dict) and _ts(u.get("at")) and u.get("message")]})
    for m in (raw.get("maintenance") or [])[:20]:
        if not isinstance(m, dict) or m.get("status") not in MAINT_STATUS:
            continue
        out["maintenance"].append({
            "title": _txt(m.get("title"), 120), "message": _txt(m.get("message"), 2000), "status": m["status"],
            "components": [c for c in (m.get("components") or []) if c in dict((k, 1) for k, _, _ in COMPONENTS)],
            "starts_at": m.get("starts_at") if _ts(m.get("starts_at")) else None,
            "ends_at": m.get("ends_at") if _ts(m.get("ends_at")) else None})
    return out


def merge_health(s: dict, health: dict | None, now: dt.datetime) -> tuple[dict, list[str]]:
    """Externe Sicht hat Vorrang: nicht erreichbar → Störung; veraltete Daten → Hinweis, Bereiche unbekannt."""
    notes = []
    g = _ts(s.get("generated_at"))
    stale = g is None or (now - g).total_seconds() > STALE_S
    h = health if isinstance(health, dict) else {}
    if h and not h.get("healthz_ok", True):
        s["components"]["api"] = "major_outage"
        for k in ("sending", "mailboxes", "webmail"):
            if s["components"].get(k) != "not_available":
                s["components"][k] = "unknown"
        notes.append("unreachable")
    elif stale:
        for k in s["components"]:
            if s["components"][k] not in ("not_available",):
                s["components"][k] = "unknown"
        notes.append("stale")
    worst = "operational"
    for v in s["components"].values():
        if RANK.get(v, 0) > RANK.get(worst, 0):
            worst = v
    if all(v in ("unknown", "not_available") for v in s["components"].values()):
        worst = "unknown"
    s["status"] = worst
    return s, notes


def _fmt(v) -> str:
    t = _ts(v)
    return t.strftime("%d.%m.%Y %H:%M UTC") if t else "–"


def _badge(st: str) -> str:
    de, en, cls = STATUS.get(st, STATUS["unknown"])
    return f'<span class="b {cls}">{html.escape(de)}<span class="en"> · {html.escape(en)}</span></span>'


def render(s: dict, notes: list[str], now: dt.datetime) -> str:
    e = html.escape
    names = {k: (de, en) for k, de, en in COMPONENTS}
    head = {"operational": ("Alle Systeme betriebsbereit", "All systems operational"),
            "degraded": ("Einzelne Bereiche eingeschränkt", "Some systems degraded"),
            "partial_outage": ("Teilweise Störung", "Partial outage"), "major_outage": ("Störung", "Major outage"),
            "maintenance": ("Wartungsarbeiten", "Maintenance in progress"), "unknown": ("Zustand unbekannt", "Status unknown")}
    h_de, h_en = head.get(s["status"], head["unknown"])
    cls = STATUS.get(s["status"], STATUS["unknown"])[2]
    rows = "".join(f'<li><span>{e(names[k][0])}<span class="en"> · {e(names[k][1])}</span></span>{_badge(s["components"][k])}</li>'
                   for k, _, _ in COMPONENTS)
    banner = ""
    if "unreachable" in notes:
        banner = ('<p class="note bad">Der Dienst ist von außen derzeit nicht erreichbar (automatische Prüfung).'
                  '<span class="en"> The service is currently unreachable (automatic check).</span></p>')
    elif "stale" in notes:
        banner = ('<p class="note warn">Die Statusdaten sind nicht aktuell; der Zustand ist derzeit unbekannt.'
                  '<span class="en"> Status data is outdated; current state unknown.</span></p>')

    def comp_list(cs):
        return ", ".join(e(names[c][0]) for c in cs) or "alle Bereiche"
    inc = ""
    for i in s["incidents"]:
        de, en = INC_STATUS[i["status"]]
        ups = "".join(f'<li><time>{e(_fmt(u["at"]))}</time> {e(INC_STATUS.get(u["status"] or "", ("", ""))[0])} – {e(u["message"])}</li>'
                      for u in i["updates"])
        inc += (f'<article><h3>{e(i["title"])}</h3><p class="meta">{e(de)} · {e(en)} · seit {e(_fmt(i["started_at"]))}'
                f'{" · behoben " + e(_fmt(i["resolved_at"])) if i["resolved_at"] else ""} · {comp_list(i["components"])}</p>'
                f'<p>{e(i["message"])}</p>{"<ul>" + ups + "</ul>" if ups else ""}</article>')
    mnt = ""
    for m in s["maintenance"]:
        de, en = MAINT_STATUS[m["status"]]
        mnt += (f'<article><h3>{e(m["title"])}</h3><p class="meta">{e(de)} · {e(en)} · {e(_fmt(m["starts_at"]))} – '
                f'{e(_fmt(m["ends_at"]))} · {comp_list(m["components"])}</p><p>{e(m["message"])}</p></article>')
    return f"""<!DOCTYPE html>
<html lang="de"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="refresh" content="120"><meta name="robots" content="noindex">
<title>RyhCC Mail – Status</title><link rel="stylesheet" href="style.css"></head>
<body><main>
<h1>RyhCC Mail – Status</h1>
<section class="sum {cls}"><strong>{e(h_de)}</strong><span class="en">{e(h_en)}</span></section>
{banner}
<ul class="comps">{rows}</ul>
<h2>Aktuelle Störungen <span class="en">· Current incidents</span></h2>
{inc or '<p class="none">Keine aktuellen Störungen. <span class="en">No current incidents.</span></p>'}
<h2>Wartungsarbeiten <span class="en">· Maintenance</span></h2>
{mnt or '<p class="none">Keine geplanten Wartungsarbeiten. <span class="en">No scheduled maintenance.</span></p>'}
<footer>Stand der Daten: {e(_fmt(s["generated_at"]))} · Seite erzeugt: {e(now.strftime("%d.%m.%Y %H:%M UTC"))}
<span class="en"> · Data as of / page generated</span></footer>
</main></body></html>
"""


CSS = """:root{color-scheme:light dark;--ok:#1a7f37;--warn:#9a6700;--bad:#cf222e;--maint:#0969da;--na:#6e7781}
*{box-sizing:border-box}body{margin:0;font:16px/1.5 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;background:Canvas;color:CanvasText}
main{max-width:46rem;margin:0 auto;padding:1.5rem 1rem 3rem}h1{font-size:1.4rem}h2{font-size:1.1rem;margin-top:2rem}
h3{font-size:1rem;margin:.2rem 0}.en{opacity:.65;font-size:.85em}.sum{display:flex;flex-direction:column;padding:1rem;border-radius:.5rem;color:#fff}
.sum.ok{background:var(--ok)}.sum.warn{background:var(--warn)}.sum.bad{background:var(--bad)}.sum.maint{background:var(--maint)}.sum.na{background:var(--na)}
.comps{list-style:none;padding:0;margin:1rem 0;border:1px solid #8884;border-radius:.5rem}
.comps li{display:flex;justify-content:space-between;gap:1rem;padding:.7rem 1rem;border-top:1px solid #8884}.comps li:first-child{border-top:0}
.b{font-weight:600;white-space:nowrap}.b.ok{color:var(--ok)}.b.warn{color:var(--warn)}.b.bad{color:var(--bad)}.b.maint{color:var(--maint)}.b.na{color:var(--na)}
article{border-left:4px solid var(--warn);padding:.2rem 1rem;margin:1rem 0}.meta{opacity:.75;font-size:.9em;margin:.2rem 0}
.note{padding:.7rem 1rem;border-radius:.5rem;border:1px solid}.note.bad{border-color:var(--bad)}.note.warn{border-color:var(--warn)}
.none{opacity:.75}footer{margin-top:2.5rem;font-size:.85em;opacity:.7}time{font-variant-numeric:tabular-nums}
"""


def build(status_path: str | None, health_path: str | None, out: str) -> dict:
    def load(p):
        try:
            return json.loads(pathlib.Path(p).read_text(encoding="utf-8")) if p else None
        except (OSError, ValueError):
            return None
    now = dt.datetime.now(dt.timezone.utc)
    s, notes = merge_health(sanitize(load(status_path)), load(health_path), now)
    o = pathlib.Path(out)
    o.mkdir(parents=True, exist_ok=True)
    (o / "index.html").write_text(render(s, notes, now), encoding="utf-8")
    (o / "style.css").write_text(CSS, encoding="utf-8")
    pub = dict(s, notes=notes, page_generated_at=now.strftime("%Y-%m-%dT%H:%M:%SZ"))
    (o / "status.json").write_text(json.dumps(pub, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    return pub


def fetch(base: str, out: str, attempts: int = 3) -> int:
    """Externer Health-Check: /healthz (erwartet 200) und /api/public/status. Drei Versuche, ein Erfolg genügt."""
    o = pathlib.Path(out)
    o.mkdir(parents=True, exist_ok=True)
    health = {"checked_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "healthz_ok": False, "status_ok": False,
              "latency_ms": None}
    for _ in range(attempts):
        t0 = time.monotonic()
        try:
            with urllib.request.urlopen(urllib.request.Request(base.rstrip("/") + "/healthz", headers={"User-Agent": UA}), timeout=10) as r:
                health["healthz_ok"] = r.status == 200
                health["latency_ms"] = round((time.monotonic() - t0) * 1000)
        except (urllib.error.URLError, OSError):
            pass
        if health["healthz_ok"]:
            break
        time.sleep(5)
    try:
        with urllib.request.urlopen(urllib.request.Request(base.rstrip("/") + "/api/public/status", headers={"User-Agent": UA}),
                                    timeout=10) as r:
            data = json.loads(r.read(200_000))
            (o / "status.json").write_text(json.dumps(sanitize(data), separators=(",", ":")), encoding="utf-8")
            health["status_ok"] = True
    except (urllib.error.URLError, OSError, ValueError):
        pass
    (o / "health.json").write_text(json.dumps(health), encoding="utf-8")
    print(json.dumps(health))
    return 0 if health["healthz_ok"] else 1


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fetch")
    f.add_argument("--base", required=True)
    f.add_argument("--out", required=True)
    b = sub.add_parser("build")
    b.add_argument("--status")
    b.add_argument("--health")
    b.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    if a.cmd == "fetch":
        return fetch(a.base, a.out)
    pub = build(a.status, a.health, a.out)
    print(f"ok {pub['status']} {' '.join(pub['notes'])}".strip())
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
