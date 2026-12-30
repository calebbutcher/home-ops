# Offsite backup checks

## Intent

TrueNAS copies data to Hetzner and AWS S3 every day. We want to know when a copy stops
completing, and to prove by hand each month that Immich photos can be recovered without the NAS.

**Goals**

- A Discord alert when either provider has gone too long without a successful sync.
- A monthly restore of random photos from both providers onto a Mac, checked by hash and by eye.

**Non-goals**

- Restoring the Immich database (albums, people, accounts).
- Verifying every file offsite.
- Changing what TrueNAS syncs.

**It has failed if** monitoring can break a backup, or a restore test passes only because the NAS
is up.

## Constraints

- Both tasks run daily in Copy mode, so offsite files survive deletion on the NAS. A changed file
  still overwrites its offsite copy.
- TrueNAS 25.10 runs the post-script only after a successful sync. A non-zero exit from either
  script fails the job. Dry runs also run both scripts.
- TrueNAS passes the provider credentials to the scripts as environment variables, so the scripts
  must never print their environment.
- This repo is public: no account names, bucket names or keys.

## Approaches

**Sync checks**

- *Pre/post scripts (picked):* no polling and no API key. Reuses the ZFS metrics path.
- *Poll the TrueNAS API from cron:* also sees error text, but is more code to maintain.

**Photo test**

- *From the Mac (picked):* also proves the keys exist somewhere other than the NAS.
- *On the NAS:* less setup, but can pass when recovery without the NAS is impossible.

## Sync checks

`scripts/truenas/cloudsync-hook.sh <start|success> <name>` writes a timestamp to the existing
node_exporter textfile directory, atomically, one file per event and provider:

- `truenas_cloudsync_last_start_timestamp{name}`
- `truenas_cloudsync_last_success_timestamp{name}`

Each task calls it from its Pre-script and Post-script fields, with `|| true` so that it can never
fail a backup. Names are `hetzner` and `aws`.

`prometheusrule-truenas-cloudsync.yaml` holds:

| Alert | Fires when | Severity |
| --- | --- | --- |
| `TrueNASCloudSyncOverdue` | no success for 36h | critical |
| `TrueNASCloudSyncMetricMissing` | no success metric for a provider, for 1h | warning |
| `OffsiteRestoreTestDue` | one hour on the 1st of each month | warning |

There is no separate "stuck" alert: a stuck run also stops successes, so Overdue covers it.
The reminder is a plain calendar alert. It does not know whether the test was done.

Merge the alerts only after both first full uploads finish and both hooks have reported.

## Photo restore test

`scripts/offsite-restore-test.sh`, run on the Mac:

1. Ask Immich for 10 random assets uploaded more than 2 days ago, so they should be offsite.
2. Download each original from both providers with `rclone`.
3. Compare each file's SHA-1 with the one Immich recorded at upload. This also catches damage that
   happened on the NAS before the sync.
4. Print pass, missing or mismatch per file and provider, and exit non-zero on any failure.
5. Open the folder in Finder, with one subfolder per provider, to look at the photos.

The restored photos go in a new temporary folder, which the script leaves for the user to delete.

Setup, done once by hand:

- `rclone` `crypt` remotes on the Mac, one per provider. Both tasks use TrueNAS encryption. These
  already exist and work. The rclone config has a password, which the script asks for once per run.
- An Immich API key with only `asset.read`, stored in the macOS Keychain.
- A config file outside the repo with the Immich URL, remote names and paths.
- The provider keys and any encryption password saved in the password manager.

Immich must be up to pick photos and supply hashes. For a real disaster, the runbook gives the plain
`rclone` commands, which need neither Immich nor the NAS.

## Docs

`docs/offsite-backups.md` covers setup, the monthly test and recovery without the NAS.
`docs/backup-recovery.md` loses its "no offsite copy" warning only for data the tasks really cover.

## Testing

- Hook: run both events against a temporary directory. Check the output, permissions, and that a
  bad directory cannot fail a task.
- Alerts: `promtool` unit tests for overdue, missing and the monthly reminder.
- Restore script: run against local `rclone` remotes with a good, a missing and a corrupted file.
  Then one real run by the user.

## Left to the builder

Script internals, config file format and alert wording.
