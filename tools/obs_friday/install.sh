#!/bin/bash
# Box2 Friday: write the OBS scene collection for this Mac from the kit's template.
#
# It changes nothing in OBS. It only writes obs/Box2_Friday.json inside the kit folder; you then import that
# file in OBS (Scene Collection -> Import) as a NEW collection, so existing collections and profiles stay
# as they are. It refuses to run if anything is missing or does not verify.
#
#   ./install.sh            first time
#   ./install.sh --force    rewrite obs/Box2_Friday.json (for example after moving the kit folder)
set -euo pipefail

fail() { echo "FAIL: $*" >&2; exit 1; }

ROOT="$(cd "$(dirname "$0")" && pwd -P)"
TPL="$ROOT/obs/Box2_Friday.template.json"
OUT="$ROOT/obs/Box2_Friday.json"

case "$ROOT" in
  *'|'*|*'&'*|*'\'*|*'"'*) fail "the kit's path ($ROOT) contains | & \\ or \"; move the kit to ~/Box2Friday" ;;
esac
[ -f "$TPL" ] || fail "missing $TPL"
[ -f "$ROOT/obs/box2_friday.lua" ] || fail "missing obs/box2_friday.lua"
for card in standby opening intermission closing privacy; do
  [ -f "$ROOT/assets/cards/$card.png" ] || fail "missing assets/cards/$card.png"
done
[ -s "$ROOT/assets/cards/empty_slot.jpg" ] || fail "missing assets/cards/empty_slot.jpg"
[ -f "$ROOT/current/SHA256SUMS" ] || fail "missing current/SHA256SUMS (run week.sh for this week's media first)"
[ -s "$ROOT/current/SHA256SUMS" ] || fail "current/SHA256SUMS is empty"
if [ -e "$OUT" ] && [ "${1:-}" != "--force" ]; then
  fail "$OUT exists; nothing changed (use --force to rewrite it)"
fi

echo "Checking this week's media against current/SHA256SUMS ..."
if ! (cd "$ROOT/current" && shasum -a 256 -c SHA256SUMS); then
  fail "a media file is missing or differs from SHA256SUMS"
fi

TMP="$OUT.tmp.$$"
trap 'rm -f "$TMP"' EXIT
sed "s|__BOX2_FRIDAY__|$ROOT|g" "$TPL" > "$TMP"
if grep -q "__BOX2_FRIDAY__" "$TMP"; then fail "path substitution incomplete"; fi
if ! grep -q "\"$ROOT/obs/box2_friday.lua\"" "$TMP"; then fail "script path not found in the written collection"; fi
mv "$TMP" "$OUT"
trap - EXIT

echo
echo "PASS: wrote $OUT"
echo "Next (OBS must be open): Scene Collection -> Import -> choose that file -> Import."
echo "Then Scene Collection -> Box2 Friday. Continue with checkpoint M3 of the runbook."
