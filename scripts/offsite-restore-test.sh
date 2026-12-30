#!/usr/bin/env bash
#
# offsite-restore-test.sh — restore random Immich originals from both offsite
# copies, check them against the hash Immich recorded at upload, and open them.
# Runs on a Mac. Setup: docs/offsite-backups.md.
#
# Usage: scripts/offsite-restore-test.sh [count]     (default 10)
#
# Config: ~/.config/offsite-restore-test.conf, or $OFFSITE_RESTORE_CONF.

set -uo pipefail

CONF="${OFFSITE_RESTORE_CONF:-$HOME/.config/offsite-restore-test.conf}"
COUNT="${1:-10}"

die() { echo "ERROR: $*" >&2; exit 2; }

[[ "$COUNT" =~ ^[1-9][0-9]*$ ]] || die "count must be a positive number"
[ -r "$CONF" ] || die "no config at $CONF (see docs/offsite-backups.md)"
# shellcheck source=/dev/null
. "$CONF"
: "${IMMICH_URL:?missing in $CONF}" "${HETZNER_REMOTE:?missing in $CONF}" "${AWS_REMOTE:?missing in $CONF}"
IMMICH_PREFIX="${IMMICH_PREFIX:-/usr/src/app/upload/}"
KEYCHAIN_ITEM="${KEYCHAIN_ITEM:-immich-restore-test}"

for tool in rclone jq curl openssl; do
  command -v "$tool" >/dev/null || die "$tool is not installed"
done

key="$(security find-generic-password -s "$KEYCHAIN_ITEM" -w)" \
  || die "no Immich API key in the Keychain under '$KEYCHAIN_ITEM'"

# Ask once, instead of once per rclone command.
if [ -z "${RCLONE_CONFIG_PASS:-}" ] && [ -z "${RCLONE_PASSWORD_COMMAND:-}" ] \
   && grep -q '^RCLONE_ENCRYPT_V0:' "$(rclone config file | tail -1)" 2>/dev/null; then
  read -rsp "rclone config password: " RCLONE_CONFIG_PASS && echo
  export RCLONE_CONFIG_PASS
fi

dest="$(mktemp -d "${TMPDIR:-/tmp}/offsite-restore.XXXXXX")" || die "cannot create a folder"

# Skip recent uploads: the daily sync may not have copied them yet.
before="$(date -u -v-2d +%Y-%m-%dT%H:%M:%S.000Z)"
# The key goes through stdin so it does not show up in the process list.
printf 'x-api-key: %s\n' "$key" | curl -fsS -H @- -H 'Content-Type: application/json' \
  --data "{\"size\": $COUNT, \"createdBefore\": \"$before\"}" \
  "${IMMICH_URL%/}/api/search/random" > "$dest/assets.json" || die "Immich request failed"

jq -r --arg p "$IMMICH_PREFIX" \
  '.[] | select(.originalPath | startswith($p)) | "\(.checksum) \(.originalPath[($p | length):])"' \
  "$dest/assets.json" > "$dest/expected.txt" || die "unexpected answer from Immich"
picked="$(jq length "$dest/assets.json")"
total="$(wc -l < "$dest/expected.txt" | tr -d ' ')"
[ "$total" -gt 0 ] || die "no photos to test (Immich returned $picked, none under $IMMICH_PREFIX)"
[ "$total" -eq "$picked" ] || die "$((picked - total)) of $picked photos are not under $IMMICH_PREFIX"
cut -d' ' -f2- "$dest/expected.txt" > "$dest/files.txt"

failed=0
for provider in hetzner aws; do
  case "$provider" in
    hetzner) remote="$HETZNER_REMOTE" ;;
    aws)     remote="$AWS_REMOTE" ;;
  esac
  echo
  echo "== $provider"
  mkdir "$dest/$provider"
  absent="MISSING  "
  if ! rclone copy --files-from-raw "$dest/files.txt" --no-traverse "$remote" "$dest/$provider"; then
    echo "  FAILED    rclone reported an error, see above"
    absent="UNKNOWN  "   # may well exist: do not call it missing
    failed=$((failed + 1))
  fi
  while IFS=' ' read -r want path; do
    file="$dest/$provider/$path"
    if [ ! -f "$file" ]; then
      echo "  $absent $path"; failed=$((failed + 1))
    elif [ "$(openssl dgst -sha1 -binary "$file" | base64)" != "$want" ]; then
      echo "  MISMATCH  $path"; failed=$((failed + 1))
    else
      echo "  ok        $path"
    fi
  done < "$dest/expected.txt"
done

echo
if [ "$failed" -eq 0 ]; then
  echo "PASS: all $total photos restored from both providers with matching hashes."
else
  echo "FAIL: $failed problem(s)."
fi
echo "Look through the photos, then delete $dest"
open "$dest"
[ "$failed" -eq 0 ]
