# Backup & Recovery Runbook

This cluster is GitOps-managed (Flux). Most state is reconstructable from this
Git repo. This document covers the state that is **not** in Git and how to
recover it.

## What is backed up, and where

| State | Mechanism | Destination |
| --- | --- | --- |
| Desired state (manifests, HelmReleases) | Git | GitHub |
| App config PVCs (`*-config` in `media` + `home-assistant`, `n8n-data`) | VolSync (restic) | RustFS `volsync` bucket on NAS |
| etcd (cluster runtime state) | k3s `--etcd-s3` snapshots | RustFS `etcd-snapshots` bucket + local on each control node |
| Postgres (CNPG clusters, e.g. `tracearr-postgres`, `authentik-postgres`, `n8n-postgres`) | barman-cloud plugin (base backup + WAL archive, PITR) | RustFS `postgres-backups` bucket |
| Authentik signing key (`AUTHENTIK_SECRET_KEY`) | Git (SOPS) | `kubernetes/apps/authentik/secret.sops.yaml` |
| n8n credential-encryption key (`N8N_ENCRYPTION_KEY`) | Git (SOPS) | `kubernetes/apps/n8n/secret.sops.yaml` |
| MariaDB (mariadb-operator) | native `Backup` CR (nightly `mariadb-dump` → S3) | RustFS `mariadb-backups` bucket |
| Longhorn volumes (block-level) | `daily-backup` RecurringJob, 04:00, `default` group | RustFS `longhorn-backups` bucket |
| Technitium primary (zones, settings) | `technitium-backup` CronJob, 06:30, settings-backup API → restic | RustFS `technitium-backups` bucket |
| Media / downloads / other NFS exports | TrueNAS-side ZFS snapshots — **not managed by this cluster** | NAS `mainPool` |
| SOPS age key | **Manual / offline** | Password manager + offline copy |

RustFS (S3-compatible object storage) runs on the TrueNAS at
`10.2.40.10:30292`, intentionally independent of the cluster it protects.

> ⚠️ **Every tier above lands on the same TrueNAS box.** etcd, VolSync/restic,
> CNPG barman, MariaDB dumps, Longhorn backups, Loki and Thanos all target
> `10.2.40.10`. Losing that host — or a ransomware event reaching it — takes out
> every tier simultaneously. There is currently no offsite copy and no
> append-only credential. The 2026-08-06 NAS outage demonstrated the correlated
> failure: all 7 Postgres clusters lost a night of backups at once.
>
> Update: TrueNAS now copies some data to Hetzner and AWS S3 every day. See
> [offsite-backups.md](offsite-backups.md). A tier above is only covered if its dataset is in
> those tasks.

### Two layers protect Longhorn volumes, and they are not the same thing

Longhorn's RecurringJob takes **block-level** volume backups of everything in the
`default` recurring-job group. VolSync takes **file-level** restic backups of
specific PVCs. Most app config PVCs have both; they are complementary, not
redundant:

- Longhorn backups restore a whole volume quickly, but only to a Longhorn cluster.
- Restic backups are portable, deduplicated, browsable, and restorable file-by-file
  onto any storage class — which is what the per-app restore procedures below use.

### Deliberately NOT backed up

Verified by inspecting contents rather than inferred from a PVC list. Do not
"fix" these by adding a `ReplicationSource` without re-checking:

| PVC | Why not |
| --- | --- |
| `paperless/paperless-data` (77M) | Search index, classifier model, and logs. All regenerable: `document_index reindex` + `document_create_classifier`. Documents live on NFS, metadata in CNPG Postgres. |
| `audiobookshelf/audiobookshelf-metadata` (60K) | Covers/streams/cache only. The actual database is `absdatabase.sqlite` in `audiobookshelf-config`, which **is** backed up by VolSync. |
| `volsync-src-*-cache` (14 PVCs) | VolSync's own restic scratch caches. The data they accelerate already lives in the restic repository. Excluded from `LonghornVolumeNeverBackedUp` for this reason. |
| `*-redis`, `immich-model-cache` | Caches, rebuilt on start. |
| `monitoring/*` (Prometheus, Thanos, Loki, Alertmanager) | Prometheus keeps 2d locally; long-term history is already in RustFS via Thanos/Loki object storage. |
| CNPG `*-postgres-N` PVCs | Covered by barman base backups + WAL archiving, which is restorable to a point in time. Backing up the raw volume would be strictly worse. |

