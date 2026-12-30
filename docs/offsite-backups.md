# Offsite backups

TrueNAS copies data to a Hetzner Storage Box and to AWS S3 once a day, using two encrypted Cloud
Sync tasks in Copy mode. This page covers the alerts, the monthly photo test, and getting photos
back without the NAS.

## What this protects against

| Event | Offsite copy |
| --- | --- |
| NAS lost, or files deleted on it | Safe. Copy mode never deletes offsite files. |
| File changed or encrypted on the NAS | **Overwritten** at the next sync, unless the provider keeps old versions. |
| Immich database lost (albums, people, accounts) | Only safe if the RustFS dataset is in the tasks too. |

> ⚠️ **Keep these in the password manager, not only on the NAS:** the login for both providers, and
> each task's encryption password and salt. The offsite copies cannot be read without them.

## Sync alerts: setup

1. Copy `scripts/truenas/cloudsync-hook.sh` to `/mnt/mainPool/scripts/` and `chmod +x` it.
2. Edit each task under **Data Protection → Cloud Sync Tasks** and set its scripts, using `hetzner`
   or `aws` as the name:

   ```sh
   # Pre-script
   /mnt/mainPool/scripts/cloudsync-hook.sh start hetzner || true
   # Post-script
   /mnt/mainPool/scripts/cloudsync-hook.sh success hetzner || true
   ```

3. Run both tasks. When they finish, `truenas_cloudsync_last_success_timestamp` should show both
   names in Grafana.

A dry run also counts as a success, because TrueNAS runs the post-script for it too.

| Alert | Meaning |
| --- | --- |
| `TrueNASCloudSyncOverdue` | No successful sync for 36 hours. Read the task's log in TrueNAS. |
| `TrueNASCloudSyncMetricMissing` | A provider has no data. Check its post-script and node_exporter. |
| `OffsiteRestoreTestDue` | Reminder on the 1st to run the test below. |

## Monthly photo test

One-time setup on the Mac:

1. In Immich, create an API key with only the `asset.read` permission. Save it to the Keychain; this
   asks for the key:

   ```sh
   security add-generic-password -a "$USER" -s immich-restore-test -w
   ```

2. Create `~/.config/offsite-restore-test.conf`. Each remote is the **crypt** remote plus the folder
   that holds Immich's `library/` and `upload/` folders:

   ```sh
   IMMICH_URL="https://immich.example.com"
   HETZNER_REMOTE="hetzner-crypt:path/to/immich-data"
   AWS_REMOTE="aws-crypt:path/to/immich-data"
   ```

   `rclone lsd <remote>` should list those folders.

Then each month:

```sh
scripts/offsite-restore-test.sh        # or pass a number of photos, default 10
```

It downloads random photos and videos that are more than 2 days old from both providers, compares
them with the hash Immich recorded at upload, and opens the folder. Look through the photos, then
delete the folder.

| Result | Meaning |
| --- | --- |
| `ok` | Restored, and identical to the original upload. |
| `MISSING` | Not in the offsite copy. Check the remote path first, then the sync task. |
| `MISMATCH` | Restored but different. Compare it with the file on the NAS before the next sync. |
| `FAILED` | rclone could not finish. The error is printed above it. |
| `UNKNOWN` | Not downloaded because rclone failed. It may still be there. |

## Restoring without the NAS

This needs only the Mac, the provider login and the encryption password.

```sh
rclone lsd hetzner-crypt:path/to/immich-data
rclone copy --progress hetzner-crypt:path/to/immich-data/library ~/restored-photos
```

On a new machine, recreate the remotes with `rclone config`: one for the provider, then a `crypt`
remote on top with the task's encryption password and salt. File name encryption must match the
task's setting.
