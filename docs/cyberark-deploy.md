# CyberArk PAM → Loki/Grafana (v1: ingest + dashboards, no alerts)

Feeds a self-hosted CyberArk PAM estate into the existing stack: Vault audit records
and PVWA/PSM/CPM application logs into Loki, Windows host/service metrics into
Prometheus, two Grafana dashboards. **v1 is audit/learn mode — no alerts** (those come
in Phase 2 once a baseline is established). The plan's phasing:

- **v1 (this doc):** ingest + ECS normalization + dashboards.
- **P2:** tuned LogQL + Prometheus alerts → Discord.
- **P3 (if SIEM):** Sigma→Loki ruler, CrowdSec correlation, n8n cases, WORM retention.

## Architecture

```
Digital Vault (Windows, HARDENED — NO agent)
  └─ DBParm.ini [SYSLOG] → CEF/RFC5424/TCP → 10.2.169.83:1517 (alloy-syslog) → Loki

PVWA / PSM / CPM (Windows)
  └─ Grafana Alloy (service)
       ├─ files + Windows events → loki-push.int.nerdbox.dev → Loki
       └─ windows exporter       → prom-push.int.nerdbox.dev → Prometheus
```

Why no agent on the Vault: it's a hardened appliance; its filesystem-protection module
and built-in firewall block third-party software, and CyberArk advises against
installing anything on it. Native syslog only.

## 1. Cluster side (Flux — in this repo)

Already committed under `kubernetes/apps/monitoring/`:
- `alloy/helmrelease-syslog.yaml` — new `:1517` CEF listener (`app="cyberark"`), with a
  `loki.process` that normalizes CEF → ECS structured-metadata fields.
- `kube-prometheus-stack/helmrelease.yaml` — `enableRemoteWriteReceiver: true`.
- `cyberark/` — push Ingresses, basic-auth middleware, both dashboards.

**One manual prerequisite:** create the push credential secret —
see `kubernetes/apps/monitoring/cyberark/README.md`. Until it exists the push
endpoints fail closed (401), which is safe.

## 2. Vault side (on the Windows Digital Vault)

Edit `...\PrivateArk\Server\Conf\DBParm.ini`, `[SYSLOG]` section:

```ini
[SYSLOG]
SyslogServerIP=10.2.169.83
SyslogServerPort=1517
SyslogServerProtocol=TCP
SyslogTranslatorFile=Syslog\Arcsight.sample.xsl
UseLegacySyslogFormat=Yes
SyslogMessageCodeFilter=0-999
```

- **`UseLegacySyslogFormat=Yes` is required.** With `No`, the Vault emits a broken
  RFC5424 header — it places the CEF payload where RFC5424 expects
  `APP-NAME..STRUCTURED-DATA`, with no nil `-`, so Alloy's strict rfc5424 parser
  rejects every line (`error parsing syslog stream: expecting a structured data
  section ... or a nil value`). `Yes` produces legacy BSD/RFC3164 framing, which the
  `loki.source.syslog "cyberark"` listener parses (`syslog_format = "rfc3164"`).
  Confirmed against a 15.2 Vault, 2026-12-24.
- `0-999` forwards everything to start — this is the noisiest setting on purpose, so
  the "Vault message-code volume" dashboard panel can show what to trim. Narrow it once
  the useful codes are known.
- Restart the Vault via Central Administration (stop/start PrivateArk Server) to apply.
- Confirmed CEF shape (Arcsight XSL): `CEF:0|Cyber-Ark|Vault|<ver>|<id>|<name>|<sev>|
  act=.. suser=<user> shost=<src ip> fname=<object> cs1=<affected user> cs2=<safe>`.
  The Alloy pipeline maps these to `cyberark_code / event_action / user_name /
  source_ip / object_name / affected_user / safe_name` structured metadata.
- **Later (P2+ hardening):** switch to `SyslogServerProtocol=TLS` with a cert on the
  Alloy listener — these are sensitive audit records.

## 3. Component servers (PVWA / PSM / CPM)

1. Install Grafana Alloy for Windows (MSI) as a service on each box. Add AV/CyberArk
   exclusions for the Alloy binary + its positions directory if the server is hardened.
2. Deploy `docs/cyberark-alloy-windows.alloy` as the Alloy config, substituting
   `__HOST__` and `__COMPONENT__` per host (Ansible `win_template` or hand-edit).
3. Set the push credentials as machine environment variables (NOT in the config file):
   `LOKI_PUSH_USER`, `LOKI_PUSH_PASS` (the user/pass from the secret in step 1), then
   restart the Alloy service.
4. Start with ONE server (CPM is lowest-volume) and verify before rolling to the rest.

## 4. Verify

- Vault: `kubectl -n monitoring logs deploy/alloy-syslog` shows the listener; Grafana
  Explore `{app="cyberark"}` returns CEF lines after a Vault action.
- Component: `{job="cyberark", component="cpm"}` and `{job="winevent", component="cpm"}`
  return lines; Alloy's debug UI (`http://<host>:12345`) shows components healthy.
- Metrics: Prometheus/Grafana show `up{job="cyberark-windows"}` and
  `windows_service_state{...}`.
- Normalization (the Phase 3 gate): `{app="cyberark"} | user_name!=""` and
  `{job="winevent"} | event_outcome="failure"` return rows.
- Dashboards "CyberArk / Audit" and "CyberArk / Platform Health" render with data.

## 5. Baseline, then Phase 2

Leave it running quietly. Use the dashboards to learn normal rates, trim
`SyslogMessageCodeFilter` and any noisy trace logs, confirm Loki ingestion headroom.
Only then add alerts, tuning thresholds to what you observed.

## Notes / known adjustments

- The CEF extension-key → ECS mapping in the Alloy configs is best-effort; the exact
  keys depend on the Vault version's `Arcsight.sample.xsl`. Confirm against a real
  sample and widen the regexes (e.g. values containing spaces are currently truncated).
- `{job="syslog"}` / `{job="cyberark"}` / `{job="winevent"}` inherit Loki's 1-year
  default retention tier (good for an audit trail). Add a `retention_stream` rule in
  `loki/helmrelease.yaml` only if a different period is wanted.
