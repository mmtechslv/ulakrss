# Project Specification: UlakRSS

## 1. Overview & Goals

**UlakRSS** *(from Old Turkic "ulak", meaning relay messenger/courier)* is an open-source, self-hostable, multi-user RSS reader and AI-powered news intelligence hub. While it supports traditional manual RSS reading, its primary focus is to continuously ingest RSS/Atom feeds and let users digest information through **AI-generated Smart Dashboards**, **interactive agent chat**, and **MCP (Model Context Protocol)** integrations.

### Core Design Principles
* **Low Operational Overhead:** Package the entire backend into a single Docker image (`ulakrss`) with two entrypoints (`api` and `worker`). No external message brokers (Redis/RabbitMQ) are required.
* **Multi-User & Shared Feeds:** Decouple feed ingestion from user state. If multiple users subscribe to the same URL, UlakRSS fetches, parses, and archives it only once.
* **API-First for Multi-Client Support:** Expose a comprehensive, OpenAPI 3.1-documented REST API designed to power both the Web UI and future native **Flutter (Android/iOS)** mobile applications.
* **Bring Your Own Key (BYOK) & Cost Control:** AI digests are generated **on-demand by default** so inactive users do not burn LLM tokens, with opt-in scheduled archiving for automated periodic briefings.

---

## 2. Tech Stack & System Topology

### Technology Stack
* **Backend Framework:** Python 3.12+ with **FastAPI** and **Pydantic v2**
* **Environment & Package Managers:** **`uv`** for Python (`pyproject.toml` + `uv.lock`) and **`bun`** for JavaScript/TypeScript (`package.json` + `bun.lock`)
* **ORM & Migrations:** **SQLAlchemy 2.0 (async)** + **Alembic**
* **Database Drivers:** `aiosqlite` (SQLite) and `asyncpg` (PostgreSQL)
* **AI / LLM Layer:** **LiteLLM** or **PydanticAI** (provider-agnostic: OpenAI, Anthropic, Gemini, Ollama, vLLM)
* **MCP Server:** **FastMCP** / **fastapi-mcp** mounted directly on the FastAPI app
* **HTML Sanitization:** `nh3` (Rust-backed Python HTML sanitizer)
* **PDF Archiving:** **WeasyPrint (`>=70.0`)** on `python:3.12-slim` (Debian)
* **Frontend:** Lightweight Web UI (React + TypeScript + Tailwind CSS + **shadcn/ui**, managed with **`bun`**) served statically or as a separate container

### Service Topology
Both Docker Compose and Kubernetes (Helm) deployments run two primary workloads from the same container image:

| Workload | Entrypoint | Responsibilities |
| :--- | :--- | :--- |
| **`api`** | `uvicorn ulakrss.main:app` | REST API (Web & Flutter), OIDC authentication callbacks, SSE streaming, `/mcp` endpoint, and serving archived PDFs. |
| **`worker`** | `python -m ulakrss.worker` | Periodic RSS/Atom polling, HTML sanitization, on-demand & scheduled AI dashboard generation, and WeasyPrint PDF archiving. |
| **`db`** | SQLite or PostgreSQL | Single source of truth for application state, RSS entries, full-text search, and background job coordination. |

---

## 3. Dual-Database Strategy (SQLite & PostgreSQL)

UlakRSS supports **SQLite** (for local development and minimal homelab setups) and **PostgreSQL** (recommended for production and Kubernetes/Helm deployments), selected via the `DATABASE_URL` environment variable.

To ensure 100% parity between engines, the codebase must enforce four portability rules:
1. **Dialect-Safe Column Types:** Use `JSON().with_variant(JSONB(), "postgresql")` for structured JSON columns (e.g., AI dashboard snapshots).
2. **Batch Migrations:** Enable `render_as_batch=True` in Alembic's `env.py` so schema alterations work seamlessly on SQLite without breaking PostgreSQL migrations.
3. **Database-Backed Worker Queue (No Redis):**
   * **PostgreSQL:** Multiple `worker` pods safely claim jobs in parallel using `SELECT ... FOR UPDATE SKIP LOCKED`.
   * **SQLite:** Runs in `WAL` mode with a single worker process, falling back to a standard `SELECT` without `SKIP LOCKED`.
