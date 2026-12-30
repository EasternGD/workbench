#!/bin/bash
# Installs or updates the agent side on this computer. Needs docker, systemd and a finished setup.sh.
#   build: only the images; containers: everything but the background service
#   previous: the background service of before the last improvement, which is then taken back, in case nothing else works
set -euo pipefail
cd "$(dirname "$0")/.."
. deploy/common.sh
STATE=~/.local/share/workbench
if [ "${1:-}" = previous ]; then
  id=$(sed -n 's/.*"id": \([0-9]*\).*/\1/p' $STATE/changes/live.json 2> /dev/null || true)
  if [ -z "$id" ] || [ "$(cat $STATE/good/id 2> /dev/null)" != "$id" ]; then
    echo "最近一次上線沒有改到背景程式，沒有上一版可以換；網頁請用 deploy/center.sh previous" >&2; exit 1
  fi
  printf '{"id": %s, "why": "在電腦上手動退回"}' "$id" > $STATE/fallen.json
  systemctl --user restart workbench-worker; exit
fi
# signing in from the page is done by Claude Code on this computer
if [ -z "${1:-}" ] && ! command -v claude > /dev/null; then
  echo "電腦上沒有裝 Claude Code。請先安裝（https://code.claude.com/docs/en/setup），終端機打得出 claude 之後再執行一次 deploy/local.sh" >&2
  exit 1
fi
git config core.hooksPath .githooks 2> /dev/null || true  # keeps personal details out of commits
if [ ! -x .tools/gitleaks ]; then
  mkdir -p .tools
  id=$(docker create ghcr.io/gitleaks/gitleaks:v8.30.1)
  docker cp "$id:/usr/bin/gitleaks" .tools/gitleaks
  docker rm "$id" > /dev/null
fi
for s in agent dev authproxy ${DB_NAME:+sqlproxy}; do docker build -q -f "deploy/Dockerfile.$s" -t "workbench-$s" . ; done
if [ "${1:-}" = build ]; then exit; fi
bring_tokens

docker network inspect workbench > /dev/null 2>&1 || docker network create workbench > /dev/null
docker rm -f workbench-sqlproxy > /dev/null 2>&1 || true  # in case the database was turned off
for s in authproxy ${DB_NAME:+sqlproxy}; do
  docker rm -f "workbench-$s" > /dev/null 2>&1 || true
  as=(--user 65534 --env-file "$TOKENS/$s.env")
  if [ $s = authproxy ]; then  # reads which account is in use, writes down how much of it is left
    mkdir -p "$TOKENS/proxy"; chmod 700 "$TOKENS/proxy"
    as=(--user "$(id -u):$(id -g)" -v "$TOKENS/proxy:/state")
    if [ -f "$TOKENS/authproxy.env" ]; then as+=(--env-file "$TOKENS/authproxy.env"); fi  # the token from before
  fi
  docker run -d --name "workbench-$s" --network workbench --network-alias "$s" --restart unless-stopped \
    "${as[@]}" --cap-drop ALL --security-opt no-new-privileges:true -e "TZ=$TZ" "workbench-$s" > /dev/null
done

if [ "${1:-}" = containers ]; then exit; fi

mkdir -p ~/.config/systemd/user $STATE
cp runner/start.py $STATE/start.py  # a copy, so that no improvement can change it
rm -f $STATE/fallen.json $STATE/trying.json  # installed by hand: this is the version to use
cat > ~/.config/systemd/user/workbench-worker.service <<UNIT
[Unit]
Description=Workbench agent worker

[Service]
WorkingDirectory=$PWD
EnvironmentFile=$CFG/settings.env
EnvironmentFile=$TOKENS/worker.env
Environment="PATH=${PATH//%/%%}" PYTHONUNBUFFERED=1
ExecStart=/usr/bin/python3 %h/.local/share/workbench/start.py $PWD
Restart=always
RestartSec=10

[Install]
WantedBy=default.target
UNIT
systemctl --user daemon-reload
# keeps the service running while no terminal is open
loginctl enable-linger 2> /dev/null || echo "請自己執行一次：sudo loginctl enable-linger $USER" >&2
systemctl --user enable workbench-worker
systemctl --user restart workbench-worker
rm -f "$CFG"/{authproxy,worker,sqlproxy}.env  # kept in $TOKENS now
systemctl --user --no-pager status workbench-worker | head -4
