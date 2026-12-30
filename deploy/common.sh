# Sourced by the other scripts: personal settings, and a way to run commands where the center lives.
CFG=${CFG:-$HOME/.config/workbench}
if [ ! -f "$CFG/settings.env" ]; then
  echo "找不到 $CFG/settings.env，請先複製 config/settings.example.env 過去並修改" >&2
  exit 1
fi
. "$CFG/settings.env"
TOKENS=${SECRETS_DIR:-$HOME/.config/secrets}/workbench  # passwords and tokens are kept here only
DIR=$(printf '%q' "$SERVER_DIR")

bring_tokens() { # from where they were before; local.sh removes the old ones once nothing uses them
  mkdir -p "$TOKENS"; chmod 700 "$TOKENS"
  for f in authproxy.env worker.env sqlproxy.env; do
    if [ -f "$CFG/$f" ] && [ ! -e "$TOKENS/$f" ]; then cp -p "$CFG/$f" "$TOKENS/$f"; fi
  done
}

on_center() { # on_center <command>: on this computer, or through ssh if SERVER_SSH is set
  if [ -n "$SERVER_SSH" ]; then ssh "$SERVER_SSH" "$1"; else sh -c "$1"; fi
}

listen() { # listen <port>: where the page can be reached, as options for docker run
  printf -- '-p %s:%s:8000' "$BIND_IP" "$1"
  if [ -n "${ALSO_BIND_IP:-}" ] && [ "$ALSO_BIND_IP" != "$BIND_IP" ]; then printf -- ' -p %s:%s:8000' "$ALSO_BIND_IP" "$1"; fi
}