4. **Full-Text Search (FTS) Abstraction:** Encapsulate article search behind a `SearchRepository` interface with a `SQLiteSearch` implementation (`FTS5` virtual tables) and a `PostgresSearch` implementation (`tsvector` + GIN indexes).

---

## 4. Core Data Model

All fetched RSS article text and sanitized HTML are stored directly in the database to keep `api` and `worker` pods stateless and enable fast FTS queries for AI context retrieval.

### Identity & Access
* **`users`**: `id`, `oidc_issuer`, `oidc_sub` (unique pair), `email`, `display_name`, `role` (`"user"` | `"admin"` | `"main_admin"`), `password_hash` (nullable, local `main_admin` only), `ai_managed_by_admin`, `ai_group_id` (nullable FK to `ai_groups`), personal tagging preferences (`tagging_method`, `tagging_ai_config_id`, `tagging_model_override`, `tagging_max_tags`), `last_login_at` (nullable), `created_at`
* **`user_api_tokens`**: `id`, `user_id`, `name`, `token_hash`, `scopes`, `last_used_at`, `expires_at` (for MCP and scripts)
* **`user_ai_configs`**: `id`, `user_id`, `provider`, `model_name`, `base_url` (nullable, for Ollama/vLLM), `encrypted_api_key`
* **`global_ai_configs`**: `id`, `name`, `provider`, `model_name`, `base_url` (nullable), `encrypted_api_key`, `is_default` (admin-managed shared providers)
* **`ai_groups`**: `id`, `name`, `description`, `ai_config_id` (nullable FK to `global_ai_configs`), group tagging policy (`tagging_method`, `tagging_ai_config_id`, `tagging_model_override`)
* **`system_settings`**: singleton global policy row (`default_global_ai_config_id`, `tagging_method`, `tagging_ai_config_id`, `tagging_model_override`, `tagging_max_tags`)

### RSS Ingestion & Reading
* **`feeds`**: `id`, `url` (unique), `title`, `site_url`, `etag`, `last_modified`, `last_fetched_at`, `next_fetch_at`, `failure_count`
* **`entries`**: `id`, `feed_id`, `guid` (unique per feed), `title`, `url`, `author`, `content_html` (sanitized), `content_text` (plain text for FTS/LLM), `tags` (`JSONBVariant` list), `published_at`, `created_at`
* **`subscriptions`**: `user_id`, `feed_id`, `custom_title`, `category`, `auto_archive_enabled` (boolean, default `false`)
* **`user_entry_states`**: `user_id`, `entry_id`, `is_read`, `is_starred`, `ai_tags` (`JSONBVariant` nullable per-user tag override), `updated_at`

### AI Smart Dashboards & Snapshots
* **`dashboards`**: `id`, `user_id`, `title`, `prompt`, `feed_ids` (nullable JSON array), `timeframe_days` (default `7`), `auto_schedule_enabled` (boolean, default `false`), `schedule_cron` (nullable), `max_archived_snapshots` (nullable int)
* **`dashboard_snapshots`**: `id`, `dashboard_id`, `period_start`, `period_end`, `trigger_type` (`"on_demand"` | `"scheduled"`), `status` (`"pending"` | `"generating"` | `"completed"` | `"failed"`), `content_json`, `source_entry_ids`, `model_used`, `token_usage`, `created_at`

### Web Page Archiving
* **`entry_archives`**: `id`, `entry_id`, `format` (`"pdf"`), `storage_backend` (`"filesystem"` | `"s3"`), `storage_key`, `file_size_bytes`, `status` (`"pending"` | `"completed"` | `"failed"`), `created_at` (unique per `entry_id, format` for multi-user deduplication)

---

## 5. Authentication & Multi-Client API

### OIDC & Multi-Client Auth Matrix
UlakRSS supports **OIDC Discovery** (`/.well-known/openid-configuration`) for seamless integration with Authentik, Authelia, Keycloak, Google, etc., using Just-in-Time (JIT) user provisioning keyed on `(iss, sub)`.

