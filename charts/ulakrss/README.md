# UlakRSS Helm Chart

[![Artifact Hub](https://img.shields.io/endpoint?url=https://artifacthub.io/badge/repository/ulakrss)](https://artifacthub.io/packages/search?repo=ulakrss)

Official Kubernetes Helm chart for **[UlakRSS](https://github.com/mmtechslv/ulakrss)** — a self-hostable, multi-user RSS reader and AI-powered news intelligence hub.

## Architecture

This chart deploys cleanly separated, least-privilege components from a single container image:
- **`web` Deployment (`web.enabled: true`):** Zero-secret static Web UI server (`ulakrss.web_app:app`) serving ONLY `web/dist` and `/config.js` (zero DB credentials, zero encryption keys, zero `/api/*` or `/mcp/*` routes). The main `ingress` routes exclusively to `ulakrss-web`.
- **`api` Deployment:** Horizontally scalable FastAPI server (`/api/v1/*`, OIDC + local `main_admin` auth, SSE streaming) with an Alembic `migrate` initContainer (`pg_advisory_xact_lock`) and `startupProbe` / `livenessProbe` / `readinessProbe`. **Not exposed on the main `ingress`** — enable `apiIngress.enabled=true` to expose on a dedicated, separate Ingress (with its own `ingressClassName`, host, IP allowlist, or TLS). API docs (`/docs`, `/openapi.json`) are disabled by default (`config.enableApiDocs: false`).
- **`worker` Deployment:** Background feed poller, `nh3` sanitizer, YAKE/AI auto-tagger, AI Smart Dashboard generator, cron scheduler, and WeasyPrint PDF archiver (`FOR UPDATE SKIP LOCKED` on PostgreSQL).
- **`mcp` Deployment (`mcp.enabled: false`):** Optional standalone **zero-secret** MCP server (`ulakrss.mcp.app:app`, port `8001`). Holds **NO** database credentials, **NO** `ENCRYPTION_KEY`, **NO** OIDC/admin secrets, and **NO** PVC; talks exclusively internally to `http://<fullname>-api:<port>` forwarding each caller's Bearer PAT. Can optionally be exposed on its own `mcp.ingress`.
- **Optional resources:** Three independent Ingresses (`ingress`, `apiIngress`, `mcp.ingress`), `HorizontalPodAutoscaler`, `PodDisruptionBudget`, zero-trust `NetworkPolicy` (restricts `mcp` egress to `api` only and `web` egress to none), `ServiceAccount`, `PersistentVolumeClaim`, and optional Bitnami `postgresql` subchart.

---

## Prerequisites

- Kubernetes `1.25+`
- Helm `3.12+` (with OCI support enabled by default)
- PostgreSQL (external managed DB or bundled `postgresql.enabled=true` subchart) for multi-replica deployments

---

## Quickstart (No Git Clone Required)

Prebuilt charts are published both as a **classic Helm repository** (indexed on **Artifact Hub**) and as an **OCI artifact**, paired with multi-arch (`linux/amd64`, `linux/arm64`) images at **`ghcr.io/mmtechslv/ulakrss`**.

Generate a Fernet `ENCRYPTION_KEY` first:
```bash
ENCRYPTION_KEY=$(python3 -c "import base64, os; print(base64.urlsafe_b64encode(os.urandom(32)).decode())")
```

### Option 1: Classic Helm Repository (Artifact Hub Compatible)

```bash
helm repo add ulakrss https://mmtechslv.github.io/ulakrss
helm repo update

helm upgrade --install ulakrss ulakrss/ulakrss \
  --devel \
  --namespace ulakrss --create-namespace \
  --set postgresql.enabled=true \
  --set postgresql.auth.password="change-me-strong-password" \
  --set config.appBaseUrl="https://rss.example.com" \
  --set secrets.encryptionKey="$ENCRYPTION_KEY"
```

> **Prerelease Note:** Pass `--devel` while UlakRSS is in `-alpha` / `-beta` SemVer prereleases.

### Option 2: OCI Registry (`ghcr.io`)

```bash
helm upgrade --install ulakrss oci://ghcr.io/mmtechslv/charts/ulakrss \
  --version 0.4.0-alpha \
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

# Main Web UI Ingress (routes ONLY to ulakrss-web — zero /api or /mcp exposure)
ingress:
  enabled: true
  className: nginx
  hosts:
    - host: rss.example.com
      paths:
        - path: /
          pathType: Prefix

# Separate opt-in API & OIDC Ingress (can use a different IngressClass, WAF, or VPN/internal class)
apiIngress:
  enabled: true
  className: nginx
  annotations:
    nginx.ingress.kubernetes.io/proxy-buffering: "off"
    nginx.ingress.kubernetes.io/proxy-read-timeout: "300"
  hosts:
    - host: api.rss.example.com
      paths:
        - path: /api/v1
          pathType: Prefix

# Optional standalone zero-secret MCP pod (talks ONLY internally to ulakrss-api)
mcp:
  enabled: true
  ingress:
    enabled: false # Keep internal/Tailscale-only, or enable on a separate private IngressClass

config:
  appBaseUrl: "https://rss.example.com"
  apiPublicUrl: "https://api.rss.example.com"
  sessionCookieSecure: true
  sessionCookieDomain: ".rss.example.com"
  enableApiDocs: false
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
  --version 0.4.0-alpha \
  --namespace ulakrss --create-namespace \
  -f my-values.yaml
```

### Option C: Single-Node k3s / Kind Cluster

Single-node clusters (`local-path` StorageClass) support `ReadWriteOnce` PVCs instead of `ReadWriteMany`:
```bash
helm upgrade --install ulakrss oci://ghcr.io/mmtechslv/charts/ulakrss \
  --version 0.4.0-alpha \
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
| `web.enabled` / `web.replicaCount` | `true` / `1` | Zero-secret static Web UI Deployment (keeps `/api/v1/*` off the main `ingress`) |
| `mcp.enabled` / `mcp.replicaCount` | `false` / `1` | Standalone zero-secret MCP Deployment talking internally to `ulakrss-api` only |
| `mcp.ingress.enabled` | `false` | Separate opt-in Ingress for `/mcp` (`ulakrss-mcp:8001`) |
| `service.type` / `service.port` | `ClusterIP` / `80` | Kubernetes Service exposing `ulakrss-api` internally |
| `ingress.enabled` | `false` | Web UI Ingress (routes to `ulakrss-web` when `web.enabled=true`) |
| `apiIngress.enabled` | `false` | Separate opt-in Ingress for `/api/v1` (supports its own `className`, host, annotations, TLS) |
| `config.appBaseUrl` | `"https://ulakrss.local"` | Public base URL of the Web UI |
| `config.apiPublicUrl` | `""` | Separate public API origin (e.g. `"https://api.ulakrss.local"`) injected into `/config.js` |
| `config.sessionCookieSecure` | `true` | Require HTTPS for session cookies |
| `config.sessionCookieDomain` | `""` | Optional cookie domain (e.g. `".ulakrss.local"`) for split Web/API OIDC login |
| `config.enableApiDocs` | `false` | Enable `/docs`, `/redoc`, and `/openapi.json` on `api` |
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
helm show values oci://ghcr.io/mmtechslv/charts/ulakrss --version 0.4.0-alpha

# Upgrade to a new release
helm upgrade ulakrss oci://ghcr.io/mmtechslv/charts/ulakrss \
  --version <new-version> \
  --namespace ulakrss \
  -f my-values.yaml

# Uninstall release (PVCs are retained by Kubernetes unless deleted explicitly)
helm uninstall ulakrss --namespace ulakrss
```

---

## Artifact Hub

This repository is compatible with **[Artifact Hub](https://artifacthub.io)**:
- **Classic Helm repository URL:** `https://mmtechslv.github.io/ulakrss` (backed by GitHub Pages `gh-pages` branch with `index.yaml` and `artifacthub-repo.yml`)
- **OCI repository URL:** `oci://ghcr.io/mmtechslv/charts/ulakrss`
- **Verified Publisher badge:** Once added on Artifact Hub, copy the generated `repositoryID` into `charts/artifacthub-repo.yml` and commit/sync it to `gh-pages`.