## Critical secrets (the things that make recovery possible)

1. **SOPS age private key** — `~/.config/sops/age/keys.txt`
   (pubkey `age1wcyzl9vjwakzxtxzw2qupn5332q7kpe8j4zyz434dcx2frqwd58qeutllz`).
   Without it, every `*.sops.yaml` in Git is permanently undecryptable.
   **Store it in the password manager and keep one offline copy.**
2. **Restic repository password(s)** — in the VolSync secret
   (`kubernetes/apps/media/backup/s3-secret.sops.yaml`). Without it the restic
   repos cannot be opened even with RustFS access. Store in the password
   manager.
3. **RustFS access/secret keys** — used by both VolSync and k3s etcd-s3.
4. **`k3s_token`** — must live in the ansible-vaulted secrets file, never
   committed in plaintext.

> ⚠️ On each control node, `/etc/rancher/k3s/config.yaml` holds items 3 and 4
> **in plaintext**. It must be `0600 root:root`; the default umask makes it
> `0644`, which exposes both to any local user. Check with
> `ls -l /etc/rancher/k3s/config.yaml` on 10.2.169.30/31/32 and see
> [`secrets-encryption.md`](secrets-encryption.md) for what does — and does not —
> protect secrets at rest today.

## Restore: a single app config PVC (VolSync)

1. Suspend the app's HelmRelease and scale the deployment to 0 so nothing holds
   the PVC.
2. Create a `ReplicationDestination` in `media` with `copyMethod: Direct`
   pointing at the same restic secret, e.g.:

   ```yaml
   apiVersion: volsync.backube/v1alpha1
   kind: ReplicationDestination
   metadata:
     name: seerr-config-restore
     namespace: media
   spec:
     trigger:
       manual: restore-once
     restic:
       repository: seerr-restic-secret
       copyMethod: Direct
       destinationPVC: seerr-config   # restore in place, or a scratch PVC
       cacheCapacity: 1Gi
       moverSecurityContext:
         runAsUser: 1000
         runAsGroup: 1000
         fsGroup: 1000
   ```

3. Wait for the mover job to complete (`kubectl get replicationdestination -n media`).
4. Remove the `ReplicationDestination`, scale the app back up, resume the HR.

## Restore: Home Assistant config (VolSync)

Home Assistant lives in its **own `home-assistant` namespace** and follows the same
VolSync `ReplicationDestination` procedure as above, with three deltas:

- namespace `home-assistant`, repository secret `home-assistant-restic-secret`,
  `destinationPVC: home-assistant-config`;
- the mover must run as the image's user — **`runAsUser`/`runAsGroup`/`fsGroup:
  65534`** (not `1000`);
- suspend the HelmRelease first (`flux suspend hr home-assistant -n
  home-assistant`) so nothing holds the PVC, then resume afterwards.

```yaml
apiVersion: volsync.backube/v1alpha1
kind: ReplicationDestination
metadata:
  name: home-assistant-config-restore
  namespace: home-assistant
spec:
  trigger:
    manual: restore-once
  restic:
    repository: home-assistant-restic-secret
    copyMethod: Direct
    destinationPVC: home-assistant-config   # restore in place, or a scratch PVC
    cacheCapacity: 2Gi
    moverSecurityContext:
      runAsUser: 65534
      runAsGroup: 65534
      fsGroup: 65534
```

> This restores an existing in-cluster config from backup. **Migrating a fresh HA
> install from HAOS** is a separate one-time procedure — see
> [home-assistant-migration.md](home-assistant-migration.md).

## etcd snapshots: where they go

k3s auto-snapshots etcd twice daily on each control node. Snapshots are written
locally (`/var/lib/rancher/k3s/server/db/snapshots/`) **and** uploaded to RustFS
(`s3://etcd-snapshots`).

The offsite config currently lives in `/etc/rancher/k3s/config.yaml` on each
control node (holds the RustFS keys — **must be `0600`**, see the warning under
"Critical secrets" above; it was found `0644` on all three nodes on 2026-08-09),
applied directly + `systemctl restart k3s` — not via Ansible, because re-running
the server play re-invokes `k3s-init` (unsafe on a live cluster). The Ansible `etcd_s3_enabled` toggle in
`group_vars/all.yml` stays `false` until the RustFS creds are ansible-vaulted;
once vaulted, flip it to `true` so Ansible is the source of truth again. The
relevant config.yaml keys:

