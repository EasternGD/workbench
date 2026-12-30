#!/bin/bash
# Lets the agent's read-only account read the schemas in DB_SCHEMAS (settings.env). setup.sh runs it too.
set -euo pipefail
cd "$(dirname "$0")/.."
. deploy/common.sh
sql() { # SQL on stdin, as the database owner inside the postgres container
  on_center "$SERVER_DOCKER exec -i $DB_CONTAINER sh -c 'exec psql -X -q -At -v ON_ERROR_STOP=1 -U \"\${POSTGRES_USER:-postgres}\" -d $DB_NAME'"
}
for schema in ${DB_SCHEMAS:-}; do
  [[ $schema =~ ^[a-z_][a-z0-9_]*$ ]] || { echo "DB_SCHEMAS 不合法：$schema" >&2; exit 1; }
  owner=$(echo "SELECT pg_get_userbyid(nspowner) FROM pg_namespace WHERE nspname = '$schema'" | sql)
  [ -n "$owner" ] || { echo "資料庫沒有這個 schema：$schema" >&2; exit 1; }
  { printf "\\\\set schema '%s'\n\\\\set owner '%s'\nBEGIN;\n" "$schema" "$owner"; cat deploy/readonly_schema.sql; echo "COMMIT;"; } | sql
  echo "OK    唯讀帳號可以讀 schema $schema"
done
