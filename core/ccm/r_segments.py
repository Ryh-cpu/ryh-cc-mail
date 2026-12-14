"""API-Modul Kontaktfelder und Segmente (Vertrag: api/fragments/segments.yaml, Migration core/sql/060_segments.sql).

Kontaktfelder: Definitionen je Organisation (ccm.contact_fields, max. 50), Werte in ccm.contacts.custom. Die Prüfung der Werte
liegt in der Datenbank (ccm.custom_errors, Trigger) – diese API ruft dieselbe Funktion vorab, um saubere 422-Fehler zu liefern.

Segmente: JSON-Regelwerk, in Python zu parametrisiertem SQL übersetzt. Werte, Feldschlüssel und IDs gehen ausschließlich als
Parameter (%s) in die Abfrage; der SQL-Text entsteht nur aus festen Bausteinen dieses Moduls.

Definition (Beispiel):
    {"op": "all", "rules": [
        {"field": "tags", "operator": "has_any", "value": ["vip"]},
        {"op": "any", "rules": [
            {"field": "custom", "key": "plan", "operator": "in", "value": ["gold", "silver"]},
            {"field": "birthday", "operator": "month_eq", "value": 12}]}]}
Grenzen: Verschachtelung höchstens 3 Ebenen (Wurzel = 1), höchstens 30 Bedingungen, jede Gruppe mit 1..30 Einträgen.

Schnittstelle für andere Module (im Mandantenkontext db.tenant(org_id), RLS aktiv):
    sql, params = segment_contact_ids(cur, org_id, definition)
        -> "SELECT c.contact_id FROM ccm.contacts c WHERE c.org_id = %s AND (...)", [org_id, ...]
        Prüft Definition, Felder, Gruppen und Kampagnen (Fail 422 bei Fehlern). Verwendung z. B.:
        cur.execute(f"SELECT count(*) FROM ({sql}) s", params)
    expr, params = compile_definition(definition, fields)       # reiner Übersetzer, Alias c = ccm.contacts
    refresh_snapshot(cur, org_id, segment_id) -> int            # ccm.segment_snapshots neu berechnen
    custom_errors(cur, org_id, new, old) -> dict                # Prüfung der Feldwerte (wie der Trigger)
    coerce_import_value(field, text) -> Wert                    # CSV-Text -> typisierter Wert (ValueError bei Fehler)
SQL-Aufrufer (Kampagnen, Worker) nutzen den materialisierten Stand ccm.segment_snapshots bzw. ccm.marketing_audience_v2.
"""
from __future__ import annotations

import json
import math
import re
import uuid
from contextlib import contextmanager
from datetime import date
from decimal import Decimal, InvalidOperation

import psycopg
from fastapi import APIRouter, Depends, Request, Response

from . import db
from .app import (CONTACT_COLS, LIMIT, RELATIONSHIPS, Fail, _contact_out, audit, body_json, ctx, dec_cursor, enc_cursor, lim, need,
                  raw_body)

router = APIRouter()

