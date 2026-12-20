#!/usr/bin/env bash
# =============================================================================
# run_fixtures.sh - a declared hold may excuse a pin that is BEHIND, and nothing else.
# =============================================================================
# Runs the LIVE tools/check_pin_drift.sh against a fixture store, offline: a stub
# `curl` on PATH answers the ghcr token and tags endpoints from per-case files.
#
#   must-not-flag : pin == published; pin behind WITH a valid hold; hold on an
#                   add-on that is not behind (note only).
#   must-flag     : pin behind without a hold; hold without reason / bad date /
#                   expired / open-ended / for an unknown add-on / malformed file;
#                   a hold that does not reach the newest published version; a hold
#                   next to a pin AHEAD of the published image or a MISSING image
#                   (strict); an add-on that could not be checked (strict).
#   loud          : a non-strict run with an unchecked add-on must not print the
#                   old "every self-build pin matches" line.
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
GATE="$ROOT/tools/check_pin_drift.sh"
RED=$'\033[0;31m'; GRN=$'\033[0;32m'; NC=$'\033[0m'
fails=0; ran=0
bad() { printf '  %sFAIL%s  %s\n' "$RED" "$NC" "$*"; fails=$((fails + 1)); }
ok()  { printf '  %sok%s    %s\n' "$GRN" "$NC" "$*"; }

[[ -f "$GATE" ]] || { echo "FATAL: $GATE missing"; exit 1; }
# Extraction guard: if the hold handling vanishes from the live gate, fail, never skip.
grep -q 'pin-drift-holds' "$GATE" || { echo "FATAL: $GATE has no hold handling - nothing to test"; exit 1; }
command -v jq >/dev/null || { echo "FATAL: jq required"; exit 1; }

WORK="$(mktemp -d)"; trap 'rm -rf "$WORK"' EXIT
mkdir -p "$WORK/bin"
# curl stub: token endpoint -> a token; tags endpoint -> $STUB_DIR/<repo with / as _>.tags
# (comma separated, quoted); no file -> exit 22 like `curl -f` on a 404.
cat > "$WORK/bin/curl" <<'SH'
#!/bin/sh
out=""; hdr=""; url=""
while [ $# -gt 0 ]; do
  case "$1" in
    -o) out="$2"; shift 2 ;;
    -D) hdr="$2"; shift 2 ;;
    -m|-u|-H) shift 2 ;;
    -*) shift ;;
    *) url="$1"; shift ;;
  esac
done
case "$url" in
  *"/token?"*) body='{"token":"stub"}' ;;
  *"/tags/list"*)
    repo="$(printf '%s' "$url" | sed -E 's#https://ghcr.io/v2/(.*)/tags/list.*#\1#' | tr / _)"
    [ -f "$STUB_DIR/$repo.tags" ] || exit 22
    body="{\"name\":\"x\",\"tags\":[$(cat "$STUB_DIR/$repo.tags")]}" ;;
  *) exit 22 ;;
esac
[ -n "$hdr" ] && : > "$hdr"
if [ -n "$out" ]; then printf '%s' "$body" > "$out"; else printf '%s' "$body"; fi
SH
chmod +x "$WORK/bin/curl"

TODAY="2026-12-21"
reset() { rm -rf "$WORK/store" "$WORK/tags"; mkdir -p "$WORK/store/tools" "$WORK/tags"; }
add() { # add <dir> <pinned> <published-tags or "-" for none>
  mkdir -p "$WORK/store/$1"
  printf 'name: "%s"\nversion: "%s"\nslug: "%s"\nimage: ghcr.io/greenautarky/%s-{arch}\n' "$1" "$2" "$1" "$1" > "$WORK/store/$1/config.yaml"
  [ "$3" = "-" ] || printf '%s' "$3" > "$WORK/tags/greenautarky_${1}-armv7.tags"
}
holds() { printf '%s\n' "$1" > "$WORK/store/tools/pin-drift-holds.json"; }
run() { # run <label> <want-rc> <regex-that-must-match> [regex-that-must-NOT-match]; env STRICT=1 for strict
  local label="$1" want="$2" expect="$3" never="${4:-}" out rc
  ran=$((ran + 1))
  out="$(PATH="$WORK/bin:$PATH" STUB_DIR="$WORK/tags" GA_TODAY="$TODAY" DRIFT_ROOT="$WORK/store" \
         DRIFT_STRICT="${STRICT:-0}" bash "$GATE" 2>&1)"; rc=$?
  if [ "$rc" != "$want" ]; then bad "$label - exit $rc, expected $want"; printf '%s\n' "$out" | sed 's/^/          /' | head -14; return; fi
  if ! grep -qE "$expect" <<<"$out"; then bad "$label - expected /$expect/"; printf '%s\n' "$out" | sed 's/^/          /' | head -14; return; fi
  if [ -n "$never" ] && grep -qE "$never" <<<"$out"; then bad "$label - must NOT contain /$never/"; printf '%s\n' "$out" | sed 's/^/          /' | head -14; return; fi
  ok "$label"
}
T='"0.280.11","0.288.0"'
H='{"holds":{"gm":{"reason":"1.6.3 content, Thomas 2026-12-09","until":"2027-01-08"}}}'

