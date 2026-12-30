#!/usr/bin/env bash
#
# cloudsync-hook.sh — record when a TrueNAS Cloud Sync task starts and succeeds,
# for node_exporter's textfile collector.
#
# Usage, in the task's script fields:
#   Pre-script:   /mnt/mainPool/scripts/cloudsync-hook.sh start hetzner || true
#   Post-script:  /mnt/mainPool/scripts/cloudsync-hook.sh success hetzner || true
#
# TrueNAS runs the post-script only after a successful sync, but also after a dry
# run. A failing script fails the task, so this always exits 0.
#
# TrueNAS puts provider credentials in the environment. Never print it.
#
# Env override: TEXTFILE_DIR.

TEXTFILE_DIR="${TEXTFILE_DIR:-/mnt/mainPool/node_exporter}"
event="${1:-}"
name="${2:-}"

skip() { echo "cloudsync-hook: $1, metric not written"; exit 0; }

case "$event" in
  start|success) ;;
  *) skip "event must be start or success" ;;
esac
[[ "$name" =~ ^[a-z0-9-]+$ ]] || skip "name must be lowercase letters, digits or dashes"

metric="truenas_cloudsync_last_${event}_timestamp"
out="${TEXTFILE_DIR}/cloudsync-${name}-${event}.prom"
tmp="$(mktemp "${out}.XXXXXX" 2>/dev/null)" || skip "cannot write to ${TEXTFILE_DIR}"
trap 'rm -f "$tmp"' EXIT

{
  echo "# HELP ${metric} Unix time of the last cloud sync ${event}."
  echo "# TYPE ${metric} gauge"
  echo "${metric}{name=\"${name}\"} $(date +%s)"
} > "$tmp" && chmod 0644 "$tmp" && mv -f "$tmp" "$out" || skip "write failed"
exit 0
