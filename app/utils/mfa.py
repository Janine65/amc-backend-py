"""Cryptographic helpers for authenticator-app enrolment and recovery."""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
from datetime import UTC, datetime

import pyotp
from cryptography.fernet import Fernet


def _cipher() -> Fernet:
    key = os.environ.get("MFA_ENCRYPTION_KEY", "").strip()
    if not key:
        raise RuntimeError("MFA_ENCRYPTION_KEY is required for two-factor authentication")
    try:
        return Fernet(key.encode("ascii"))
    except (ValueError, UnicodeEncodeError) as exc:
        raise RuntimeError("MFA_ENCRYPTION_KEY must be a valid Fernet key") from exc


def encrypt_secret(secret: str) -> str:
    return _cipher().encrypt(secret.encode("ascii")).decode("ascii")


def validate_configuration() -> None:
    _cipher()


def decrypt_secret(secret: str) -> str:
    return _cipher().decrypt(secret.encode("ascii")).decode("ascii")


def digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def challenge_token() -> str:
    return secrets.token_urlsafe(32)


def email_code() -> str:
    return f"{secrets.randbelow(100_000_000):08d}"


def new_secret() -> str:
    return pyotp.random_base32()


def authenticator_uri(secret: str, email: str) -> str:
    return pyotp.TOTP(secret).provisioning_uri(name=email, issuer_name="Auto-Moto-Club Swissair")


def verify_totp(secret: str, code: str, now: datetime, last_step: int | None) -> int | None:
    if len(code) != 6 or not code.isascii() or not code.isdigit():
        return None
    step = int(now.timestamp()) // 30
    totp = pyotp.TOTP(secret)
    for candidate in (step - 1, step, step + 1):
        if last_step is not None and candidate <= last_step:
            continue
        when = datetime.fromtimestamp(candidate * 30, UTC)
        if hmac.compare_digest(totp.at(when), code):
            return candidate
    return None


def create_backup_codes() -> tuple[list[str], list[str]]:
    codes = [secrets.token_hex(16) for _ in range(10)]
    return codes, [digest(code) for code in codes]


def consume_backup_code(code: str, hashes: list[str]) -> list[str] | None:
    if len(code) != 32 or not code.isascii() or any(ch not in "0123456789abcdef" for ch in code.lower()):
        return None
    candidate = digest(code.lower())
    for index, stored in enumerate(hashes):
        if hmac.compare_digest(stored, candidate):
            return hashes[:index] + hashes[index + 1 :]
    return None
