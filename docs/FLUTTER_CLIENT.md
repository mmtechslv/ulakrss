# UlakRSS Flutter & Mobile Client Integration Guide

UlakRSS exposes an OpenAPI 3.1-documented `/api/v1/...` REST API with strict Pydantic v2 request/response schemas and cursor-based pagination designed for native Flutter (Android/iOS) clients.

## 1. Exporting the OpenAPI 3.1 Schema

Generate a deterministic `openapi.json` directly from the FastAPI app (no running server required):

```bash
uv run python scripts/export_openapi.py --output openapi.json
```

## 2. Generating a Strongly Typed Dart Client

Using [`openapi-generator`](https://openapi-generator.tech/docs/generators/dart-dio/):

```bash
openapi-generator generate \
  -i openapi.json \
  -g dart-dio \
  -o ../ulakrss-flutter/packages/ulakrss_api \
  --additional-properties=pubName=ulakrss_api,nullableFields=true
```

## 3. OIDC PKCE + Rotating Refresh Token Flow

1. Configure `MOBILE_OIDC_REDIRECT_URIS` on the UlakRSS server (comma-separated allowlist, default `ulakrss://auth/callback`).
2. In Flutter (e.g., via `flutter_appauth`), run Authorization Code + PKCE (`S256`) in the system browser against your OIDC provider (`OIDC_ISSUER_URL`), receiving `code` at `ulakrss://auth/callback`.
3. Exchange the code with UlakRSS:
   ```http
   POST /api/v1/auth/mobile/oidc/exchange
   Content-Type: application/json

   {
     "code": "<authorization_code>",
     "code_verifier": "<pkce_code_verifier>",
     "redirect_uri": "ulakrss://auth/callback",
     "nonce": "<optional_oidc_nonce>"
   }
   ```
   Returns `{ "access_token", "refresh_token", "token_type": "bearer", "expires_in", "user" }`.
4. Send `Authorization: Bearer <access_token>` on all `/api/v1/...` requests.
5. Before `expires_in` elapses (or on `401`), rotate via `POST /api/v1/auth/mobile/refresh` with `{ "refresh_token": "<current_refresh_token>" }`.
   - **Security note:** Refresh tokens are single-use and rotated on every call. Replaying a previously rotated token revokes the entire token family immediately.
6. On sign-out, call `POST /api/v1/auth/mobile/logout` with `{ "refresh_token": "..." }` and clear secure storage.

## 4. Cursor Pagination & SSE Streaming

- **Infinite scroll lists** (`GET /api/v1/entries`, `GET /api/v1/dashboards/{id}/snapshots`) return `{ items, next_cursor, has_more }`. Pass `cursor=<next_cursor>` for the next page.
- **Live SSE endpoints** (`GET /api/v1/snapshots/{id}/stream` and `POST /api/v1/chat/stream`) set `X-Accel-Buffering: no` and emit standard `event:` / `data:` JSON frames.
