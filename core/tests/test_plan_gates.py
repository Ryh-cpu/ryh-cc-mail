"""Tarifabhängigkeiten (x-plan-gate) durch tatsächliches Abschalten prüfen.

Für jede Operation mit x-plan-gate im Vertrag gibt es hier einen Aufruf. Der Test schaltet die Tarif-Funktion für eine
frische Testorganisation ab (ccm.org_feature_overrides) und prüft die deklarierte Wirkung:
  deny      → 403 feature_disabled mit details.feature
  not_found → 404 (öffentliche Seiten verraten nichts)
  blocker   → 200, Prüfergebnis enthält feature_disabled
  field     → 200 (nur Inhalt/Felder ändern sich)
Mit eingeschalteter Funktion darf dieselbe Wirkung nicht auftreten. Neue x-plan-gate-Einträge ohne Aufruf hier lassen
test_every_plan_gate_has_a_probe scheitern – so bleibt die Prüfung vollständig."""
from __future__ import annotations

import uuid

import pytest

from .contract import spec as S
from .test_campaigns import create, send, subscriber
from .test_campaigns_plus import P, mk, pub
from .test_tracking import settings


def _gates() -> dict[str, list[dict]]:
    sp = S.load()
    if sp is None:
        pytest.skip(S.SKIP_REASON)
    return {o.key: o.op["x-plan-gate"] for o in sp.ops if o.op.get("x-plan-gate")}


def _off(su, org: str, feature: str, enabled: bool = False):
    su.execute("INSERT INTO ccm.org_feature_overrides(org_id, feature, enabled, set_by) VALUES (%s,%s,%s,'test') "
               "ON CONFLICT (org_id, feature) DO UPDATE SET enabled = EXCLUDED.enabled", (org, feature, enabled))


class World:
    """Eine Testorganisation mit allem, was die Aufrufe brauchen (bei eingeschalteten Funktionen angelegt)."""

    def __init__(self, su, api):
        from ccm import unsub
        self.su, self.o = su, mk(su)
        self.org = self.o["org"]
        self.ca = api(self.o)
        settings(su, self.o, "per_recipient")
        subscriber(su, self.org, "gate@x.test")
        self.camp = create(self.ca, subject="Tarif")
        self.cid = self.camp["campaign_id"]
        r = self.ca.put(f"/api/campaigns/{self.cid}/ab", json={"criterion": "manual", "variants": [{"subject": "A"}, {"subject": "B"}]})
        assert r.status_code == 200, r.text
        r = self.ca.post(f"/api/campaigns/{self.cid}/polls", json={"question": "Q", "options": ["a", "b"]})
        assert r.status_code == 201, r.text
        self.poll = r.json()
        self.poll_tok = P().poll_token(self.poll["poll_id"], 0, "A")
        assert self.ca.put("/api/preference-center/settings", json={"enabled": True}).status_code == 200
        self.pc = f"/pc/{self.org}/{unsub.email_ref('gate@x.test')}/{unsub.token(self.org, 'gate@x.test', 'marketing')}"
        # Archiv: zweite, versandte Kampagne öffentlich
        arch = create(self.ca, subject="Archiv")
        assert self.ca.put(f"/api/campaigns/{arch['campaign_id']}/archive", json={"published": True, "slug": "gate"}).status_code == 200
        assert send(self.ca, self.ca.get(f"/api/campaigns/{arch['campaign_id']}").json()).status_code == 202
        self.pub = pub()

    def version(self):
        return self.ca.get(f"/api/campaigns/{self.cid}").json()["version"]


def _ab_start(w: World):
    chk = w.ca.post(f"/api/campaigns/{w.cid}/ab/check").json()
    return w.ca.post(f"/api/campaigns/{w.cid}/ab/start", headers={"Idempotency-Key": str(uuid.uuid4())},
                     json={"confirm": {"version": w.version(), "recipient_count": chk.get("recipient_count", 0)}})


