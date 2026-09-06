#!/bin/sh
# Additional workers require separate databases: each Lite lifecycle reconciler
# must see only the bot processes running in its own container. Never drop data.
set -eu
case "${VEXA_WORKER_COUNT:-}" in [1-8]) ;; *) exit 2 ;; esac
i=2
while [ "$i" -le "$VEXA_WORKER_COUNT" ]; do
  psql -v ON_ERROR_STOP=1 -v dbname="vexa_$i" <<'SQL'
SELECT format('CREATE DATABASE %I', :'dbname')
WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = :'dbname')
\gexec
SQL
  i=$((i + 1))
done
