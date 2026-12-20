#!/usr/bin/env bash
# ==============================================================================
# Pin-drift detector — "built but never wired".
#
# For every add-on pinned to a greenautarky self-build image
# (image: ghcr.io/greenautarky/<name>-{arch}), compare the version pinned in
# <addon>/config.yaml against the newest version tag actually PUBLISHED on ghcr.
# If ghcr has a newer tag than the pin, a fix/build was published but never
# wired into the pin — exactly what happened with ga_mosquitto 7.1.2 (built +
# pushed 2026-07-17, pin left at 7.1.1 for 6 days → the K31 subscribe-deny
# incident).
#
# Read-only: ghcr pull token + the registry v2 tags API (paginated). Uses
# GHCR_TOKEN (basic-auth to the token endpoint) for private packages when set —
# in CI pass the workflow's GITHUB_TOKEN. Falls back to an anonymous token for
# public packages. Exit non-zero if any pin lags its published image.
#
# HOLDS. A pin that is BEHIND on purpose (a release line deliberately stays on an
# older version) is declared in tools/pin-drift-holds.json - reason and end date
# mandatory, see tools/pin_drift_hold.py. A valid hold turns DRIFT into a loud HOLD
# line; it never excuses a pin that is ahead of the published image, a missing image,
# or an add-on that could not be checked. An invalid or expired hold fails the run.
# ==============================================================================
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
root="${DRIFT_ROOT:-$(cd "$here/.." && pwd)}"   # DRIFT_ROOT: fixture store for the self-test
HOLDS="${DRIFT_HOLDS:-$root/tools/pin-drift-holds.json}"
HOLD_PY="$here/pin_drift_hold.py"
ARCH="${DRIFT_ARCH:-armv7}"   # the constraining fleet arch; all self-builds ship it
drift=0
errors=0
held=0
pin_bad=0
holds_invalid=0
inspected=0
unchecked_names=""
held_lines=""

# A ghcr pull token for <repo> (basic-auth with GHCR_TOKEN when present so
# private packages resolve; anonymous otherwise). Empty on failure.
ghcr_token() {
  local repo="$1"
  local url="https://ghcr.io/token?scope=repository:${repo}:pull&service=ghcr.io"
  if [ -n "${GHCR_TOKEN:-}" ]; then
    curl -fsS -m 20 -u "${GHCR_USER:-token}:${GHCR_TOKEN}" "$url" 2>/dev/null
  else
    curl -fsS -m 20 "$url" 2>/dev/null
  fi | sed -E 's/.*"token":"([^"]+)".*/\1/'
}

# All tags for <repo>, following registry v2 pagination (Link: rel="next").
# Prints one tag per line. Non-zero on hard error.
ghcr_tags() {
  local repo="$1" token="$2"
  local url="https://ghcr.io/v2/${repo}/tags/list?n=100"
  local hdr body next
  hdr="$(mktemp)"; body="$(mktemp)"
  while [ -n "$url" ]; do
    if ! curl -fsS -m 20 -D "$hdr" -o "$body" \
        -H "Authorization: Bearer ${token}" "$url" 2>/dev/null; then
      rm -f "$hdr" "$body"; return 1
    fi
    grep -oE '"[^"]+"' "$body" | tr -d '"' | grep -vxE 'tags|name'
    # follow Link: <https://ghcr.io/v2/.../tags/list?last=X&n=100>; rel="next"
    next="$(grep -i '^link:' "$hdr" | sed -nE 's/.*<([^>]+)>;[[:space:]]*rel="next".*/\1/p')"
    if [ -n "$next" ]; then
      case "$next" in http*) url="$next" ;; *) url="https://ghcr.io${next}" ;; esac
    else
      url=""
    fi
  done
  rm -f "$hdr" "$body"
}

# Newest version-like tag (starts with a digit, dotted), semver-sorted.
latest_published_tag() {
  local repo="$1" token
  token="$(ghcr_token "$repo")" || return 1
  [ -n "$token" ] || return 1
  ghcr_tags "$repo" "$token" \
    | grep -vxE 'latest' \
    | grep -E '^[0-9]+([.][0-9]+)+' \
    | sort -V | tail -1
}

