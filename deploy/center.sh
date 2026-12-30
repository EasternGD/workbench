#!/bin/bash
# Installs or updates the center, here or on another machine (SERVER_SSH in settings.env).
# Copies only app/ and what builds it: never your repos.  build: only the image; previous: back to the last version
set -euo pipefail
cd "$(dirname "$0")/.."
. deploy/common.sh
# on this computer the files of the center are the current user's; on another machine the settings say whose
if [ -z "$SERVER_SSH" ]; then APP_UID=$(id -u) APP_GID=$(id -g); fi

if [ "${1:-}" = previous ]; then
  on_center "$SERVER_DOCKER tag workbench-center:previous workbench-center"
else
tar czf - --mode='u=rwX,go=rX' --exclude=__pycache__ app deploy/Dockerfile.app .dockerignore | on_center "set -e
  mkdir -p $DIR; cd $DIR; rm -rf app; tar xzpf -
  mkdir -p data/app data/memory secrets; chmod 700 data secrets; touch secrets/app.env; chmod 600 secrets/app.env"
on_center "cat > $DIR/data/memory/repo-map.md" < "$CFG/repo-map.md"
on_center "$SERVER_DOCKER tag workbench-center workbench-center:previous 2> /dev/null || true"
on_center "cd $DIR && $SERVER_DOCKER build -q -f deploy/Dockerfile.app -t workbench-center ."
if [ "${1:-}" = build ]; then exit; fi
fi
on_center "cd $DIR && test -s secrets/app.env || { echo '還沒設定密碼，先執行 deploy/setup.sh' >&2; exit 1; }
  $SERVER_DOCKER rm -f workbench-center > /dev/null 2>&1
  $SERVER_DOCKER run -d --name workbench-center --restart unless-stopped --user $APP_UID:$APP_GID \
    --cap-drop ALL --security-opt no-new-privileges:true $(listen 8780) -e TZ=$TZ -e IMAGE_DAYS=${IMAGE_DAYS:-30} \
    --env-file secrets/app.env -v $DIR/data/app:/data -v $DIR/data/memory:/memory workbench-center"

# it counts only when the page opens, at the address that is used to reach it
url="${WORKBENCH_URL%/}/login"
end=$((SECONDS + ${OPEN_WAIT:-60}))
until page=$(curl -sSf --noproxy '*' --max-time 5 "$url" 2>&1) && [[ $page == *password* ]]; do
  if [ $SECONDS -ge $end ]; then
    [[ $page == curl:* ]] || page="有回應，但不是工作台的登入頁"
    { echo "網頁打不開：$url"
      echo "原因：$page"
      echo "中心最後的紀錄："
      on_center "$SERVER_DOCKER logs --tail 20 workbench-center 2>&1" || true
    } >&2
    exit 1
  fi
  sleep 1
done
echo "網頁打得開：$WORKBENCH_URL"
