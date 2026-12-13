#!/usr/bin/env bash
# Build the Box2 stage-screen app for the Apple TV on a Mac, the same way every time.
#
#   ./mac_build.sh check                         tools present; the protocol package's tests pass
#   ./mac_build.sh project TEAM_ID BUNDLE_ID     write Box2Stage/Local.xcconfig and generate Box2Stage.xcodeproj
#   ./mac_build.sh build                         compile for the tvOS simulator, unsigned (proves the app builds)
#   ./mac_build.sh all TEAM_ID BUNDLE_ID         all three, in order
#
# Installing on the Apple TV is then one Run in Xcode (docs/runbooks/APPLE_TV_STAGE_SCREEN.md, step B4).
# Stops at the first failure with a reason and a non-zero exit. Changes nothing outside this folder, sends
# nothing anywhere, and never touches the Jetson.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
core="$here/../Box2StageCore"
min_xcode=15

die() { echo "FAIL: $*" >&2; exit 1; }
usage() { sed -n '2,11p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//' >&2; exit 2; }

valid_args() {
  local team="$1" bundle="$2"
  [[ "$team" =~ ^[A-Z0-9]{10}$ ]] || { echo "refused: TEAM_ID is 10 capital letters or digits (got '$team')" >&2; exit 2; }
  [[ "$bundle" =~ ^[A-Za-z][A-Za-z0-9-]*(\.[A-Za-z0-9-]+)+$ ]] \
    || { echo "refused: BUNDLE_ID is reverse-DNS, for example com.yourname.box2stage (got '$bundle')" >&2; exit 2; }
  [[ "$bundle" != org.example.* && "$bundle" != com.yourname.* ]] \
    || { echo "refused: choose your own BUNDLE_ID, not the example" >&2; exit 2; }
}

need_mac() {
  [[ "$(uname -s)" == "Darwin" ]] || { echo "refused: this needs macOS with Xcode (this is $(uname -s))" >&2; exit 2; }
}

check() {
  command -v xcodebuild >/dev/null || die "Xcode is not installed (App Store), or run: sudo xcode-select -s /Applications/Xcode.app"
  local ver major
  ver="$(xcodebuild -version | head -1)" || die "xcodebuild did not run; open Xcode once to finish its setup"
  major="$(sed -E 's/^Xcode ([0-9]+).*/\1/' <<<"$ver")"
  [[ "$major" =~ ^[0-9]+$ && "$major" -ge "$min_xcode" ]] || die "$ver is older than Xcode $min_xcode"
  echo "ok: $ver"
  local sdk
  sdk="$(xcrun --sdk appletvsimulator --show-sdk-version 2>/dev/null)" \
    || die "the tvOS platform is not installed: Xcode > Settings > Components > tvOS, or: xcodebuild -downloadPlatform tvOS"
  echo "ok: tvOS simulator SDK $sdk"
  command -v xcodegen >/dev/null || die "XcodeGen is not installed: brew install xcodegen"
  echo "ok: XcodeGen $(xcodegen --version 2>/dev/null | tail -1)"
  echo "running the protocol package's tests (the same ones CI runs on Linux)"
  swift test --package-path "$core" || die "Box2StageCore tests failed"
  echo "ok: Box2StageCore tests"
}

project() {
  local team="$1" bundle="$2"
  local cfg="$here/Box2Stage/Local.xcconfig" tmp
  tmp="$(mktemp "$here/Box2Stage/.Local.xcconfig.XXXXXX")"
  {
    echo "// Written by mac_build.sh; git ignores this file."
    echo "DEVELOPMENT_TEAM = $team"
    echo "PRODUCT_BUNDLE_IDENTIFIER = $bundle"
    echo "CODE_SIGN_STYLE = Automatic"
  } >"$tmp"
  mv "$tmp" "$cfg"
  echo "ok: wrote Box2Stage/Local.xcconfig (team $team, bundle $bundle)"
  (cd "$here" && xcodegen generate --spec project.yml) || die "xcodegen could not generate the project"
  [[ -d "$here/Box2Stage.xcodeproj" ]] || die "Box2Stage.xcodeproj was not created"
  echo "ok: generated Box2Stage.xcodeproj"
}

build() {
  [[ -d "$here/Box2Stage.xcodeproj" ]] || die "no project yet: run ./mac_build.sh project TEAM_ID BUNDLE_ID first"
  local log="$here/build/xcodebuild.log" status
  mkdir -p "$here/build"
  echo "compiling for the tvOS simulator, unsigned (log: build/xcodebuild.log)"
  set +e
  xcodebuild -project "$here/Box2Stage.xcodeproj" -scheme Box2Stage -configuration Debug \
    -destination 'generic/platform=tvOS Simulator' -derivedDataPath "$here/build/derived" \
    CODE_SIGNING_ALLOWED=NO build >"$log" 2>&1
  status=$?
  set -e
  if [[ $status -ne 0 ]]; then
    grep -E "error:|BUILD FAILED" "$log" | head -20 >&2 || true
    die "the app did not compile (exit $status); the full log is build/xcodebuild.log"
  fi
  grep -q "BUILD SUCCEEDED" "$log" || die "xcodebuild exited 0 without BUILD SUCCEEDED; see build/xcodebuild.log"
  local app
  app="$(find "$here/build/derived/Build/Products" -maxdepth 2 -name 'Box2 Stage.app' -type d | head -1)"
  [[ -n "$app" ]] || die "the app bundle was not found under build/derived"
  echo "ok: BUILD SUCCEEDED ($app)"
  echo "source revision: $(git -C "$here" rev-parse --short HEAD 2>/dev/null || echo unknown)$(git -C "$here" diff --quiet -- . 2>/dev/null || echo ' (with local changes)')"
}

cmd="${1:-}"
case "$cmd" in
  check) [[ $# -eq 1 ]] || usage; need_mac; check ;;
  project) [[ $# -eq 3 ]] || usage; valid_args "$2" "$3"; need_mac; project "$2" "$3" ;;
  build) [[ $# -eq 1 ]] || usage; need_mac; build ;;
  all) [[ $# -eq 3 ]] || usage; valid_args "$2" "$3"; need_mac; check; project "$2" "$3"; build
       echo "PASS: ready to install from Xcode (runbook step B4)" ;;
  *) usage ;;
esac