echo "== must NOT flag =="
reset; add gm 0.288.0 "$T";                                    run "pin == published, no holds file" 0 'PASS' 'HOLD'
reset; add gm 0.280.11 "$T"; holds "$H";                       run "pin behind + valid hold -> HOLD, passes" 0 'HOLD.*gm.*0.280.11.*0.288.0.*until 2027-01-08.*1.6.3 content'
reset; add gm 0.280.11 "$T"; holds "$H";                       run "hold is counted loudly in the summary" 0 'HELD: 1 add-on'
reset; add gm 0.280.11 "$T"
holds '{"holds":{"gm":{"reason":"r","until":"2027-01-08","up_to":"0.288.0"}}}'; run "hold with up_to == published -> excused" 0 'HOLD.*gm'
reset; add gm 0.288.0 "$T"; holds "$H";                        run "hold on an up-to-date add-on -> note to remove, passes" 0 'NOTE.*gm.*not behind'
reset; add gm 0.280.11 "$T"; add other 1.0.0 '"1.0.0"'; holds "$H"; run "hold covers only its own add-on, others ok" 0 'ok.*'
reset; add gm 0.280.11 "$T"; holds '{"holds":{"gm":{"reason":"r","until":"2027-01-20"}}}'; run "hold ending exactly 30 days ahead is allowed" 0 'HOLD.*gm'

echo "== must FLAG (a hold excuses exactly one thing) =="
reset; add gm 0.280.11 "$T";                                   run "pin behind, no hold -> DRIFT" 1 'DRIFT.*gm' 'PASS'
reset; add gm 0.280.11 "$T"; add ok 1.0.0 '"1.0.0"'; holds '{"holds":{"ok":{"reason":"r","until":"2027-01-08"}}}'; run "hold on add-on A does not excuse add-on B" 1 'DRIFT.*gm'
reset; add gm 0.280.11 "$T"; holds '{"holds":{"gm":{"until":"2027-01-08"}}}';            run "hold without reason" 1 'HOLD INVALID.*gm.*reason'
reset; add gm 0.280.11 "$T"; holds '{"holds":{"gm":{"reason":"  ","until":"2027-01-08"}}}'; run "hold with blank reason" 1 'HOLD INVALID.*gm.*reason'
reset; add gm 0.280.11 "$T"; holds '{"holds":{"gm":{"reason":"r"}}}';                     run "hold without end date" 1 'HOLD INVALID.*gm.*until'
reset; add gm 0.280.11 "$T"; holds '{"holds":{"gm":{"reason":"r","until":"next week"}}}'; run "hold with malformed date" 1 'HOLD INVALID.*gm.*YYYY-MM-DD'
reset; add gm 0.280.11 "$T"; holds '{"holds":{"gm":{"reason":"r","until":"2026-12-20"}}}'; run "expired hold" 1 'HOLD INVALID.*gm.*expired on 2026-12-20'
reset; add gm 0.288.0 "$T";  holds '{"holds":{"gm":{"reason":"r","until":"2026-12-20"}}}'; run "expired hold fails even when the add-on is up to date" 1 'HOLD INVALID.*gm.*expired'
reset; add gm 0.280.11 "$T"; holds '{"holds":{"gm":{"reason":"r","until":"2027-01-21"}}}'; run "open-ended hold (> 30 days)" 1 'HOLD INVALID.*gm.*more than 30 days'
reset; add gm 0.280.11 "$T"; holds '{"holds":{"gone":{"reason":"r","until":"2027-01-08"}}}'; run "hold for an add-on that is not in the store" 1 'HOLD INVALID.*gone.*no such add-on'
reset; add gm 0.280.11 "$T"; holds '{"holds":'; run "malformed holds file" 1 'HOLD INVALID.*not valid JSON'
reset; add gm 0.280.11 '"0.280.11","0.288.0","0.288.1"'
holds '{"holds":{"gm":{"reason":"r","until":"2027-01-08","up_to":"0.288.0"}}}';         run "hold does not reach a version published AFTER it was granted" 1 'DRIFT.*gm.*0.288.1'
reset; add gm 0.290.0 "$T"; holds "$H";                        STRICT=1 run "hold never hides a pin NEWER than the published image" 1 'gm.*WARN.*pinned ahead.*HOLD IGNORED'
reset; add gm 0.290.0 "$T"; holds "$H";                        run "non-strict: pin-ahead + hold is still reported, not ok" 0 'INCOMPLETE.*gm' 'every self-build pin matches'
reset; add gm 0.280.11 -;  holds "$H";                         STRICT=1 run "hold never hides a MISSING image" 1 'gm.*WARN.*no tags.*HOLD IGNORED'
reset; add gm 0.280.11 -;                                      STRICT=1 run "strict: unchecked add-on fails" 1 'gm.*WARN'
reset; add gm 0.280.11 -;                                      run "non-strict: unchecked add-on is loud, not 'ok'" 0 'INCOMPLETE.*1 of 1.*gm' 'every self-build pin matches'
reset;                                                          run "zero add-ons inspected -> fail, never pass" 1 'no self-build add-on'

echo
echo "ran $ran, failed $fails"
[ "$ran" -gt 0 ] || { echo "FATAL: no case ran"; exit 1; }
[ "$fails" -eq 0 ]
