<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/logo-dark.png" />
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/logo.png" />
    <img alt="UlakRSS" src="docs/assets/logo.png" width="220" />
  </picture>
</p>

<h1 align="center">UlakRSS</h1>

<p align="center">
  <strong>Self-hostable, multi-user RSS reader and AI-powered news intelligence hub.</strong><br />
  No Redis, no RabbitMQ, no bloated infrastructure — one container image, SQLite or PostgreSQL, ready for Docker Compose and Kubernetes.
</p>

<p align="center">
  <a href="https://artifacthub.io/packages/search?repo=ulakrss"><img alt="Artifact Hub" src="https://img.shields.io/endpoint?url=https://artifacthub.io/badge/repository/ulakrss" /></a>
</p>

---

## Features at a Glance

- **Multi-User RSS & Atom Reader:** Shared-feed deduplication, OPML 2.0 import/export, site feed auto-discovery, full-text search (SQLite FTS5 / PostgreSQL `tsvector` GIN), keyboard shortcuts, read/star states, and bulk mark-as-read.
- **Automatic Article Tagging:** Extracts topic tags on fetched news automatically using local **[YAKE](https://github.com/INESCTEC/yake)** (zero LLM cost by default) or an optional small/mini AI model, with `#tag` filtering in the Reader and Chat UI.
- **AI Smart Dashboards & Scheduled Briefings:** Define custom natural-language briefings with on-demand `202 Accepted` + Server-Sent Events (SSE) streaming, opt-in cron schedules, historical snapshot archives, and grounded article citations.
- **Smart Interactive Agent Chat:** Multi-week topic synthesis powered by stopword-stripped OR-BM25 full-text search, tag matching, weekly chronological spreading, explicit `#tag`/feed/timeframe scoping, and streaming citations.
- **Flexible AI Governance (BYOK + Managed Groups):** Users can bring their own Fernet-encrypted OpenAI, Anthropic, Gemini, Ollama, or vLLM keys — or admins can configure **Global AI Providers**, system tagging policies, and **Dedicated Managed AI Groups** that lock personal BYOK setup for managed users.
- **Modern Authentication & Admin Controls:** OIDC Discovery + PKCE (Authentik, Authelia, Keycloak, Google, etc.), scoped Personal Access Tokens (PATs), IP-restricted local `main_admin` login (`/admin/login`) with max-1 OIDC admin delegation, feed-health diagnostics, and Flutter/mobile rotating refresh tokens.
- **Native `/mcp` Server:** Built-in Streamable HTTP Model Context Protocol server authenticated via PATs (`list_subscriptions`, `search_entries`, `get_dashboard_digest`, `trigger_digest`).
- **Opt-In PDF Archiving:** Multi-user deduplicated WeasyPrint PDF snapshots stored on local `filesystem` PVCs or stateless `s3`-compatible object storage.
- **Security-First Design:** Strict outbound SSRF protection across feed polling, redirects, WeasyPrint, and LLM base URLs; server-side `nh3` HTML sanitization with tracking-pixel removal; and `<untrusted_article>` XML prompt-injection guardrails.

---

## Self-Hosting Quickstart (Docker Compose)

UlakRSS runs as a single container image powering two processes (`api` and `worker`) plus a one-shot `migrate` init service.

### 1. Clone and Configure `.env`

```bash
git clone https://github.com/mmtechslv/ulakrss.git
cd ulakrss
cp .env.example .env
```

Generate a 32-byte URL-safe Fernet `ENCRYPTION_KEY` (used to encrypt stored LLM API keys and web session cookies) and append it to `.env`:

```bash
# Using Python (no extra packages needed):
python3 -c "import base64, os; print('ENCRYPTION_KEY=' + base64.urlsafe_b64encode(os.urandom(32)).decode())" >> .env
```

> **Tip (First-Time Admin Access):** If you don't have an OIDC identity provider wired up yet, set `ADMIN_USERNAME` and `ADMIN_PASSWORD` in `.env` (and keep `ADMIN_LOGIN_ALLOWED_IPS` restricted to your LAN/VPN/localhost), then sign in at `http://localhost:8000/admin/login`.

### 2. Start UlakRSS

**Default (Zero-Config SQLite + Named Volume):**
```bash
docker compose up --build -d
```

> **Prebuilt Multi-Arch Images (`linux/amd64`, `linux/arm64`):** Published automatically to GitHub Container Registry at **`ghcr.io/mmtechslv/ulakrss`** (tagged by release version such as `0.4.0-alpha`, plus `edge` on `main`). You can pull directly (`docker pull ghcr.io/mmtechslv/ulakrss:0.4.0-alpha`) or reference it in Kubernetes via [`charts/ulakrss/values.yaml`](charts/ulakrss/values.yaml).

**Production-Like (PostgreSQL 16 Profile):**
```bash
DATABASE_URL=postgresql+asyncpg://ulakrss:ulakrss@postgres:5432/ulakrss \
  docker compose --profile postgres up --build -d
```

Open **`http://localhost:8000`** (API docs at **`http://localhost:8000/docs`**).

*(Optional: for quick local testing without OIDC or admin login, you can bootstrap a dev user & PAT via `docker compose exec api python -m ulakrss.cli bootstrap-dev-user`.)*

---

## Self-Hosting Tips

### Using Self-Hosted / Private LLMs (Ollama, vLLM, LiteLLM Proxy)
By default, UlakRSS blocks outbound requests to loopback, RFC1918 private IPs, and Tailscale/CGNAT (`100.64.0.0/10`) ranges to prevent SSRF. To allow a self-hosted LLM gateway, explicitly allowlist it in `.env`:

```dotenv
LLM_ALLOWED_PRIVATE_ENDPOINTS=http://ollama:11434,http://100.64.1.10:4000
```

> **Linux + Tailscale Note:** On native Linux Docker hosts where containers cannot reach Tailscale MagicDNS (`100.100.100.100`) or `tailscale0` across the Docker bridge, ensure `firewalld` allows Docker bridge masquerading or use a local `docker-compose.override.yml` with `network_mode: host` on `migrate`, `api`, and `worker`.

### Running Behind a Reverse Proxy (Nginx, Caddy, Traefik)
1. Set `APP_BASE_URL=https://rss.example.com` and `SESSION_COOKIE_SECURE=true` in `.env`.
2. Set `TRUSTED_PROXY_IPS` to your proxy's IP/CIDR (e.g., `172.18.0.1/32` or `10.0.0.0/8`) so `ADMIN_LOGIN_ALLOWED_IPS` and auth rate limiting see the real client IP via `X-Forwarded-For`.
3. **Disable response buffering** for Server-Sent Events (`/api/v1/snapshots/{id}/stream` and `/api/v1/chat/stream`). UlakRSS sends `X-Accel-Buffering: no`, and on Nginx you should also set `proxy_buffering off;` and `proxy_read_timeout 300s;`.

### Connecting MCP Clients (Claude Desktop, Cursor, etc.)
The MCP server runs as an isolated, **zero-secret** container (`ulakrss.mcp.app:app`, port `8001`) that holds no database credentials or encryption keys and communicates exclusively with `api` over internal HTTP:

1. Start the opt-in MCP container via Docker Compose (or set `mcp.enabled=true` in Helm):
   ```bash
   docker compose --profile mcp up -d
   ```
2. Create a **Personal Access Token** with the `mcp` scope in **Settings → Personal Access Tokens**.
3. Point your Streamable HTTP MCP client at `http://localhost:8001/mcp/` (or your dedicated MCP Ingress) with header:
   ```text
   Authorization: Bearer <your-ulakrss-pat>
   ```

---

## Kubernetes Deployment (Helm)

Prebuilt Helm charts are published both as a **classic Helm repository** (`https://mmtechslv.github.io/ulakrss`) and as an **OCI artifact** (`oci://ghcr.io/mmtechslv/charts/ulakrss`) with least-privilege component isolation:
- Separate **`web`** Deployment (zero-secret static UI on `ingress` — `/api/v1/*` is **not** exposed on the main Ingress)
- Separate **`api`** Deployment (internal by default; expose via dedicated opt-in **`apiIngress`** with its own `ingressClassName`, host, and TLS)
- Separate **`worker`** Deployment (horizontally scalable on PostgreSQL)
- Optional standalone zero-secret **`mcp`** Deployment (`mcp.enabled=true`) with its own opt-in **`mcp.ingress`** (talks exclusively to `api` internally)

```bash
# Classic Helm repo (Artifact Hub compatible; --devel required for alpha/beta)
helm repo add ulakrss https://mmtechslv.github.io/ulakrss
helm repo update
helm upgrade --install ulakrss ulakrss/ulakrss --devel \
  --namespace ulakrss --create-namespace \
  --set postgresql.enabled=true \
  --set postgresql.auth.password="<db-password>" \
  --set config.appBaseUrl="https://rss.example.com" \
  --set secrets.encryptionKey="<fernet-key>"

# Or install directly via OCI
helm upgrade --install ulakrss oci://ghcr.io/mmtechslv/charts/ulakrss \
  --version 0.4.0-alpha \
  --namespace ulakrss --create-namespace \
  --set postgresql.enabled=true \
  --set postgresql.auth.password="<db-password>" \
  --set config.appBaseUrl="https://rss.example.com" \
  --set secrets.encryptionKey="<fernet-key>"
```

See **[`charts/ulakrss/README.md`](charts/ulakrss/README.md)** for full production examples (external PostgreSQL, `existingSecret`, stateless S3 archives, Ingress with SSE annotations, and single-node k3s setup).

> **Scaling Note:** Scale `worker.replicaCount > 1` only when backed by **PostgreSQL** (`FOR UPDATE SKIP LOCKED`). Keep `worker.replicaCount=1` when using SQLite.

---

## Key Environment Variables

See [`.env.example`](.env.example) for the full annotated list.

| Variable | Default | Description |
| :--- | :--- | :--- |
| `DATABASE_URL` | `sqlite+aiosqlite:///./data/ulakrss.db` | SQLite or PostgreSQL (`postgresql+asyncpg://...`) connection string |
| `ENCRYPTION_KEY` | *(required)* | Fernet key for encrypting BYOK/global LLM API keys and session cookies |
| `APP_BASE_URL` | `http://localhost:8000` | Public base URL of your UlakRSS instance |
| `SESSION_COOKIE_SECURE` | `false` | Set `true` when serving over HTTPS |
| `OIDC_ISSUER_URL` / `OIDC_CLIENT_ID` / `OIDC_CLIENT_SECRET` | *(empty)* | OpenID Connect provider settings (Discovery + PKCE) |
| `ADMIN_USERNAME` / `ADMIN_PASSWORD` | *(empty)* | Enables local `main_admin` login at `/admin/login` |
| `ADMIN_LOGIN_ALLOWED_IPS` | `127.0.0.1/32,::1/128` | CIDRs allowed to access `/api/v1/admin/auth/login` |
| `TRUSTED_PROXY_IPS` | *(empty)* | Reverse-proxy CIDRs trusted for `X-Forwarded-For` |
| `LLM_ALLOWED_PRIVATE_ENDPOINTS` | *(empty)* | Private/LAN/Tailscale LLM base URLs or CIDRs exempted from SSRF blocks |
| `ARCHIVE_STORAGE_BACKEND` | `filesystem` | `filesystem` (local/PVC) or `s3` (S3-compatible object storage) |

---

## Documentation

- **Roadmap (including Flutter Android & iOS Apps):** [ROADMAP.md](ROADMAP.md)
- **System Architecture & Diagrams:** [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
- **Contributing & Local Development Guide:** [CONTRIBUTING.md](CONTRIBUTING.md)
- **Technical Specification & Roadmap:** [docs/SPEC.md](docs/SPEC.md)
- **Flutter / Mobile Client Integration:** [docs/FLUTTER_CLIENT.md](docs/FLUTTER_CLIENT.md)
- **Changelog & Versioning (SemVer):** [CHANGELOG.md](CHANGELOG.md) (Current: `0.4.0-alpha`)
- **Progress Tracker:** [TODO.md](TODO.md)
- **AI Agent Engineering Guide:** [AGENTS.md](AGENTS.md)

## License

Licensed under the terms in [LICENSE](LICENSE).
