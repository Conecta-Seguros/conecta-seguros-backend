#!/bin/sh
set -eu

: "${APP_DB_USERNAME:?APP_DB_USERNAME must be set}"
: "${APP_DB_PASSWORD:?APP_DB_PASSWORD must be set}"

psql --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
  --set=app_db_username="$APP_DB_USERNAME" \
  --set=app_db_password="$APP_DB_PASSWORD" <<'SQL'
SELECT format(
  'CREATE ROLE %I LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT',
  :'app_db_username',
  :'app_db_password'
) \gexec

SELECT format('ALTER DATABASE %I OWNER TO %I', current_database(), :'app_db_username') \gexec
SELECT format('REVOKE ALL ON DATABASE %I FROM PUBLIC', current_database()) \gexec
SELECT format('GRANT CONNECT, TEMPORARY ON DATABASE %I TO %I', current_database(), :'app_db_username') \gexec
REVOKE CONNECT ON DATABASE postgres FROM PUBLIC;
REVOKE CONNECT ON DATABASE template1 FROM PUBLIC;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
SELECT format('ALTER SCHEMA public OWNER TO %I', :'app_db_username') \gexec
SELECT format('GRANT USAGE, CREATE ON SCHEMA public TO %I', :'app_db_username') \gexec
SQL
