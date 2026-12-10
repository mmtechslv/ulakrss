# UlakRSS Helm Chart

Official Kubernetes Helm chart for **[UlakRSS](https://github.com/mmtechslv/ulakrss)** — a self-hostable, multi-user RSS reader and AI-powered news intelligence hub.

## Architecture

This chart deploys:
- **`api` Deployment:** Horizontally scalable FastAPI server (REST `/api/v1/*`, OIDC + local `main_admin` auth, SSE streaming, `/mcp` server, Web UI) with an Alembic `migrate` initContainer (serialized via PostgreSQL `pg_advisory_xact_lock`) and `startupProbe` / `livenessProbe` / `readinessProbe`.
- **`worker` Deployment:** Background feed poller, `nh3` sanitizer, YAKE/AI auto-tagger, AI Smart Dashboard generator, cron scheduler, and WeasyPrint PDF archiver (uses `FOR UPDATE SKIP LOCKED` on PostgreSQL for safe multi-replica scaling).
- **Optional resources:** `Ingress` (with SSE `proxy-buffering: "off"` annotations), `HorizontalPodAutoscaler`, `PodDisruptionBudget`, `NetworkPolicy`, `ServiceAccount`, `PersistentVolumeClaim` (`filesystem` archive storage), and optional Bitnami `postgresql` subchart.

---

## Prerequisites

- Kubernetes `1.25+`
- Helm `3.12+` (with OCI support enabled by default)
- PostgreSQL (external managed DB or bundled `postgresql.enabled=true` subchart) for multi-replica deployments

---

## Quickstart (OCI Registry — No Git Clone Required)

Prebuilt charts are published to GitHub Container Registry at **`oci://ghcr.io/mmtechslv/charts/ulakrss`**, paired with multi-arch (`linux/amd64`, `linux/arm64`) images at **`ghcr.io/mmtechslv/ulakrss`**.

Generate a Fernet `ENCRYPTION_KEY` first:
```bash
ENCRYPTION_KEY=$(python3 -c "import base64, os; print(base64.urlsafe_b64encode(os.urandom(32)).decode())")
```

### Option A: Quick Install with Bundled PostgreSQL

```bash
helm upgrade --install ulakrss oci://ghcr.io/mmtechslv/charts/ulakrss \
  --version 0.2.0-alpha \
  --namespace ulakrss --create-namespace \
  --set postgresql.enabled=true \
  --set postgresql.auth.password="change-me-strong-password" \
  --set config.appBaseUrl="https://rss.example.com" \
  --set secrets.encryptionKey="$ENCRYPTION_KEY"
```

### Option B: Production Install (External PostgreSQL + Existing Secret + Stateless S3 Archives)

Create a Kubernetes Secret containing your credentials:
```bash
kubectl -n ulakrss create secret generic ulakrss-prod-secrets \
  --from-literal=DATABASE_URL="postgresql+asyncpg://ulakrss:strongpass@pg.internal:5432/ulakrss" \
  --from-literal=ENCRYPTION_KEY="$ENCRYPTION_KEY" \
  --from-literal=OIDC_CLIENT_SECRET="your-oidc-client-secret" \
  --from-literal=ADMIN_PASSWORD="optional-local-admin-password"
```

Create a `my-values.yaml`:
```yaml
api:
  replicaCount: 2
  autoscaling:
    enabled: true
    minReplicas: 2
    maxReplicas: 6
  pdb:
    enabled: true
    minAvailable: 1

worker:
  replicaCount: 2

ingress:
  enabled: true
  className: nginx
  annotations:
    nginx.ingress.kubernetes.io/proxy-buffering: "off"
    nginx.ingress.kubernetes.io/proxy-read-timeout: "300"
  hosts:
    - host: rss.example.com
      paths:
        - path: /
          pathType: Prefix

config:
  appBaseUrl: "https://rss.example.com"
  sessionCookieSecure: true
  oidcIssuerUrl: "https://auth.example.com/application/o/ulakrss/"
  oidcClientId: "ulakrss-client-id"
  trustedProxyIps: "10.0.0.0/8"

secrets:
  existingSecret: ulakrss-prod-secrets

archiveStorage:
  mode: s3
  s3:
    endpointUrl: "https://s3.example.com"
    bucket: "ulakrss-archives"
    region: "us-east-1"
    existingSecret: "ulakrss-s3-creds" # keys: S3_ACCESS_KEY_ID, S3_SECRET_ACCESS_KEY
```

Install or upgrade:
```bash
helm upgrade --install ulakrss oci://ghcr.io/mmtechslv/charts/ulakrss \
  --version 0.2.0-alpha \
  --namespace ulakrss --create-namespace \
  -f my-values.yaml
```

### Option C: Single-Node k3s / Kind Cluster

Single-node clusters (`local-path` StorageClass) support `ReadWriteOnce` PVCs instead of `ReadWriteMany`:
```bash
helm upgrade --install ulakrss oci://ghcr.io/mmtechslv/charts/ulakrss \
  --version 0.2.0-alpha \
  --namespace ulakrss --create-namespace \
  --set postgresql.enabled=true \
  --set postgresql.auth.password="dev-password" \
  --set archiveStorage.filesystem.accessModes[0]=ReadWriteOnce \
  --set config.appBaseUrl="http://localhost:8000" \
  --set config.sessionCookieSecure=false \
  --set config.adminUsername="admin" \
  --set config.adminLoginAllowedIps="0.0.0.0/0" \
  --set secrets.adminPassword="dev-admin-password" \
  --set secrets.encryptionKey="$ENCRYPTION_KEY"

# Access locally via port-forward:
kubectl -n ulakrss port-forward svc/ulakrss-api 8000:80
```

### Option D: Installing from Local Source Checkout

```bash
helm dependency update charts/ulakrss
helm upgrade --install ulakrss charts/ulakrss --namespace ulakrss --create-namespace -f my-values.yaml
```

---

## Configuration Reference (`values.yaml`)

| Key | Default | Description |
| :--- | :--- | :--- |
| `image.repository` | `ghcr.io/mmtechslv/ulakrss` | Container image repository |
| `image.tag` | `""` *(defaults to `Chart.appVersion`)* | Image tag |
| `image.pullPolicy` | `IfNotPresent` | Kubernetes image pull policy |
| `api.replicaCount` | `2` | Number of `api` replicas |
| `api.autoscaling.enabled` | `false` | Enable HorizontalPodAutoscaler for `api` |
| `api.pdb.enabled` | `false` | Enable PodDisruptionBudget for `api` |
| `api.resources.limits.memory` | `1Gi` | Memory limit for `api` pods |
| `worker.replicaCount` | `1` | Number of `worker` replicas (scale `> 1` only with PostgreSQL) |
| `service.type` / `service.port` | `ClusterIP` / `80` | Kubernetes Service exposing `ulakrss-api` |
| `ingress.enabled` | `false` | Enable Ingress (pre-configured with SSE no-buffering annotations) |
| `config.appBaseUrl` | `"https://ulakrss.local"` | Public base URL of the UlakRSS deployment |
| `config.sessionCookieSecure` | `true` | Require HTTPS for session cookies |
| `config.oidcIssuerUrl` / `oidcClientId` | `""` | OpenID Connect provider configuration |
| `config.adminUsername` | `""` | Enables local `main_admin` login at `/admin/login` |
| `config.adminLoginAllowedIps` | `"127.0.0.1/32,::1/128"` | Allowed CIDRs for `/api/v1/admin/auth/login` |
| `config.trustedProxyIps` | `""` | Proxy CIDRs trusted for `X-Forwarded-For` |
| `config.llmAllowedPrivateEndpoints` | `""` | Private/internal LLM URLs or CIDRs exempted from SSRF blocks |
| `secrets.existingSecret` | `""` | Existing Secret name (`DATABASE_URL`, `ENCRYPTION_KEY`, `OIDC_CLIENT_SECRET`, `ADMIN_PASSWORD`) |
| `secrets.databaseUrl` / `encryptionKey` | `""` | Inline secret values (used only when `existingSecret` is empty) |
| `postgresql.enabled` | `false` | Deploy the bundled Bitnami PostgreSQL 16 subchart |
| `archiveStorage.mode` | `"filesystem"` | `"filesystem"` (PVC at `/data/archives`) or `"s3"` (stateless pods) |
| `archiveStorage.filesystem.accessModes` | `["ReadWriteMany"]` | PVC access mode (override to `ReadWriteOnce` on single-node clusters) |
| `archiveStorage.s3.*` | — | S3 endpoint, bucket, region, and `existingSecret` (`S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY`) |
| `networkPolicy.enabled` | `false` | Optional default-deny egress `NetworkPolicy` |
| `podSecurityContext.runAsUser` | `10001` | Non-root UID matching the `ulakrss` image user |

---

## Upgrading & Uninstalling

```bash
# Inspect chart metadata or default values
helm show values oci://ghcr.io/mmtechslv/charts/ulakrss --version 0.2.0-alpha

# Upgrade to a new release
helm upgrade ulakrss oci://ghcr.io/mmtechslv/charts/ulakrss \
  --version <new-version> \
  --namespace ulakrss \
  -f my-values.yaml

# Uninstall release (PVCs are retained by Kubernetes unless deleted explicitly)
helm uninstall ulakrss --namespace ulakrss
```
