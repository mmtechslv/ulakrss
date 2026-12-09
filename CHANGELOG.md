# Changelog

All notable changes to **UlakRSS** will be documented in this file.

This project adheres to [Semantic Versioning (SemVer 2.0.0)](https://semver.org/) and follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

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
