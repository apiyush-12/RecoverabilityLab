#!/bin/bash
# Create the research workload role on the research PostgreSQL server.
#
#   research_admin  the superuser the image creates (POSTGRES_USER). Used
#                   only for maintenance; the runner never connects as it.
#   research_app    owns the synthetic workload schema. It may create and
#                   drop its own tables, because scenario E deliberately
#                   damages the schema and the generator repairs it between
#                   scenarios. It is not a superuser and cannot create roles
#                   or databases.
#
# This server holds nothing but disposable synthetic data. It is a separate
# instance from the demonstration application's PostgreSQL precisely so that
# a controlled schema fault cannot reach real application data: the research
# runner has credentials for this server and for no other.
set -euo pipefail

if [ -z "${RESEARCH_APP_PASSWORD:-}" ]; then
  echo "RESEARCH_APP_PASSWORD must be set" >&2
  exit 1
fi

# The password is passed to psql as a bound variable, never interpolated
# into the SQL text, and never echoed.
psql -v ON_ERROR_STOP=1 \
     --username "$POSTGRES_USER" \
     --dbname "$POSTGRES_DB" \
     -v app_password="$RESEARCH_APP_PASSWORD" <<-'SQL'
	DO $$
	BEGIN
	  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'research_app') THEN
	    CREATE ROLE research_app LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE
	      NOINHERIT NOREPLICATION NOBYPASSRLS;
	  END IF;
	END
	$$;

	ALTER ROLE research_app PASSWORD :'app_password';

	GRANT CONNECT ON DATABASE researchdb TO research_app;
	GRANT USAGE, CREATE ON SCHEMA public TO research_app;
	ALTER SCHEMA public OWNER TO research_app;
SQL

echo "Research role ready: research_app (owns the disposable synthetic schema)."
