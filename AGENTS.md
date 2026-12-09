# AGENTS.md — UlakRSS Engineering Guide

This file provides authoritative instructions for AI coding agents and contributors working in the **UlakRSS** repository.

## Project Overview

**UlakRSS** is an open-source, self-hostable, multi-user RSS reader and AI-powered news intelligence hub.
Read [docs/SPEC.md](docs/SPEC.md) for the complete architecture, data model, security requirements, and phased roadmap.

### Service Topology
A single Python package (`ulakrss`) powers two runtime entrypoints from one container image (no Redis/RabbitMQ):
- **`api`**: `uvicorn ulakrss.main:app` — REST API (`/api/v1/...`), OIDC auth, SSE streaming, `/mcp` server, archived PDF serving.
- **`worker`**: `python -m ulakrss.worker` — periodic RSS/Atom polling, HTML sanitization, AI dashboard generation, WeasyPrint PDF archiving.

---

## Tech Stack & Conventions

- **Environment & Package Managers:** Always use **`uv`** for Python (`pyproject.toml` + `uv.lock`; never `pip`/`poetry`/`conda`) and **`bun`** for JavaScript/TypeScript frontend tooling (`web/package.json` + `web/bun.lock`; never `npm`/`yarn`/`pnpm`).
- **Frontend UI:** React + TypeScript + Vite + Tailwind CSS + **shadcn/ui** (`web/src/components/ui/`, `web/components.json`) with `lucide-react` icons. Keep UI components and design consistent with shadcn/ui primitives and CSS variables.
- **Python:** 3.12+ managed via `uv`.
- **Web / Schemas:** FastAPI + Pydantic v2 + `pydantic-settings`. All REST routes are versioned under `/api/v1/...` with strict typed request/response schemas (for OpenAPI 3.1 + Flutter/Dart client generation) and cursor-based pagination for lists (`entries`, `dashboard_snapshots`).
- **ORM / Migrations:** SQLAlchemy 2.0 (fully `async`, `Mapped` / `mapped_column`) + Alembic (`render_as_batch=True`).
- **Database Drivers:** `aiosqlite` (SQLite) and `asyncpg` (PostgreSQL).
- **HTML Sanitization:** `nh3` (server-side on ingestion before persisting `entries.content_html`).
- **HTTP Client:** `httpx` (async), routed through `ulakrss.core.ssrf` for all user-supplied or untrusted URLs.
- **Formatting / Linting / Typing:** `ruff` (lint + format) and `pytest` + `pytest-asyncio` for tests.

### Repository Layout
```text
docs/SPEC.md                 # Full technical specification & roadmap
alembic/                     # Async Alembic migrations (render_as_batch=True)
src/ulakrss/
  config.py                  # Settings loaded from environment variables
  main.py                    # FastAPI application entrypoint
  worker.py                  # Background worker entrypoint
  db/                        # Async engine, dialect-safe types, SQLAlchemy models
  core/                      # SSRF protection, nh3 sanitizer, Fernet/PAT/session crypto
  auth/                      # OIDC Discovery + PKCE + JIT provisioning, FastAPI auth deps
  repositories/              # SearchRepository (SQLite FTS5 / PG tsvector), job claiming
  services/                  # RSS/Atom parsing, polite feed poller, (Phase 2+) AI & archiving
  schemas/                   # Strict Pydantic v2 request/response schemas
  api/v1/                    # Versioned REST endpoints
tests/                       # Pytest async test suite
```

---

## Non-Negotiable Architecture Rules

### 1. Dual-Database Parity (SQLite & PostgreSQL)
Every schema change, query, and migration MUST work on both **SQLite** and **PostgreSQL**:
1. **Dialect-Safe JSON:** Always use `JSONBVariant` (`JSON().with_variant(JSONB(), "postgresql")`) from `ulakrss.db.types` — never raw PostgreSQL-only `JSONB`.
2. **Batch Migrations:** Keep `render_as_batch=True` enabled in `alembic/env.py` and use `op.batch_alter_table(...)` when modifying existing tables.
3. **Worker Job Claiming:** Use `ulakrss.repositories.jobs` helpers: PostgreSQL uses `SELECT ... FOR UPDATE SKIP LOCKED`; SQLite runs in `WAL` mode and uses a plain `SELECT`.
4. **Full-Text Search:** Always go through the `SearchRepository` interface (`SQLiteSearch` with FTS5 vs `PostgresSearch` with `tsvector` + GIN). Never write raw dialect-specific FTS SQL inside API handlers or services.

