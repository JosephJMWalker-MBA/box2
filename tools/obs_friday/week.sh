#!/bin/bash
# Box2 Friday: put this week's media into current/ (the paths the OBS collection uses).
#
#   ./week.sh --roasts FILE.mp4 --picture-this FILE.mp4 --news DIR [--label TEXT]
#
# * OBS must be closed (the files OBS reads are replaced).
# * The Picture This video is copied without being opened and saved as current/picture_this.blind, so Finder
#   and Quick Look make no thumbnail of it. Do not open it, and do not open the folder it came from in Finder.
# * Newsroom: the .jpg files in DIR, in name order, become news/01.jpg ... (8 at most); unused slots get a
#   placeholder that the control script refuses to show.
# * Everything is built in current.new first and checked; last week's current/ is kept in previous/.
set -euo pipefail

fail() { echo "FAIL: $*" >&2; exit 1; }

ROOT="$(cd "$(dirname "$0")" && pwd -P)"
ROASTS="" PT="" NEWS="" LABEL=""
while [ $# -gt 0 ]; do
  case "$1" in
    --roasts) ROASTS="${2:-}"; shift 2 ;;
    --picture-this) PT="${2:-}"; shift 2 ;;
    --news) NEWS="${2:-}"; shift 2 ;;
    --label) LABEL="${2:-}"; shift 2 ;;
    *) fail "unknown argument $1" ;;
  esac
done
[ -n "$ROASTS" ] && [ -n "$PT" ] && [ -n "$NEWS" ] || fail "usage: week.sh --roasts FILE --picture-this FILE --news DIR [--label TEXT]"
[ -s "$ROASTS" ] || fail "Roasts video not found or empty: $ROASTS"
[ -s "$PT" ] || fail "Picture This video not found or empty"
[ -d "$NEWS" ] || fail "Newsroom folder not found: $NEWS"
if pgrep -xi obs >/dev/null 2>&1; then fail "OBS is running; quit OBS first"; fi

NEW="$ROOT/current.new"
[ -e "$NEW" ] && fail "$NEW exists from an earlier attempt; remove it and run again"
# From here on, any failure (including fail) removes the half-built current.new; current/ is untouched.
trap 'rm -rf "$NEW"' EXIT
mkdir -p "$NEW/news"

cp "$ROASTS" "$NEW/roasts.mp4"
cp "$PT" "$NEW/picture_this.blind"
n=0
LIST=()
while IFS= read -r f; do LIST+=("$f"); done < <(find "$NEWS" -maxdepth 1 -type f \( -iname '*.jpg' -o -iname '*.jpeg' \) | LC_ALL=C sort)
[ "${#LIST[@]}" -ge 1 ] || fail "no .jpg files in $NEWS"
[ "${#LIST[@]}" -le 8 ] || fail "${#LIST[@]} .jpg files in $NEWS; 8 at most"
EMPTY="$ROOT/assets/cards/empty_slot.jpg"
[ -s "$EMPTY" ] || fail "kit file missing: assets/cards/empty_slot.jpg"
COUNT=${#LIST[@]}
{
  echo "${LABEL:-week of $(date +%Y-%m-%d)}"
  for f in "${LIST[@]}"; do
    n=$((n + 1))
    dest=$(printf 'news/%02d.jpg' "$n")
    cp "$f" "$NEW/$dest"
    echo "$dest <- $(basename "$f")"
  done
  while [ "$n" -lt 8 ]; do
    n=$((n + 1))
    dest=$(printf 'news/%02d.jpg' "$n")
    cp "$EMPTY" "$NEW/$dest"
    echo "$dest <- (no graphic this week)"
  done
} > "$NEW/WEEK.txt"

(
  cd "$NEW"
  : > SHA256SUMS
  for f in roasts.mp4 picture_this.blind news/*.jpg; do shasum -a 256 "$f" >> SHA256SUMS; done
  shasum -a 256 -c SHA256SUMS >/dev/null
) || fail "checksum check of the new files failed"

[ "$(wc -l < "$NEW/SHA256SUMS")" -eq 10 ] || fail "SHA256SUMS does not list every file"

if [ -e "$ROOT/current" ]; then
  mkdir -p "$ROOT/previous"
  mv "$ROOT/current" "$ROOT/previous/current-$(date +%Y%m%d-%H%M%S)"
fi
mv "$NEW" "$ROOT/current" || fail "could not move current.new to current; last week's copy is in previous/"
trap - EXIT
echo "PASS: current/ holds this week's media ($COUNT Newsroom graphics). Last week's copy is in previous/."
echo "Check: (cd \"$ROOT/current\" && shasum -a 256 -c SHA256SUMS)"
