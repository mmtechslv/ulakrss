# UlakRSS — Project TODO & Progress Tracker

Tracks implementation progress against [docs/SPEC.md](docs/SPEC.md).

---

## Phase 1 — Core RSS & Auth (MVP)

### Completed
- [x] Project scaffolding with `uv` (Python 3.12+), `pyproject.toml`, `.env.example`, `docs/SPEC.md`, and `AGENTS.md`
- [x] Dual-DB SQLAlchemy 2.0 async layer (`aiosqlite` with WAL/FK pragmas & `asyncpg`) + dialect-safe `JSONBVariant` & `UTCDateTime`
- [x] Core ORM data model for all 10 tables (`users`, `user_api_tokens`, `user_ai_configs`, `feeds`, `entries`, `subscriptions`, `user_entry_states`, `dashboards`, `dashboard_snapshots`, `entry_archives`)
- [x] Async Alembic migration setup (`render_as_batch=True`) & initial migration (`0001_initial_schema`) with SQLite FTS5 virtual table/triggers and PostgreSQL `tsvector` GIN index
- [x] Security primitives: Fernet `SecretBox`, SHA-256 PAT generation/verification, and RFC 7636 PKCE (`S256`) helpers
- [x] SSRF protection (`ulakrss.core.ssrf`): scheme/host/IP blocking (loopback, RFC1918, CGNAT, link-local, cloud metadata `169.254.169.254`, IPv4-mapped IPv6), per-hop redirect validation, and response byte limit
- [x] Server-side HTML sanitization (`ulakrss.core.sanitizer`): `nh3` allowlist, 1×1 tracking-pixel removal, and plain-text extraction for FTS/LLM
- [x] Authentication: OIDC Discovery + Authorization Code + PKCE + JWKS ID-token validation + JIT user provisioning on `(iss, sub)`
- [x] Multi-client auth dependencies: encrypted `HttpOnly` session cookies and `Authorization: Bearer` PATs with scope checks
- [x] Dual-DB repositories: `SearchRepository` (`SQLiteSearch` FTS5 / `PostgresSearch` `tsvector`) and worker feed claiming (`FOR UPDATE SKIP LOCKED` on PostgreSQL / plain `SELECT` on SQLite)
- [x] RSS/Atom feed parser and polite background poller (`ETag`/`If-None-Match`, `If-Modified-Since`, `304 Not Modified`, exponential backoff + `Retry-After`)
- [x] FastAPI `/api/v1` endpoints: `/health`, `/auth/oidc/*`, `/auth/logout`, `/auth/me`, `/auth/tokens`, `/subscriptions` (shared-feed deduplication), `/entries` (cursor pagination, FTS search, read/star states)
- [x] Worker runtime entrypoint (`python -m ulakrss.worker`) with graceful shutdown
- [x] Automated async `pytest` test suite (35 passing tests) and `ruff` linting

### Remaining (Phase 1 Polish)
- [x] OPML subscription import & export endpoints (`POST /api/v1/subscriptions/import/opml`, `GET /api/v1/subscriptions/export/opml`)
- [x] Feed URL auto-discovery from site HTML (`<link rel="alternate" type="application/rss+xml|atom+xml">`) via SSRF-safe fetch
- [x] Bulk mark-as-read endpoint (by feed, category, or all entries)
- [x] PostgreSQL integration tests verifying `asyncpg`, `FOR UPDATE SKIP LOCKED`, and `PostgresSearch` (`tsvector` + GIN) (`tests/test_postgres_integration.py`)

---

## Phase 2 — AI Smart Dashboards & Interactive Agent Chat

- [x] User BYOK AI provider config CRUD (`/api/v1/ai-configs`) storing Fernet-encrypted API keys in `user_ai_configs`
- [x] Provider-agnostic LLM client integration (**LiteLLM**) supporting OpenAI, Anthropic, Gemini, Ollama, and vLLM
- [x] Prompt-injection guardrails wrapping RSS content in `<untrusted_article>...</untrusted_article>` delimiters with hardened system prompts
- [x] Structured dashboard output schema (`headline`, `sections[]`, `key_takeaways[]`, `citations[]` referencing `entry_id`)
- [x] Smart Dashboards CRUD (`/api/v1/dashboards`) and cursor-paginated snapshot history (`/api/v1/dashboards/{id}/snapshots`)
- [x] On-demand snapshot generation: `202 Accepted` queueing, worker job claiming for `pending` snapshots, and SSE streaming (`GET /api/v1/snapshots/{id}/stream` with `X-Accel-Buffering: no`)
- [x] Opt-in cron scheduling (`auto_schedule_enabled`, `schedule_cron`) and snapshot retention pruning (`max_archived_snapshots`) in the worker
- [x] Interactive Agent Chat (`POST /api/v1/chat/stream`) retrieving recent/FTS-matched subscribed entries and streaming cited responses
- [x] Unit & integration tests for BYOK crypto handling, dashboard snapshot lifecycle, SSE streaming, and chat retrieval

