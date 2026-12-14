#!/bin/bash
# Rollen beim ersten Start der Datenbank. Eigentümer ohne Login; App und Worker ohne BYPASSRLS, nie Eigentümer.
set -euo pipefail
psql -v ON_ERROR_STOP=1 -U postgres -d ccm <<SQL
CREATE ROLE ccm_owner NOLOGIN NOBYPASSRLS;
CREATE ROLE ccm_app LOGIN NOBYPASSRLS PASSWORD '${CCM_APP_DB_PASS}';
CREATE ROLE ccm_worker LOGIN NOBYPASSRLS PASSWORD '${CCM_WORKER_DB_PASS}';
REVOKE ALL ON DATABASE ccm FROM PUBLIC;
GRANT CONNECT ON DATABASE ccm TO ccm_app, ccm_worker;
GRANT CREATE, TEMPORARY ON DATABASE ccm TO ccm_owner;   -- enqueue_message nutzt eine temporäre Tabelle
CREATE TABLE IF NOT EXISTS public.ccm_migrations (name text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now());
REVOKE ALL ON public.ccm_migrations FROM PUBLIC;
SQL