LOCALES = ("en", "de", "vi")
TYPES = ("text", "number", "date", "boolean", "select", "multiselect")
KEY_RE = re.compile(r"^[a-z][a-z0-9_]{1,39}$")
CTRL_RE = re.compile(r"[\x00-\x1f\x7f]")
DOMAIN_RE = re.compile(r"^(?=.{3,253}$)[a-z0-9-]+(\.[a-z0-9-]+)+$")
LANG_RE = re.compile(r"^[a-z]{2}$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
MAX_FIELDS, MAX_OPTIONS = 50, 100
MAX_DEPTH, MAX_CONDITIONS, MAX_LIST = 3, 30, 50
CONSENT_STATES = ("none", "pending", "granted", "withdrawn")
FIELD_COLS = "field_id, key, label, type, options, required, position, archived, created_at, updated_at"
SEG_COLS = ("segment_id, name, description, definition, version, snapshot_count, snapshot_at, snapshot_version, created_by, "
            "created_at, updated_at")
CCOLS = ", ".join("c." + x.strip() for x in CONTACT_COLS.split(","))
PREVIEW_TIMEOUT_MS, REFRESH_TIMEOUT_MS = 5000, 30000
# Codes aus SQL, die db.STATUS nicht kennt (dort 400)
EXTRA_STATUS = {"invalid": 422, "custom_invalid": 422, "field_limit_reached": 409, "conflict": 409}
# Bedingungsarten -> erlaubte Operatoren (custom: je Feldtyp, siehe CUSTOM_OPS)
FIELD_OPS = {
    "email_domain": ("eq", "neq", "in", "not_in"),
    "tags": ("has_any", "has_all", "has_none"),
    "relationship": ("eq", "neq", "in", "is_set", "is_empty"),
    "locale": ("eq", "neq", "in", "is_set", "is_empty"),
    "group": ("in_any", "in_none"),
    "custom": (),
    "birthday": ("month_eq", "month_day_eq", "is_set", "is_empty"),
    "created_at": ("within_last_days", "older_than_days"),
    "consent_marketing": ("eq", "neq", "in"),
    "campaign": ("received", "not_received"),
    "delivered": ("within_last_days", "not_within_last_days"),
}
CUSTOM_OPS = {
    "text": ("eq", "neq", "contains", "is_set", "is_empty"),
    "number": ("eq", "neq", "gt", "gte", "lt", "lte", "is_set", "is_empty"),
    "date": ("eq", "neq", "gt", "gte", "lt", "lte", "is_set", "is_empty"),
    "boolean": ("eq", "is_set", "is_empty"),
    "select": ("eq", "neq", "in", "is_set", "is_empty"),
    "multiselect": ("contains", "in", "has_all", "is_set", "is_empty"),
}
CMP = {"eq": "=", "gt": ">", "gte": ">=", "lt": "<", "lte": "<="}
CONSENT_EXPR = ("coalesce((SELECT k.status FROM ccm.consents k WHERE k.contact_id = c.contact_id AND k.purpose = 'marketing' "
                "ORDER BY k.at DESC, k.consent_id DESC LIMIT 1), 'none')")


# ---------------------------------------------------------------- Hilfen
@contextmanager
def _tenant(org_id: str):
    try:
        with db.tenant(org_id) as cur:
            yield cur
    except Fail as e:
        if e.status == 400 and e.code in EXTRA_STATUS:
            raise Fail(EXTRA_STATUS[e.code], e.code, e.details) from None
        raise


def _dumps(v) -> str:
    try:
        return json.dumps(v, allow_nan=False, ensure_ascii=False)
    except (ValueError, TypeError):
        raise Fail(422, "invalid", {"fields": {"value": "invalid"}}) from None


def _feature(cur, org_id: str, feature: str):
    cur.execute("SELECT ccm.org_feature(%s, %s) AS ok", (org_id, feature))
    if not cur.fetchone()["ok"]:
        raise Fail(403, "feature_unavailable", {"feature": feature})


def _text(v, mx: int) -> str | None:
    if not isinstance(v, str):
        return None
    v = v.strip()
    return v if 1 <= len(v) <= mx and not CTRL_RE.search(v) else None


def _label(v) -> dict | None:
    if not isinstance(v, dict) or not v or any(k not in LOCALES for k in v):
        return None
    out = {}
    for k, x in v.items():
        if x is None or (isinstance(x, str) and not x.strip()):
            continue
        t = _text(x, 80)
        if t is None:
            return None
        out[k] = t
    return out or None


def _uuid_list(v, mx: int = MAX_LIST) -> list[str] | None:
    if not isinstance(v, list) or not 1 <= len(v) <= mx:
        return None
    try:
        return list(dict.fromkeys(str(uuid.UUID(str(x))) for x in v))
    except (ValueError, TypeError, AttributeError):
        return None


def _int(v, lo: int, hi: int) -> int | None:
    return v if isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi else None


def _number(v) -> Decimal | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or (isinstance(v, float) and not math.isfinite(v)):
        return None
    d = Decimal(str(v))
    return d if abs(d) <= Decimal("1e15") else None


def _date(v) -> date | None:
    if not isinstance(v, str) or not DATE_RE.match(v):
        return None
    try:
        d = date.fromisoformat(v)
    except ValueError:
        return None
    return d if date(1900, 1, 1) <= d <= date(2100, 12, 31) else None


# ---------------------------------------------------------------- Felder: Laden und Prüfen
def load_fields(cur, include_archived: bool = True) -> dict[str, dict]:
    """Felddefinitionen des Mandanten (RLS) als {key: row}."""
    cur.execute(f"SELECT {FIELD_COLS} FROM ccm.contact_fields {'' if include_archived else 'WHERE NOT archived'} ORDER BY position, key")
    return {r["key"]: r for r in cur.fetchall()}


def option_values(field: dict) -> list[str]:
    return [o["value"] for o in (field.get("options") or [])]


def custom_errors(cur, org_id: str, new: dict, old: dict | None) -> dict:
    """Wie der Trigger: {key: code}; {} = gültig."""
    cur.execute("SELECT ccm.custom_errors(%s, %s::jsonb, %s::jsonb) AS e", (org_id, _dumps(new), _dumps(old) if old is not None else None))
    return cur.fetchone()["e"] or {}


def _options(v, ftype: str) -> list[dict] | None:
    if ftype not in ("select", "multiselect"):
        return [] if v in (None, []) else None
    if not isinstance(v, list) or not 1 <= len(v) <= MAX_OPTIONS:
        return None
    out, seen = [], set()
    for o in v:
        if isinstance(o, str):
            o = {"value": o}
        if not isinstance(o, dict) or any(k not in ("value", "label") for k in o):
            return None
        val = _text(o.get("value"), 80)
        if val is None or val in seen:
            return None
        seen.add(val)
        item = {"value": val}
        if o.get("label") is not None:
            lb = _label(o["label"])
            if lb is None:
                return None
            item["label"] = lb
        out.append(item)
    return out


def _field_input(d: dict, partial: bool, ftype: str | None) -> dict:
    out, errs = {}, {}
    if not partial:
        if not isinstance(d.get("key"), str) or not KEY_RE.match(d["key"]):
            errs["key"] = "invalid"
        else:
            out["key"] = d["key"]
        if d.get("type") not in TYPES:
            errs["type"] = "invalid"
        else:
            out["type"] = ftype = d["type"]
    else:
        for f in ("key", "type"):
            if f in d:
                errs[f] = "immutable"
    if "label" in d or not partial:
        lb = _label(d.get("label"))
        if lb is None:
            errs["label"] = "invalid"
        else:
            out["label"] = json.dumps(lb, ensure_ascii=False)
    if "options" in d or (not partial and ftype in ("select", "multiselect")):
        if ftype is None:
            pass
        else:
            o = _options(d.get("options"), ftype)
            if o is None:
                errs["options"] = "invalid"
            else:
                out["options"] = o
    for f in ("required", "archived"):
        if f in d:
            if not isinstance(d[f], bool):
                errs[f] = "invalid"
            else:
                out[f] = d[f]
    if "position" in d:
        p = _int(d["position"], 0, 1000)
        if p is None:
            errs["position"] = "invalid"
        else:
            out["position"] = p
    if errs:
        raise Fail(422, "invalid", {"fields": errs})
    return out


def coerce_import_value(field: dict, text: str):
    """CSV-Text -> Wert für contacts.custom (für den Import). Leerer Text -> None. ValueError bei ungültigem Wert."""
    s = (text or "").strip()
    if not s:
        return None
    t = field["type"]
    if t == "text":
        if len(s) > 500 or CTRL_RE.sub("", s.replace("\t", " ")) != s.replace("\t", " "):
            raise ValueError("invalid")
        return s
    if t == "number":
        x = s.replace(" ", "").replace(" ", "")
        if "," in x and "." not in x:
            x = x.replace(",", ".")
        try:
            d = Decimal(x)
        except InvalidOperation:
            raise ValueError("invalid") from None
        if not d.is_finite() or abs(d) > Decimal("1e15"):
            raise ValueError("invalid")
        return int(d) if d == d.to_integral_value() and abs(d) < 2 ** 53 else float(d)
    if t == "date":
        return parse_date_text(s).isoformat()
    if t == "boolean":
        low = s.lower()
        if low in ("true", "yes", "y", "1", "ja", "j", "x", "có", "co", "đúng"):
            return True
        if low in ("false", "no", "n", "0", "nein", "không", "khong", "sai"):
            return False
        raise ValueError("invalid")
    opts = field.get("options") or []

    def match(v: str) -> str:
        v = v.strip()
        for o in opts:
            if o["value"] == v:
                return o["value"]
        for o in opts:
            if o["value"].lower() == v.lower() or any(v.lower() == (lb or "").lower() for lb in (o.get("label") or {}).values()):
                return o["value"]
        raise ValueError("not_an_option")
    if t == "select":
        return match(s)
    vals = list(dict.fromkeys(match(p) for p in s.split("|") if p.strip()))
    if not 1 <= len(vals) <= 50:
        raise ValueError("invalid")
    return vals


def parse_date_text(s: str) -> date:
    """YYYY-MM-DD, DD.MM.YYYY oder DD/MM/YYYY (Tag zuerst, wie in DE/VN üblich)."""
    s = (s or "").strip()
    m = re.match(r"^(\d{4})-(\d{1,2})-(\d{1,2})$", s) or None
    try:
        if m:
            d = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        else:
            m = re.match(r"^(\d{1,2})[./](\d{1,2})[./](\d{4})$", s)
            if not m:
                raise ValueError("invalid")
            d = date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
    except ValueError:
        raise ValueError("invalid") from None
    if not date(1900, 1, 1) <= d <= date(2100, 12, 31):
        raise ValueError("invalid")
    return d


# ---------------------------------------------------------------- Regel-Übersetzer
class _Bad(Exception):
    def __init__(self, code: str, path: str):
        super().__init__(code)
        self.code, self.path = code, path


def compile_definition(definition, fields: dict[str, dict]) -> tuple[str, list, dict]:
    """Definition -> (SQL-Ausdruck über Alias c = ccm.contacts, Parameter, Verweise {groups, campaigns, custom}).
    Fail 422 (invalid, details.fields.definition = Code, details.path) bei jeder Abweichung."""
    refs = {"groups": set(), "campaigns": set(), "custom": set()}
    params: list = []
    count = [0]

    def group(node, path: str, depth: int) -> str:
        if not isinstance(node, dict) or set(node) - {"op", "rules"} or "rules" not in node:
            raise _Bad("invalid_group", path)
        if node.get("op") not in ("all", "any"):
            raise _Bad("unknown_operator", path + ".op")
        if depth > MAX_DEPTH:
            raise _Bad("too_deep", path)
        rules = node["rules"]
        if not isinstance(rules, list) or not 1 <= len(rules) <= MAX_CONDITIONS:
            raise _Bad("invalid_group", path + ".rules")
        parts = []
        for i, r in enumerate(rules):
            p = f"{path}.rules[{i}]"
            if isinstance(r, dict) and "rules" in r:
                parts.append(group(r, p, depth + 1))
            else:
                parts.append(cond(r, p))
        return "(" + (" AND " if node["op"] == "all" else " OR ").join(parts) + ")"

    def add(*vals) -> None:
        params.extend(vals)

    def cond(node, path: str) -> str:
        if not isinstance(node, dict):
            raise _Bad("invalid_condition", path)
        count[0] += 1
        if count[0] > MAX_CONDITIONS:
            raise _Bad("too_many_conditions", path)
        if set(node) - {"field", "operator", "value", "key"}:
            raise _Bad("invalid_condition", path)
        field, op, v = node.get("field"), node.get("operator"), node.get("value")
        if field not in FIELD_OPS:
            raise _Bad("unknown_field", path + ".field")
        if field == "custom":
            return custom(node, path)
        if "key" in node:
            raise _Bad("invalid_condition", path + ".key")
        if op not in FIELD_OPS[field]:
            raise _Bad("unknown_operator", path + ".operator")
        no_value = op in ("is_set", "is_empty")
        if no_value and v is not None:
            raise _Bad("invalid_value", path + ".value")

        def strs(check, mx=MAX_LIST, lower=False) -> list[str]:
            if not isinstance(v, list) or not 1 <= len(v) <= mx or not all(isinstance(x, str) for x in v):
                raise _Bad("invalid_value", path + ".value")
            out = [x.strip().lower() if lower else x.strip() for x in v]
            if not all(check(x) for x in out):
                raise _Bad("invalid_value", path + ".value")
            return list(dict.fromkeys(out))

        def one(check, lower=False) -> str:
            if not isinstance(v, str):
                raise _Bad("invalid_value", path + ".value")
            x = v.strip().lower() if lower else v.strip()
            if not check(x):
                raise _Bad("invalid_value", path + ".value")
            return x

        if field == "email_domain":
            expr = "split_part(c.email_norm, '@', 2)"
            ok = DOMAIN_RE.match
            if op in ("in", "not_in"):
                add(strs(ok, lower=True))
                return f"({expr} {'= ANY' if op == 'in' else '<> ALL'}(%s::text[]))"
            add(one(ok, lower=True))
            return f"({expr} {'=' if op == 'eq' else '<>'} %s)"
        if field == "tags":
            add(strs(lambda x: 1 <= len(x) <= 40, 20))
            return {"has_any": "(c.tags && %s::text[])", "has_all": "(c.tags @> %s::text[])",
                    "has_none": "(NOT (c.tags && %s::text[]))"}[op]
        if field in ("relationship", "locale"):
            expr = "c.relationship" if field == "relationship" else "lower(left(c.locale, 2))"
            ok = (lambda x: x in RELATIONSHIPS) if field == "relationship" else LANG_RE.match
            if op == "is_set":
                return f"({expr} IS NOT NULL)"
            if op == "is_empty":
                return f"({expr} IS NULL)"
            if op == "in":
                add(strs(ok, lower=True))
                return f"({expr} = ANY(%s::text[]))"
            add(one(ok, lower=True))
            return f"({expr} = %s)" if op == "eq" else f"({expr} IS DISTINCT FROM %s)"
        if field == "group":
            ids = _uuid_list(v)
            if ids is None:
                raise _Bad("invalid_value", path + ".value")
            refs["groups"].update(ids)
            add(ids)
            e = ("EXISTS (SELECT 1 FROM ccm.contact_group_members gm WHERE gm.org_id = c.org_id AND gm.contact_id = c.contact_id "
                 "AND gm.group_id = ANY(%s::uuid[]))")
            return f"({e})" if op == "in_any" else f"(NOT {e})"
        if field == "birthday":
            if op == "is_set":
                return "(c.birthday IS NOT NULL)"
            if op == "is_empty":
                return "(c.birthday IS NULL)"
            if op == "month_eq":
                m = _int(v, 1, 12)
                if m is None:
                    raise _Bad("invalid_value", path + ".value")
                add(m)
                return "(extract(month FROM c.birthday) = %s)"
            if not isinstance(v, dict) or set(v) != {"month", "day"}:
                raise _Bad("invalid_value", path + ".value")
            m, dd = _int(v["month"], 1, 12), _int(v["day"], 1, 31)
            if m is None or dd is None:
                raise _Bad("invalid_value", path + ".value")
            try:
                date(2000, m, dd)          # Schaltjahr: 29.2. erlaubt
            except ValueError:
                raise _Bad("invalid_value", path + ".value") from None
            add(m, dd)
            return "(extract(month FROM c.birthday) = %s AND extract(day FROM c.birthday) = %s)"
        if field in ("created_at", "delivered"):
            n = _int(v, 1, 3650)
            if n is None:
                raise _Bad("invalid_value", path + ".value")
            add(n)
            if field == "created_at":
                return f"(c.created_at {'>=' if op == 'within_last_days' else '<'} now() - make_interval(days => %s))"
            e = ("EXISTS (SELECT 1 FROM ccm.message_recipients mr JOIN ccm.send_jobs j ON j.job_id = mr.job_id "
                 "WHERE mr.contact_id = c.contact_id AND mr.status = 'delivered' AND NOT j.is_test "
                 "AND j.sent_at >= now() - make_interval(days => %s))")
            return f"({e})" if op == "within_last_days" else f"(NOT {e})"
        if field == "consent_marketing":
            ok = lambda x: x in CONSENT_STATES  # noqa: E731
            if op == "in":
                add(strs(ok, 4))
                return f"({CONSENT_EXPR} = ANY(%s::text[]))"
            add(one(ok))
            return f"({CONSENT_EXPR} {'=' if op == 'eq' else '<>'} %s)"
        # campaign
        ids = _uuid_list([v], 1) if isinstance(v, str) else None
        if ids is None:
            raise _Bad("invalid_value", path + ".value")
        refs["campaigns"].update(ids)
        add(ids[0])
        e = ("EXISTS (SELECT 1 FROM ccm.message_recipients mr JOIN ccm.send_jobs j ON j.job_id = mr.job_id "
             "WHERE mr.contact_id = c.contact_id AND mr.campaign_id = %s::uuid AND NOT j.is_test "
             "AND mr.status IN ('sent','delivered','delayed'))")
        return f"({e})" if op == "received" else f"(NOT {e})"

    def custom(node, path: str) -> str:
        key, op, v = node.get("key"), node.get("operator"), node.get("value")
        if not isinstance(key, str) or not KEY_RE.match(key):
            raise _Bad("unknown_field", path + ".key")
        f = fields.get(key)
        if not f:
            raise _Bad("unknown_field", path + ".key")
        t = f["type"]
        if op not in CUSTOM_OPS[t]:
            raise _Bad("unknown_operator", path + ".operator")
        refs["custom"].add(key)
        if op in ("is_set", "is_empty"):
            if v is not None:
                raise _Bad("invalid_value", path + ".value")
            add(key)
            return "(c.custom ? %s::text)" if op == "is_set" else "(NOT (c.custom ? %s::text))"
        bad = _Bad("invalid_value", path + ".value")
        opts = option_values(f)
        if t == "text":
            s = _text(v, 500)
            if s is None:
                raise bad
            add(key, s)
            if op == "contains":
                return "(strpos(lower(c.custom ->> %s::text), lower(%s::text)) > 0)"
            return "((c.custom ->> %s::text) = %s)" if op == "eq" else "((c.custom ->> %s::text) IS DISTINCT FROM %s)"
        if t in ("number", "date"):
            x = _number(v) if t == "number" else _date(v)
            if x is None:
                raise bad
            if t == "number":
                val = "(CASE WHEN jsonb_typeof(c.custom -> %s::text) = 'number' THEN (c.custom ->> %s::text)::numeric END)"
                cast = "%s::numeric"
            else:
                val = "(CASE WHEN pg_input_is_valid(c.custom ->> %s::text, 'date') THEN (c.custom ->> %s::text)::date END)"
                cast = "%s::date"
            add(key, key, x)
            if op == "neq":
                return f"({val} IS DISTINCT FROM {cast})"
            return f"({val} {CMP[op]} {cast})"
        if t == "boolean":
            if not isinstance(v, bool):
                raise bad
            add(key, json.dumps(v))
            return "((c.custom -> %s::text) = %s::jsonb)"
        if t == "select":
            if op == "in":
                if not isinstance(v, list) or not 1 <= len(v) <= MAX_OPTIONS or any(x not in opts for x in v):
                    raise _Bad("not_an_option", path + ".value")
                add(key, list(dict.fromkeys(v)))
                return "((c.custom ->> %s::text) = ANY(%s::text[]))"
            if v not in opts:
                raise _Bad("not_an_option", path + ".value")
            add(key, v)
            return "((c.custom ->> %s::text) = %s)" if op == "eq" else "((c.custom ->> %s::text) IS DISTINCT FROM %s)"
        # multiselect
        if op == "contains":
            if v not in opts:
                raise _Bad("not_an_option", path + ".value")
            add(key, json.dumps([v], ensure_ascii=False))
            return "((c.custom -> %s::text) @> %s::jsonb)"
        if not isinstance(v, list) or not 1 <= len(v) <= MAX_OPTIONS or any(x not in opts for x in v):
            raise _Bad("not_an_option", path + ".value")
        if op == "in":
            add(key, list(dict.fromkeys(v)))
            return "((c.custom -> %s::text) ?| %s::text[])"
        add(key, json.dumps(list(dict.fromkeys(v)), ensure_ascii=False))
        return "((c.custom -> %s::text) @> %s::jsonb)"

    try:
        if not isinstance(definition, dict):
            raise _Bad("invalid_group", "$")
        if len(json.dumps(definition, allow_nan=False)) > 20000:
            raise _Bad("too_large", "$")
        expr = group(definition, "$", 1)
    except _Bad as b:
        raise Fail(422, "invalid", {"fields": {"definition": b.code}, "path": b.path}) from None
    except (ValueError, TypeError, RecursionError):
        raise Fail(422, "invalid", {"fields": {"definition": "invalid"}, "path": "$"}) from None
    return expr, params, refs


def _check_refs(cur, refs: dict):
    """Gruppen und Kampagnen müssen dem Mandanten gehören (RLS): sonst 422 (fremde IDs sind nicht sichtbar)."""
    if refs["groups"]:
        cur.execute("SELECT count(*) AS n FROM ccm.contact_groups WHERE group_id = ANY(%s::uuid[])", (sorted(refs["groups"]),))
        if cur.fetchone()["n"] != len(refs["groups"]):
            raise Fail(422, "invalid", {"fields": {"definition": "group_not_found"}})
    if refs["campaigns"]:
        cur.execute("SELECT count(*) AS n FROM ccm.campaigns WHERE campaign_id = ANY(%s::uuid[])", (sorted(refs["campaigns"]),))
        if cur.fetchone()["n"] != len(refs["campaigns"]):
            raise Fail(422, "invalid", {"fields": {"definition": "campaign_not_found"}})


def segment_contact_ids(cur, org_id: str, definition) -> tuple[str, list]:
    """Öffentliche Schnittstelle: SELECT der Kontakt-IDs eines Segments (Mandantenkontext, RLS)."""
    expr, params, refs = compile_definition(definition, load_fields(cur))
    _check_refs(cur, refs)
    return f"SELECT c.contact_id FROM ccm.contacts c WHERE c.org_id = %s AND {expr}", [org_id] + params


def refresh_snapshot(cur, org_id: str, segment_id) -> int:
    """ccm.segment_snapshots für ein Segment neu berechnen (Mandantenkontext). -> Anzahl."""
    cur.execute("SELECT definition, version FROM ccm.segments WHERE segment_id = %s FOR UPDATE", (segment_id,))
    s = cur.fetchone()
    if not s:
        raise Fail(404, "not_found")
    sql, params = segment_contact_ids(cur, org_id, s["definition"])
    cur.execute(f"SET LOCAL statement_timeout = {REFRESH_TIMEOUT_MS}")
    try:
        cur.execute("DELETE FROM ccm.segment_snapshots WHERE segment_id = %s", (segment_id,))
        cur.execute(f"""INSERT INTO ccm.segment_snapshots(org_id, segment_id, contact_id, computed_at)
                        SELECT %s, %s, x.contact_id, now() FROM ({sql}) x""", [org_id, segment_id] + params)
        n = cur.rowcount
    except psycopg.errors.QueryCanceled:
        raise Fail(422, "segment_timeout") from None
    cur.execute("SET LOCAL statement_timeout = 0")
    cur.execute("""UPDATE ccm.segments SET snapshot_count = %s, snapshot_at = now(), snapshot_version = version
                    WHERE segment_id = %s""", (n, segment_id))
    return n


# ---------------------------------------------------------------- Endpunkte: Kontaktfelder
def _field_out(r: dict) -> dict:
    return {k: r[k] for k in ("field_id", "key", "label", "type", "options", "required", "position", "archived", "created_at", "updated_at")}


def _segments_using_field(cur, key: str) -> list[str]:
    cur.execute("""SELECT segment_id FROM ccm.segments
                    WHERE jsonb_path_exists(definition, '$.** ? (@.field == "custom" && @.key == $k)', jsonb_build_object('k', %s::text))
                    ORDER BY name""", (key,))
    return [str(r["segment_id"]) for r in cur.fetchall()]


@router.get("/api/contact-fields")
def fields_list(req: Request, include_archived: bool = False):
    c = ctx(req)
    need(c, "contacts.read")
    with _tenant(c["org_id"]) as cur:
        items = [_field_out(r) for r in load_fields(cur, include_archived).values()]
    return {"items": items, "max": MAX_FIELDS, "next_cursor": None}


@router.post("/api/contact-fields", status_code=201)
def fields_create(req: Request, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "contacts.fields")
    f = _field_input(body_json(raw), partial=False, ftype=None)
    with _tenant(c["org_id"]) as cur:
        _feature(cur, c["org_id"], "custom_fields")
        cur.execute("SELECT field_id FROM ccm.contact_fields WHERE key = %s", (f["key"],))
        ex = cur.fetchone()
        if ex:
            raise Fail(409, "field_exists", {"field_id": str(ex["field_id"])})
        f.setdefault("options", [])
        f["options"] = json.dumps(f["options"], ensure_ascii=False)
        cols = ["org_id", "created_by"] + list(f)
        cur.execute(f"INSERT INTO ccm.contact_fields({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))}) RETURNING {FIELD_COLS}",
                    [c["org_id"], c["user_id"]] + list(f.values()))
        r = cur.fetchone()
        audit(cur, c, "contact_field.created", "contact_field", str(r["field_id"]), {"key": r["key"], "type": r["type"]}, req)
        return _field_out(r)


@router.patch("/api/contact-fields/{field_id}")
def fields_patch(req: Request, field_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "contacts.fields")
    d = body_json(raw)
    with _tenant(c["org_id"]) as cur:
        cur.execute(f"SELECT {FIELD_COLS} FROM ccm.contact_fields WHERE field_id = %s FOR UPDATE", (field_id,))
        old = cur.fetchone()
        if not old:
            raise Fail(404, "not_found")
        f = _field_input(d, partial=True, ftype=old["type"])
        if "options" in f:
            removed = sorted(set(option_values(old)) - {o["value"] for o in f["options"]})
            if removed:
                if old["type"] == "select":
                    cur.execute("SELECT count(*) AS n FROM ccm.contacts WHERE custom ->> %s::text = ANY(%s::text[])", (old["key"], removed))
                else:
                    cur.execute("SELECT count(*) AS n FROM ccm.contacts WHERE (custom -> %s::text) ?| %s::text[]", (old["key"], removed))
                n = cur.fetchone()["n"]
                if n:
                    raise Fail(409, "option_in_use", {"values": removed, "contacts": n})
            f["options"] = json.dumps(f["options"], ensure_ascii=False)
        if not f:
            return _field_out(old)
        sets = ", ".join(f"{k} = %s" for k in f) + ", updated_at = now()"
        cur.execute(f"UPDATE ccm.contact_fields SET {sets} WHERE field_id = %s RETURNING {FIELD_COLS}", list(f.values()) + [field_id])
        r = cur.fetchone()
        audit(cur, c, "contact_field.updated", "contact_field", str(field_id), {"fields": sorted(f)}, req)
        return _field_out(r)


@router.delete("/api/contact-fields/{field_id}", status_code=204)
def fields_delete(req: Request, field_id: uuid.UUID, purge: bool = False):
    """Löschen. Hat ein Kontakt einen Wert: 409 field_in_use (Archivieren empfohlen) – mit purge=true werden die Werte entfernt.
    Wird das Feld in Segmenten verwendet: immer 409 field_in_use_by_segments."""
    c = ctx(req)
    need(c, "contacts.fields")
    with _tenant(c["org_id"]) as cur:
        cur.execute("SELECT field_id, key FROM ccm.contact_fields WHERE field_id = %s FOR UPDATE", (field_id,))
        f = cur.fetchone()
        if not f:
            raise Fail(404, "not_found")
        segs = _segments_using_field(cur, f["key"])
        if segs:
            raise Fail(409, "field_in_use_by_segments", {"segment_ids": segs})
        cur.execute("SELECT count(*) AS n FROM ccm.contacts WHERE custom ? %s::text", (f["key"],))
        n = cur.fetchone()["n"]
        if n and not purge:
            raise Fail(409, "field_in_use", {"contacts": n})
        cur.execute("DELETE FROM ccm.contact_fields WHERE field_id = %s", (field_id,))
        if n:
            cur.execute("UPDATE ccm.contacts SET custom = custom - %s::text, updated_at = now() WHERE custom ? %s::text", (f["key"], f["key"]))
        audit(cur, c, "contact_field.deleted", "contact_field", str(field_id), {"key": f["key"], "values_removed": n}, req)
    return Response(status_code=204)


# ---------------------------------------------------------------- Endpunkte: Werte je Kontakt
def _custom_view(r: dict) -> dict:
    return {"contact_id": r["contact_id"], "custom": r["custom"] or {}, "birthday": r["birthday"], "updated_at": r["updated_at"]}


@router.get("/api/contacts/{contact_id}/custom")
def contact_custom_get(req: Request, contact_id: uuid.UUID):
    c = ctx(req)
    need(c, "contacts.read")
    with _tenant(c["org_id"]) as cur:
        cur.execute("SELECT contact_id, custom, birthday, updated_at FROM ccm.contacts WHERE contact_id = %s", (contact_id,))
        r = cur.fetchone()
    if not r:
        raise Fail(404, "not_found")
    return _custom_view(r)


def merge_custom(old: dict, values) -> dict:
    """Zusammenführen: null, "" und [] entfernen den Schlüssel; Text wird getrimmt."""
    if not isinstance(values, dict) or len(values) > MAX_FIELDS:
        raise Fail(422, "invalid", {"fields": {"values": "invalid"}})
    new = dict(old or {})
    for k, v in values.items():
        if not isinstance(k, str) or not KEY_RE.match(k):
            raise Fail(422, "invalid", {"fields": {"custom": {str(k)[:40]: "unknown_field"}}})
        if isinstance(v, str):
            v = v.strip()
        if isinstance(v, float) and not math.isfinite(v):
            raise Fail(422, "invalid", {"fields": {"custom": {k: "invalid_value"}}})
        if v is None or v == "" or v == []:
            new.pop(k, None)
        else:
            new[k] = v
    return new


@router.patch("/api/contacts/{contact_id}/custom")
def contact_custom_patch(req: Request, contact_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    """{"values": {key: Wert|null}, "birthday": "YYYY-MM-DD"|null} – Werte werden zusammengeführt und geprüft."""
    c = ctx(req)
    need(c, "contacts.write")
    d = body_json(raw, 100_000)
    if set(d) - {"values", "birthday"} or not d:
        raise Fail(422, "invalid", {"fields": {"body": "values_or_birthday"}})
    bday = None
    if "birthday" in d and d["birthday"] is not None:
        bday = _date(d["birthday"])
        if bday is None:
            raise Fail(422, "invalid", {"fields": {"birthday": "invalid"}})
    with _tenant(c["org_id"]) as cur:
        cur.execute("SELECT contact_id, custom, birthday, updated_at FROM ccm.contacts WHERE contact_id = %s FOR UPDATE", (contact_id,))
        r = cur.fetchone()
        if not r:
            raise Fail(404, "not_found")
        sets, args = [], []
        changed = []
        if "values" in d:
            new = merge_custom(r["custom"], d["values"])
            errs = custom_errors(cur, c["org_id"], new, r["custom"] or {})
            if errs:
                raise Fail(422, "invalid", {"fields": {"custom": errs}})
            if new != (r["custom"] or {}):
                sets.append("custom = %s::jsonb"); args.append(_dumps(new))
                o = r["custom"] or {}
                changed += [k for k in set(new) | set(o) if o.get(k) != new.get(k)]
        if "birthday" in d and bday != r["birthday"]:
            sets.append("birthday = %s"); args.append(bday)
            changed.append("birthday")
        if sets:
            cur.execute(f"""UPDATE ccm.contacts SET {', '.join(sets)}, updated_at = now() WHERE contact_id = %s
                            RETURNING contact_id, custom, birthday, updated_at""", args + [contact_id])
            r = cur.fetchone()
            audit(cur, c, "contact.custom_updated", "contact", str(contact_id), {"fields": sorted(set(changed))}, req)
        return _custom_view(r)


# ---------------------------------------------------------------- Endpunkte: Segmente
def _seg_out(r: dict) -> dict:
    return {"segment_id": r["segment_id"], "name": r["name"], "description": r["description"], "definition": r["definition"],
            "version": r["version"], "snapshot": {"count": r["snapshot_count"], "computed_at": r["snapshot_at"],
                                                   "stale": r["snapshot_version"] != r["version"]},
            "created_by": str(r["created_by"]) if r["created_by"] else None, "created_at": r["created_at"], "updated_at": r["updated_at"]}


def _seg_input(d: dict, partial: bool) -> dict:
    out, errs = {}, {}
    if "name" in d or not partial:
        n = _text(d.get("name"), 80)
        if n is None:
            errs["name"] = "invalid"
        out["name"] = n
    if "description" in d:
        v = d["description"]
        if v is None or (isinstance(v, str) and not v.strip()):
            out["description"] = None
        elif isinstance(v, str) and len(v.strip()) <= 300 and not re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", v):
            out["description"] = v.strip()
        else:
            errs["description"] = "invalid"
    if "definition" in d or not partial:
        if not isinstance(d.get("definition"), dict):
            errs["definition"] = "invalid"
        out["definition"] = d.get("definition")
    if errs:
        raise Fail(422, "invalid", {"fields": errs})
    return out


def _load_seg(cur, segment_id, lock: bool = False) -> dict:
    cur.execute(f"SELECT {SEG_COLS} FROM ccm.segments WHERE segment_id = %s{' FOR UPDATE' if lock else ''}", (segment_id,))
    r = cur.fetchone()
    if not r:
        raise Fail(404, "not_found")
    return r


@router.get("/api/segments")
def segments_list(req: Request, q: str = "", limit: int = 50, cursor: str | None = None):
    c = ctx(req)
    need(c, "segments.read")
    where, args = ["TRUE"], []
    if q:
        where.append("strpos(lower(name), %s) > 0"); args.append(q.lower()[:80])
    cur_ = dec_cursor(cursor)
    if cur_:
        where.append("(updated_at, segment_id) < (%s, %s::uuid)"); args += list(cur_)
    n = lim(limit)
    with _tenant(c["org_id"]) as cur:
        cur.execute(f"SELECT {SEG_COLS} FROM ccm.segments WHERE {' AND '.join(where)} ORDER BY updated_at DESC, segment_id DESC LIMIT %s",
                    args + [n + 1])
        rows = cur.fetchall()
    more = len(rows) > n
    rows = rows[:n]
    return {"items": [_seg_out(r) for r in rows],
            "next_cursor": enc_cursor(rows[-1]["updated_at"], rows[-1]["segment_id"]) if more else None}


@router.post("/api/segments", status_code=201)
def segments_create(req: Request, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "segments.write")
    d = _seg_input(body_json(raw, 50_000), partial=False)
    LIMIT.check(f"segwrite:{c['user_id']}", 120, 3600)
    with _tenant(c["org_id"]) as cur:
        _feature(cur, c["org_id"], "segments")
        segment_contact_ids(cur, c["org_id"], d["definition"])          # prüfen (422)
        cur.execute("SELECT segment_id FROM ccm.segments WHERE lower(name) = lower(%s)", (d["name"],))
        ex = cur.fetchone()
        if ex:
            raise Fail(409, "segment_exists", {"segment_id": str(ex["segment_id"])})
        cur.execute(f"""INSERT INTO ccm.segments(org_id, name, description, definition, created_by) VALUES (%s,%s,%s,%s::jsonb,%s)
                        RETURNING segment_id""",
                    (c["org_id"], d["name"], d.get("description"), _dumps(d["definition"]), c["user_id"]))
        sid = cur.fetchone()["segment_id"]
        n = refresh_snapshot(cur, c["org_id"], sid)
        audit(cur, c, "segment.created", "segment", str(sid), {"count": n}, req)
        return _seg_out(_load_seg(cur, sid))


@router.post("/api/segments/preview")
def segments_preview(req: Request, raw: bytes = Depends(raw_body)):
    """Definition -> Anzahl, davon newsletterfähig (Einwilligung, keine Sperre), bis zu 5 Beispiele. 5 s Zeitlimit."""
    c = ctx(req)
    need(c, "segments.read")
    need(c, "contacts.read")
    d = body_json(raw, 50_000)
    LIMIT.check(f"segpreview:{c['user_id']}", 30, 60)
    with _tenant(c["org_id"]) as cur:
        _feature(cur, c["org_id"], "segments")
        sql, params = segment_contact_ids(cur, c["org_id"], d.get("definition"))
        cur.execute(f"SET LOCAL statement_timeout = {PREVIEW_TIMEOUT_MS}")
        try:
            cur.execute(f"""SELECT count(*) AS n, count(*) FILTER (WHERE ccm.marketing_allowed(%s, c.contact_id)) AS m
                              FROM ccm.contacts c WHERE c.contact_id IN ({sql})""", [c["org_id"]] + params)
            agg = cur.fetchone()
            cur.execute(f"""SELECT c.contact_id, c.email, c.first_name, c.last_name FROM ccm.contacts c
                             WHERE c.contact_id IN ({sql}) ORDER BY c.created_at DESC, c.contact_id DESC LIMIT 5""", params)
            sample = cur.fetchall()
        except psycopg.errors.QueryCanceled:
            raise Fail(422, "segment_timeout", {"limit_ms": PREVIEW_TIMEOUT_MS}) from None
    return {"count": agg["n"], "marketing_eligible": agg["m"], "sample": sample}


@router.get("/api/segments/{segment_id}")
def segments_get(req: Request, segment_id: uuid.UUID):
    c = ctx(req)
    need(c, "segments.read")
    with _tenant(c["org_id"]) as cur:
        return _seg_out(_load_seg(cur, segment_id))


@router.patch("/api/segments/{segment_id}")
def segments_patch(req: Request, segment_id: uuid.UUID, raw: bytes = Depends(raw_body)):
    c = ctx(req)
    need(c, "segments.write")
    body = body_json(raw, 50_000)
    ver = body.pop("version", None)
    if ver is not None and (not isinstance(ver, int) or isinstance(ver, bool)):
        raise Fail(422, "invalid", {"fields": {"version": "invalid"}})
    d = _seg_input(body, partial=True)
    with _tenant(c["org_id"]) as cur:
        s = _load_seg(cur, segment_id, lock=True)
        if ver is not None and ver != s["version"]:
            raise Fail(409, "version_conflict")
        if not d:
            return _seg_out(s)
        if "definition" in d:
            _feature(cur, c["org_id"], "segments")
            segment_contact_ids(cur, c["org_id"], d["definition"])
        if "name" in d:
            cur.execute("SELECT segment_id FROM ccm.segments WHERE lower(name) = lower(%s) AND segment_id <> %s", (d["name"], segment_id))
            ex = cur.fetchone()
            if ex:
                raise Fail(409, "segment_exists", {"segment_id": str(ex["segment_id"])})
        new_def = "definition" in d and d["definition"] != s["definition"]
        sets, args = [], []
        for k in ("name", "description"):
            if k in d:
                sets.append(f"{k} = %s"); args.append(d[k])
        if new_def:
            sets += ["definition = %s::jsonb", "version = version + 1"]; args.append(_dumps(d["definition"]))
        if sets:
            cur.execute(f"UPDATE ccm.segments SET {', '.join(sets)}, updated_at = now() WHERE segment_id = %s", args + [segment_id])
        if new_def:
            refresh_snapshot(cur, c["org_id"], segment_id)
        audit(cur, c, "segment.updated", "segment", str(segment_id), {"fields": sorted(d), "definition_changed": new_def}, req)
        return _seg_out(_load_seg(cur, segment_id))


@router.delete("/api/segments/{segment_id}", status_code=204)
def segments_delete(req: Request, segment_id: uuid.UUID):
    c = ctx(req)
    need(c, "segments.write")
    with _tenant(c["org_id"]) as cur:
        _load_seg(cur, segment_id, lock=True)
        cur.execute("""SELECT campaign_id FROM ccm.campaigns WHERE %s = ANY(audience_segment_ids)
                        AND status IN ('draft','scheduled','sending','paused') ORDER BY updated_at DESC""", (segment_id,))
        used = [str(r["campaign_id"]) for r in cur.fetchall()]
        if used:
            raise Fail(409, "segment_in_use", {"campaign_ids": used})
        cur.execute("DELETE FROM ccm.segments WHERE segment_id = %s", (segment_id,))
        audit(cur, c, "segment.deleted", "segment", str(segment_id), None, req)
    return Response(status_code=204)


@router.post("/api/segments/{segment_id}/refresh")
def segments_refresh(req: Request, segment_id: uuid.UUID):
    c = ctx(req)
    need(c, "segments.write")
    LIMIT.check(f"segrefresh:{c['org_id']}", 60, 600)
    with _tenant(c["org_id"]) as cur:
        _feature(cur, c["org_id"], "segments")
        n = refresh_snapshot(cur, c["org_id"], segment_id)
        audit(cur, c, "segment.refreshed", "segment", str(segment_id), {"count": n}, req)
        return _seg_out(_load_seg(cur, segment_id))


@router.get("/api/segments/{segment_id}/contacts")
def segments_contacts(req: Request, segment_id: uuid.UUID, source: str = "snapshot", limit: int = 50, cursor: str | None = None):
    """Mitglieder: source=snapshot (gespeicherter Stand, Standard) oder live (Definition jetzt auswerten, 5 s Zeitlimit)."""
    c = ctx(req)
    need(c, "segments.read")
    need(c, "contacts.read")
    if source not in ("snapshot", "live"):
        raise Fail(422, "invalid", {"fields": {"source": "invalid"}})
    n = lim(limit)
    cur_ = dec_cursor(cursor)
    with _tenant(c["org_id"]) as cur:
        s = _load_seg(cur, segment_id)
        if source == "snapshot":
            where, args = ["c.contact_id IN (SELECT ss.contact_id FROM ccm.segment_snapshots ss WHERE ss.segment_id = %s)"], [segment_id]
        else:
            sql, params = segment_contact_ids(cur, c["org_id"], s["definition"])
            where, args = [f"c.contact_id IN ({sql})"], list(params)
        cur.execute(f"SET LOCAL statement_timeout = {PREVIEW_TIMEOUT_MS}")
        try:
            total = None
            if source == "live":
                cur.execute(f"SELECT count(*) AS n FROM ccm.contacts c WHERE {where[0]}", args)
                total = cur.fetchone()["n"]
            if cur_:
                where.append("(c.created_at, c.contact_id) < (%s, %s::uuid)"); args += list(cur_)
            cur.execute(f"SELECT {CCOLS} FROM ccm.contacts c WHERE {' AND '.join(where)} ORDER BY c.created_at DESC, c.contact_id DESC LIMIT %s",
                        args + [n + 1])
            rows = cur.fetchall()
        except psycopg.errors.QueryCanceled:
            raise Fail(422, "segment_timeout", {"limit_ms": PREVIEW_TIMEOUT_MS}) from None
        cur.execute("SET LOCAL statement_timeout = 0")
        more = len(rows) > n
        rows = rows[:n]
        items = _contact_out(cur, rows, c["org_id"])
    return {"items": items, "source": source,
            "total": total if source == "live" else s["snapshot_count"],
            "computed_at": None if source == "live" else s["snapshot_at"],
            "next_cursor": enc_cursor(rows[-1]["created_at"], rows[-1]["contact_id"]) if more else None}