```yaml
etcd-s3: true
etcd-s3-endpoint: "10.2.40.10:30292"
etcd-s3-bucket: "etcd-snapshots"
etcd-s3-access-key: "<key>"
etcd-s3-secret-key: "<secret>"
etcd-s3-insecure: true            # http endpoint
etcd-snapshot-retention: 14
```

## Restore: etcd (cluster-level disaster)

On a control node, with the cluster stopped:

```bash
k3s server \
  --cluster-reset \
  --cluster-reset-restore-path=<snapshot> \
  --etcd-s3 \
  --etcd-s3-endpoint=10.2.40.10:30292 \
  --etcd-s3-bucket=etcd-snapshots \
  --etcd-s3-access-key=<key> \
  --etcd-s3-secret-key=<secret> \
  --etcd-s3-insecure
```

Then restart k3s on that node and rejoin the other servers. See the k3s docs on
cluster reset for the multi-server rejoin sequence.

## Restore: CNPG Postgres (point-in-time)

Postgres runs under the **CloudNativePG** operator (`cnpg-system`), one cluster
per app (e.g. `tracearr-postgres` in `media`). Backups go to RustFS
`s3://postgres-backups/` via the **barman-cloud plugin** (base backups +
continuous WAL archiving = PITR). The `ObjectStore`, plugin wiring, and a daily
`ScheduledBackup` live alongside each app (e.g. `kubernetes/apps/media/tracearr/`).

To restore, bootstrap a **new** Cluster that recovers from the ObjectStore — do
not restore in place. Outline:

```yaml
spec:
  bootstrap:
    recovery:
      source: tracearr-postgres
      # recoveryTarget:           # optional PITR target
      #   targetTime: "2026-06-24 00:00:00+00"
  externalClusters:
    - name: tracearr-postgres
      plugin:
        name: barman-cloud.cloudnative-pg.io
        parameters:
          barmanObjectName: tracearr-postgres-store
```

Then repoint the app at the new cluster's `-rw` service / `-app` secret. See the
CloudNativePG recovery docs for the full bootstrap-from-objectstore flow.

> **Token caveat:** a snapshot can only be restored with the **server token that
> was in effect when it was taken**. Snapshots predating a token rotation need
> the old token; keep retired tokens in the password manager until their
> snapshots age out.

### Idle clusters and the "WAL ends before end of online backup" trap

A base backup is only restorable once the WAL segment holding its **end LSN** has
been archived. Every cluster here sets `backup.target: primary` for that reason,
and the reason is not obvious.

CNPG's default is `prefer-standby`, which runs the base backup on a replica. A
standby cannot write WAL, so such a backup emits **no WAL records at all** —
`pg_backup_stop` merely reports the current insert LSN, which sits inside the
primary's still-open segment. That segment gets archived when it fills or when a
switch is forced, and `archive_timeout` (5min, a CNPG default) deliberately
*skips* its forced switch if nothing has been written since the last one —
otherwise an idle server would archive an endless run of empty 16 MB files.

On a cluster with real write traffic the segment rolls over within minutes and
nobody notices. On an **idle** cluster it never rolls over, so the newest backup
is permanently unrestorable while its `Backup` CR still reads `completed`.
Recovery fails at bootstrap with:

```text
FATAL: WAL ends before end of online backup
HINT:  All WAL generated while online backup was taken must be available at recovery.
```

`backup.target: primary` fixes it at the source: on the primary the backup writes
its own WAL (`pg_backup_start` forces a checkpoint, `pg_backup_stop` writes the
backup-end record), so `archive_timeout` always has something to flush.

Diagnosing it — the tell is `last_archived_wal` sitting exactly one segment behind
`pg_current_wal_lsn()` with an archive time hours or days old, and **no** stuck
`.ready` files (the archiver is healthy; there is genuinely nothing to archive):

```sh
kubectl -n <ns> exec <primary-pod> -c postgres -- psql -U postgres -Atx -c \
  "SELECT pg_walfile_name(pg_current_wal_lsn()), last_archived_wal, last_archived_time,
          failed_count, last_failed_wal FROM pg_stat_archiver"
```