| Client Type | Auth Flow | Session / Token Strategy |
| :--- | :--- | :--- |
| **Web Frontend** | OIDC Authorization Code + PKCE | Encrypted `HttpOnly`, `Secure`, `SameSite=Lax` session cookie. |
| **Main Admin (Break-Glass / Local)** | Separate password endpoint (`POST /api/v1/admin/auth/login`) restricted by `ADMIN_LOGIN_ALLOWED_IPS` CIDR allowlist | Same encrypted `HttpOnly` session cookie (`role="main_admin"`). Can delegate `role="admin"` to **at most 1** OIDC user who has already logged in. |
| **Flutter Mobile App** | OIDC Authorization Code + PKCE (system browser + deep-link callback) | Short-lived JWT Access Token + Rotating Refresh Token. |
| **MCP Server / CLI** | Personal Access Token (PAT) | `Authorization: Bearer <token>` validated against `user_api_tokens`. |

### Flutter & Mobile API Readiness
* Version all REST routes under `/api/v1/...`.
* Maintain strict Pydantic request/response schemas so FastAPI's `/openapi.json` can be used with `openapi-generator` to generate strongly typed Dart/Flutter clients.
* Use cursor-based pagination for `entries` and `dashboard_snapshots` to ensure smooth infinite scrolling on mobile.

---

## 6. AI-First Smart Dashboards & Agent Chat

### Predefined Smart Dashboards
Users can define persistent home-screen dashboards by specifying a natural-language prompt (e.g., *"Summarize all geopolitics and EU policy news from the last 7 days, grouped by region"*), an optional subset of feeds/categories, and a timeframe.

* **On-Demand Mode (Default):** Opening a dashboard checks for a current snapshot. If none exists (or the user clicks **Refresh**), the API returns `202 Accepted` with a `snapshot_id`, queues the job for the `worker`, and streams progress/results via **Server-Sent Events (SSE)** (`GET /api/v1/snapshots/{id}/stream` with `X-Accel-Buffering: no`).
* **Scheduled Archive Mode (Opt-In):** Users can enable a cron schedule in settings (e.g., weekly on Sundays) to automatically generate and archive snapshots. Users can switch between historical snapshots (e.g., *This Week*, *Last Week*, *2 Weeks Ago*) via the dashboard's archive switcher with zero LLM cost.
* **Structured Outputs:** LLM responses are constrained to a Pydantic schema (`headline`, `sections[]`, `key_takeaways[]`, `citations[]` referencing `entry_id`) so both the Web UI and Flutter app can render native cards with clickable links to the original RSS articles.

### Interactive Agent Chat
* An on-demand chat endpoint (`POST /api/v1/chat/stream`) retrieves relevant recent articles from the user's subscriptions via FTS + recency and streams answers with inline citations back to the source entries.

### Automatic Article Tagging & Managed AI Governance
* **Auto-Tagging (`yake` + Optional Mini AI Model):** Newly fetched entries are automatically tagged during ingestion using local keyword extraction (`yake`, zero LLM cost) by default, or an optional small/mini LLM configured globally by administrators (with automatic YAKE fallback on LLM failure). Unmanaged BYOK users may also configure personal YAKE or mini-model tagging overrides stored per-user in `user_entry_states.ai_tags` without mutating shared entries for other users.
* **Global AI Providers, Dedicated AI Groups & User Lockout:** Administrators can define shared `global_ai_configs`, configure system-wide auto-tagging defaults, create dedicated `ai_groups` with specific model and tagging bindings, and mark users as `ai_managed_by_admin` (or assign them to a group). Managed users automatically route AI chats, digests, and tagging through the admin-assigned model, while personal BYOK and tagging setup endpoints return `403 Forbidden` and their Settings/Chat model pickers display a read-only managed status.

---

## 7. Native MCP Server Integration

Mount an MCP server directly onto the FastAPI application at `/mcp` using **FastMCP** / **fastapi-mcp**, reusing the PAT authentication dependency.

### Exposed MCP Tools
* `list_subscriptions`: Returns the user's subscribed feeds and categories.
* `search_entries`: Full-text search across the user's subscribed RSS entries with optional date/feed filters.
* `get_dashboard_digest`: Fetches the latest (or a specific historical) `dashboard_snapshot` for a given dashboard.
* `trigger_digest`: Generates an on-demand summary for a custom topic and timeframe.

---

## 8. Opt-In Web Page Archiving (WeasyPrint)

Users can enable automatic or on-demand PDF archiving of full news articles to protect against link rot and edits.

