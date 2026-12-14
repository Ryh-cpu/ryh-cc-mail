"""Testhilfe Strang Recht (199): eine Organisation rechtlich freigabebereit machen (ccm.legal_ready), damit Tests, die den
Versandmodus 'live' oder Marketing über die Konsole schalten, das zusätzliche Gate erfüllen. Nur per Superuser in der
Wegwerf-Datenbank; nutzt eigene Testversionen 0.0.1 (de), die andere Tests nicht verändern."""
from __future__ import annotations

import hashlib
import json

DOCS = {"agb": "AGB (Test)", "datenschutz": "Datenschutz (Test)", "avv": "AVV (Test)", "tom": "TOM (Test)",
        "pilot_agreement": "Pilotvereinbarung (Test)"}


def _sha(t: str) -> str:
    return hashlib.sha256(t.encode()).hexdigest()


def make_legal_ready(su, o) -> None:
    org = o["org"] if isinstance(o, dict) else o
    user = su.execute("SELECT user_id FROM ccm.memberships WHERE org_id = %s LIMIT 1", (org,)).fetchone()["user_id"]
    for key, title in DOCS.items():
        su.execute("""INSERT INTO ccm.legal_documents(doc_key, version, language, title, body_markdown, status, approved_by, approved_at,
                                                      published_by, published_at, imported_by, review_required, source)
                      VALUES (%s,'0.0.1','de',%s,%s,'published','test',now(),'test',now(),'test',false,'manual')
                      ON CONFLICT DO NOTHING""", (key, title, f"# {title}\n\n{{{{org_name}}}}\n"))
    lv = su.execute("SELECT max(list_version) AS v FROM ccm.legal_subprocessor_lists").fetchone()["v"]
    if lv is None:
        snap = json.dumps([{"name": "Testanbieter", "purpose": "Test", "status": "active"}])
        su.execute("""INSERT INTO ccm.legal_subprocessor_lists(list_version, snapshot, sha256, published_by, reason)
                      VALUES (1, %s, %s, 'test', 'Testliste') ON CONFLICT DO NOTHING""", (snap, _sha(snap)))
        lv = 1
    lsha = su.execute("SELECT sha256 FROM ccm.legal_subprocessor_lists WHERE list_version = %s", (lv,)).fetchone()["sha256"]
    for key in ("agb", "datenschutz"):
        sha = su.execute("SELECT sha256 FROM ccm.legal_documents WHERE doc_key = %s AND version = '0.0.1' AND language = 'de'",
                         (key,)).fetchone()["sha256"]
        su.execute("""INSERT INTO ccm.legal_acceptances(org_id, user_id, doc_key, version, language, sha256, method, signer_role,
                                                        authority_confirmed)
                      VALUES (%s,%s,%s,'0.0.1','de',%s,'click_wrap','owner',true) ON CONFLICT DO NOTHING""", (org, user, key, sha))
    su.execute("""INSERT INTO ccm.legal_acceptances(org_id, user_id, doc_key, version, language, sha256, method, signer_role,
                                                    authority_confirmed)
                  VALUES (%s,%s,'subprocessor_list',%s,NULL,%s,'acknowledgement','owner',true) ON CONFLICT DO NOTHING""",
               (org, user, str(lv), lsha))
    for kind in ("avv", "pilot_agreement"):
        if su.execute("SELECT 1 FROM ccm.legal_contracts WHERE org_id = %s AND kind = %s AND status = 'countersigned'",
                      (org, kind)).fetchone():
            continue
        su.execute("""INSERT INTO ccm.legal_contracts(org_id, kind, language, documents, rendered_text, sha256, status, signatory_name,
                                                      created_by, customer_signed_by, customer_signed_at, countersigned_by, countersigned_at)
                      VALUES (%s,%s,'de','{}','Testvertrag',%s,'countersigned','Test Person','test',%s,now(),'test',now())""",
                   (org, kind, _sha("Testvertrag"), user))
    st = su.execute("SELECT ccm.legal_status_raw(%s) AS r", (org,)).fetchone()["r"]
    assert st["ready"], st
