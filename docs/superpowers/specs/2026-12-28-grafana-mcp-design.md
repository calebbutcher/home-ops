# Design: in-cluster Grafana MCP server

Date: 2026-12-28

## Intent / why

Give Claude Code durable, least-privilege access to Grafana (dashboards, Loki,
Prometheus/Thanos, alerts) so it can analyse the cluster's observability data
directly going forward, instead of the user pasting results. Run the MCP server
**in the cluster** (GitOps) rather than on a laptop, so the Grafana credential never
leaves the cluster and every Claude session on the user's machine gets the tools.

## Goals

- `grafana-mcp` Deployment in `monitoring`, running `grafana/mcp-grafana:2.10.0` in
  `streamable-http` mode, read-only (`--disable-write`), talking to Grafana's
  in-cluster Service.
- A **dedicated `claude-mcp` Viewer service account**, kept durable despite Grafana's
  `emptyDir` DB by a **token-minter sidecar** that re-mints the SA token from the
  (durable) admin credential whenever the stored token stops working.
- Exposed on an **internal-only** Traefik ingress `grafana-mcp.int.nerdbox.dev`,
  guarded by mcp-grafana's own static bearer token (`--server-auth-token`).
- Claude Code connects as a remote HTTP MCP (user-scope config), with the bearer in
  the `Authorization` header.

## Non-goals / anti-goals

- No laptop-side mcp-grafana install.
- The MCP process must **never** hold the admin credential — it holds only the Viewer
  SA token. Admin is confined to the minter sidecar.
- Do not re-enable Grafana DB persistence (the `emptyDir` de-pin fixed a real upgrade
  deadlock — see monitoring-platform memory). Durability is solved by re-minting, not
  by persisting the DB.
- No write/mutating Grafana access (belt-and-suspenders: Viewer role *and*
  `--disable-write`).

## Constraints

- Public repo: no secrets in git. `*.sops.yaml` are hand-created by the user with the
  offline age key — **Claude never creates/edits them**. `grafana-mcp.int.nerdbox.dev`
  rides the same internal-only pattern as `grafana.int.nerdbox.dev` (public DNS/LE
  cert, RFC1918-only via `traefik-internal-only`).
- Grafana Service: `kube-prometheus-stack-grafana.monitoring.svc.cluster.local:80`.
- Grafana admin cred is durable: `grafana-admin-secret` keys `admin-user` /
  `admin-password`, re-seeded into Grafana on every boot. Local admin login stays
  enabled (confirmed in the kube-prometheus-stack values).
- `monitoring` namespace is PodSecurity `privileged` (node-logs-systemd memory), so no
  PSA exceptions are needed; still run both containers non-root with a read-only root
  FS where practical.

## Approaches considered

- **(chosen) In-cluster MCP + dedicated Viewer SA kept fresh by a minter sidecar.**
  Credential stays in-cluster; MCP holds only Viewer; GitOps-native.
- **(rejected) Laptop stdio mcp-grafana.** Simpler, but puts the Grafana credential +
  internal URL on the laptop and only helps one machine.
- **(rejected) In-cluster MCP using admin basic-auth + read-only.** No minter needed,
  but the identity is admin (even if read-only), not a dedicated Viewer — the user
  explicitly wanted a dedicated service user.
- **(rejected) Persist Grafana's DB so a click-ops SA token survives.** Reopens the
  upgrade-deadlock the `emptyDir` de-pin deliberately fixed.

## How it's built

**`kubernetes/apps/monitoring/grafana-mcp/`** (all added to `monitoring/kustomization.yaml`):

- `deployment.yaml` — one pod, two containers + two volumes:
  - container `app` (`grafana/mcp-grafana:2.10.0`): args `-t streamable-http
    --address=0.0.0.0:8000 --disable-write --allowed-hosts=grafana-mcp.int.nerdbox.dev`
    plus `--disable-{incident,oncall,asserts,rendering}`. Env `GRAFANA_URL` (in-cluster
    Service), `GRAFANA_SERVICE_ACCOUNT_TOKEN_FILE=/creds/token`, `MCP_GRAFANA_SERVER_TOKEN`
    from secret `grafana-mcp`. Mounts `creds` (ro).
  - container `token-minter` (`curlimages/curl`): runs `/scripts/mint.sh` in a loop;
    env `GRAFANA_URL`, `GRAFANA_ADMIN_USER`/`GRAFANA_ADMIN_PASSWORD` from
    `grafana-admin-secret`. Mounts `creds` (rw) + `scripts` (ro). This is the only
    place the admin cred lives.
  - volume `creds`: `emptyDir{medium: Memory}` (token never hits disk).
  - volume `scripts`: ConfigMap `grafana-mcp-minter`, mode 0555.
- `minter-configmap.yaml` — `mint.sh`: if `/creds/token` is missing or a
  `GET /api/search?limit=1` with it is not 200, ensure the `claude-mcp` Viewer SA
  exists (search; create if absent) and POST a uniquely-named token, writing the key to
  `/creds/token`. Lazy: mints once per Grafana lifetime (old tokens die with the DB, so
  it never lists/deletes — no fragile JSON array parsing; POSIX sh + curl, no jq).
- `service.yaml` — ClusterIP `grafana-mcp:8000`.
- `ingress.yaml` — host `grafana-mcp.int.nerdbox.dev`, backend `grafana-mcp:8000`,
  middlewares `traefik-internal-only` + `traefik-rate-limit`, LE cert `grafana-mcp-tls`,
  external-dns target `ingress.int.nerdbox.dev` (mirrors `grafana-ingress.yaml`).

**User handoff (cannot be done by Claude):**
1. Create `grafana-mcp/secret.sops.yaml` (Secret `grafana-mcp`, key `server-token` =
   a random bearer) and add it to `monitoring/kustomization.yaml`.
2. After merge + deploy, register the MCP in Claude Code user scope:
   `claude mcp add --transport http grafana https://grafana-mcp.int.nerdbox.dev/mcp
   --header "Authorization: Bearer <server-token>"`.
3. Verify the exact `--enabled/--disable` flag names, `--allowed-hosts`, and the
   endpoint path against `grafana/mcp-grafana:2.10.0 --help` on first deploy.

## Left to the builder / follow-ups

- Confirm `monitoring` has no default-deny NetworkPolicy that would block Traefik→pod
  or pod→Grafana (Grafana itself is reached fine today, so likely none).
- Renovate tracks the `grafana/mcp-grafana` image tag like any other.
- If a Viewer SA can't `GET /api/search`, switch the minter's health probe to another
  Viewer-allowed read endpoint.