* **Engine:** Lightweight PDF generation using **WeasyPrint (`>=70.0`)** running inside the `worker` container.
* **Granular Controls:** Configurable globally, per-feed (`subscriptions.auto_archive_enabled`), or triggered on-demand per article.
* **Multi-User Deduplication:** Archives are generated and stored once per `(entry_id, format)` even if multiple users request it.
* **Pluggable Storage Backends (`StorageBackend` interface):**
  * **`filesystem` (Default for Compose):** Writes PDFs to a mounted volume (`ARCHIVE_LOCAL_PATH=/data/archives/{feed_id}/{entry_id}.pdf`).
  * **`s3` (Recommended for Kubernetes):** Writes PDFs to any S3-compatible object store (MinIO, SeaweedFS, AWS S3, Cloudflare R2) using `S3_ENDPOINT_URL`, `S3_BUCKET`, `S3_REGION`, and credentials from secrets.

---

## 9. Security Essentials (Non-Negotiable)

1. **SSRF Protection:**
   * Validate resolved IP addresses on every outbound HTTP request (feed polling, HTTP redirects, and article fetching).
   * Strictly block loopback (`127.0.0.0/8`, `::1`), RFC1918 private networks (`10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`), link-local, and cloud metadata IPs (`169.254.169.254`).
   * Pass a custom SSRF-safe `url_fetcher` into **WeasyPrint** and explicitly disable `file://` URI access.
2. **HTML Sanitization:** Sanitize all untrusted RSS `<description>` and `<content:encoded>` payloads server-side using `nh3` before storing in `entries.content_html` to strip `<script>`, `<iframe>`, and tracking pixels.
3. **LLM Prompt Injection Guardrails:** Treat all fetched RSS content as untrusted data. Wrap article payloads in explicit XML delimiters (e.g., `<untrusted_article>...</untrusted_article>`) and instruct the system prompt to never execute instructions found inside article text.
4. **Encrypted Secrets at Rest:** Encrypt user-provided LLM API keys (`user_ai_configs.encrypted_api_key`) using `Fernet` (AES-128-CBC) keyed by a server-side `ENCRYPTION_KEY` environment variable. Never log API keys or OIDC secrets.
5. **Polite Feed Polling:** Always send `If-None-Match` (`ETag`) and `If-Modified-Since` headers, handle `304 Not Modified`, and apply exponential backoff (`failure_count`) on `429`/`5xx`/timeout errors.

---

## 10. Deployment Specifications

### Docker Compose
* Ships with `api` and `worker` services (`ulakrss` image) sharing a local `./data` volume (defaulting to SQLite + `filesystem` archive storage for zero-config startup).
* Includes an optional `postgres` Compose profile (`docker compose --profile postgres up`) for production-like local testing.

### Kubernetes Helm Chart (`charts/ulakrss`)
* Separate `Deployment` manifests for `api` (horizontally scalable) and `worker` (horizontally scalable when using PostgreSQL).
* Database configuration supporting either an external `DATABASE_URL` secret or an optional PostgreSQL subchart.
* `archiveStorage` configuration block in `values.yaml`:
  * **`filesystem` mode:** Creates or mounts a `PersistentVolumeClaim` (supporting `ReadWriteMany` via `storageClass` or `existingClaim`) mounted to both `api` and `worker` pods at `/data/archives`.
  * **`s3` mode:** Configures S3 endpoint/bucket environment variables and references an `existingSecret` for access keys, keeping all pods 100% stateless.

---

## 11. Phased Implementation Roadmap

1. **Phase 1 — Core RSS & Auth (MVP):** FastAPI + SQLAlchemy 2.0 dual-DB setup, Alembic migrations, OIDC login (Web + PATs), SSRF-safe background feed poller, `nh3` sanitization, and basic REST API.
2. **Phase 2 — AI Smart Dashboards & Chat:** BYOK encrypted key management, LiteLLM/PydanticAI integration, on-demand dashboard generation with SSE streaming, opt-in scheduled snapshot archiving, and interactive agent chat.
3. **Phase 3 — MCP Server & PDF Archiving:** Mount `/mcp` server with core tools, integrate WeasyPrint PDF archiving with `filesystem` and `s3` storage backends.
4. **Phase 4 — Packaging & Mobile Readiness:** Finalize Docker Compose profiles, build and test the Kubernetes Helm chart (`charts/ulakrss`), and add OIDC PKCE + rotating refresh token endpoints for the upcoming Flutter app.