# Minecraft Logs → Loki Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ship the Minecraft server's `latest.log` and `debug.log` (on an out-of-cluster VM) into Loki via the existing `alloy-syslog` receiver, with retention tiering and crash/error alerts.

**Architecture:** rsyslog `imfile` on the VM forwards each file RFC5424/TCP to two new `alloy-syslog` listeners (ports 1517/1518 on LB `10.2.169.83`). Alloy applies multiline re-join + `level` labeling (latest) and multiline + rate-limit (debug), then pushes to `loki-gateway`. Loki demotes the debug stream to 14d; LogQL ruler alerts fire to Discord.

**Tech Stack:** Grafana Alloy (River config in a Helm `configMap.content`), bjw-s/grafana Helm charts via Flux, Loki `retention_stream`, Loki ruler LogQL, rsyslog `imfile`/`omfwd`.

**Spec:** `docs/superpowers/specs/2026-12-28-minecraft-logs-loki-design.md`

## Global Constraints

- Public repo: no secrets; no new IPs/hostnames beyond those already present (`10.2.169.83` is).
- No kustomize transformers over SOPS files (N/A here — no secret added).
- Port names in the Service `extraPorts` ≤ 15 chars.
- Player names / chat text MUST NOT become labels — LogQL at read time only. Only `level` (bounded enum) is promoted, on the `latest` stream.
- debug stream MUST be rate-limited (shared Loki ingestion budget) and short-retention (14d = `336h`).
- Every change via branch → PR to `main`.

## Review Focus

- **Versioned path breaks on modpack upgrade** — chosen trade-off ("literal path for now"); the runbook (Task 4) must state the bump step explicitly so a future upgrade doesn't silently stop ingestion.
- **Multi-line stack traces fragmenting** — `stage.multiline` firstline regex must match the real line prefix; Task 1 pins `^\[\d{2}:\d{2}:\d{2}\]` and the runbook says to verify against a real sample.
- **debug.log flooding Loki's tenant limit** — Task 1 `stage.limit` on the debug pipeline; Task 2 confirms the limit label selector exists so retention + rate-cap both target `stream="debug"`.
- **`level` regex missing modded Log4j layout** (`[thread/LEVEL] [modid]:`) — Task 1 regex keys on `/LEVEL]` which is layout-stable; follow-up to adjust against a real sample.
- **Port/label collision with the CyberArk `:1517` relay** — that relay is on a *different* LB IP (`10.2.169.85`); Task 1 uses `10.2.169.83`, no collision. Verified by reading both manifests.

---

### Task 1: alloy-syslog — two Minecraft listeners

**Files:**
- Modify: `kubernetes/apps/monitoring/alloy/helmrelease-syslog.yaml`

**Interfaces:**
- Produces: Loki streams `{job="syslog", host="minecraft", stream="latest"|"debug"}`; `level` label on `latest`. Consumed by Task 2 (retention) and Task 3 (alerts).

- [ ] **Step 1:** Add two `extraPorts` entries — name `mc-latest` port/targetPort `1517`, name `mc-debug` port/targetPort `1518`, both `protocol: TCP` — after the `syslog-dns` entry, with a comment explaining they are the out-of-cluster Minecraft VM feeds.
- [ ] **Step 2:** In `configMap.content`, add a `loki.source.syslog "minecraft_latest"` block on `0.0.0.0:1517`, `syslog_format = "rfc5424"`, `labels = { job = "syslog", host = "minecraft", stream = "latest" }`, `forward_to = [loki.process.minecraft_latest.receiver]`.
- [ ] **Step 3:** Add `loki.process "minecraft_latest"`: `stage.multiline { firstline = "^\\[\\d{2}:\\d{2}:\\d{2}\\]" }` then `stage.regex { expression = "\\[[^\\]]*/(?P<level>TRACE|DEBUG|INFO|WARN|ERROR|FATAL)\\]" }` then `stage.labels { values = { level = "" } }`, `forward_to = [loki.write.default.receiver]`.
- [ ] **Step 4:** Add `loki.source.syslog "minecraft_debug"` on `0.0.0.0:1518`, same format, `labels = { job = "syslog", host = "minecraft", stream = "debug" }`, `forward_to = [loki.process.minecraft_debug.receiver]`.
- [ ] **Step 5:** Add `loki.process "minecraft_debug"`: `stage.multiline { firstline = "^\\[\\d{2}:\\d{2}:\\d{2}\\]" }` then `stage.limit { rate = 200, burst = 2000, drop = true }`, `forward_to = [loki.write.default.receiver]`. Comment the rate as a first guess to tune.
- [ ] **Step 6:** Verify River syntax by eye against the existing `technitium` blocks (same component shapes); verify YAML lints (Task 5 runs the full gate).

### Task 2: Loki — debug stream retention

**Files:**
- Modify: `kubernetes/apps/monitoring/loki/helmrelease.yaml` (`limits_config.retention_stream`)

**Interfaces:**
- Consumes: `stream="debug"` label from Task 1.

- [ ] **Step 1:** Add a `retention_stream` entry after the Technitium rule: selector `'{job="syslog", host="minecraft", stream="debug"}'`, `priority: 5`, `period: 336h`, with a comment (14d; debug firehose, recent-forensics only; `latest` falls to the 1y default).
- [ ] **Step 2:** Confirm `336h < max_query_length (8784h)` — no query-ceiling change needed.

### Task 3: Loki ruler — Minecraft alerts

**Files:**
- Modify: `kubernetes/apps/monitoring/loki/alerting-rules.yaml`

**Interfaces:**
- Consumes: `{job="syslog", host="minecraft", stream="latest"}` + `level` label from Task 1.

- [ ] **Step 1:** Add a `minecraft.yaml` data key with group `minecraft-server`, two rules:
  - `MinecraftServerCrash` (critical, `component: minecraft`, `host: minecraft`): `sum(count_over_time({job="syslog", host="minecraft", stream="latest"} |~ `(?i)(/FATAL\]|this crash report has been saved|encountered an unexpected exception|exception in server tick loop|failed to start the minecraft server)` [10m])) > 0`, `for: 0m`.
  - `MinecraftHighErrorRate` (warning, same labels): `sum(count_over_time({job="syslog", host="minecraft", stream="latest", level="ERROR"} [10m])) > 20`, `for: 0m`. Comment the threshold as a baseline to tune.
- [ ] **Step 2:** Update the header comment: add the `minecraft.yaml` bullet and change the "Seven rule files" count to "Eight".

### Task 4: VM-side runbook

**Files:**
- Create: `docs/minecraft-log-forwarding.md`

- [ ] **Step 1:** Document the rsyslog `imfile` snippet (two inputs tailing the literal `latest.log`/`debug.log` paths, two `omfwd` rulesets → `10.2.169.83:1517`/`:1518`, `template="RSYSLOG_SyslogProtocol23Format"`), install/validate steps, the verify queries (`{job="syslog", host="minecraft"}` in Grafana Explore), and the **modpack-upgrade path-bump** reminder.

### Task 5: Validate + PR

- [ ] **Step 1:** Run the CI gate locally as far as possible: `kustomize build` the monitoring kustomization (or the repo's validate script) and `yamllint` the changed files. Expected: no errors.
- [ ] **Step 2:** Commit (conventional: `feat(monitoring): ship Minecraft server logs to Loki`), push the branch, open a **draft** PR to `main` with a plain-English body + the VM-side snippet.
