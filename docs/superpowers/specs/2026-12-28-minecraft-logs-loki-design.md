# Design: Minecraft server logs → Loki

Date: 2026-12-28

## Intent / why

The Minecraft server (modpack "CABIN 2.1.9") runs in a `screen` session on a VM
**outside** the k3s cluster, writing to log files on disk. Its logs are therefore
not collected by the in-cluster Alloy DaemonSet (which only tails k8s pod logs).
Get those logs into Loki so the server's history is searchable alongside the rest
of the estate, with lightweight alerting on crashes/errors.

## Goals

- `latest.log` (INFO+ console: player join/leave, chat, warnings, errors) searchable
  in Loki under `{job="syslog", host="minecraft", stream="latest"}`, 1y retention
  (the syslog default — low volume, cheap).
- `debug.log` (Log4j firehose) searchable under `{..., stream="debug"}` as a
  **separate, short-retention (14d), rate-limited** stream so it cannot starve
  Loki's shared tenant ingestion budget.
- `level` promoted to a label on the `latest` stream (bounded: TRACE/DEBUG/INFO/
  WARN/ERROR/FATAL). Multi-line Java stack traces re-joined so one exception = one
  Loki entry.
- Two Loki-ruler alerts (TrueNAS/Proxmox style, auto-routed to Discord): a crash/
  fatal detector and a sustained-ERROR-rate detector.

## Non-goals / anti-goals

- No RCON/metrics scraping, no player-count dashboards (deferred).
- No new **writable** Loki endpoint exposed on the LAN — ingestion stays one-way
  syslog TCP to the existing `alloy-syslog` listener.
- Do not touch the unrelated WIP `minecraft-discord-bot` app.
- Player names must NOT become labels (cardinality) — parse in LogQL at read time,
  same decision as the Technitium DNS stream.

## Constraints

- Public repo: no secrets, and no IPs/hostnames not already present. `10.2.169.83`
  (alloy-syslog) is already in the repo; nothing new added.
- Every change via branch → PR to `main`; Flux applies on merge.
- Loki's tenant-wide ingestion limit is shared — a chatty source must be rate-capped
  (precedent: the Technitium `stage.limit`).
- The versioned path (`CABIN 2.1.9`) changes on modpack upgrade; "literal path for
  now" was chosen, so the rsyslog config needs a manual bump on each upgrade.

## Approaches considered

- **A (chosen): rsyslog `imfile` on the VM → new `alloy-syslog` listener.** The 4th
  instance of a pattern already run for TrueNAS/Proxmox/Technitium. No new attack
  surface; cluster change is one PR; VM side is a drop-in rsyslog snippet.
- **B (rejected): Grafana Alloy agent on the VM → HTTP push to Loki.** Higher
  fidelity (native file tail, edge parsing), but requires exposing a writable Loki
  push endpoint to the LAN and running a managed agent on a screen-session box.

## How it's built

**Cluster (this PR):**

1. `alloy/helmrelease-syslog.yaml` — two new `extraPorts` (1517 `mc-latest`, 1518
   `mc-debug`) on the existing LB IP `10.2.169.83`, plus two `loki.source.syslog`
   blocks:
   - `:1517` → static labels `{job="syslog", host="minecraft", stream="latest"}`;
     a `loki.process` that re-joins multi-line stack traces (`stage.multiline`,
     firstline `^\[\d{2}:\d{2}:\d{2}\]`) and promotes `level` via regex
     (`\[[^]]*/(?P<level>TRACE|DEBUG|INFO|WARN|ERROR|FATAL)\]`).
   - `:1518` → static labels `{..., stream="debug"}`; `loki.process` with
     `stage.multiline` then `stage.limit` (rate cap, drop excess — mirrors
     Technitium). No `level` label (debug is mostly DEBUG; kept lean).
2. `loki/helmrelease.yaml` — one `retention_stream` rule: selector
   `{job="syslog", host="minecraft", stream="debug"}`, priority 5, period `336h`
   (14d). `latest` matches no rule → default 1y. Both well within `max_query_length`.
3. `loki/alerting-rules.yaml` — new `minecraft.yaml` data key (two alerts); update
   the header file-list and count.

**VM (manual, handed to the user — cannot be reached from the cluster):** an
rsyslog `imfile` snippet tailing both files and forwarding RFC5424/TCP to
`10.2.169.83:1517` and `:1518`. Documented in `docs/minecraft-log-forwarding.md`.

## Left to the builder / follow-ups

- Alert thresholds (`MinecraftHighErrorRate`) and the debug `stage.limit` rate are
  first guesses; tune once a baseline is seen (house habit).
- Confirm the exact log-line format against a real sample once logs flow; adjust the
  `level`/firstline regex if the modpack's Log4j layout differs.
- Death/advancement parsing and a Grafana dashboard deferred.
- On modpack upgrade, bump the path in the VM rsyslog config (chosen trade-off).
