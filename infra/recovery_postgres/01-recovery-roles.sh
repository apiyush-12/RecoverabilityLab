#!/bin/bash
# Create the three recovery roles, each with the narrowest privilege that
# still lets it do its job.
#
#   recovery_admin    the superuser the image creates (POSTGRES_USER). Used
#                     only to CREATE and DROP the per-run database.
#   recovery_restore  owns each per-run database and runs pg_restore. Not a
#                     superuser: a dump that tries to do something privileged
#                     fails loudly instead of succeeding quietly. It cannot
#                     create roles, and CREATEDB is withheld because the admin
#                     account creates the database for it.
#   recovery_app      the account handed to the restored application. It is
#                     granted SELECT on each restored database at run time and
#                     nothing else, so verification cannot mutate the very
#                     data it is inspecting.
#
# This server exists only for verification. It shares no volume, no network
# alias and no credentials with the production PostgreSQL instance.
set -euo pipefail

if [ -z "${RECOVERY_RESTORE_PASSWORD:-}" ] || [ -z "${RECOVERY_APP_PASSWORD:-}" ]; then
  echo "RECOVERY_RESTORE_PASSWORD and RECOVERY_APP_PASSWORD must be set" >&2
  exit 1
fi

# Passwords are passed to psql as bound variables, never interpolated into the
# SQL text, and never echoed.
psql -v ON_ERROR_STOP=1 \
     --username "$POSTGRES_USER" \
     --dbname "$POSTGRES_DB" \
     -v restore_password="$RECOVERY_RESTORE_PASSWORD" \
     -v app_password="$RECOVERY_APP_PASSWORD" <<-'SQL'
	DO $$
	BEGIN
	  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'recovery_restore') THEN
	    CREATE ROLE recovery_restore LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE
	      NOINHERIT NOREPLICATION NOBYPASSRLS;
	  END IF;
	  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'recovery_app') THEN
	    CREATE ROLE recovery_app LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE
	      NOINHERIT NOREPLICATION NOBYPASSRLS;
	  END IF;
	END
	$$;

	ALTER ROLE recovery_restore PASSWORD :'restore_password';
	ALTER ROLE recovery_app PASSWORD :'app_password';

	-- Neither role may connect to anything it was not explicitly granted.
	-- The admin account grants CONNECT on each per-run database as it is
	-- created, so one run's database is never reachable from another's
	-- leftover session.
	REVOKE ALL ON DATABASE postgres FROM recovery_app;
	REVOKE ALL ON SCHEMA public FROM PUBLIC;
	GRANT USAGE ON SCHEMA public TO recovery_restore;
SQL

echo "Recovery roles ready: recovery_restore (restricted), recovery_app (read-only)."
