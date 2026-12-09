"""Tests for Fernet SecretBox, PAT hashing, and PKCE helpers."""

from __future__ import annotations

import base64
import hashlib

import pytest
from cryptography.fernet import Fernet

from ulakrss.core.security import (
    PAT_PREFIX,
    SecretBox,
    SecurityConfigError,
    TokenValidationError,
    generate_pat,
    generate_pkce_pair,
    verify_pat_hash,
)


def test_secret_box_roundtrip_and_tamper_detection() -> None:
    key = Fernet.generate_key().decode("ascii")
    box = SecretBox(key)

    encrypted = box.encrypt_secret("sk-test-secret-123")
    assert encrypted != "sk-test-secret-123"
    assert box.decrypt_secret(encrypted) == "sk-test-secret-123"

    token = box.encrypt_json({"user_id": "abc", "role": "user"})
    assert box.decrypt_json(token, ttl_seconds=60) == {"user_id": "abc", "role": "user"}

    with pytest.raises(TokenValidationError):
        box.decrypt_secret(encrypted + "tampered")


def test_secret_box_rejects_missing_or_invalid_key() -> None:
    with pytest.raises(SecurityConfigError):
        SecretBox("")
    with pytest.raises(SecurityConfigError):
        SecretBox("not-a-valid-fernet-key")


def test_pat_generation_and_verification() -> None:
    raw, digest = generate_pat()
    assert raw.startswith(PAT_PREFIX)
    assert len(digest) == 64
    assert verify_pat_hash(raw, digest) is True
    assert verify_pat_hash(raw + "x", digest) is False


def test_pkce_s256_pair() -> None:
    verifier, challenge = generate_pkce_pair()
    expected = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest())
        .rstrip(b"=")
        .decode("ascii")
    )
    assert challenge == expected
