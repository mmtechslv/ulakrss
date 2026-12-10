# Changelog

All notable changes to **UlakRSS** will be documented in this file.

This project adheres to [Semantic Versioning (SemVer 2.0.0)](https://semver.org/) and follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [0.4.0-alpha] - 2026-12-10

### Added
- **Action Queue Web UI & Mid-Run Cancellation:** Added a dedicated **Queue** sidebar tab (`QueueView`) with a live active-job badge, status filters, auto-polling, and one-click mid-run cancellation (`GET /api/v1/queue`, `POST /api/v1/queue/{kind}/{id}/cancel`, `POST /api/v1/snapshots/{id}/cancel`) for AI dashboard digests and PDF archives. Cancelled jobs clear their worker `claim_token` lease so late results are discarded and SSE streams close cleanly.
- **Refresh Digest 3s Cooldown & Deduplication:** Added a synchronous click lock and 3-second animated cooldown countdown on the **Refresh Digest** button (`DashboardsView`), backed by server-side deduplication of active (`pending`/`generating`) on-demand snapshots.
- **Classic Helm Repository & Artifact Hub Integration:** Added GitHub Pages Helm chart repository publishing (`https://mmtechslv.github.io/ulakrss`), Artifact Hub Verified Publisher metadata (`charts/artifacthub-repo.yml` + `Chart.yaml` annotations), and automated dual app (`v*`) / Helm chart (`ulakrss-*`) GitHub Releases.

### Fixed
- **YAKE Auto-Tagging:** Stripped URLs and RSS link-aggregator boilerplate (`Article URL:`, `Comments URL:`, `Points:`, `# Comments:`) before keyword extraction in `extract_tags_yake` (`src/ulakrss/services/tagging.py`).
- **Helm Config/Secret Rollouts:** Added `checksum/config` and `checksum/secret` pod template annotations to `deployment-api.yaml` and `deployment-worker.yaml` so `helm upgrade` rolls pods automatically when config or secrets change.

## [0.3.0-alpha] - 2026-12-10

### Added
- **Standalone Zero-Secret MCP Container/Pod (`ulakrss.mcp.app:app`):** Separated MCP from the main `api` process into an isolated container/Deployment that holds zero DB credentials, zero `ENCRYPTION_KEY`, and zero OIDC/admin secrets, forwarding caller Bearer PATs exclusively to `api` over internal HTTP (`ULAKRSS_API_URL`, `GET /api/v1/auth/mcp-check`, `POST /api/v1/dashboards/adhoc-digest`).
- **Dedicated Zero-Secret Web UI Pod & Split Ingresses (`ulakrss.web_app:app`):** Added a static Web UI Deployment (`web.enabled=true`) serving only `web/dist` and runtime `/config.js`, keeping `/api/v1/*`, `/docs`, and `/mcp` physically unreachable from the main `ingress`. Added separate opt-in `apiIngress` and `mcp.ingress` Helm resources, `API_PUBLIC_URL`, `SESSION_COOKIE_DOMAIN`, `ENABLE_API_DOCS`, and strict zero-trust `NetworkPolicy` isolation for `mcp` and `web` pods.
- **CI/CD & OCI Publishing:** Re-enabled automated GitHub Actions CI (SQLite + PostgreSQL 16 + `bun` + Helm + Docker), added multi-arch (`linux/amd64`, `linux/arm64`) GHCR container image publishing (`ghcr.io/mmtechslv/ulakrss`), and added OCI Helm chart publishing (`oci://ghcr.io/mmtechslv/charts/ulakrss`).
- **Documentation:** Reorganized `README.md` for self-hosters, added `CONTRIBUTING.md`, `ROADMAP.md`, `docs/ARCHITECTURE.md` (with Mermaid diagrams), and `charts/ulakrss/README.md`.

### Fixed
- **PostgreSQL Migrations:** Switched `alembic/env.py` to transaction-scoped `pg_advisory_xact_lock` inside `context.begin_transaction()` to serialize concurrent Kubernetes initContainers without interfering with externally managed SQLAlchemy transactions.

## [0.2.0-alpha] - 2026-12-10

### Added
- **Automatic News Tagging (`yake` + Optional Mini AI Model):** Automatically tags fetched articles during ingestion using local YAKE keyword extraction by default or an optional small/mini LLM (with YAKE fallback), plus per-user tag overrides (`user_entry_states.ai_tags`), Reader `#tag` filter/pills, and re-tagging endpoints.
- **Global Admin AI Providers, Dedicated AI Groups & BYOK Lockout:** Admin-managed `global_ai_configs`, system tagging policy (`system_settings`), dedicated `ai_groups`, and `ai_managed_by_admin` lockout that routes managed users to admin-configured models while hiding/locking personal BYOK setup (`403 Forbidden`).
- **Smart Multi-Week Agent Chat Retrieval:** Dual-DB OR-BM25 search (`match_any=True`), stopword stripping, natural-language timeframe inference (up to 90d), tag-aware matching + explicit `#tag` scoping in Chat UI, chronological weekly bucket spreading (`limit=30`), and sanitized `tags` attributes on `<untrusted_article>` XML blocks.
- **shadcn/ui Web UI & Brand Logo:** Rebuilt Web UI with Tailwind CSS v4 + shadcn/ui components, dark/light theme support, and custom UlakRSS branding.
- **Admin Auth, Diagnostics & Hardening:** IP-restricted local `main_admin` password login (`/admin/login`) with max-1 OIDC admin delegation, feed-health & worker diagnostics tab, auth endpoint rate limiting, SSE-safe security headers, worker stale-job recovery, and `fetch_locked_until` feed claim leases.

### Fixed
- **Security & Reliability:** Enforced outbound SSRF checks on LLM base URLs/redirects, atomic rotating refresh token consumption, strict `TRUSTED_PROXY_IPS` client IP extraction, and WeasyPrint archive SSRF/streaming hardening.
- **Packaging & Linux Docker:** Anchored `/lib/` in `.gitignore` so `web/src/lib/utils.ts` is tracked, switched `docker-compose.yml` to a named `ulakrss_data` volume for non-root Linux (`uid 10001`) permissions, and set `LITELLM_LOCAL_MODEL_COST_MAP=True` in `Dockerfile`.

## [0.1.0-alpha] - 2026-12-09

### Added
- **Core RSS & Dual-DB Engine:** Async FastAPI + SQLAlchemy 2.0 backend with full SQLite (WAL + FTS5) and PostgreSQL (`asyncpg` + `tsvector` GIN + `FOR UPDATE SKIP LOCKED`) parity and Alembic batch migrations (`0001_initial_schema`, `0002_refresh_tokens`).
- **Security Controls:** SSRF-safe HTTP fetching with per-hop redirect validation, `nh3` server-side HTML sanitization with 1×1 tracking-pixel removal, Fernet-encrypted secrets at rest, SHA-256 PAT hashing, and `<untrusted_article>` XML prompt-injection guardrails.
- **Multi-Client Authentication:** OIDC Discovery + Authorization Code + PKCE + JIT user provisioning, `HttpOnly` encrypted web sessions, scoped Personal Access Tokens (PATs), and Flutter/mobile JWT + rotating refresh tokens with replay-attack family revocation.
- **Feed Ingestion & Reader API:** Polite feed poller (`ETag`, `If-Modified-Since`, `304`, exponential backoff + `Retry-After`), shared-feed deduplication, cursor-paginated `/api/v1/entries`, full-text search, OPML 2.0 import/export, feed auto-discovery, and bulk mark-as-read.
- **AI Smart Dashboards & Agent Chat:** BYOK encrypted AI provider configs (`/api/v1/ai-configs`), provider-agnostic LiteLLM integration, structured digest outputs with grounded citations, on-demand `202 Accepted` + SSE streaming (`/api/v1/snapshots/{id}/stream`), opt-in cron scheduling + retention pruning, and SSE agent chat (`/api/v1/chat/stream`).
- **Native `/mcp` Server:** PAT-authenticated Streamable HTTP MCP server exposing `list_subscriptions`, `search_entries`, `get_dashboard_digest`, and `trigger_digest`.
- **Opt-In WeasyPrint PDF Archiving:** Multi-user deduplicated PDF archiving with SSRF-safe `url_fetcher` (`file://` disabled) and pluggable `filesystem` & `s3` storage backends.
- **Web UI, Packaging & CI:** TypeScript Web UI managed with `bun` (`web/`), multi-stage `Dockerfile`, `docker-compose.yml` (SQLite default + `--profile postgres`), Kubernetes Helm chart (`charts/ulakrss`), and GitHub Actions CI.
