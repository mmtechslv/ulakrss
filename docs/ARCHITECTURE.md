# UlakRSS Architecture

This document describes UlakRSS's runtime topology, dual-database design, data isolation model, ingestion and AI pipelines, and security boundaries.

---

## 1. High-Level System Topology

A single Python 3.12+ container image (`ulakrss`) powers two runtime entrypoints with **no external message broker or cache** (no Redis or RabbitMQ):

- **`api`** (`uvicorn ulakrss.main:app`): Serves the built React/shadcn/ui Web UI (`web/dist`), versioned REST API (`/api/v1/*`), OIDC & local `main_admin` authentication, Server-Sent Events (SSE) streaming, native Streamable HTTP `/mcp` server, and authenticated PDF archive downloads.
- **`worker`** (`python -m ulakrss.worker`): Runs periodic RSS/Atom feed polling, `nh3` HTML sanitization, automatic YAKE/AI tagging, AI Smart Dashboard snapshot generation, cron scheduling & retention pruning, stale-job recovery, and opt-in WeasyPrint PDF archiving.

```mermaid
flowchart TB
    subgraph Clients["Clients"]
        Web["Web UI (React + shadcn/ui)"]
        Mobile["Flutter / Mobile Client (OIDC PKCE + JWT)"]
        MCP["MCP Clients (Claude, Cursor, Agents)"]
    end

    Proxy["Reverse Proxy / K8s Ingress (TLS + X-Accel-Buffering: no)"]

    subgraph Runtime["UlakRSS Runtime (Single Container Image)"]
        API["api Pods (uvicorn ulakrss.main:app)\nREST /api/v1/* · SSE · /mcp · Web UI"]
        Worker["worker Pods (python -m ulakrss.worker)\nPoller · Tagger · AI Digests · PDF Archiver"]
    end

    subgraph Storage["State & Storage"]
        DB[("SQLite (WAL + FTS5)\nor\nPostgreSQL (tsvector GIN + SKIP LOCKED)")]
        Archives[("Archive Storage\nFilesystem PVC or S3")]
    end

    subgraph External["External Services (SSRF-Guarded)"]
        Feeds["RSS / Atom Feeds & Web Pages"]
        OIDC["OIDC Provider (Authentik, Keycloak, etc.)"]
        LLM["LLM Providers via LiteLLM\n(OpenAI, Anthropic, Gemini, Ollama, vLLM)"]
    end

    Web --> Proxy
    Mobile --> Proxy
    MCP --> Proxy
    Proxy --> API

    API <--> DB
    Worker <--> DB
    API --> Archives
    Worker --> Archives

    API <--> OIDC
    API <--> LLM
    Worker <--> Feeds
    Worker <--> LLM
```

---

## 2. Multi-User Data & Isolation Model

UlakRSS deduplicates shared internet content (`feeds`, `entries`, `entry_archives`) globally while enforcing strict per-user isolation on subscriptions, read/star states, personal tags, AI keys, dashboards, and API tokens.

```mermaid
erDiagram
    users ||--o{ subscriptions : owns
    users ||--o{ user_entry_states : tracks
    users ||--o{ user_ai_configs : configures
    users ||--o{ user_api_tokens : mints
    users ||--o{ dashboards : defines
    ai_groups ||--o{ users : manages
    global_ai_configs ||--o{ ai_groups : powers
    global_ai_configs ||--o{ system_settings : default_for

    feeds ||--o{ subscriptions : subscribed_via
    feeds ||--o{ entries : contains
    entries ||--o{ user_entry_states : per_user_state
    entries ||--o{ entry_archives : archived_as
    dashboards ||--o{ dashboard_snapshots : generates

    users {
        uuid id PK
        string role "user | admin | main_admin"
        bool ai_managed_by_admin
        uuid ai_group_id FK
        string tagging_method "default | yake | ai"
    }
    feeds {
        uuid id PK
        string url UK
        string etag
        datetime next_fetch_at
        datetime fetch_locked_until
        int failure_count
    }
    entries {
        uuid id PK
        uuid feed_id FK
        string guid
        text content_html "nh3 sanitized"
        text content_text "FTS + LLM"
        json tags "shared YAKE/AI tags"
    }
    user_entry_states {
        uuid user_id PK
        uuid entry_id PK
        bool is_read
        bool is_starred
        json ai_tags "optional per-user override"
    }
    entry_archives {
        uuid id PK
        uuid entry_id FK
        string format "pdf"
        string storage_backend "filesystem | s3"
        string status "pending | generating | completed | failed"
    }
```

### Dual-Database Parity Strategy
| Concern | SQLite (Zero-Config / Single Node) | PostgreSQL (Production / Multi-Replica) |
| :--- | :--- | :--- |
| **Driver** | `aiosqlite` (`WAL` mode + `foreign_keys=ON`) | `asyncpg` |
| **JSON Columns** | `JSONBVariant` → SQLite `JSON` | `JSONBVariant` → PostgreSQL `JSONB` |
| **Full-Text Search** | `SQLiteSearch` (`entries_fts` FTS5 + triggers) | `PostgresSearch` (`to_tsvector` + GIN index) |
| **Job Claiming** | Plain `SELECT` + `fetch_locked_until` lease | `SELECT ... FOR UPDATE SKIP LOCKED` |
| **Concurrent Migrations** | Single-node `alembic upgrade head` | PostgreSQL `pg_advisory_lock` in `alembic/env.py` |

---

