"""Cryptographic helpers for secret encryption, PAT hashing, sessions, and PKCE."""

from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import json
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import jwt
from cryptography.fernet import Fernet, InvalidToken

from ulakrss.config import Settings, get_settings

PAT_PREFIX = "ulak_"
REFRESH_PREFIX = "ulakr_"


class SecurityConfigError(RuntimeError):
    """Raised when required cryptographic configuration is missing or invalid."""


class TokenValidationError(ValueError):
    """Raised when an encrypted token/cookie cannot be decrypted or has expired."""


class SecretBox:
    """Fernet-backed authenticated encryption for API keys and session cookies."""

    def __init__(self, key: str) -> None:
        if not key:
            raise SecurityConfigError(
                "ENCRYPTION_KEY is not configured. Generate one with: "
                'python -c "from cryptography.fernet import Fernet; '
                'print(Fernet.generate_key().decode())"'
            )
        try:
            self._fernet = Fernet(key.encode("utf-8"))
        except Exception as exc:
            raise SecurityConfigError(
                "ENCRYPTION_KEY must be a valid URL-safe base64-encoded 32-byte Fernet key."
            ) from exc

    @classmethod
    def from_settings(cls, settings: Settings | None = None) -> SecretBox:
        resolved = settings or get_settings()
        return cls(resolved.encryption_key.get_secret_value())

    def encrypt_secret(self, plaintext: str) -> str:
        """Encrypt a sensitive string (e.g., user LLM API key) for storage at rest."""
        return self._fernet.encrypt(plaintext.encode("utf-8")).decode("utf-8")

    def decrypt_secret(self, ciphertext: str) -> str:
        """Decrypt a previously encrypted secret string."""
        try:
            return self._fernet.decrypt(ciphertext.encode("utf-8")).decode("utf-8")
        except InvalidToken as exc:
            raise TokenValidationError("Failed to decrypt secret payload.") from exc

    def encrypt_json(self, payload: dict[str, Any]) -> str:
        """Serialize and encrypt a JSON dictionary into a tamper-proof token."""
        raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
        return self._fernet.encrypt(raw).decode("utf-8")

    def decrypt_json(self, token: str, *, ttl_seconds: int | None = None) -> dict[str, Any]:
        """Decrypt and validate an encrypted JSON token with optional TTL enforcement."""
        try:
            raw = self._fernet.decrypt(token.encode("utf-8"), ttl=ttl_seconds)
            data = json.loads(raw.decode("utf-8"))
        except (InvalidToken, ValueError) as exc:
            raise TokenValidationError("Invalid or expired encrypted token.") from exc
        if not isinstance(data, dict):
            raise TokenValidationError("Encrypted token payload is not a JSON object.")
        return data


def generate_pat() -> tuple[str, str]:
    """Generate a new Personal Access Token and its SHA-256 hex digest."""
    raw_token = f"{PAT_PREFIX}{secrets.token_urlsafe(32)}"
    return raw_token, hash_pat(raw_token)


