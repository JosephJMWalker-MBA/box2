#!/usr/bin/env bash
# Box2 Control Center on an office Linux computer: an SSH tunnel to the Jetson and a full-screen browser.
#
# The Control Center listens on the Jetson itself (127.0.0.1:8780). This script reaches it through SSH, so
# nothing new is exposed on the venue network and no certificate is involved (the browser talks to this
# computer's own 127.0.0.1, SSH encrypts the rest). It never disables certificate or host-key checks.
#
#   BOX2_JETSON=box2-jetson tools/control_center/kiosk/box2-control-kiosk.sh
#
# BOX2_JETSON     the SSH host (an alias from ~/.ssh/config is best; required, no default)
# BOX2_CC_PORT    the Control Center's port on the Jetson (default 8780)
# BOX2_LOCAL_PORT the port on this computer (default 18780)
# BOX2_BROWSER    the browser to run (default: the first of chromium, chromium-browser, google-chrome, firefox)
# BOX2_WINDOWED=1 a normal window instead of full screen
#
# The SSH key must already be set up (ssh-copy-id); the tunnel never asks for a password. Ctrl+C or closing
# the browser ends the tunnel. A dropped tunnel reconnects by itself; the page shows "No answer from the
# Jetson" until it does.
set -euo pipefail

host="${BOX2_JETSON:-}"
remote_port="${BOX2_CC_PORT:-8780}"
local_port="${BOX2_LOCAL_PORT:-18780}"

die() { echo "box2-control-kiosk: $*" >&2; exit 2; }

[[ -n "$host" ]] || die "set BOX2_JETSON to the Jetson's SSH host (an alias in ~/.ssh/config is best)"
[[ "$host" =~ ^[A-Za-z0-9._@-]+$ ]] || die "BOX2_JETSON may hold only letters, digits, . _ @ and -"
[[ "$remote_port" =~ ^[0-9]{2,5}$ && "$local_port" =~ ^[0-9]{2,5}$ ]] || die "ports must be numbers"
command -v ssh >/dev/null || die "ssh is not installed"

port_busy() { (exec 3<>"/dev/tcp/127.0.0.1/$1") 2>/dev/null; }
port_busy "$local_port" && die "port $local_port on this computer is already in use (set BOX2_LOCAL_PORT)"

browser="${BOX2_BROWSER:-}"
if [[ -z "$browser" ]]; then
  for b in chromium chromium-browser google-chrome firefox; do
    if command -v "$b" >/dev/null; then browser="$b"; break; fi
  done
fi
[[ -n "$browser" ]] && command -v "$browser" >/dev/null || die "no browser found (set BOX2_BROWSER)"

# The tunnel: BatchMode (never a password prompt), strict host keys as configured, forward only to the
# Jetson's own loopback, exit if the forward cannot be set up, and notice a dead link within ~45 s. The
# keeper owns the ssh process and starts a new one 2 s after it ends, until this script exits.
keeper() {
  local child=""
  trap '[[ -n "$child" ]] && kill "$child" 2>/dev/null; exit 0' TERM INT
  while true; do
    ssh -N -o BatchMode=yes -o ExitOnForwardFailure=yes -o ServerAliveInterval=15 -o ServerAliveCountMax=3 \
        -L "127.0.0.1:${local_port}:127.0.0.1:${remote_port}" "$host" &
    child=$!
    wait "$child" || true
    child=""
    sleep 2
  done
}

keeper_pid=""
cleanup() {
  if [[ -n "$keeper_pid" ]]; then kill "$keeper_pid" 2>/dev/null || true; wait "$keeper_pid" 2>/dev/null || true; fi
}
trap cleanup EXIT
trap 'exit 130' INT TERM

keeper &
keeper_pid=$!
for _ in $(seq 1 50); do
  port_busy "$local_port" && break
  sleep 0.2
done
port_busy "$local_port" || die "the SSH tunnel to $host did not open within 10 s (check: ssh $host true)"

url="http://127.0.0.1:${local_port}/"
profile="${XDG_CONFIG_HOME:-$HOME/.config}/box2-control-kiosk"
mkdir -p "$profile"
chmod 700 "$profile"
case "$browser" in
  *firefox*)
    args=(--new-instance --profile "$profile")
    [[ "${BOX2_WINDOWED:-}" == "1" ]] || args+=(--kiosk)
    "$browser" "${args[@]}" "$url"
    ;;
  *)
    args=(--user-data-dir="$profile" --no-first-run --disable-translate --password-store=basic)
    if [[ "${BOX2_WINDOWED:-}" == "1" ]]; then args+=(--app="$url"); else args+=(--kiosk "$url"); fi
    "$browser" "${args[@]}"
    ;;
esac