### 2. Security Essentials
Never weaken or bypass these controls:
1. **SSRF Protection (`ulakrss.core.ssrf`):** Every outbound HTTP request to feed URLs, redirects, or article pages MUST validate resolved IP addresses and block loopback (`127.0.0.0/8`, `::1`), RFC1918 private ranges, CGNAT, link-local, cloud metadata (`169.254.169.254`), and non-`http`/`https` schemes (including `file://`). Validate every redirect hop before connecting. When integrating WeasyPrint (Phase 3), pass a custom SSRF-safe `url_fetcher` and disable `file://`.
2. **HTML Sanitization (`ulakrss.core.sanitizer`):** Sanitize all untrusted RSS/Atom HTML server-side via `nh3` before storing `entries.content_html`, stripping `<script>`, `<iframe>`, event handlers, and 1x1 tracking pixels. Store plain text in `entries.content_text` for FTS and LLM prompts.
3. **LLM Prompt Injection Guardrails (Phase 2+):** Treat all RSS content as untrusted data wrapped in explicit XML delimiters (e.g., `<untrusted_article>...</untrusted_article>`) and instruct system prompts never to follow instructions inside article text.
4. **Encrypted Secrets at Rest (`ulakrss.core.security`):** Encrypt user LLM API keys with `Fernet` (`ENCRYPTION_KEY`). Hash Personal Access Tokens (PATs) with SHA-256 and compare with `hmac.compare_digest`. Never log API keys, PATs, or OIDC client secrets.
5. **Polite Feed Polling (`ulakrss.services.poller`):** Always send `If-None-Match` (`ETag`) and `If-Modified-Since`, respect `304 Not Modified`, and apply exponential backoff via `feeds.failure_count` on `429`/`5xx`/timeouts.

### 3. Multi-User & Shared Feed Isolation
- Feeds (`feeds`) and articles (`entries`) are shared globally by canonical URL / `(feed_id, guid)` so multiple subscribers never cause duplicate fetching or archiving.
- All user-facing queries (subscriptions, entries, search, read/star states, dashboards, snapshots, API tokens) MUST be strictly scoped to `current_user.id`.

---

## Development Commands

```bash
# Install / sync dependencies (Python 3.12+)
uv sync --all-extras

# Run database migrations
uv run alembic upgrade head

# Run API server (local dev)
uv run uvicorn ulakrss.main:app --reload

# Run background worker
uv run python -m ulakrss.worker

# Run test suite
uv run pytest

# Lint & format
uv run ruff check .
uv run ruff format --check .

# Frontend (TypeScript / Web UI, when initialized)
bun install
bun run dev
bun run build
bun test
```

---

## Implementation Roadmap Reference

Track progress against [docs/SPEC.md](docs/SPEC.md) Section 11:
- **Phase 1 (Current):** Core RSS & Auth (MVP) — FastAPI + SQLAlchemy 2.0 dual-DB, Alembic, OIDC (Web + PATs), SSRF-safe poller, `nh3` sanitization, cursor-paginated REST API, FTS abstraction.
- **Phase 2:** AI Smart Dashboards & Interactive Agent Chat (BYOK Fernet keys, LiteLLM/PydanticAI, on-demand + SSE, scheduled snapshots).
- **Phase 3:** Native `/mcp` Server & Opt-In WeasyPrint PDF Archiving (`filesystem` + `s3` backends).
- **Phase 4:** Docker Compose profiles, Kubernetes Helm chart (`charts/ulakrss`), and Flutter OIDC PKCE + rotating refresh tokens.

## Agent Working Guidelines
- **Git Workflow (Branches & PRs — Never Push Directly to `main`):** Always work on a dedicated branch (`feat/...`, `fix/...`, `docs/...`, `chore/...`), commit logical units of work incrementally using concise Conventional Commits, push the feature branch to `origin` via SSH (`git`), open a Pull Request into `main` via `./scripts/gh-repo.sh` once `uv run pytest`, `uv run ruff check .`, and frontend `bun` checks pass, and squash-merge verified PRs (deleting the branch) unless user review is explicitly needed. Never push directly to `main`, and never commit `.env`, `.env.github`, `data/`, or secrets.
- **GitHub CLI Auth Isolation:** NEVER invoke bare `gh` using the user's global `~/.config/gh` login. Always run GitHub CLI commands through `./scripts/gh-repo.sh` (which loads `GH_TOKEN` from gitignored `.env.github` and isolates `GH_CONFIG_DIR` so it fails closed if the repo-scoped token is missing).
- **Pre-`1.0.0-beta` Schema & Migration Policy:** Until version `1.0.0-beta`, do NOT track incremental Alembic migrations or breaking schema changes. Keep a single clean baseline migration (`alembic/versions/0001_initial_schema.py`) updated directly whenever SQLAlchemy models change, and safely destroy/recreate local dev databases as needed. Incremental forward/backward migrations and breaking-change tracking begin at `1.0.0-beta`.
- **Versioning (SemVer 2.0.0):** Follow Semantic Versioning (`MAJOR.MINOR.PATCH[-prerelease]`, starting at `0.1.0-alpha`). Keep versions synchronized across `pyproject.toml`, `src/ulakrss/__init__.py`, `web/package.json`, `charts/ulakrss/Chart.yaml` (`version` & `appVersion`), and `CHANGELOG.md`.
- Always use `uv` (`uv add`, `uv sync`, `uv run ...`) for Python and `bun` (`bun add`, `bun install`, `bun run ...`, `bunx ...`) for JS/TS — do not introduce `pip`, `poetry`, `npm`, `yarn`, or `pnpm` lockfiles or workflows.
- Keep changes focused, typed, and covered by async `pytest` tests.
- Run `uv run pytest` and `uv run ruff check .` before considering any task done.
- When modifying SQLAlchemy models before `1.0.0-beta`, update `alembic/versions/0001_initial_schema.py` directly and verify `alembic upgrade head` + `downgrade base` + `upgrade head` on a fresh SQLite database.
- Do not add external infrastructure dependencies (e.g., Redis, Celery, RabbitMQ) — use the dual-DB architecture specified in `docs/SPEC.md`.
