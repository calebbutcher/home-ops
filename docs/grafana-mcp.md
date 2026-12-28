# Grafana MCP server

An in-cluster [Grafana MCP](https://github.com/grafana/mcp-grafana) server that gives
Claude Code **read-only** access to Grafana — dashboards, Loki, Prometheus/Thanos and
alerts. It runs in the `monitoring` namespace, authenticates to Grafana with a
dedicated `claude-mcp` **Viewer** service account, and is reached over an
internal-only ingress at `https://grafana-mcp.int.nerdbox.dev/mcp`.

## How it stays durable

Grafana's DB here is `emptyDir` (deliberate — see the monitoring-platform note), so a
service-account token is wiped on every Grafana restart. A `token-minter` sidecar
re-mints the Viewer token from the admin credential whenever the stored one stops
working and writes it to an in-memory file the MCP reads per request. The MCP process
itself only ever holds the Viewer token; the admin credential is confined to the
sidecar.

Files: `kubernetes/apps/monitoring/grafana-mcp/`.

## Setup (one-time)

### 1. Create the bearer-token Secret (SOPS)

The MCP endpoint is guarded by a static bearer token. Generate one and store it in a
hand-made SOPS Secret (the repo's age key is offline; Claude never creates these):

```bash
# From the repo root. Generate a random token and encrypt it in place.
TOKEN=$(openssl rand -hex 32)

cat > kubernetes/apps/monitoring/grafana-mcp/secret.sops.yaml <<EOF
apiVersion: v1
kind: Secret
metadata:
  name: grafana-mcp
  namespace: monitoring
type: Opaque
stringData:
  server-token: ${TOKEN}
EOF

sops --encrypt --in-place kubernetes/apps/monitoring/grafana-mcp/secret.sops.yaml
echo "Save this token for step 3: ${TOKEN}"
```

Then register it in the kustomization (next to the other `*.sops.yaml` entries):

```yaml
# kubernetes/apps/monitoring/kustomization.yaml
  - grafana-mcp/secret.sops.yaml
```

Commit both to the PR branch, then merge. Flux deploys the Deployment, Service and
ingress; the sidecar mints the Viewer SA within ~a minute.

### 2. Confirm it's healthy

```bash
kubectl -n monitoring rollout status deploy/grafana-mcp
kubectl -n monitoring logs deploy/grafana-mcp -c token-minter   # "wrote a fresh token"
```

In Grafana → Administration → Service accounts, a `claude-mcp` (Viewer) account should
appear with one token.

### 3. Register the MCP in Claude Code (user scope — not this repo)

```bash
claude mcp add --transport http --scope user grafana \
  https://grafana-mcp.int.nerdbox.dev/mcp \
  --header "Authorization: Bearer <the token from step 1>"
```

Your machine must be able to reach `grafana-mcp.int.nerdbox.dev` (LAN or Tailscale).

## First-deploy checks

`mcp-grafana` flags move between versions. On the first deploy, confirm against the
pinned image that the arguments in `deployment.yaml` are still valid:

```bash
docker run --rm docker.io/grafana/mcp-grafana:2.10.0 --help
```

In particular verify `--allowed-hosts`, `-t streamable-http`, the `--disable-*` names,
and that the endpoint path is `/mcp`. If a Viewer SA cannot `GET /api/search`, change
the probe endpoint in `minter-configmap.yaml` to another Viewer-allowed read.

## Security notes

- Read-only twice over: the SA is **Viewer** and the server runs with `--disable-write`.
- `traefik-internal-only` restricts the router to RFC1918; the bearer token is the
  second factor. The hostname appears in public DNS + CT logs like the other
  `*.int.nerdbox.dev` names, but nothing off-LAN can reach it.
- The admin credential is only in the `token-minter` container's env; the MCP container
  and the exposed endpoint never hold it.