def hash_pat(raw_token: str) -> str:
    """Compute the SHA-256 hex digest of a Personal Access Token."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def verify_pat_hash(raw_token: str, expected_hash: str) -> bool:
    """Constant-time verification of a PAT against a stored SHA-256 digest."""
    return hmac.compare_digest(hash_pat(raw_token), expected_hash)


def generate_pkce_pair() -> tuple[str, str]:
    """Generate an RFC 7636 PKCE (code_verifier, S256 code_challenge) pair."""
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def _derive_jwt_signing_key(settings: Settings) -> bytes:
    """Derive a domain-separated HS256 signing key from ENCRYPTION_KEY."""
    raw = settings.encryption_key.get_secret_value()
    if not raw:
        raise SecurityConfigError("ENCRYPTION_KEY is required to sign mobile JWT access tokens.")
    return hashlib.sha256(f"ulakrss-jwt-v1:{raw}".encode()).digest()


def mint_mobile_access_token(user_id: UUID, settings: Settings) -> tuple[str, int]:
    """Mint a short-lived signed HS256 JWT access token for native mobile clients."""
    key = _derive_jwt_signing_key(settings)
    now = datetime.now(UTC)
    ttl = settings.jwt_access_ttl_seconds
    payload = {
        "iss": settings.app_base_url.rstrip("/"),
        "sub": str(user_id),
        "typ": "access",
        "jti": str(uuid4()),
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(seconds=ttl)).timestamp()),
    }
    token = jwt.encode(payload, key, algorithm="HS256")
    return token, ttl


def verify_mobile_access_token(token: str, settings: Settings) -> UUID:
    """Validate a mobile HS256 JWT access token and return the authenticated user UUID."""
    key = _derive_jwt_signing_key(settings)
    try:
        claims = jwt.decode(
            token,
            key=key,
            algorithms=["HS256"],
            issuer=settings.app_base_url.rstrip("/"),
            options={"require": ["exp", "iat", "sub", "iss", "typ"]},
        )
    except jwt.PyJWTError as exc:
        raise TokenValidationError("Invalid or expired mobile access token.") from exc

    if claims.get("typ") != "access":
        raise TokenValidationError("Unexpected JWT token type.")
    try:
        return UUID(str(claims["sub"]))
    except ValueError as exc:
        raise TokenValidationError("Invalid subject UUID in access token.") from exc


def generate_refresh_token() -> tuple[str, str]:
    """Generate a high-entropy rotating refresh token and its SHA-256 hex digest."""
    raw = f"{REFRESH_PREFIX}{secrets.token_urlsafe(48)}"
    return raw, hash_pat(raw)


def hash_password(password: str) -> str:
    """Hash a password with scrypt and a random 16-byte salt."""
    salt = secrets.token_bytes(16)
    derived = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=16384, r=8, p=1, dklen=32)
    salt_b64 = base64.b64encode(salt).decode("ascii")
    dk_b64 = base64.b64encode(derived).decode("ascii")
    return f"scrypt$16384$8$1${salt_b64}${dk_b64}"


def verify_password(password: str, encoded_hash: str) -> bool:
    """Constant-time verification of a password against a stored scrypt hash."""
    try:
        scheme, n_str, r_str, p_str, salt_b64, dk_b64 = encoded_hash.split("$", 5)
        if scheme != "scrypt":
            return False
        salt = base64.b64decode(salt_b64.encode("ascii"))
        expected = base64.b64decode(dk_b64.encode("ascii"))
        candidate = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=int(n_str),
            r=int(r_str),
            p=int(p_str),
            dklen=len(expected),
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(candidate, expected)


def _normalize_ip(raw_ip: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        ip_obj = ipaddress.ip_address(raw_ip.strip())
    except ValueError:
        return None
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        return ip_obj.ipv4_mapped
    return ip_obj


def is_ip_in_allowlist(client_ip: str | None, allowed_entries: list[str]) -> bool:
    """Return True if client_ip matches any IP/CIDR (or '*') in allowed_entries."""
    if not client_ip or not allowed_entries:
        return False
    ip_obj = _normalize_ip(client_ip)
    if ip_obj is None:
        return False

    for entry in allowed_entries:
        cleaned = entry.strip()
        if not cleaned:
            continue
        if cleaned == "*":
            return True
        try:
            network = ipaddress.ip_network(cleaned, strict=False)
        except ValueError:
            continue
        if ip_obj.version == network.version and ip_obj in network:
            return True
    return False


def extract_client_ip(
    *,
    peer_host: str | None,
    x_forwarded_for: str | None,
    trusted_proxies: list[str],
) -> str | None:
    """Resolve real client IP, honoring X-Forwarded-For ONLY when peer_host is a trusted proxy."""
    if not peer_host:
        return None
    if x_forwarded_for and trusted_proxies and is_ip_in_allowlist(peer_host, trusted_proxies):
        # Walk X-Forwarded-For from right to left, skipping trusted proxy hops.
        hops = [part.strip() for part in x_forwarded_for.split(",") if part.strip()]
        for hop in reversed(hops):
            if not is_ip_in_allowlist(hop, trusted_proxies):
                return hop
        if hops:
            return hops[0]
    return peer_host
