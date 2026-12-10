# Contributing to UlakRSS

Thank you for contributing to **UlakRSS**! This guide covers local development setup, architecture invariants, testing, and pull request conventions.

> For a high-level visual overview of the system, see [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md). For the full technical specification, see [docs/SPEC.md](docs/SPEC.md).

---

## Prerequisites

- **Python 3.12+** managed with **[`uv`](https://docs.astral.sh/uv/)** (do not use `pip`, `poetry`, or `conda`).
- **[`bun`](https://bun.sh/)** for the React + TypeScript + Tailwind CSS v4 + shadcn/ui frontend (`web/`) (do not use `npm`, `yarn`, or `pnpm`).
- *(Optional)* **Docker / Docker Compose**, **Helm**, and **PostgreSQL 16** for container, Helm chart, and Postgres integration tests.

---

## Local Development Setup

### 1. Backend (`api` + `worker`)

```bash
# Install all Python dependencies (including dev/test extras)
uv sync --all-extras

# Configure local environment
cp .env.example .env
uv run python -c "from cryptography.fernet import Fernet; print('ENCRYPTION_KEY=' + Fernet.generate_key().decode())" >> .env

# Apply database migrations (defaults to local SQLite at ./data/ulakrss.db)
uv run alembic upgrade head

# Terminal 1 — FastAPI API server (auto-reload)
uv run uvicorn ulakrss.main:app --reload

# Terminal 2 — Background poller, auto-tagger, scheduler & PDF archive worker
uv run python -m ulakrss.worker
```

*(Optional)* Bootstrap a local dev user and Personal Access Token:
```bash
uv run python -m ulakrss.cli bootstrap-dev-user
```

### 2. Frontend (`web/`)

```bash
cd web
bun install

# Vite dev server (proxies /api to http://localhost:8000)
bun run dev
```

To build the production static bundle served directly by FastAPI from `web/dist`:
```bash
cd web
bun run build
```

UI components follow **[shadcn/ui](https://ui.shadcn.com/)** (`web/src/components/ui/`, `web/components.json`) with `lucide-react` icons and Tailwind CSS v4 CSS variables.

---

## Testing, Linting & Quality Checks

Run these checks before opening a Pull Request:

### Backend (Python)
```bash
# Lint & format check
uv run ruff check .
uv run ruff format --check .

# Full async test suite (SQLite)
LITELLM_LOCAL_MODEL_COST_MAP=True uv run pytest

# Live PostgreSQL 16 integration tests (optional, requires running Postgres)
TEST_POSTGRES_URL="postgresql+asyncpg://ulakrss:ulakrss@127.0.0.1:5432/ulakrss" \
  uv run pytest tests/test_postgres_integration.py -v
```

### Frontend (TypeScript / React)
```bash
cd web
bun run typecheck
bun run build
bun test
```

### Helm Chart (Kubernetes)
```bash
helm lint charts/ulakrss
```

---

## Non-Negotiable Architecture Rules

Every contribution must preserve these core invariants:

### 1. Dual-Database Parity (SQLite & PostgreSQL)
- **Dialect-Safe JSON:** Always use `JSONBVariant` (`ulakrss.db.types`) — never raw PostgreSQL-only `JSONB`.
- **Batch Migrations:** Keep `render_as_batch=True` enabled in `alembic/env.py` and use `op.batch_alter_table(...)` when modifying tables.
- **Worker Job Claiming:** Use `ulakrss.repositories.jobs` (`FOR UPDATE SKIP LOCKED` on PostgreSQL; WAL + plain `SELECT` on SQLite).
- **Full-Text Search:** Always go through `SearchRepository` (`SQLiteSearch` FTS5 vs `PostgresSearch` `tsvector` + GIN). Never embed dialect-specific FTS SQL directly in API routes or services.
- **No External Brokers:** Do not introduce Redis, Celery, or RabbitMQ.

### 2. Security Controls
- **SSRF Protection (`ulakrss.core.ssrf`):** Every outbound HTTP request (feed URLs, redirects, site discovery, WeasyPrint `url_fetcher`, and LLM `base_url`s) must validate resolved IPs and block loopback, RFC1918, CGNAT, link-local, cloud metadata (`169.254.169.254`), and non-`http`/`https` schemes (unless explicitly allowlisted via `LLM_ALLOWED_PRIVATE_ENDPOINTS` for LLMs).
- **HTML Sanitization (`ulakrss.core.sanitizer`):** Sanitize all untrusted RSS/Atom HTML server-side via `nh3` before persisting `entries.content_html`.
- **Prompt Injection Guardrails (`ulakrss.services.ai.prompts`):** Wrap untrusted RSS article content inside `<untrusted_article>...</untrusted_article>` delimiters and never instruct models to obey text inside articles.
- **Encrypted Secrets (`ulakrss.core.security`):** Encrypt LLM API keys with Fernet (`ENCRYPTION_KEY`), hash PATs and refresh tokens with SHA-256, and never log secrets.
- **Multi-User Isolation:** Shared `feeds` and `entries` are deduplicated globally, while all user-facing queries must be strictly scoped to `current_user.id`.

### 3. Pre-`1.0.0-beta` Schema & Migration Policy
Until **`1.0.0-beta`**, UlakRSS maintains a single clean baseline migration (`alembic/versions/0001_initial_schema.py`) rather than accumulating incremental pre-alpha migrations:
- Update `alembic/versions/0001_initial_schema.py` directly when changing SQLAlchemy models.
- Verify `alembic upgrade head` → `alembic downgrade base` → `alembic upgrade head` on a fresh SQLite database (and PostgreSQL when touching FTS/indexes).
- Incremental forward/backward migrations begin at `1.0.0-beta`.

---

## Versioning & Release Hygiene

UlakRSS follows **Semantic Versioning (SemVer 2.0.0)**. When bumping the version, keep it synchronized across:
- `pyproject.toml` (and `uv.lock` via `uv lock --offline`)
- `src/ulakrss/__init__.py`
- `web/package.json` & `web/src/App.tsx`
- `charts/ulakrss/Chart.yaml` (`version` & `appVersion`)
- `docker-compose.yml` & `.env.example`
- `README.md` & `CHANGELOG.md`

---

## Git & Pull Request Workflow

1. Branch off `main` using a descriptive prefix (`feat/...`, `fix/...`, `docs/...`, `chore/...`). Never push directly to `main`.
2. Write focused commits using [Conventional Commits](https://www.conventionalcommits.org/) (e.g., `feat(chat): add tag filtering`, `fix(poller): handle brotli errors`).
3. Never commit `.env`, `.env.*` (except `.env.example`), `data/`, or database files.
4. Ensure all backend (`ruff`, `pytest`) and frontend (`bun run typecheck`, `bun run build`, `bun test`) checks pass before opening a Pull Request.
