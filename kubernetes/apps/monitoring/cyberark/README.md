# CyberArk log + metric ingestion (v1)

Feeds the self-hosted CyberArk PAM estate into the existing Loki/Prometheus/Grafana
stack. See `docs/cyberark/` for the Vault runbook and the Windows Alloy config.

## What's here (Flux-managed, in-cluster)

| File | Purpose |
| --- | --- |
| `vector-relay.yaml` | Lenient Vector relay (MetalLB `10.2.169.85:1517`) that receives the Vault's non-conformant CEF syslog, parses it, and pushes to Loki. Alloy's strict syslog parser can't take the Vault, so this replaces the retired `:1517` Alloy listener. |
| `ingress-loki-push.yaml` | Write-only `loki-push.int.nerdbox.dev` → `loki-gateway` (`/loki/api/v1/push` only). |
| `ingress-prom-push.yaml` | Write-only `prom-push.int.nerdbox.dev` → Prometheus (`/api/v1/write`, remote_write). |
| `middleware-basic-auth.yaml` | Traefik `cyberark-push-auth` basic-auth gate for both push Ingresses. |
| `dashboard-audit.yaml` | "CyberArk / Audit" Grafana dashboard. |
| `dashboard-health.yaml` | "CyberArk / Platform Health" Grafana dashboard. |

The Vault audit listener (`:1517`, CEF) lives in
`../alloy/helmrelease-syslog.yaml`; the Prometheus remote-write receiver is enabled in
`../kube-prometheus-stack/helmrelease.yaml`.

## PREREQUISITE — create the push credential (one manual step)

The push Ingresses reference a basic-auth secret that is **not** committed in plaintext.
Until it exists, both push endpoints fail closed (401), which is safe. Create it, then
add it to `../kustomization.yaml`:

```sh
# 1. Pick a username + strong password (store the plaintext in your password manager;
#    it also goes into the Windows Alloy config's basic_auth block).
USER=cyberark-push
PASS='<generate-a-strong-password>'

# 2. Build an htpasswd (bcrypt) secret manifest and encrypt it with SOPS.
cat > kubernetes/apps/monitoring/cyberark/push-auth.sops.yaml <<EOF
apiVersion: v1
kind: Secret
metadata:
  name: cyberark-push-auth
  namespace: monitoring
type: Opaque
stringData:
  users: |
    $(htpasswd -nbB "$USER" "$PASS")
EOF
sops --encrypt --in-place kubernetes/apps/monitoring/cyberark/push-auth.sops.yaml

# 3. Register it (add the line next to the other cyberark/ resources):
#    - cyberark/push-auth.sops.yaml
```

Then point the Windows Alloy `basic_auth` (Loki `loki.write` and Prometheus
`remote_write`) at the same `USER`/`PASS`.
