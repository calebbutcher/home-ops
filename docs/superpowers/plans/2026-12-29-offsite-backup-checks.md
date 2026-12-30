# Offsite Backup Checks Implementation Plan

**Goal:** Alert when an offsite sync stops completing, and make a monthly photo restore test easy.

**Architecture:** TrueNAS task scripts write timestamps for node_exporter, and Prometheus rules
alert on them. A separate Mac script restores random Immich originals with rclone.

**Tech Stack:** bash (3.2 on the Mac), rclone, jq, PrometheusRule.

**Spec:** `docs/superpowers/specs/2026-12-29-offsite-backup-checks-design.md`

## Global constraints

- The hook must never fail a backup or print its environment.
- No account names, bucket names or keys in the repo.

## Review focus

- rclone cannot connect: reported as a failure, not as missing photos.
- File names with spaces.
- Immich returns no assets: an error, not a pass.
- An unwritable metrics directory: the sync still succeeds.
- A provider that has never reported: alerts.

## Tasks

- [x] `scripts/truenas/cloudsync-hook.sh <start|success> <name>`. Test output, mode and bad input.
- [x] `prometheusrule-truenas-cloudsync.yaml`. Test each alert with `promtool test rules`.
- [x] `scripts/offsite-restore-test.sh [count]`. Test good, missing, corrupt and unreachable cases
      with local crypt remotes and a stub Immich API.
- [x] `docs/offsite-backups.md`, plus links from the scripts README and backup runbook.
