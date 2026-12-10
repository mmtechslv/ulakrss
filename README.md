<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/logo-dark.png" />
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/logo.png" />
    <img alt="UlakRSS" src="docs/assets/logo.png" width="220" />
  </picture>
</p>

# UlakRSS

Self-hostable, multi-user RSS reader and AI-powered news intelligence hub with OIDC auth, customizable Smart Dashboards, native MCP server, and PDF archiving. Built with Python 3.12+, FastAPI, SQLAlchemy 2.0 (SQLite & PostgreSQL), and ready for Docker & Kubernetes.

## Documentation
- **Technical Specification & Roadmap:** [docs/SPEC.md](docs/SPEC.md)
- **Engineering & Agent Guidelines:** [AGENTS.md](AGENTS.md)
- **Progress & Task Tracker:** [TODO.md](TODO.md)
- **Changelog & Versioning (SemVer):** [CHANGELOG.md](CHANGELOG.md) (Current: `0.2.0-alpha`)

## Quickstart (Docker Compose)

```bash
# 1. Create a .env file with a fresh Fernet ENCRYPTION_KEY
cp .env.example .env
uv run python -c "from cryptography.fernet import Fernet; print('ENCRYPTION_KEY=' + Fernet.generate_key().decode())" >> .env

# 2. Start api + worker (default SQLite + ulakrss_data volume)
docker compose up --build -d

# 3. Bootstrap a local dev user & Personal Access Token (if not using OIDC yet)
docker compose exec api python -m ulakrss.cli bootstrap-dev-user

# Open http://localhost:8000 (or http://localhost:8000/docs for OpenAPI 3.1)
# To test with PostgreSQL 16:
# DATABASE_URL=postgresql+asyncpg://ulakrss:ulakrss@postgres:5432/ulakrss docker compose --profile postgres up --build -d
```

## Quickstart (Local Development)

```bash
# 1. Install dependencies (requires uv + Python 3.12+)
uv sync

# 2. Configure environment
cp .env.example .env
# Generate and paste an ENCRYPTION_KEY into .env:
uv run python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"

# 3. Apply database migrations (defaults to local SQLite in ./data/ulakrss.db)
uv run alembic upgrade head

# 4. Run the API server
uv run uvicorn ulakrss.main:app --reload

# 5. In a second terminal, run the background feed poller worker
uv run python -m ulakrss.worker
```

## Testing & Linting

```bash
uv run pytest
uv run ruff check .
```