---

## Phase 3 — Native MCP Server & Opt-In PDF Archiving

- [x] Mount native MCP server at `/mcp` (`mcp` v2 `MCPServer` Streamable HTTP) reusing PAT authentication & `mcp` scope
- [x] Implement MCP tools:
  - [x] `list_subscriptions`
  - [x] `search_entries`
  - [x] `get_dashboard_digest`
  - [x] `trigger_digest`
- [x] Implement pluggable `StorageBackend` abstraction:
  - [x] `filesystem` backend (`ARCHIVE_LOCAL_PATH=/data/archives/{feed_id}/{entry_id}.pdf`)
  - [x] `s3` backend (`S3_ENDPOINT_URL`, `S3_BUCKET`, `S3_REGION`, credentials)
- [x] Integrate **WeasyPrint (`>=70.0`)** in the worker with a custom SSRF-safe `url_fetcher` and `file://` disabled
- [x] Multi-user archive deduplication keyed on `(entry_id, format)`
- [x] Auto-archiving hook (`subscriptions.auto_archive_enabled`), on-demand archive trigger endpoint, and authenticated PDF serving endpoint (`/api/v1/entries/{entry_id}/archive`)
- [x] Tests for MCP tool scoping, SSRF-safe WeasyPrint `url_fetcher`, deduplication, and both storage backends

---

## Phase 4 — Web UI, Packaging & Mobile Readiness

### Web Frontend (`bun` + React + shadcn/ui)
- [x] Initialize React + TypeScript + Tailwind CSS v4 + **shadcn/ui** workspace managed with **`bun`** (`web/package.json`, `web/bun.lock`, `web/components.json`)
- [x] Auth flow (OIDC login/logout + PAT fallback), feed & subscription management (with OPML import/export), entry reader with search/filters & bulk mark-read
- [x] Smart Dashboard viewer, SSE refresh indicator, historical snapshot archive switcher, and interactive chat UI
- [x] Settings UI for BYOK AI configs, Personal Access Tokens, and per-feed PDF archiving
- [x] Static serving of `web/dist` directly from FastAPI (`main.py`) and frontend `bun test` suite

### Packaging & Deployment
- [x] Multi-stage `Dockerfile` (`oven/bun:1-slim` + `python:3.12-slim` + WeasyPrint system deps + `uv`) serving both `api` and `worker` entrypoints
- [x] `docker-compose.yml` with default SQLite + `./data` volume and optional `--profile postgres`
- [x] Kubernetes Helm chart (`charts/ulakrss`):
  - [x] Separate horizontally scalable `api` and `worker` `Deployment` manifests
  - [x] External `DATABASE_URL` secret & optional PostgreSQL subchart
  - [x] `archiveStorage` (`filesystem` PVC / `ReadWriteMany` and stateless `s3` mode with `existingSecret`)

### Flutter / Mobile Readiness & CI
- [x] Mobile OIDC PKCE flow (system browser + deep-link callback allowlist)
- [x] Short-lived JWT Access Token + Rotating Refresh Token endpoints with replay-attack family revocation
- [x] OpenAPI 3.1 schema export/validation test for Dart/Flutter client generation
- [x] GitHub Actions CI pipeline (`ruff`, `pytest` on SQLite, PostgreSQL 16 migration check, frontend `bun` build/test, Helm lint, Docker build)

---

## Phase 5 — Production Hardening, Observability & UX Polish

- [x] HTTP security headers middleware (SSE-safe pure ASGI) & configurable CORS (`CORS_ALLOWED_ORIGINS`)
- [x] Separate liveness (`/api/v1/health/live`) and DB readiness (`/api/v1/health`) probes
- [x] Worker stale-job recovery (`reclaim_stale_jobs`) for dashboard snapshots and PDF archives left stuck in `generating`
- [x] Helm chart hardening (`wait-for-db` init containers, `ServiceAccount`, optional `HPA` & `PodDisruptionBudget`, `NOTES.txt`)
- [x] IP-restricted local `main_admin` password login (`/api/v1/admin/auth/login`, `/admin/login`) & max-1 OIDC admin delegation
- [x] Interactive Chat UI feed/timeframe/model scoping, per-message citations, and AbortController cancel/clear controls
- [x] Admin feed-health & worker diagnostics dashboard view
- [x] Rate limiting for sensitive authentication endpoints (`/api/v1/admin/auth/login`, `/api/v1/auth/mobile/refresh`)
- [x] Automatic article tagging on ingestion via `yake` (default) or configurable small/mini AI models, with tag filtering & clickable pills in the Reader UI
- [x] Global admin-configured AI providers (`global_ai_configs`), system tagging policy (`system_settings`), dedicated managed AI groups (`ai_groups`), and BYOK lockout for admin-managed users
