"""API KI-Funktionen (optional). Vertrag: api/fragments/ai.yaml, Grundsätze: docs/KI-DATENSCHUTZ.md.

Ablauf je Aufruf (nur auf ausdrückliche Benutzeraktion – es gibt keine KI-Worker-Runde, nichts läuft im Hintergrund):
  Betreiberschalter (CCM_AI_ENABLED=1, sonst 404) → Recht ai.use → Tarif (ccm.ai_plan_allowed) → Organisation eingeschaltet,
  Auftragsverarbeitung in aktueller Version bestätigt, Funktion erlaubt → Anbieter verfügbar → ggf. Freigabe für Mail-Inhalte
  → Ratenlimit je Benutzer, Monatskontingent je Organisation → Schwärzung → Anbieter → Wiederherstellung → Bereinigung
  → Verbrauch zählen, Protokoll ohne Inhalte. Ergebnisse sind Vorschläge: nichts wird gespeichert, gesendet oder geändert.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Request

from . import ai as A
from . import content as C
from . import db
from .app import LIMIT, Fail, audit, body_json, ctx, need, raw_body


def _gate():
    if not A.globally_enabled():
        raise Fail(404, "not_found")


router = APIRouter(dependencies=[Depends(_gate)])

MAIL_CONTENT = {"reply", "summarise"}      # translate nur mit inbound_id
URLS = {"compose": "compose", "reply": "reply", "improve": "improve", "translate": "translate", "summarise": "summarise",
        "subject_suggestions": "subject-suggestions", "newsletter_draft": "newsletter-draft", "search_assist": "search-assist"}
DEFAULT_SETTINGS = {"enabled": False, "provider": None, "model": None, "allowed_features": [], "redact_pii": True,
                    "allow_mail_content": False, "retention": "none", "data_processing_confirmed_by": None,
                    "data_processing_confirmed_at": None, "dpa_version": None, "updated_at": None}
SET_COLS = ("enabled, provider, model, allowed_features, redact_pii, allow_mail_content, retention, data_processing_confirmed_by, "
            "data_processing_confirmed_at, dpa_version, updated_at")


def _max_chars() -> int:
    return A.env_int("CCM_AI_MAX_INPUT_CHARS", 20000)


# ---------------------------------------------------------------- Zustand
def _settings(cur) -> dict:
    cur.execute(f"SELECT {SET_COLS} FROM ccm.ai_settings")
    return cur.fetchone() or dict(DEFAULT_SETTINGS, provider=A.default_provider())


def _quota(cur, org_id: str) -> dict:
    cur.execute("SELECT p.features->>'ai_tokens_month' AS lim FROM ccm.orgs o JOIN ccm.plans p USING (plan_id) WHERE o.org_id = %s",
                (org_id,))
    r = cur.fetchone()
    try:
        limit = int(r["lim"]) if r and r["lim"] is not None else A.env_int("CCM_AI_DEFAULT_MONTHLY_TOKENS", 200000)
    except ValueError:
        limit = 0
    cur.execute("""SELECT coalesce(sum(tokens_in), 0) AS i, coalesce(sum(tokens_out), 0) AS o, coalesce(sum(requests), 0) AS n
                     FROM ccm.ai_usage WHERE month = date_trunc('month', now() AT TIME ZONE 'UTC')::date""")
    u = cur.fetchone()
    used = int(u["i"]) + int(u["o"])
    return {"limit_tokens": limit, "used_tokens": used, "tokens_in": int(u["i"]), "tokens_out": int(u["o"]),
            "requests": int(u["n"]), "exceeded": used >= limit}


def _state(cur, c: dict) -> dict:
    cur.execute("SELECT ccm.ai_plan_allowed(%s) AS ok", (c["org_id"],))
    plan = bool(cur.fetchone()["ok"])
    s = _settings(cur)
    cur.execute("SELECT inbox_enabled FROM ccm.orgs WHERE org_id = %s", (c["org_id"],))
    o = cur.fetchone()
    return {"plan": plan, "settings": s, "quota": _quota(cur, c["org_id"]), "inbox": bool(o and o["inbox_enabled"]),
            "provider": A.provider_for(s), "confirmed": s["dpa_version"] == A.dpa_version(s["provider"])
            and s["data_processing_confirmed_at"] is not None}


def _org_reason(st: dict, c: dict) -> str | None:
    """Grund, warum KI für diesen Benutzer insgesamt nicht nutzbar ist (None = nutzbar)."""
    if "ai.use" not in c["permissions"]:
        return "forbidden"
    if not st["plan"]:
        return "ai_not_in_plan"
    if not st["settings"]["enabled"]:
        return "ai_disabled"
    if not st["confirmed"]:
        return "ai_confirmation_required"
    if st["provider"] is None:
        return "ai_provider_unavailable"
    return None


def _feature_reason(st: dict, c: dict, f: str) -> str | None:
    r = _org_reason(st, c)
    if r:
        return r
    if f not in st["settings"]["allowed_features"]:
        return "ai_feature_not_allowed"
    if f in MAIL_CONTENT:
        if not st["settings"]["allow_mail_content"]:
            return "ai_mail_content_not_allowed"
        if not st["inbox"]:
            return "not_available_yet"
        if "inbox.read" not in c["permissions"]:
            return "forbidden"
    if f == "newsletter_draft" and "campaigns.write" not in c["permissions"]:
        return "forbidden"
    if st["quota"]["exceeded"]:
        return "ai_quota_exceeded"
    return None


_STATUS = {"forbidden": 403, "ai_not_in_plan": 403, "ai_disabled": 403, "ai_confirmation_required": 403,
           "ai_feature_not_allowed": 403, "ai_mail_content_not_allowed": 403, "not_available_yet": 403,
           "ai_provider_unavailable": 503, "ai_quota_exceeded": 429}


def _raise(reason: str):
    raise Fail(_STATUS.get(reason, 403), reason)


# ---------------------------------------------------------------- Übersicht, Einstellungen, Verbrauch
@router.get("/api/ai/features")
def ai_features(req: Request):
    c = ctx(req)
    with db.tenant(c["org_id"]) as cur:
        st = _state(cur, c)
    s = st["settings"]
    reason = _org_reason(st, c)
    feats = {}
    for f in A.FEATURES:
        r = _feature_reason(st, c, f)
        feats[f] = {"enabled": r is None, "reason": r, "uses_mail_content": f in MAIL_CONTENT}
    q = st["quota"]
    return {"enabled": reason is None, "reason": reason, "provider": s["provider"],
            "model": getattr(st["provider"], "model", None) if st["provider"] is not None and st["provider"].name != "mock" else None,
            "redact_pii": s["redact_pii"], "allow_mail_content": s["allow_mail_content"],
            "dpa_version_current": A.dpa_version(s["provider"]), "dpa_confirmed": st["confirmed"],
            "quota": {"limit_tokens": q["limit_tokens"], "used_tokens": q["used_tokens"]},
            "rate_limit_per_minute": A.env_int("CCM_AI_RATE_PER_MIN", 20), "max_input_chars": _max_chars(),
            "locales": list(A.LOCALES), "features": feats}


def _provider_of(c: dict) -> str:
    with db.tenant(c["org_id"]) as cur:
        cur.execute("SELECT provider FROM ccm.ai_settings")
        r = cur.fetchone()
    return (r and r["provider"]) or A.default_provider()


def _settings_out(s: dict) -> dict:
    out = {k: s.get(k) for k in DEFAULT_SETTINGS}
    out["provider"] = s.get("provider") or A.default_provider()
    out["dpa_version_current"] = A.dpa_version(out["provider"])
    out["dpa_confirmed"] = s.get("dpa_version") == out["dpa_version_current"] and s.get("data_processing_confirmed_at") is not None
    out["models"] = list(A.models_for(out["provider"]))
    out["features_available"] = list(A.FEATURES)
    return out


@router.get("/api/ai/settings")
def ai_settings_get(req: Request):
    c = ctx(req)
    need(c, "ai.settings")
    with db.tenant(c["org_id"]) as cur:
        s = _settings(cur)
        cur.execute("SELECT ccm.ai_plan_allowed(%s) AS ok", (c["org_id"],))
        plan = bool(cur.fetchone()["ok"])
    return {**_settings_out(s), "plan_allows_ai": plan}


@router.put("/api/ai/settings")
def ai_settings_put(req: Request, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "ai.settings")
    d = body_json(raw, 5000)
    fields: dict = {}
    for k in ("enabled", "redact_pii", "allow_mail_content"):
        if k in d:
            if not isinstance(d[k], bool):
                raise Fail(422, "invalid", {"fields": {k: "invalid"}})
            fields[k] = d[k]
    if "allowed_features" in d:
        v = d["allowed_features"]
        if not isinstance(v, list) or any(x not in A.FEATURES for x in v):
            raise Fail(422, "invalid", {"fields": {"allowed_features": "invalid"}})
        fields["allowed_features"] = sorted(set(v))
    if "model" in d:
        if d["model"] is not None and d["model"] not in A.models_for(_provider_of(c)):
            raise Fail(422, "invalid", {"fields": {"model": "invalid"}})
        fields["model"] = d["model"]
    confirm = d.get("confirm_data_processing")
    if confirm is not None:
        if not isinstance(confirm, dict) or confirm.get("accepted") is not True or not isinstance(confirm.get("version"), str):
            raise Fail(422, "invalid", {"fields": {"confirm_data_processing": "invalid"}})
        if confirm["version"] != A.dpa_version(_provider_of(c)):
            raise Fail(409, "ai_dpa_version_mismatch", {"dpa_version": A.dpa_version(_provider_of(c))})
    if not fields and confirm is None:
        raise Fail(422, "invalid")
    with db.tenant(c["org_id"]) as cur:
        cur.execute("INSERT INTO ccm.ai_settings(org_id, provider) VALUES (%s,%s) ON CONFLICT DO NOTHING", (c["org_id"], A.default_provider()))
        cur.execute(f"SELECT {SET_COLS} FROM ccm.ai_settings FOR UPDATE")
        cur_s = cur.fetchone()
        if confirm is not None:
            fields.update(data_processing_confirmed_by=c["user_id"], dpa_version=A.dpa_version(cur_s["provider"]))
        will_enable = fields.get("enabled", cur_s["enabled"])
        cur_v = A.dpa_version(cur_s["provider"])
        confirmed = confirm is not None or (cur_s["dpa_version"] == cur_v and cur_s["data_processing_confirmed_at"])
        if will_enable and not confirmed:
            raise Fail(409, "ai_confirmation_required", {"dpa_version": cur_v})
        sets = [f"{k} = %s" for k in fields] + ["updated_by = %s", "updated_at = now()"]
        args = list(fields.values()) + [c["user_id"]]
        if confirm is not None:
            sets.append("data_processing_confirmed_at = now()")
        cur.execute(f"UPDATE ccm.ai_settings SET {', '.join(sets)} RETURNING {SET_COLS}", args)
        s = cur.fetchone()
        audit(cur, c, "ai.settings_changed", "ai_settings", c["org_id"],
              {"enabled": s["enabled"], "allowed_features": s["allowed_features"], "redact_pii": s["redact_pii"],
               "allow_mail_content": s["allow_mail_content"], "model": s["model"],
               "dpa_confirmed": confirm is not None, "dpa_version": s["dpa_version"]}, req)
    return _settings_out(s)


@router.get("/api/ai/data-processing")
def ai_dpa(req: Request):
    """Kurzfassung für den Bestätigungsdialog. Der verbindliche Text der Auftragsverarbeitung wird vom Betreiber gestellt."""
    c = ctx(req)
    prov = _provider_of(c)
    sub = {"openai": "OpenAI (Vertragspartner gemäß Vertrag mit OpenAI, zu prüfen)", "anthropic": "Anthropic PBC"}[prov]
    return {"version": A.dpa_version(prov), "provider": prov, "subprocessor": sub, "processing_region": "USA",
            "retention": "none", "training_on_customer_data": False,
            "verify": ["zero_data_retention_agreement", "data_residency_options", "dpa_signed_with_provider"],
            "document_url": "/legal/ai-data-processing",
            # 199 (Recht): AVV mit dem Anbieter und Zero Data Retention sind vertraglich noch nicht bestätigt. retention/
            # training_on_customer_data beschreiben die beabsichtigte Einstellung, keine bestätigte Zusage.
            "contract_status": "unconfirmed", "retention_confirmed": False, "training_exclusion_confirmed": False,
            "notice": {"de": "Auftragsverarbeitungsvertrag mit dem KI-Anbieter und Zero Data Retention sind noch nicht vertraglich "
                             "bestätigt. Angaben zu Speicherung und Training sind beabsichtigt, nicht zugesichert.",
                       "en": "The data processing agreement with the AI provider and zero data retention are not yet contractually "
                             "confirmed. Statements on retention and training are intended, not guaranteed."}}


@router.get("/api/ai/usage")
def ai_usage(req: Request):
    c = ctx(req)
    if "ai.use" not in c["permissions"] and "usage.read" not in c["permissions"]:
        raise Fail(403, "forbidden")
    with db.tenant(c["org_id"]) as cur:
        q = _quota(cur, c["org_id"])
        cur.execute("""SELECT feature, requests, tokens_in, tokens_out FROM ccm.ai_usage
                        WHERE month = date_trunc('month', now() AT TIME ZONE 'UTC')::date ORDER BY feature""")
        rows = cur.fetchall()
    return {"month": datetime.now(timezone.utc).strftime("%Y-%m"), **{k: q[k] for k in ("limit_tokens", "used_tokens", "tokens_in", "tokens_out", "requests")},
            "by_feature": rows}


# ---------------------------------------------------------------- Eingaben
def _text(d: dict, key: str, required: bool, max_len: int | None = None, html_ok: bool = False) -> str:
    v = d.get(key)
    if v is None or v == "":
        if required:
            raise Fail(422, "invalid", {"fields": {key: "required"}})
        return ""
    if not isinstance(v, str):
        raise Fail(422, "invalid", {"fields": {key: "invalid"}})
    if len(v) > (max_len or _max_chars()):
        raise Fail(413, "too_large", {"field": key, "max_chars": max_len or _max_chars()})
    return C.clean_html(v) if html_ok else v


def _choice(d: dict, key: str, options, default):
    v = d.get(key, default)
    if v is None:
        return default
    if v not in options:
        raise Fail(422, "invalid", {"fields": {key: "invalid"}})
    return v


def _uuid(v, key: str) -> str:
    try:
        return str(uuid.UUID(str(v)))
    except ValueError:
        raise Fail(422, "invalid", {"fields": {key: "invalid"}}) from None


def _thread(cur, conversation_id: str) -> tuple[str, str]:
    """Unterhaltung als Text (älteste zuerst), gekürzt von vorn auf die Höchstlänge. RLS: fremde IDs → 404."""
    cur.execute("SELECT subject FROM ccm.conversations WHERE conversation_id = %s", (conversation_id,))
    conv = cur.fetchone()
    if not conv:
        raise Fail(404, "not_found")
    cur.execute("""SELECT received_at AS at, coalesce(from_name, '') AS who, from_email AS addr, coalesce(body_text, '') AS t, 'in' AS dir
                     FROM ccm.inbound_messages WHERE conversation_id = %s AND fetch_status = 'fetched'
                   UNION ALL
                   SELECT coalesce(queued_at, updated_at), 'us', '', coalesce(body_html, ''), 'out'
                     FROM ccm.messages WHERE conversation_id = %s AND state <> 'draft'
                    ORDER BY 1 LIMIT 200""", (conversation_id, conversation_id))
    parts = []
    for r in cur.fetchall():
        body = r["t"] if r["dir"] == "in" else C.html_to_text(r["t"])
        head = f"--- {'Incoming from ' + (r['who'] + ' ' + r['addr']).strip() if r['dir'] == 'in' else 'Sent by us'}, {r['at']:%Y-%m-%d %H:%M} UTC"
        parts.append(f"{head}\n{body.strip()}")
    text = "\n\n".join(parts)
    mx = _max_chars()
    if len(text) > mx:
        text = "[…]\n" + text[-mx:]
    return conv["subject"], text


def _inbound(cur, inbound_id: str) -> tuple[str, str]:
    cur.execute("SELECT subject, coalesce(body_text, '') AS t FROM ccm.inbound_messages WHERE inbound_id = %s AND fetch_status = 'fetched'",
                (inbound_id,))
    r = cur.fetchone()
    if not r:
        raise Fail(404, "not_found")
    return r["subject"], r["t"][:_max_chars()]


def _needs_mail(st: dict, c: dict):
    if not st["settings"]["allow_mail_content"]:
        raise Fail(403, "ai_mail_content_not_allowed")
    if not st["inbox"]:
        raise Fail(403, "not_available_yet")
    need(c, "inbox.read")


def _inputs(feature: str, cur, c: dict, d: dict, st: dict) -> tuple[dict, bool]:
    """Eingaben je Funktion; zweiter Wert: enthält vorhandene Mail-Inhalte."""
    tone = _choice(d, "tone", A.TONES, "neutral")
    if feature == "compose":
        return {"instructions": _text(d, "instructions", True), "subject": _text(d, "subject", False, 250), "tone": tone,
                "length": _choice(d, "length", A.LENGTHS, "medium")}, False
    if feature == "improve":
        return {"text": _text(d, "text", True, html_ok=True), "tone": tone, "instructions": _text(d, "instructions", False, 1000)}, False
    if feature == "subject_suggestions":
        return {"text": _text(d, "text", True, html_ok=True), "tone": tone}, False
    if feature == "newsletter_draft":
        return {"topic": _text(d, "topic", True, 4000), "audience": _text(d, "audience", False, 500), "tone": tone,
                "length": _choice(d, "length", A.LENGTHS, "medium"), "instructions": _text(d, "instructions", False, 4000)}, False
    if feature == "search_assist":
        q = _text(d, "query", True, 300)
        if len(q.strip()) < 2:
            raise Fail(422, "invalid", {"fields": {"query": "invalid"}})
        return {"query": q}, False
    if feature == "translate":
        if not _choice(d, "target_locale", A.LOCALES, None):
            raise Fail(422, "invalid", {"fields": {"target_locale": "required"}})
        src = _choice(d, "source_locale", A.LOCALES, None)
        if d.get("inbound_id"):
            iid = _uuid(d["inbound_id"], "inbound_id")
            _needs_mail(st, c)
            subj, text = _inbound(cur, iid)
            return {"subject": subj, "text": text, "source_locale": src}, True
        return {"subject": _text(d, "subject", False, 250), "text": _text(d, "text", True, html_ok=True), "source_locale": src}, False
    if feature in ("reply", "summarise"):
        _needs_mail(st, c)
        if feature == "reply" and d.get("inbound_id") and not d.get("conversation_id"):
            cur.execute("SELECT conversation_id FROM ccm.inbound_messages WHERE inbound_id = %s",
                        (_uuid(d["inbound_id"], "inbound_id"),))
            r = cur.fetchone()
            if not r or not r["conversation_id"]:
                raise Fail(404, "not_found")
            cid = str(r["conversation_id"])
        else:
            if not d.get("conversation_id"):
                raise Fail(422, "invalid", {"fields": {"conversation_id": "required"}})
            cid = _uuid(d["conversation_id"], "conversation_id")
        subj, thread = _thread(cur, cid)
        out = {"subject": subj, "thread": thread}
        if feature == "reply":
            out.update(instructions=_text(d, "instructions", False, 4000), tone=tone,
                       length=_choice(d, "length", A.LENGTHS, "short"))
        return out, True
    raise Fail(404, "not_found")


# ---------------------------------------------------------------- Ausgaben (Vorschläge, bereinigt)
def _html(v, red: A.Redactor) -> str:
    if not isinstance(v, str):
        return ""
    return C.clean_html(red.restore(v, escape=True))


def _plain(v, red: A.Redactor, n: int = 250) -> str:
    return A.plain(red.restore(v) if isinstance(v, str) else v, n)


def _list(v, red: A.Redactor, n: int = 10, max_len: int = 500) -> list[str]:
    return A.str_list([red.restore(x) if isinstance(x, str) else x for x in v] if isinstance(v, list) else None, n, max_len)


def _search_filters(o: dict) -> dict:
    target = o.get("target")
    p = o.get("params") if isinstance(o.get("params"), dict) else {}
    out: dict = {}
    if target == "conversations":
        if p.get("folder") in ("inbox", "archive", "spam", "trash"):
            out["folder"] = p["folder"]
        if isinstance(p.get("unread"), bool):
            out["unread"] = p["unread"]
        endpoint = "/api/mailbox/conversations"
    elif target == "contacts":
        for k in ("q", "tag"):
            if isinstance(p.get(k), str) and p[k].strip():
                out[k] = A.plain(p[k], 100)
        if p.get("relationship") in ("member", "volunteer", "partner", "participant", "supporter", "other"):
            out["relationship"] = p["relationship"]
        endpoint = "/api/contacts"
    else:
        target, endpoint = "mailbox_search", "/api/mailbox/search"
        q = A.plain(p.get("q"), 100) if isinstance(p.get("q"), str) else ""
        if len(q) >= 2:
            out["q"] = q
        if p.get("scope") in ("all", "conversations", "messages"):
            out["scope"] = p["scope"]
    return {"target": target, "endpoint": endpoint, "params": out, "explanation": A.plain(o.get("explanation"), 250)}


def _shape(feature: str, o: dict, red: A.Redactor, inputs: dict, d: dict) -> dict:
    if feature in ("compose", "reply", "improve", "translate"):
        body = _html(o.get("body_html"), red)
        out = {"body_html": body, "body_text": C.html_to_text(body)}
        if feature in ("compose", "translate"):
            out["subject"] = _plain(o.get("subject"), red) or None
        if feature == "improve":
            out["changes"] = _list(o.get("changes"), red)
        if feature == "translate":
            out["target_locale"] = d.get("target_locale")
        if feature == "reply":
            out["subject"] = C.reply_subject(inputs.get("subject") or "")
        return out
    if feature == "summarise":
        return {"summary": _plain(o.get("summary"), red, 4000), "key_points": _list(o.get("key_points"), red),
                "open_questions": _list(o.get("open_questions"), red), "action_items": _list(o.get("action_items"), red)}
    if feature == "subject_suggestions":
        return {"subjects": _list(o.get("subjects"), red, 5, 120)}
    if feature == "newsletter_draft":
        blocks = []
        for b in (o.get("blocks") if isinstance(o.get("blocks"), list) else [])[:12]:
            if isinstance(b, dict) and b.get("type") in ("heading", "text", "list", "cta"):
                h = _html(b.get("html"), red)
                if h:
                    blocks.append({"type": b["type"], "html": h})
        return {"subject": _plain(o.get("subject"), red), "preheader": _plain(o.get("preheader"), red),
                "blocks": blocks, "body_html": "\n".join(blocks_i["html"] for blocks_i in blocks)}
    return _search_filters(o)


# ---------------------------------------------------------------- Aufruf
def _record(org_id: str, c: dict, feature: str, req: Request, tin: int, tout: int, outcome: str, model: str | None,
            redactions: int, mail: bool):
    with db.tenant(org_id) as cur:
        if outcome == "ok" or tin or tout:
            cur.execute("""INSERT INTO ccm.ai_usage AS u (org_id, month, feature, requests, tokens_in, tokens_out)
                           VALUES (%s, date_trunc('month', now() AT TIME ZONE 'UTC')::date, %s, 1, %s, %s)
                           ON CONFLICT (org_id, month, feature) DO UPDATE
                             SET requests = u.requests + 1, tokens_in = u.tokens_in + EXCLUDED.tokens_in,
                                 tokens_out = u.tokens_out + EXCLUDED.tokens_out, updated_at = now()""",
                        (org_id, feature, tin, tout))
        # Nur Zähler und Kennzeichen – nie Eingaben, Ausgaben, Adressen oder IDs von Nachrichten
        audit(cur, c, "ai.call", "ai_feature", feature,
              {"feature": feature, "outcome": outcome, "tokens_in": tin, "tokens_out": tout, "model": model,
               "redactions": redactions, "mail_content": mail}, req)


def _run(feature: str, req: Request, raw: bytes) -> dict:
    c = ctx(req)
    need(c, "ai.use")
    d = body_json(raw, 300_000)
    loc = d.get("target_locale") if feature == "translate" else d.get("locale")
    with db.tenant(c["org_id"]) as cur:
        st = _state(cur, c)
        r = _org_reason(st, c)
        if r:
            _raise(r)
        if feature not in st["settings"]["allowed_features"]:
            _raise("ai_feature_not_allowed")
        if feature == "newsletter_draft":
            need(c, "campaigns.write")
        inputs, mail = _inputs(feature, cur, c, d, st)
        if st["quota"]["exceeded"]:
            _raise("ai_quota_exceeded")
    locale = loc if loc in A.LOCALES else (c.get("locale") if c.get("locale") in A.LOCALES else "en")
    LIMIT.check(f"ai:{c['user_id']}", A.env_int("CCM_AI_RATE_PER_MIN", 20), 60)
    red = A.Redactor(st["settings"]["redact_pii"])
    sent = {k: (red.redact(v) if isinstance(v, str) and k not in ("tone", "length", "source_locale") else v)
            for k, v in inputs.items() if v}
    model = getattr(st["provider"], "model", st["provider"].name)
    res = None
    try:
        res = st["provider"].generate(feature, sent, locale)
        out = _shape(feature, A.parse_json(res.text), red, inputs, d)
    except A.AIError as e:
        tin, tout = (res.tokens_in, res.tokens_out) if res is not None else (0, 0)
        _record(c["org_id"], c, feature, req, tin, tout, e.code, model, red.count, mail)
        raise Fail(e.status, e.code) from None
    _record(c["org_id"], c, feature, req, res.tokens_in, res.tokens_out, "ok", res.model, red.count, mail)
    return {"feature": feature, "suggestion": out, "suggestion_only": True, "review_required": True,
            "redactions": red.count, "mail_content_used": mail, "locale": locale,
            "usage": {"tokens_in": res.tokens_in, "tokens_out": res.tokens_out}, "model": res.model}


def _endpoint(feature: str):
    def handler(req: Request, raw: bytes = Depends(raw_body)):
        return _run(feature, req, raw)
    handler.__name__ = f"ai_{feature}"
    return handler


for _f in A.FEATURES:
    router.add_api_route(f"/api/ai/{URLS[_f]}", _endpoint(_f), methods=["POST"], name=f"ai_{_f}")