## 3. Feed Ingestion, Auto-Tagging & Archiving Pipeline

```mermaid
sequenceDiagram
    participant W as Worker Loop
    participant DB as SQLite / PostgreSQL
    participant SSRF as SSRF Guard (ulakrss.core.ssrf)
    participant Feed as Remote RSS/Atom Server
    participant Tagger as YAKE / Mini-AI Tagger
    participant PDF as WeasyPrint + Storage

    W->>DB: Claim due feeds (SKIP LOCKED + lease)
    W->>SSRF: Validate URL & resolved IPs (every redirect hop)
    SSRF->>Feed: Conditional GET (If-None-Match / If-Modified-Since)
    alt 304 Not Modified
        Feed-->>W: 304
        W->>DB: Advance next_fetch_at, reset failure_count
    else 200 OK
        Feed-->>W: RSS / Atom XML (size-capped)
        W->>W: Parse entries + nh3 sanitize HTML + extract plain text
        W->>Tagger: Extract tags (YAKE default or System Mini-AI)
        Tagger-->>W: Normalized tags list
        W->>DB: Upsert deduplicated entries + update FTS index
        opt Any subscriber has auto_archive_enabled
            W->>DB: Queue deduplicated entry_archives job (pending)
            W->>PDF: Render PDF via SSRF-safe url_fetcher (no file://)
            PDF->>DB: Mark completed + store key (filesystem or S3)
        end
    else 429 / 5xx / Timeout
        W->>DB: Increment failure_count + exponential backoff
    end
```

---

## 4. AI Governance, Smart Dashboards & Smart Agent Chat

### AI Provider Resolution Hierarchy
When any AI feature runs (Smart Dashboard digest, Interactive Chat, or AI tagging), UlakRSS resolves the active provider through `resolve_user_ai_config`:

```mermaid
flowchart LR
    Req["AI Request (Chat / Digest / Tagging)"] --> Check{"user.ai_managed_by_admin?"}
    Check -- "Yes (Managed)" --> Group{"Assigned to AI Group\nwith Global Provider?"}
    Group -- "Yes" --> GroupCfg["AIGroup -> GlobalAIConfig\n(Personal BYOK Locked: 403)"]
    Group -- "No" --> DefaultCfg["System Default GlobalAIConfig\n(Personal BYOK Locked: 403)"]
    Check -- "No (Self-Managed)" --> UserCfg["User's Personal BYOK\nUserAIConfig (Fernet-Encrypted)"]
```

### On-Demand Smart Dashboards (Async Worker + SSE)
1. Client calls `POST /api/v1/dashboards/{id}/refresh`.
2. `api` inserts a `dashboard_snapshots` row with `status="pending"` and immediately returns **`202 Accepted`** with `snapshot_id` and `stream_url`.
3. Client opens an SSE stream to `GET /api/v1/snapshots/{id}/stream` (`X-Accel-Buffering: no`).
4. `worker` claims the `pending` snapshot, fetches subscribed entries for the timeframe, wraps them in `<untrusted_article>` XML blocks, calls LiteLLM for a Pydantic-validated JSON digest (`headline`, `sections[]`, `key_takeaways[]`, `citations[]`), and marks the snapshot `completed`.
5. The SSE stream delivers status updates and the final structured digest; historical snapshots remain archived for instant zero-LLM-cost viewing.

### Smart Interactive Agent Chat (`POST /api/v1/chat/stream`)
```mermaid
flowchart LR
    Q["User Question + Scope\n(feeds, #tags, timeframe)"] --> Plan["Extract Keywords (Strip Stopwords)\n& Infer Timeframe (up to 90d)"]
    Plan --> Search["Dual-DB OR-BM25 FTS\n+ Tag Match (shared & per-user ai_tags)"]
    Search --> Spread["Chronological Weekly Bucket Spreading\n(up to 30 balanced entries)"]
    Spread --> Guard["Wrap in <untrusted_article> XML\n(with tags + citation entry_id)"]
    Guard --> Stream["LiteLLM Streaming -> SSE\n(sources -> delta -> done)"]
```

---

## 5. Security Boundaries

1. **Outbound SSRF Protection (`ulakrss.core.ssrf`):** Blocks loopback (`127.0.0.0/8`, `::1`), RFC1918 private ranges, CGNAT (`100.64.0.0/10`), link-local, cloud metadata (`169.254.169.254`), and non-`http`/`https` schemes across feed polling, every redirect hop, site discovery, WeasyPrint `url_fetcher` (`file://` disabled), and LLM base URLs (with explicit operator allowlisting via `LLM_ALLOWED_PRIVATE_ENDPOINTS`).
2. **Server-Side HTML Sanitization (`ulakrss.core.sanitizer`):** Untrusted feed HTML is sanitized with `nh3` before persistence, stripping `<script>`, `<iframe>`, event handlers, and 1×1 tracking pixels.
3. **LLM Prompt-Injection Guardrails (`ulakrss.services.ai.prompts`):** RSS titles, bodies, URLs, and tags are neutralized against delimiter breakout and enclosed in `<untrusted_article>` XML tags with hardened system prompts.
4. **Secrets & Auth Hardening (`ulakrss.core.security`, `ulakrss.auth`):** Fernet encryption at rest for LLM API keys and web session cookies; SHA-256 hashed PATs and atomic rotating mobile refresh tokens with replay-family revocation; IP-restricted `/api/v1/admin/auth/login` with strict `TRUSTED_PROXY_IPS` handling and sliding-window auth rate limiting.
