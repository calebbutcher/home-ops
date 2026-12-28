# Minecraft server logs → Loki

The Minecraft server (modpack **CABIN**) runs in a `screen` session on a VM
**outside** the k3s cluster, writing log files to disk. The in-cluster Alloy only
tails k8s pod logs, so the VM ships its logs to Loki over syslog, the same way
TrueNAS and the Proxmox nodes do.

- **Transport:** rsyslog `imfile` on the VM → `alloy-syslog` (MetalLB `10.2.169.83`),
  RFC5424 over TCP.
- **latest.log** → port **1517** → `{job="syslog", host="minecraft", stream="latest"}`
  (1y retention, `level` label).
- **debug.log** → port **1518** → `{job="syslog", host="minecraft", stream="debug"}`
  (14d retention, rate-limited — the Log4j firehose).

The cluster side lives in `kubernetes/apps/monitoring/alloy/helmrelease-syslog.yaml`
(listeners), `.../loki/helmrelease.yaml` (debug retention), and
`.../loki/alerting-rules.yaml` (`minecraft.yaml` alerts).

## VM setup (one-time, run on the Minecraft VM)

Most Linux distros already run rsyslog with the `imfile` module available.

1. Create `/etc/rsyslog.d/40-minecraft.conf`:

   ```rsyslog
   # Ship the Minecraft server logs to the cluster's alloy-syslog receiver.
   module(load="imfile")

   # latest.log — INFO+ console (players, chat, warnings, errors).
   input(type="imfile"
         File="/minecraft/cabin/CABIN 2.1.9/logs/latest.log"
         Tag="mc-latest"
         Severity="info"
         Facility="local6"
         ruleset="mc_latest")

   # debug.log — Log4j firehose (DEBUG + full stack traces).
   input(type="imfile"
         File="/minecraft/cabin/CABIN 2.1.9/logs/debug.log"
         Tag="mc-debug"
         Severity="info"
         Facility="local6"
         ruleset="mc_debug")

   ruleset(name="mc_latest") {
     action(type="omfwd" target="10.2.169.83" port="1517" protocol="tcp"
            template="RSYSLOG_SyslogProtocol23Format")
   }
   ruleset(name="mc_debug") {
     action(type="omfwd" target="10.2.169.83" port="1518" protocol="tcp"
            template="RSYSLOG_SyslogProtocol23Format")
   }
   ```

   `RSYSLOG_SyslogProtocol23Format` emits RFC5424, which is what the Alloy listeners
   expect. The quoted `File=` paths handle the spaces in the modpack directory name.

2. Validate and restart:

   ```bash
   sudo rsyslogd -N1                 # config syntax check
   sudo systemctl restart rsyslog
   ```

3. **Let rsyslog read the log files (this is the part that bites).** `imfile`
   logs `error accessing file ... Permission denied` and ships nothing — while
   `logger`/`nc` tests still land in Loki, because they never touch the files (a
   misleading "it works" signal). There are two independent gates:

   - **AppArmor (the real blocker on Ubuntu).** `rsyslogd` runs under a
     path-based AppArmor profile that denies reads outside its allowed paths
     regardless of Unix permissions. Confirm with
     `sudo journalctl -k | grep -iE 'apparmor.*DENIED.*rsyslog'` (look for
     `operation="open" ... name="/minecraft/..."`), then grant the tree:

     ```bash
     # the stock profile includes this local override file:
     printf '/minecraft/ r,\n/minecraft/** r,\n' | sudo tee /etc/apparmor.d/local/usr.sbin.rsyslogd
     sudo apparmor_parser -r /etc/apparmor.d/usr.sbin.rsyslogd
     sudo systemctl restart rsyslog
     ```

   - **Unix permissions.** `imfile` runs as the unprivileged `syslog` user, so
     the files must be readable (they're `-rw-rw-r--`, i.e. world-readable) and
     every parent directory must be traversable by `syslog`:

     ```bash
     sudo chmod o+x /minecraft /minecraft/cabin "/minecraft/cabin/CABIN 2.1.9" \
                    "/minecraft/cabin/CABIN 2.1.9/logs"
     ```

   Verify both are clear after restart:

   ```bash
   sudo journalctl -u rsyslog -n 20 --no-pager | grep -i imfile || echo "no imfile errors"
   sudo journalctl -k --no-pager | grep -iE 'apparmor.*DENIED.*rsyslog' | tail -3
   ```

## Verify

In Grafana → Explore (Loki datasource):

```logql
{job="syslog", host="minecraft"}                        # anything arriving at all
{job="syslog", host="minecraft", stream="latest"}       # the console log
{job="syslog", host="minecraft", stream="debug"}        # the firehose
{job="syslog", host="minecraft", stream="latest", level="ERROR"}
```

If nothing appears: confirm the VM can reach `10.2.169.83:1517/1518`
(`nc -vz 10.2.169.83 1517`), and check `loki_source_syslog_*` on the `alloy-syslog`
pod. If lines land but the `level` label is empty, the modpack's Log4j layout differs
from `[Server thread/INFO]` — adjust the `stage.regex` in the Alloy config.

## ⚠️ On modpack upgrade

The log path contains the modpack version (`CABIN 2.1.9`). We chose the **literal
path** for now, so when the pack updates (e.g. to `CABIN 2.2.0`) **ingestion stops
silently** until you update the two `File=` lines above and restart rsyslog. (To make
this automatic later: point `imfile` at a stable `current` symlink, or use a
`/minecraft/cabin/*/logs/latest.log` wildcard and prune old version dirs.)
