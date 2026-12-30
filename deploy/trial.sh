#!/bin/bash
# A changed version of the page for trying out, beside the center, with sample data only.
#   up <slot> <folder with the changed version>  |  down <slot>  |  used <slot>
# up builds first and swaps after: the version already there works until then.
# used prints when the trial was last looked at (else when it started), then 1 if that was in the last minutes.
# Takes only app/ from the changed version. How it is built and shut in comes from the version in use.
set -euo pipefail
cd "$(dirname "$0")/.."
. deploy/common.sh
N=$2; [[ $N =~ ^[1-9]$ ]] || exit 2
PORT=$((8780 + N)); T=workbench-trial-$N; G=workbench-gate-$N

down="$SERVER_DOCKER rm -f $G $T > /dev/null 2>&1; $SERVER_DOCKER volume rm $T > /dev/null 2>&1"
if [ "$1" = down ]; then on_center "$down; rm -rf $DIR/trial-$N; $SERVER_DOCKER rmi -f $T > /dev/null 2>&1; true"; exit; fi
if [ "$1" = used ]; then on_center "
  last=\$($SERVER_DOCKER logs -t --tail 1 $G 2>/dev/null | cut -c1-19)
  [ -n \"\$last\" ] || last=\$($SERVER_DOCKER inspect -f '{{.State.StartedAt}}' $G 2>/dev/null | cut -c1-19)
  if [ -n \"\$($SERVER_DOCKER logs --since 5m $G 2>/dev/null | head -n 1)\" ]; then echo \"\$last 1\"; else echo \"\$last 0\"; fi"
  exit; fi

tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT
mkdir "$tmp/deploy"
cp -r "$3/app" "$tmp/app"
cp deploy/Dockerfile.app "$tmp/deploy/"; cp .dockerignore "$tmp/"
# readable for the account without rights that runs it, whatever the umask here and there
tar czf - --mode='u=rwX,go=rX' --exclude=__pycache__ -C "$tmp" . | on_center "set -e
  rm -rf $DIR/trial-$N; mkdir -p $DIR/trial-$N; cd $DIR/trial-$N; tar xzpf -
  old=\$($SERVER_DOCKER images -q $T)
  $SERVER_DOCKER build -q -f deploy/Dockerfile.app -t $T . > /dev/null
  cd /; rm -rf $DIR/trial-$N
  set +e; $down; set -e
  [ -z \"\$old\" ] || $SERVER_DOCKER rmi \$old > /dev/null 2>&1 || true
  $SERVER_DOCKER volume create --opt type=tmpfs --opt device=tmpfs --opt o=size=128m,mode=1777 $T > /dev/null
  $SERVER_DOCKER run -d --name $T --network none --restart unless-stopped --user 65534:65534 --read-only -v $T:/tmp \
    --cap-drop ALL --security-opt no-new-privileges:true --memory 512m --pids-limit 128 -e TZ=$TZ -e SOCKET=/tmp/trial.sock \
    $T python -m app.sample > /dev/null
  $SERVER_DOCKER run -d --name $G --restart unless-stopped --user 65534:65534 --read-only -v $T:/tmp \
    --cap-drop ALL --security-opt no-new-privileges:true --memory 256m --pids-limit 128 --log-opt max-size=1m $(listen $PORT) \
    workbench-center python -m app.gate /tmp/trial.sock > /dev/null"
