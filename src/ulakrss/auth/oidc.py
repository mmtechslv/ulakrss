"""OIDC Discovery, Authorization Code + PKCE flow, ID token validation, and JIT provisioning."""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

import httpx
import jwt
from jwt.algorithms import get_default_algorithms
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ulakrss.config import Settings
from ulakrss.core.security import generate_pkce_pair
from ulakrss.db.models import User, utcnow


class OIDCConfigError(RuntimeError):
    """Raised when OIDC is not configured on the server."""


class OIDCAuthError(ValueError):
    """Raised when OIDC discovery, token exchange, or ID token validation fails."""


@dataclass(frozen=True, slots=True)
class OIDCDiscoveryDoc:
    issuer: str
    authorization_endpoint: str
    token_endpoint: str
    jwks_uri: str
    userinfo_endpoint: str | None = None


@dataclass(frozen=True, slots=True)
class OIDCIdentity:
    issuer: str
    sub: str
    email: str | None
    display_name: str | None


class OIDCClient:
    """Async OIDC Relying Party supporting Discovery and Authorization Code + PKCE."""

    def __init__(
        self,
        settings: Settings,
        *,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._settings = settings
        self._http_client = http_client
        self._discovery_cache: OIDCDiscoveryDoc | None = None
        self._jwks_cache: dict[str, Any] | None = None

    def _ensure_configured(self) -> tuple[str, str]:
        if not self._settings.oidc_issuer_url or not self._settings.oidc_client_id:
            raise OIDCConfigError(
                "OIDC is not configured. Set OIDC_ISSUER_URL and OIDC_CLIENT_ID."
            )
        return self._settings.oidc_issuer_url.rstrip("/"), self._settings.oidc_client_id

    async def _get_client(self) -> tuple[httpx.AsyncClient, bool]:
        if self._http_client is not None:
            return self._http_client, False
        return httpx.AsyncClient(timeout=httpx.Timeout(10.0)), True

    async def discover(self, *, force_refresh: bool = False) -> OIDCDiscoveryDoc:
        """Fetch and cache the provider's OpenID Connect discovery document."""
        if self._discovery_cache is not None and not force_refresh:
            return self._discovery_cache

        issuer_url, _ = self._ensure_configured()
        discovery_url = f"{issuer_url}/.well-known/openid-configuration"

        client, owns_client = await self._get_client()
        try:
            response = await client.get(discovery_url)
            response.raise_for_status()
            data = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise OIDCAuthError(f"Failed to fetch OIDC discovery document: {exc}") from exc
        finally:
            if owns_client:
                await client.aclose()

        try:
            doc = OIDCDiscoveryDoc(
                issuer=str(data["issuer"]),
                authorization_endpoint=str(data["authorization_endpoint"]),
                token_endpoint=str(data["token_endpoint"]),
                jwks_uri=str(data["jwks_uri"]),
                userinfo_endpoint=data.get("userinfo_endpoint"),
            )
        except KeyError as exc:
            raise OIDCAuthError(f"Incomplete OIDC discovery metadata: missing {exc}") from exc

        self._discovery_cache = doc
        return doc

    async def build_authorization_request(self) -> tuple[str, dict[str, str]]:
        """Generate PKCE parameters, state/nonce, and return (auth_url, state_payload)."""
        _, client_id = self._ensure_configured()
        doc = await self.discover()

        state = secrets.token_urlsafe(32)
        nonce = secrets.token_urlsafe(32)
        code_verifier, code_challenge = generate_pkce_pair()

        params = {
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": self._settings.effective_oidc_redirect_uri,
            "scope": self._settings.oidc_scopes,
            "state": state,
            "nonce": nonce,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
        }
        auth_url = f"{doc.authorization_endpoint}?{urlencode(params)}"
        state_payload = {
            "state": state,
            "nonce": nonce,
            "code_verifier": code_verifier,
        }
        return auth_url, state_payload

    async def _fetch_jwks(self, jwks_uri: str, *, force_refresh: bool = False) -> dict[str, Any]:
        if self._jwks_cache is not None and not force_refresh:
            return self._jwks_cache

        client, owns_client = await self._get_client()
        try:
            response = await client.get(jwks_uri)
            response.raise_for_status()
            jwks = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise OIDCAuthError(f"Failed to fetch OIDC JWKS: {exc}") from exc
        finally:
            if owns_client:
                await client.aclose()

        if not isinstance(jwks, dict) or "keys" not in jwks:
            raise OIDCAuthError("Invalid OIDC JWKS payload.")

        self._jwks_cache = jwks
        return jwks

    async def _verify_id_token(
        self,
        id_token: str,
        *,
        doc: OIDCDiscoveryDoc,
        client_id: str,
        expected_nonce: str | None,
    ) -> dict[str, Any]:
        try:
            header = jwt.get_unverified_header(id_token)
        except jwt.PyJWTError as exc:
            raise OIDCAuthError("Malformed OIDC ID token header.") from exc

        alg = str(header.get("alg") or "")
        if not alg or alg.lower() == "none" or alg.startswith("HS"):
            raise OIDCAuthError(f"Unsupported OIDC ID token signing algorithm: {alg!r}")

        kid = header.get("kid")
        jwks = await self._fetch_jwks(doc.jwks_uri)
        key_dict = _find_jwk(jwks, kid=kid)
        if key_dict is None:
            # Key rotation fallback: refresh JWKS once.
            jwks = await self._fetch_jwks(doc.jwks_uri, force_refresh=True)
            key_dict = _find_jwk(jwks, kid=kid)
        if key_dict is None:
            raise OIDCAuthError("No matching signing key found in OIDC JWKS.")

        algorithms = get_default_algorithms()
        if alg not in algorithms:
            raise OIDCAuthError(f"Algorithm {alg!r} is not supported.")
        signing_key = algorithms[alg].from_jwk(key_dict)

        try:
            claims = jwt.decode(
                id_token,
                key=signing_key,
                algorithms=[alg],
                audience=client_id,
                issuer=doc.issuer,
                options={"require": ["exp", "iss", "sub", "aud"]},
            )
        except jwt.PyJWTError as exc:
            raise OIDCAuthError(f"OIDC ID token verification failed: {exc}") from exc

        if expected_nonce is not None and claims.get("nonce") != expected_nonce:
            raise OIDCAuthError("OIDC ID token nonce mismatch.")
        return claims

    async def exchange_code(
        self,
        *,
        code: str,
        code_verifier: str,
        expected_nonce: str | None = None,
        redirect_uri: str | None = None,
    ) -> OIDCIdentity:
        """Exchange authorization code + PKCE verifier for a verified user identity."""
        _, client_id = self._ensure_configured()
        doc = await self.discover()

        form_data: dict[str, str] = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri or self._settings.effective_oidc_redirect_uri,
            "client_id": client_id,
            "code_verifier": code_verifier,
        }
        if self._settings.oidc_client_secret is not None:
            secret = self._settings.oidc_client_secret.get_secret_value()
            if secret:
                form_data["client_secret"] = secret

        client, owns_client = await self._get_client()
        try:
            response = await client.post(doc.token_endpoint, data=form_data)
            response.raise_for_status()
            token_data = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise OIDCAuthError(f"OIDC token exchange failed: {exc}") from exc
        finally:
            if owns_client:
                await client.aclose()

        id_token = token_data.get("id_token")
        if not id_token or not isinstance(id_token, str):
            raise OIDCAuthError("OIDC token response did not include an id_token.")

        claims = await self._verify_id_token(
            id_token,
            doc=doc,
            client_id=client_id,
            expected_nonce=expected_nonce,
        )

        display_name = (
            claims.get("name")
            or claims.get("preferred_username")
            or claims.get("email")
        )
        return OIDCIdentity(
            issuer=str(claims["iss"]),
            sub=str(claims["sub"]),
            email=str(claims["email"]) if claims.get("email") else None,
            display_name=str(display_name) if display_name else None,
        )


def _find_jwk(jwks: dict[str, Any], *, kid: str | None) -> dict[str, Any] | None:
    keys = jwks.get("keys")
    if not isinstance(keys, list):
        return None
    for key in keys:
        if not isinstance(key, dict):
            continue
        if kid is None or key.get("kid") == kid:
            return key
    return None


async def upsert_oidc_user(session: AsyncSession, identity: OIDCIdentity) -> User:
    """Just-in-Time (JIT) provision or update a user keyed on (oidc_issuer, oidc_sub)."""
    stmt = select(User).where(
        User.oidc_issuer == identity.issuer,
        User.oidc_sub == identity.sub,
    )
    user = (await session.execute(stmt)).scalar_one_or_none()
    now = utcnow()
    if user is None:
        user = User(
            oidc_issuer=identity.issuer,
            oidc_sub=identity.sub,
            email=identity.email,
            display_name=identity.display_name,
            role="user",
            last_login_at=now,
        )
        session.add(user)
    else:
        if identity.email is not None:
            user.email = identity.email
        if identity.display_name is not None:
            user.display_name = identity.display_name
        user.last_login_at = now

    await session.commit()
    await session.refresh(user)
    return user