# Read `image:` / `version:` from either config format. Add-ons in this repo use
# BOTH: zigbee2mqtt and hassio-ihost-sonoff-dongle-flasher ship config.json, the
# rest config.yaml. Globbing only *.yaml silently skipped zigbee2mqtt - the
# add-on that crash-loops in the very incident this detector was written for
# (mosquitto 7.1.1 files-only ACL denies its SUBSCRIBE). A detector blind to the
# case that motivated it is worse than none, because its PASS is read as cover.
addon_field() {
  # $1 = config path, $2 = field name
  case "$1" in
    *.json) jq -r --arg f "$2" '.[$f] // empty' "$1" 2>/dev/null ;;
    *)      sed -nE "s/^$2:[[:space:]]*//p" "$1" | head -1 | tr -d '"' ;;
  esac
}

# The self-build add-on configs this run inspects (yaml wins over json, matching
# Supervisor's own precedence).
configs=()
for cfg in "${root}"/*/config.yaml "${root}"/*/config.json; do
  [ -f "$cfg" ] || continue
  case "$cfg" in
    *.json) [ -f "$(dirname "$cfg")/config.yaml" ] && continue ;;
  esac
  case "$(addon_field "$cfg" image)" in *ghcr.io/greenautarky/*) configs+=("$cfg") ;; esac
done
known=""
for cfg in "${configs[@]+"${configs[@]}"}"; do known="${known},$(basename "$(dirname "$cfg")")"; done

# Validate EVERY hold up front, whether or not its add-on is behind: an expired hold
# that happens to sit on an up-to-date add-on is still a hold that rotted. A hold for
# a directory that is not a self-build add-on is stale.
if hold_err="$(python3 "$HOLD_PY" validate "$HOLDS" "$known" 2>&1)"; then :; else
  while IFS= read -r l; do
    [ -n "$l" ] || continue
    printf 'HOLD INVALID: %s\n' "$l"; holds_invalid=$((holds_invalid+1))
    [ -z "${GITHUB_ACTIONS:-}" ] || echo "::error::pin-drift HOLD INVALID: $l"
  done <<<"$hold_err"
fi

has_hold() { [ -f "$HOLDS" ] && jq -e --arg a "$1" '.holds[$a] // empty' "$HOLDS" >/dev/null 2>&1; }

printf '%-26s %-12s %-12s %s\n' "ADDON" "PINNED" "PUBLISHED" "STATUS"
printf '%-26s %-12s %-12s %s\n' "-----" "------" "---------" "------"

for cfg in "${configs[@]+"${configs[@]}"}"; do
  addon="$(basename "$(dirname "$cfg")")"
  image="$(addon_field "$cfg" image)"
  pinned="$(addon_field "$cfg" version)"
  repo="$(printf '%s' "$image" | sed -E 's#^ghcr.io/##; s/\{arch\}/'"${ARCH}"'/')"
  inspected=$((inspected+1))

  # An empty or unreadable pin is never "behind on purpose" - it is a broken config.
  if [ -z "$pinned" ] || ! printf '%s' "$pinned" | grep -Eq '^[0-9]+([.][0-9]+)*(-[0-9A-Za-z.]+)?$'; then
    printf '%-26s %-12s %-12s %s\n' "$addon" "${pinned:-?}" "-" "FAIL: pin unreadable or empty in $(basename "$cfg")"
    pin_bad=$((pin_bad+1)); continue
  fi

  published="$(latest_published_tag "$repo" || true)"
  if [ -z "$published" ]; then
    note=""; has_hold "$addon" && note=" - HOLD IGNORED: a hold never excuses a missing/unreadable image"
    printf '%-26s %-12s %-12s %s\n' "$addon" "$pinned" "?" "WARN: no tags via ghcr ($repo)$note"
    errors=$((errors+1)); unchecked_names="${unchecked_names} ${addon}"; continue
  fi

  if [ "$pinned" = "$published" ]; then
    printf '%-26s %-12s %-12s %s\n' "$addon" "$pinned" "$published" "ok"
    has_hold "$addon" && printf 'NOTE: %s carries a hold but is not behind - remove the hold\n' "$addon"
  elif [ "$(printf '%s\n%s\n' "$pinned" "$published" | sort -V | tail -1)" = "$published" ]; then
    if has_hold "$addon"; then
      hold_rc=0; why="$(python3 "$HOLD_PY" check "$HOLDS" "$addon" "$pinned" "$published" 2>&1)" || hold_rc=$?
      if [ "$hold_rc" = 0 ]; then
        printf '%-26s %-12s %-12s %s\n' "$addon" "$pinned" "$published" "HOLD: behind on purpose"
        held=$((held+1)); held_lines="${held_lines}  HOLD ${addon}: pinned ${pinned}, ${published} is published - ${why}"$'\n'
        continue
      fi
      printf '%-26s %-12s %-12s %s\n' "$addon" "$pinned" "$published" "DRIFT: newer image published, hold does not excuse it ($(printf '%s' "$why" | tr '\n' ' '))"
    else
      printf '%-26s %-12s %-12s %s\n' "$addon" "$pinned" "$published" "DRIFT: newer image published but not pinned"
    fi
    echo "DRIFT ${addon}: pinned ${pinned} but ${published} is published"
    drift=$((drift+1))
  else
    note=""; has_hold "$addon" && note=" - HOLD IGNORED: a hold never excuses a pin ahead of the published image"
    printf '%-26s %-12s %-12s %s\n' "$addon" "$pinned" "$published" "WARN: pinned ahead of published (image missing?)$note"
    errors=$((errors+1)); unchecked_names="${unchecked_names} ${addon}"
  fi
done

echo
if [ "$held" -gt 0 ]; then
  printf '%s' "$held_lines"
  [ -z "${GITHUB_ACTIONS:-}" ] || echo "::warning::pin-drift: ${held} add-on(s) held behind the published image (tools/pin-drift-holds.json)"
fi
if [ "$inspected" -eq 0 ]; then
  echo "FAIL: no self-build add-on inspected - a check that looked at nothing has proven nothing." >&2
  exit 1
fi
if [ "$errors" -gt 0 ]; then
  # Non-fatal by default: a package we can't list is usually an auth/naming/ghcr
  # hiccup, not drift - don't make PR gates flaky. DRIFT_STRICT=1 promotes to fail
  # (the weekly sweep sets it). It is never reported as ok, though: see the INCOMPLETE line.
  echo "WARN: ${errors} add-on(s) could not be reconciled (see WARN rows) - check image name / packages:read." >&2
  [ -z "${GITHUB_ACTIONS:-}" ] || echo "::warning::pin-drift INCOMPLETE: not verified:${unchecked_names}"
  [ "${DRIFT_STRICT:-0}" = "1" ] && { echo "FAIL (strict): unreconciled add-ons:${unchecked_names}" >&2; exit 1; }
fi
if [ "$pin_bad" -gt 0 ]; then
  echo "FAIL: ${pin_bad} add-on(s) with an empty or unreadable pin." >&2
  exit 1
fi
if [ "$holds_invalid" -gt 0 ]; then
  echo "FAIL: ${holds_invalid} invalid hold(s) in tools/pin-drift-holds.json (reason, until, pinned, up_to mandatory; until at most 30 days ahead)." >&2
  exit 1
fi
if [ "$drift" -gt 0 ]; then
  echo "FAIL: ${drift} add-on(s) pinned behind a published image (built-but-never-wired)." >&2
  echo "      Bump the pin in <addon>/config.{yaml,json} to the published tag, yank the stale image," >&2
  echo "      or declare a hold in tools/pin-drift-holds.json (reason + end date)." >&2
  exit 1
fi
if [ "$errors" -gt 0 ]; then
  echo "PASS (INCOMPLETE): ${errors} of ${inspected} add-on(s) NOT verified:${unchecked_names}. The others match or are held." >&2
  exit 0
fi
echo "PASS: every self-build pin matches its newest published ghcr image (${held} held on purpose)."
