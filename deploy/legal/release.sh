#!/usr/bin/env bash
# Rechtsdokumente einer Version aus docs/legal/{de,en,vi} importieren und bis "in_force" überführen (draft→review→approved→published
# →in_force). Nur auf ausdrückliche Freigabe von Lars; der Freigebende steht in approved_by/published_by und im Betreiber-Audit.
# Aufruf: bash deploy/legal/release.sh <version> "<Freigabevermerk>"   z. B. 1.0.0 "Lars Kurjo (Freigabe 2026-12-16, ausgeführt durch Claude)"
# DRY=1: alles in einer Transaktion prüfen und zurückrollen.
# Idempotent: bereits importierte, unveränderte Dokumente werden übersprungen; veröffentlichte Fassungen sind unveränderlich.
set -euo pipefail
VER=${1:?Version}; WHO=${2:?Freigabevermerk}
R=/opt/ryh-ccmail/repo; PG=ryh-ccmail-postgres-1
END=COMMIT; [ -n "${DRY:-}" ] && END=ROLLBACK
[[ "$VER" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || { echo "Version ungültig"; exit 1; }
bad=$(grep -rlE '\[OFFEN|\[ZU BEST|ENTWURF|status: draft' "$R"/docs/legal/{de,en,vi}/*.md || true)
[ -z "$bad" ] || { echo "Offene Marker in: $bad"; exit 1; }
for f in "$R"/docs/legal/{de,en,vi}/*.md; do
  grep -q "^version: $VER\$" "$f" || { echo "Falsche Version: $f"; exit 1; }
done
docker exec "$PG" rm -rf /tmp/legal && docker cp "$R/docs/legal" "$PG:/tmp/legal"
{
  echo "\\set ON_ERROR_STOP 1"
  echo "BEGIN;"
  echo "SELECT set_config('ccm.actor', :'who', true), set_config('ccm.reason', 'Freigabe ' || :'ver', true);"
  for f in "$R"/docs/legal/{de,en,vi}/*.md; do
    rel=${f#"$R/docs/legal/"}
    echo "\\set c \`cat /tmp/legal/$rel\`"
    echo "SELECT ccm.legal_doc_import(:'c', :'who')->>'result' AS r \\gset"
  done
  cat <<'SQL'
DO $d$
DECLARE d ccm.legal_documents; s text; who text := current_setting('ccm.actor'); n int := 0;
BEGIN
  FOR d IN SELECT * FROM ccm.legal_documents WHERE status <> 'in_force'
             AND version = split_part(current_setting('ccm.reason'), ' ', 2) ORDER BY doc_key, language LOOP
    FOREACH s IN ARRAY ARRAY['review','approved','published','in_force'] LOOP
      CONTINUE WHEN array_position(ARRAY['draft','review','approved','published','in_force'], s)
                    <= array_position(ARRAY['draft','review','approved','published','in_force'], d.status);
      IF s = 'in_force' AND d.valid_from IS NOT NULL AND d.valid_from > current_date THEN EXIT; END IF;
      UPDATE ccm.legal_documents SET status = s, status_reason = current_setting('ccm.reason'),
             approved_by = CASE WHEN s = 'approved' THEN who ELSE approved_by END,
             approved_at = CASE WHEN s = 'approved' THEN now() ELSE approved_at END,
             published_by = CASE WHEN s = 'published' THEN who ELSE published_by END,
             published_at = CASE WHEN s = 'published' THEN now() ELSE published_at END,
             in_force_at = CASE WHEN s = 'in_force' THEN now() ELSE in_force_at END
       WHERE document_id = d.document_id RETURNING * INTO d;
      PERFORM ccm.log(NULL, NULL, 'operator:' || who, 'admin.legal.document_status', 'legal_document', d.document_id::text,
                      jsonb_build_object('doc_key', d.doc_key, 'version', d.version, 'language', d.language, 'status', s,
                                         'reason', current_setting('ccm.reason'), 'via', 'deploy/legal/release.sh'), NULL);
    END LOOP;
    n := n + 1;
  END LOOP;
  RAISE NOTICE 'released: %', n;
END $d$;
-- Unterauftragsverarbeiterliste (nur beim ersten Lauf: Einträge wie docs/legal/*/subprocessors.md, Liste 1 veröffentlichen)
DO $s$
DECLARE snap jsonb; who text := current_setting('ccm.actor');
BEGIN
  IF EXISTS (SELECT 1 FROM ccm.legal_subprocessor_lists) THEN RETURN; END IF;
  IF NOT EXISTS (SELECT 1 FROM ccm.legal_subprocessors) THEN
    INSERT INTO ccm.legal_subprocessors(name, purpose, data_categories, locations, legal_basis, transfer_mechanism, status, valid_from,
                                        updated_by) VALUES
    ('Hetzner Online GmbH, Industriestr. 25, 91710 Gunzenhausen, Deutschland',
     'Hosting des Servers (Datenbank, Anwendung, Anmeldedienst, Datensicherungen)',
     ARRAY['alle Kundendaten','Benutzer- und Anmeldedaten'], ARRAY['Deutschland (Rechenzentrum Nürnberg)'],
     'Art. 28 DSGVO, Auftragsverarbeitungsvertrag', 'keine Drittlandübermittlung', 'active', current_date, who),
    ('Resend, Inc., USA', 'Versand ausgehender E-Mails, Zustell- und Beschwerdeereignisse, optional Abruf eingehender E-Mails',
     ARRAY['Empfängeradresse','Absender','Betreff','Inhalt','Anhänge','Zustellstatus'],
     ARRAY['EU (Irland) für Kundendomains','Japan für Systemmails','USA (Unternehmenssitz)'],
     'Art. 28 DSGVO, Auftragsverarbeitungsvertrag von Resend',
     'EU-Standardvertragsklauseln; für Japan Angemessenheitsbeschluss', 'active', current_date, who),
    ('OpenAI Ireland Ltd., Dublin, Irland; Verarbeitung auch durch OpenAI, L.L.C., USA',
     'KI-Hilfen auf Benutzeraktion; nur wenn die Organisation KI selbst einschaltet (standardmäßig aus)',
     ARRAY['Aufgabentext','freigegebene Mail-Inhalte (geschwärzt)'], ARRAY['Irland','USA'],
     'Art. 28 DSGVO', 'Art. 44 ff. DSGVO', 'planned', NULL, who);
  END IF;
  SELECT jsonb_agg(ccm.legal_subprocessor_row(x) - 'updated_by' - 'updated_at' ORDER BY x.name, x.subprocessor_id) INTO snap
    FROM ccm.legal_subprocessors x WHERE x.status IN ('active','planned');
  INSERT INTO ccm.legal_subprocessor_lists(list_version, snapshot, sha256, valid_from, published_by, reason)
  VALUES (1, snap, encode(public.digest(convert_to(snap::text, 'UTF8'), 'sha256'), 'hex'), current_date, who,
          current_setting('ccm.reason'));
  PERFORM ccm.log(NULL, NULL, 'operator:' || who, 'admin.legal.subprocessor_list_published', 'legal_subprocessor_list', '1',
                  jsonb_build_object('entries', jsonb_array_length(snap), 'via', 'deploy/legal/release.sh'), NULL);
END $s$;
-- ältere gültige Fassungen derselben Dokumente ablösen
UPDATE ccm.legal_documents o SET status = 'superseded', superseded_at = now(), status_reason = current_setting('ccm.reason'),
       superseded_by = n.document_id
  FROM ccm.legal_documents n
 WHERE n.doc_key = o.doc_key AND n.language = o.language AND n.status = 'in_force' AND o.status = 'in_force'
   AND n.version = split_part(current_setting('ccm.reason'), ' ', 2) AND o.document_id <> n.document_id;
SELECT doc_key, string_agg(language || ':' || status, ' ' ORDER BY language) FROM ccm.legal_documents
 WHERE version = split_part(current_setting('ccm.reason'), ' ', 2) GROUP BY doc_key ORDER BY doc_key;
__END__;
SQL
} | sed "s/^__END__;$/$END;/" | docker exec -i "$PG" psql -U postgres -d ccm -q -v who="$WHO" -v ver="$VER"
docker exec "$PG" rm -rf /tmp/legal