To rescue an already-taken backup, generate one WAL record and force the switch
on the **primary**. `pg_switch_wal()` alone is a no-op on a segment with no
activity, hence the `CHECKPOINT` first:

```sh
kubectl -n <ns> exec <primary-pod> -c postgres -- psql -U postgres -Atc \
  "CHECKPOINT; SELECT pg_switch_wal();"
```

Confirm the segment landed in the object store before trusting the backup:

```sh
kubectl -n <ns> exec <primary-pod> -c postgres -- env \
  AWS_ACCESS_KEY_ID=... AWS_SECRET_ACCESS_KEY=... \
  barman-cloud-wal-restore --endpoint-url http://10.2.40.10:30292 \
  s3://postgres-backups/ <server-name> <wal-segment> /controller/tmp/probe
```

## Restore: Authentik

Authentik's source of truth is its **CNPG Postgres** cluster (`authentik-postgres`
in the `authentik` namespace) — restore it exactly like any other CNPG cluster
(see [Restore: CNPG Postgres](#restore-cnpg-postgres-point-in-time)): bootstrap a
**new** Cluster that recovers from the `authentik-postgres-store` ObjectStore, then
let the HelmRelease repoint at the new `-rw` service (it reads the DB password from
the regenerated `authentik-postgres-app` secret automatically).

Two authentik-specific points:

- **The `AUTHENTIK_SECRET_KEY` must match the era of the database you restore.** It
  signs sessions and tokens; with a different key a restored DB still loads, but
  every session and signed link is invalidated (users must re-login). The key lives
  in Git (`kubernetes/apps/authentik/secret.sops.yaml`), so it is recovered with the
  repo + age key — just don't rotate it independently of a restore.
- Redis holds no durable state (cache / Celery broker only) and is **not** backed
  up; it rebuilds itself on restart.

> Migrating a fresh Authentik install **from an existing deployment** is a separate
> one-time procedure — see [authentik-migration.md](authentik-migration.md).

## Restore: n8n

n8n keeps its real state in **two** places, so a full restore is two steps:

1. **Postgres (`n8n-postgres` in the `n8n` namespace)** holds all workflows,
   credentials (encrypted), executions, and settings. Restore it exactly like any
   other CNPG cluster (see [Restore: CNPG Postgres](#restore-cnpg-postgres-point-in-time)):
   bootstrap a **new** Cluster that recovers from the `n8n-postgres-store`
   ObjectStore, then let the HelmRelease repoint at the new `-rw` service (it reads
   the DB password from the regenerated `n8n-postgres-app` secret automatically).
2. **The `n8n-data` PVC** (`/home/node/.n8n` — execution binary-data files +
   local state) follows the standard VolSync `ReplicationDestination` procedure
   (see [Restore: a single app config PVC](#restore-a-single-app-config-pvc-volsync)),
   with namespace `n8n`, repository secret `n8n-restic-secret`,
   `destinationPVC: n8n-data`, and the mover running as **`runAsUser`/`runAsGroup`/`fsGroup:
   1000`** (the n8n `node` user). Suspend the HelmRelease first so nothing holds the PVC.

One n8n-specific point:

- **The `N8N_ENCRYPTION_KEY` must match the era of the database you restore.** It
  encrypts every stored credential; with a different key the restored DB loads but
  all saved credentials become undecryptable (workflows that use them break). The key
  lives in Git (`kubernetes/apps/n8n/secret.sops.yaml`), so it is recovered with the
  repo + age key — just don't rotate it independently of a restore. (It is supplied
  via env, **not** the auto-generated `.n8n/config` on the PVC, so the DB and the key
  are the only things that must line up.)

## Restore: MariaDB (mariadb-operator)

MariaDB runs under the **mariadb-operator** (`mariadb-system`), one instance per
app — currently just `uptime-kuma-mariadb` in the `uptime-kuma` namespace. A
scheduled `Backup` CR (`kubernetes/apps/uptime-kuma/backup.yaml`) runs
`mariadb-dump` nightly (`0 2 * * *` UTC, gzip, 14-day retention) and ships the
dump to RustFS `s3://mariadb-backups/uptime-kuma/`. The S3 credentials are the
`mariadb-rustfs-creds` secret (keys `access-key-id` / `secret-access-key`).

Unlike CNPG, this is logical dump/restore, **not** PITR — you recover to the most
recent (or a chosen) nightly dump, not to an arbitrary point in time. The
operator restores **into the live `MariaDB` instance**; it does not create one,
and the target database is overwritten, so quiesce the app first.

1. Scale the app to 0 so nothing writes during the restore (Uptime Kuma is a
   single Deployment):

   ```bash
   kubectl scale deploy/uptime-kuma -n uptime-kuma --replicas=0
   ```

2. Apply a `Restore` CR in the `uptime-kuma` namespace pointing at the same S3
   location. `targetRecoveryTime` is optional — the operator picks the newest
   backup at or before it; omit it to get the latest dump:

   ```yaml
   apiVersion: k8s.mariadb.com/v1alpha1
   kind: Restore
   metadata:
     name: uptime-kuma-mariadb-restore
     namespace: uptime-kuma
   spec:
     mariaDbRef:
       name: uptime-kuma-mariadb
     # targetRecoveryTime: "2026-06-24T02:00:00Z"   # optional
     s3:
       bucket: mariadb-backups
       prefix: uptime-kuma
       endpoint: 10.2.40.10:30292
       region: us-east-1
       accessKeyIdSecretKeyRef:
         name: mariadb-rustfs-creds
         key: access-key-id
       secretAccessKeySecretKeyRef:
         name: mariadb-rustfs-creds
         key: secret-access-key
       tls:
         enabled: false
     stagingStorage:
       persistentVolumeClaim:
         storageClassName: local-path
         resources:
           requests:
             storage: 2Gi
         accessModes:
           - ReadWriteOnce
   ```

3. Watch the restore job to completion:

   ```bash
   kubectl get restore -n uptime-kuma -w
   kubectl logs -n uptime-kuma job/uptime-kuma-mariadb-restore
   ```

4. Scale the app back up and confirm it reconnects:

   ```bash
   kubectl scale deploy/uptime-kuma -n uptime-kuma --replicas=1
   ```

5. Delete the `Restore` object once it has completed — it is one-shot (leaving it
   is harmless, but tidy to remove).

**Full-rebuild order:** the `MariaDB` instance must exist and be `Ready` before
the `Restore` runs. On a from-scratch recovery, let Flux bring up
`uptime-kuma-mariadb` first, then apply the `Restore`, then let the app start.

## Rotate the k3s cluster token

The cluster token encrypts etcd bootstrap data and authorises node joins. Rotate
it if it leaks (e.g. was committed in plaintext). **Do not** just change
`k3s_token` and re-run the playbook — the server role re-invokes `k3s-init`,
which is unsafe on a live cluster. Use k3s's built-in rotation and roll it
node-by-node:

1. **Save both tokens** (old + new) to the password manager. Existing snapshots
   need the old one.
2. On one server: `sudo k3s token rotate --token <old> --new-token <new>`.
   This re-encrypts the bootstrap data; nodes keep running on the old key until
   restarted.
3. **Servers** read their token from `/var/lib/rancher/k3s/server/token` (the
   persistent `k3s.service` has no `--token`). For each server, one at a time,
   replace the token line **in place** and restart:
   ```bash
   sudo sed -i 's|^token: .*|token: "<new>"|' /etc/rancher/k3s/config.yaml
   sudo chmod 0600 /etc/rancher/k3s/config.yaml   # see the warning below
   sudo systemctl restart k3s
   ```
   > ⚠️ **Edit in place — do not `tee` the whole file.** `config.yaml` also holds
   > `etcd-s3-*` (the offsite snapshot destination and its credentials) and
   > `etcd-expose-metrics`. Overwriting the file with just a `token:` line
   > silently disables etcd S3 snapshots and etcd scraping on that node, and
   > nothing alerts on the *config* — you would find out at restore time.
   >
   > ⚠️ **`chmod 0600` matters.** `tee`/`sed` leave the file world-readable
   > (`0644`) under the default umask, and it contains the cluster join token
   > *and* the RustFS access/secret keys in plaintext. Any local user on a
   > control node can then read both. k3s reads the file as root, so `0600` is
   > fine.
   Verify `EtcdIsVoter=True` + `Ready=True` before moving on
   (`kubectl get node <name> -o jsonpath='{.status.conditions[*].type}'`).
   Do the rotate node last.
4. **Agents** have `--token` hardcoded in `/etc/systemd/system/k3s-node.service`
   (the agent unit is `k3s-node`, not `k3s`). Get the authoritative new token
   from a server (`sudo cat /var/lib/rancher/k3s/server/node-token`), then on
   each worker edit that `--token` value (keep the trailing backslash),
   `systemctl daemon-reload && systemctl restart k3s-node`.
5. Take a fresh snapshot keyed to the new token:
   `sudo k3s etcd-snapshot save --name post-token-rotation`.
6. Update `k3s_token` in the Ansible inventory (ansible-vaulted) so future
   playbook runs use the new token; never commit it in plaintext.

## Full disaster recovery (rebuild from scratch)

1. **Restore the age key** to `~/.config/sops/age/keys.txt` from the password
   manager.
2. Re-provision nodes and install k3s via the Ansible playbook
   (`ansible/`). Restore etcd from the RustFS snapshot if preserving cluster
   identity, or start fresh.
3. **`flux bootstrap`** against this Git repo — Flux reconciles all
   infrastructure and apps, decrypting secrets with the restored age key.
4. VolSync ReplicationSources come up; restore each `*-config` PVC from RustFS
   via the per-app `ReplicationDestination` procedure above before/while the
   apps start.

## Verifying backups are healthy

**This is now alerted, not just checkable.**
`kubernetes/apps/monitoring/kube-prometheus-stack/prometheusrule-backups.yaml`
covers every tier with the same question — *how long since the last success?* —
because the failure that actually happens is a backup that quietly stops running,
not one that loudly fails. Thresholds are 26h (schedule + one missed run + slack).

| Alert | Tier |
| --- | --- |
| `VolSyncOutOfSync`, `VolSyncNoRecentSync`, `VolSyncMissedIntervals` | VolSync/restic |
| `CNPGBackupStale` | CNPG base backups (never ran) |
| `CNPGBackupFailed` (in `prometheusrule-postgres.yaml`) | CNPG base backups (ran and failed) |
| `BackupCronJobStale`, `BackupCronJobSuspended` | MariaDB dump + Longhorn RecurringJob |
| `EtcdSnapshotS3Stale`, `EtcdSnapshotLocalStale`, `EtcdSnapshotNotReady` | etcd snapshots |
| `LonghornVolumeNeverBackedUp` | Longhorn coverage |
| `*MetricsMissing` (one per tier) | the collector itself |
| `RestoreVerificationFailed`, `*RestoreVerificationStale` | whether any of it restores — see [Restore drill](#restore-drill) |

Each group has an `absent()` guard, because a collector that stops reporting is
indistinguishable from "everything is fine" — which is precisely how the
2026-08-06 outage went unnoticed.

Note the split: everything above the last row answers *did a backup run?*. Only
the last row answers *would it come back?*, and a backup can pass every other
check while being unrestorable — a rotated repository password, lost pack files,
or a mover that dutifully backed up an empty mount every night.

### Manual spot-checks

- `kubectl get replicationsource -A` → `LAST SYNC` recent for every source.
  Normal `DURATION` is **15–45s**; the 8–13h durations seen on 2026-08-06 were
  restic hanging on a dead S3 endpoint during the NAS outage, not real work.
- `kubectl get scheduledbackup -A` → recent for every CNPG cluster.
- `kubectl get backups.postgresql.cnpg.io -A` → note the **fully-qualified**
  form. A bare `kubectl get backup` resolves to `backups.k8s.mariadb.com`
  (mariadb-operator wins the short name; Longhorn also registers `Backup`) and
  returns a misleading `NotFound`.
- `kubectl get etcdsnapshotfiles.k3s.cattle.io` → entries with `s3://` locations,
  newest under 12h old on each control node.
- `kubectl get cronjob -A` → recent `LAST SCHEDULE` for `uptime-kuma-mariadb`
  and `longhorn-system/daily-backup`.

### Forcing a one-off backup

CNPG `ScheduledBackup` has **no retry** — a failed run waits for the next cron
slot, up to 24h later. To force one immediately:

```bash
kubectl -n <ns> create -f - <<'YAML'
apiVersion: postgresql.cnpg.io/v1
kind: Backup
metadata:
  name: <cluster>-manual-<yyyymmdd>
spec:
  cluster:
    name: <cluster>
  method: plugin
  pluginConfiguration:
    name: barman-cloud.cloudnative-pg.io
YAML
```

Use an explicit `name` (not `generateName`) so re-running is idempotent, and omit
`backupOwnerReference: self` — that belongs to the ScheduledBackup, not a one-off.

### Restore drill

**Automated.** `kubernetes/apps/backup-verify/` restores backups on a schedule
and fails loudly when one will not come back. Every alert above answers *did a
backup run?*; these answer *would it restore?*, which is a different question
and the only one that matters on the day it matters.

| CronJob | Schedule | What it proves |
| --- | --- | --- |
| `volsync-restore-verify` | Sun 09:00 UTC | Every restic repository opens with its password, passes `restic check`, and its newest snapshot reads back blob for blob |
| `postgres-restore-verify` | Sun 10:00 UTC | Every CNPG cluster bootstraps from `s3://postgres-backups/` into a throwaway Cluster, replays WAL, promotes, and answers a query |

Both **discover** their targets (`kubectl get replicationsources -A`,
`kubectl get clusters -A`) rather than carrying a list of apps, so a new app is
covered automatically. The restic job's credential access is enumerated by name
in `rbac.yaml` — adding an app means adding its secret there, and forgetting to
fails the job with a forbidden error rather than silently narrowing coverage.

Alerts live in `prometheusrule-restore-verify.yaml`: `RestoreVerificationFailed`
(a backup did not restore), `VolSyncRestoreVerificationStale` and `PostgresRestoreVerificationStale` (10d
each), plus suspended / deleted / leftover-PVC guards.

Both run weekly. The Postgres sweep was monthly to begin with and that was too
slow twice over: a database could be unrestorable for a month before anyone
knew, and Loki kept only 720h of logs at the time, so a monthly run's own
evidence expired just as the next one replaced it — leaving the dashboard unable
to show the last sweep. Loki's pod-log retention is now 180d, so the evidence
would survive a monthly cadence; the first reason still stands, so the sweep
stays weekly. Weekly costs ~14 minutes of cluster time.

Two properties worth knowing:

- **Neither job can write to a backup target.** The restic job runs only
  `snapshots`, `check`, `stats` and `dump` — never `prune`, `forget` or
  `migrate`. The Postgres job's scratch Clusters declare no `.spec.plugins`, so
  no WAL archiver is attached, and they are named `verify-<source>` so that even
  a misconfiguration would write to a different barman server prefix than the
  source. `backup-verify`'s ObjectStore deliberately has **no**
  `retentionPolicy`.
- **A manual run counts as a run.** `kubectl create job --from=cronjob/...` sets
  a controlling `ownerReference` back to the CronJob, so the controller adopts
  the Job and advances `lastSuccessfulTime`. Triggering a drill by hand both
  proves the mechanism and resets the staleness clock.

Grafana **Backups / Restore Verification** (`uid: backup-verify`) shows the
schedule from kube-state-metrics and the per-target detail — bytes, files,
tables, rows — parsed out of the jobs' own `RESULT` log lines in Loki. Note the
Loki panels are pinned to an 8d window. That started as a workaround — Loki used
to reject any range over 30d1h and keep only 720h, and the dashboard's original
45d default put every Loki panel over that limit at once — but the ceilings have
since been raised (`max_query_length` 366d, pod-log retention 180d). The pins
stay because two of each weekly sweep is the right amount to look at; widening
the picker is now safe.

To run one on demand:

```bash
kubectl -n backup-verify create job --from=cronjob/volsync-restore-verify \
  volsync-verify-manual-$(date +%Y%m%d)
kubectl -n backup-verify logs -f job/volsync-verify-manual-$(date +%Y%m%d)
```

Both print a per-target line, so the log is the drill record: repository, snapshot
ID, restore size, and `OK` or the stage that failed.

### Still manual

The **MariaDB** dumps (`uptime-kuma`) and the **etcd** snapshots are not covered
by the jobs above — restoring either means standing up a database or a control
plane, which is a bigger intervention than a scratch namespace. `mariadb-dump`
output can be spot-checked by pulling the newest object from
`s3://mariadb-backups/uptime-kuma/` and reading its header; etcd snapshot
integrity is asserted by k3s itself and surfaced as `EtcdSnapshotNotReady`.