PROBES = {
    "PUT /api/campaigns/{campaign_id}/ab":
        lambda w: w.ca.put(f"/api/campaigns/{w.cid}/ab", json={"criterion": "manual", "variants": [{"subject": "A"}, {"subject": "C"}]}),
    "POST /api/campaigns/{campaign_id}/ab/check": lambda w: w.ca.post(f"/api/campaigns/{w.cid}/ab/check"),
    "POST /api/campaigns/{campaign_id}/ab/start": _ab_start,
    "POST /api/campaigns/{campaign_id}/polls":
        lambda w: w.ca.post(f"/api/campaigns/{w.cid}/polls", json={"question": "Q2", "options": ["x", "y"]}),
    "PUT /api/campaigns/{campaign_id}/archive": lambda w: w.ca.put(f"/api/campaigns/{w.cid}/archive", json={"published": False}),
    "GET /api/preference-center/settings": lambda w: w.ca.get("/api/preference-center/settings"),
    "PUT /api/preference-center/settings": lambda w: w.ca.put("/api/preference-center/settings", json={"enabled": True}),
    "POST /api/campaigns/{campaign_id}/preview-plus": lambda w: w.ca.post(f"/api/campaigns/{w.cid}/preview-plus", json={}),
    "GET /p/{tok}": lambda w: w.pub.get(f"/p/{w.poll_tok}"),
    "POST /p/{tok}": lambda w: w.pub.post(f"/p/{w.poll_tok}", data={"lang": "de"}),
    "GET /pc/{org_id}/{ref}/{tok}": lambda w: w.pub.get(w.pc),
    "POST /pc/{org_id}/{ref}/{tok}": lambda w: w.pub.post(w.pc, data={"action": "save", "topic": [], "pause": "0"}),
    "GET /archive/{org_id}": lambda w: w.pub.get(f"/archive/{w.org}"),
    "GET /archive/{org_id}/{slug}": lambda w: w.pub.get(f"/archive/{w.org}/gate"),
}


def _effect_seen(effect: str, feature: str, r) -> bool:
    if effect == "deny":
        if r.status_code != 403:
            return False
        b = r.json()
        return b.get("error") == "feature_disabled" and (b.get("details") or {}).get("feature") in (feature, None)
    if effect == "not_found":
        return r.status_code == 404
    if effect == "blocker":
        return r.status_code == 200 and "feature_disabled" in r.text
    return False


def test_every_plan_gate_has_a_probe():
    gates = _gates()
    assert set(gates) == set(PROBES), {"ohne Aufruf": sorted(set(gates) - set(PROBES)),
                                       "Aufruf ohne x-plan-gate": sorted(set(PROBES) - set(gates))}


@pytest.mark.parametrize("op", sorted(PROBES))
def test_plan_gate_effect(su, api, op):
    gates = _gates().get(op)
    if not gates:
        pytest.fail(f"{op}: kein x-plan-gate im Vertrag")
    for g in gates:
        f, effect = g["feature"], g["effect"]
        w = World(su, api)
        # eingeschaltet: Wirkung tritt nicht auf
        on = PROBES[op](w)
        assert on.status_code < 500, on.text
        assert not _effect_seen(effect, f, on), f"{op}: Wirkung {effect} schon bei eingeschaltetem {f}: {on.status_code} {on.text[:200]}"
        _off(su, w.org, f)
        off = PROBES[op](w)
        if effect == "field":
            assert off.status_code == 200, f"{op}: field-Wirkung darf nicht sperren: {off.status_code} {off.text[:200]}"
            if op == "GET /api/preference-center/settings":
                assert off.json()["feature"] is False and on.json()["feature"] is True
        else:
            assert _effect_seen(effect, f, off), f"{op}: {f} aus → erwartet {effect}, bekam {off.status_code} {off.text[:300]}"
        # Mandantentrennung: Abschalten wirkt nur in dieser Organisation
        other = World(su, api)
        r = PROBES[op](other)
        assert not _effect_seen(effect, f, r), f"{op}: Abschalten von {f} wirkt auf fremde Organisation"
