#!/bin/bash
# Run this yourself, on your own computer. Asks for a password and creates the rest.
# Running it again is safe: leave an answer empty to keep what is there.
set -euo pipefail
cd "$(dirname "$0")/.."
umask 077
. deploy/common.sh
bring_tokens

ask() { # hidden input, result in $answer
  printf '%s：' "$1" >&2
  IFS= read -rs answer
  # arrow keys and paste marks are not part of the answer
  answer=$(printf '%s' "$answer" | sed $'s/\x1b\\[[0-9;]*[A-Za-z~]//g' | tr -d '[:cntrl:]')
  echo >&2
}

sql() { # SQL on stdin, as the database owner inside the postgres container
  on_center "$SERVER_DOCKER exec -i $DB_CONTAINER sh -c 'exec psql -X -q -At -v ON_ERROR_STOP=1 -U \"\${POSTGRES_USER:-postgres}\" -d $DB_NAME'"
}

echo "輸入時畫面不會顯示任何字，貼上後按 Enter。已經設過的直接按 Enter 就保留。"
echo
[ -s "$TOKENS/worker.env" ] ||
  printf 'WORKER_TOKEN=%s\n' "$(openssl rand -hex 32)" > "$TOKENS/worker.env"

ask "自己取一個工作台登入密碼"
if [ -n "$answer" ]; then
  hash=$(printf '%s' "$answer" | uv run --quiet python -c \
    'import sys; from app.web import hash_password; print(hash_password(sys.stdin.read()))')
  { printf 'PASSWORD_HASH=%s\nSESSION_SECRET=%s\n' "$hash" "$(openssl rand -hex 32)"
    grep '^WORKER_TOKEN=' "$TOKENS/worker.env"
  } | on_center "umask 077; mkdir -p $DIR/secrets; cat > $DIR/secrets/app.env"
fi
unset answer
# keep the center's copy of the worker token equal to this computer's
grep '^WORKER_TOKEN=' "$TOKENS/worker.env" | on_center "cd $DIR/secrets 2> /dev/null && [ -s app.env ] || exit 0
  umask 077; read -r token
  { grep -v '^WORKER_TOKEN=' app.env; printf '%s\n' \"\$token\"; } > app.env.new && mv app.env.new app.env"

if [ -n "$DB_NAME" ] && [ -n "$DB_CONTAINER" ] && [ ! -s "$TOKENS/sqlproxy.env" ]; then
  echo "建立資料庫唯讀帳號 workbench_ro（只能 SELECT，密碼自動產生）..."
  pw=$(openssl rand -hex 24)
  if [ "$(echo "SELECT 1 FROM pg_roles WHERE rolname='workbench_ro'" | sql)" = 1 ]; then
    echo "ALTER ROLE workbench_ro PASSWORD '$pw'" | sql
  else
    { printf "\\\\set password '%s'\n\\\\set dbname %s\nBEGIN;\n" "$pw" "$DB_NAME"; cat deploy/readonly_role.sql; echo "COMMIT;"; } | sql
  fi
  printf 'DATABASE_URL=postgresql://workbench_ro:%s@%s/%s\n' "$pw" "$DB_ADDR" "$DB_NAME" > "$TOKENS/sqlproxy.env"
fi
if [ -n "$DB_NAME" ] && [ -n "$DB_CONTAINER" ]; then deploy/db_access.sh; fi

echo
for f in worker.env ${DB_NAME:+sqlproxy.env}; do
  if [ -s "$TOKENS/$f" ]; then echo "OK    本機 $f"; else echo "還缺  本機 $f"; fi
done
if on_center "test -s $DIR/secrets/app.env"; then echo "OK    中心 app.env"; else echo "還缺  中心 app.env"; fi
echo "接著（或改過設定後）執行 deploy/center.sh，再執行 deploy/local.sh。第一次請到工作台的設定頁登入 Claude 帳號"
