"""Authentication with email-confirmed authenticator enrolment."""

from __future__ import annotations

import base64
import hmac
import os
import secrets
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from webauthn import (
    generate_authentication_options,
    generate_registration_options,
    options_to_json,
    verify_authentication_response,
    verify_registration_response,
)
from webauthn.helpers.structs import PublicKeyCredentialDescriptor, UserVerificationRequirement

from app.core.database import get_db
from app.core.security import create_access_token, decode_access_token, mfa_bypass_allowed, verify_password
from app.dependencies import CurrentUser, oauth2_scheme
from app.models.auth_mfa import AuthMfa
from app.models.auth_passkey import AuthPasskey, AuthPasskeyChallenge
from app.models.user import User
from app.schemas.ret_data import CookiePayload, RetDataUser
from app.schemas.user import LoginRequest, MfaCodeRequest
from app.utils import mfa
from app.utils.mail import send_mail
from app.utils.turnstile import get_login_site_key, verify_turnstile

router = APIRouter(prefix="/auth", tags=["auth"])


class ChallengeResponse(BaseModel):
    stage: Literal["email", "totp", "setup"]
    challenge: str
    secret: str | None = None
    uri: str | None = None


class VerifiedResponse(BaseModel):
    cookie: CookiePayload
    data: dict[str, object]
    backup_codes: list[str] | None = None


class PasskeyChallengeRequest(BaseModel):
    credential: dict[str, object]
    challenge: str


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _context(user: User) -> str:
    return mfa.digest(f"{user.id}\0{user.email}\0{user.password}")


def _b64encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def _b64decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def _passkey_config() -> tuple[str, list[str]]:
    rp_id = os.getenv("PASSKEY_RP_ID", "").strip()
    origins = [v.strip() for v in os.getenv("PASSKEY_ORIGIN", "").split(",") if v.strip()]
    if not rp_id or not origins:
        raise HTTPException(status_code=503, detail="Passkeys sind auf diesem Server nicht konfiguriert.")
    return rp_id, origins


def _check_lock(state: AuthMfa, now: datetime) -> None:
    if state.locked_until is not None:
        if _utc(state.locked_until) > now:
            raise HTTPException(status_code=429, detail="Zu viele Versuche. Bitte später erneut versuchen.")
        state.locked_until = None
        state.failed_attempts = 0


async def _wrong_code(state: AuthMfa, db: AsyncSession, now: datetime) -> None:
    state.failed_attempts += 1
    if state.failed_attempts >= 5:
        state.locked_until = now + timedelta(minutes=15)
    # The request middleware rolls back error responses; persist the throttle first.
    await db.commit()
    raise HTTPException(status_code=400, detail="Der Code ist ungültig oder wurde bereits verwendet.")


@router.get("/turnstile")
async def turnstile_configuration(response: Response) -> dict[str, str]:
    response.headers["Cache-Control"] = "no-store"
    return {"site_key": get_login_site_key()}


@router.post("/login", response_model=ChallengeResponse | VerifiedResponse)
async def login(
    body: LoginRequest, response: Response, db: Annotated[AsyncSession, Depends(get_db)]
) -> ChallengeResponse | VerifiedResponse:
    response.headers["Cache-Control"] = "no-store"
    await verify_turnstile(body.turnstile_token, action="login")
    user = await db.scalar(select(User).where(User.email == body.email).with_for_update())
    if user is None or not verify_password(body.password, user.password):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Login failed")

    if mfa_bypass_allowed():
        user.last_login = datetime.now(UTC)
        await db.flush()
        token = create_access_token({"userId": user.id, "development_login": True, "session_version": user.session_version})
        return VerifiedResponse(
            cookie=CookiePayload(accessToken=token),
            data={"id": user.id, "email": user.email, "name": user.name, "role": user.role},
        )

    mfa.validate_configuration()
    state = await db.get(AuthMfa, user.id)
    if state is None:
        state = AuthMfa(user_id=user.id, backup_hashes=[], failed_attempts=0)
        db.add(state)
    now = datetime.now(UTC)
    _check_lock(state, now)
    challenge = mfa.challenge_token()
    state.challenge_hash = mfa.digest(challenge)
    state.challenge_expires = now + timedelta(minutes=10)
    state.challenge_context = _context(user)
    state.pending_secret = None
    state.email_code_hash = None
    stage: Literal["email", "totp"]
    if state.secret:
        stage = "totp"
    else:
        if state.last_email_at and _utc(state.last_email_at) > now - timedelta(minutes=1):
            raise HTTPException(status_code=429, detail="Bitte vor einer neuen E-Mail eine Minute warten.")
        code = mfa.email_code()
        stage = "email"
        state.email_code_hash = mfa.digest(f"{challenge}:{code}")
        state.last_email_at = now
        await send_mail(
            to=user.email,
            subject="AMC: Bestätigung der 2FA-Einrichtung",
            text=f"Dein Bestätigungscode lautet: {code}\nEr ist zehn Minuten gültig.",
        )
    state.challenge_stage = stage
    await db.flush()
    return ChallengeResponse(stage=stage, challenge=challenge)


@router.post("/verify", response_model=ChallengeResponse | VerifiedResponse)
async def verify(
    body: MfaCodeRequest, response: Response, db: Annotated[AsyncSession, Depends(get_db)]
) -> ChallengeResponse | VerifiedResponse:
    response.headers["Cache-Control"] = "no-store"
    challenge_hash = mfa.digest(body.challenge)
    user_id = await db.scalar(select(AuthMfa.user_id).where(AuthMfa.challenge_hash == challenge_hash))
    if user_id is None:
        raise HTTPException(status_code=401, detail="Anmeldung abgelaufen. Bitte erneut anmelden.")
    user = await db.scalar(select(User).where(User.id == user_id).with_for_update())
    state = await db.get(AuthMfa, user_id)
    now = datetime.now(UTC)
    if (
        user is None
        or state is None
        or state.challenge_hash != challenge_hash
        or state.challenge_expires is None
        or _utc(state.challenge_expires) <= now
        or state.challenge_context != _context(user)
    ):
        raise HTTPException(status_code=401, detail="Anmeldung abgelaufen. Bitte erneut anmelden.")
    _check_lock(state, now)
    if state.challenge_stage == "email":
        supplied = mfa.digest(f"{body.challenge}:{body.code}")
        if state.email_code_hash is None or not hmac.compare_digest(state.email_code_hash, supplied):
            await _wrong_code(state, db, now)
        secret = mfa.new_secret()
        state.pending_secret = mfa.encrypt_secret(secret)
        state.email_code_hash = None
        state.challenge_stage = "setup"
        await db.flush()
        return ChallengeResponse(stage="setup", challenge=body.challenge, secret=secret, uri=mfa.authenticator_uri(secret, user.email))

    if state.challenge_stage not in ("setup", "totp"):
        raise HTTPException(status_code=401, detail="Anmeldung abgelaufen. Bitte erneut anmelden.")
    encrypted = state.pending_secret if state.challenge_stage == "setup" else state.secret
    if not encrypted:
        raise HTTPException(status_code=401, detail="Anmeldung abgelaufen. Bitte erneut anmelden.")
    secret = mfa.decrypt_secret(encrypted)
    step = mfa.verify_totp(secret, body.code, now, state.last_step)
    remaining = None if state.challenge_stage == "setup" else mfa.consume_backup_code(body.code, state.backup_hashes)
    if step is None and remaining is None:
        await _wrong_code(state, db, now)
    backup_codes = None
    if state.challenge_stage == "setup":
        backup_codes, state.backup_hashes = mfa.create_backup_codes()
        state.secret = encrypted
    elif remaining is not None:
        state.backup_hashes = remaining
    if step is not None:
        state.last_step = step
    state.failed_attempts = 0
    state.locked_until = None
    state.challenge_hash = None
    state.challenge_expires = None
    state.challenge_context = None
    state.challenge_stage = None
    state.pending_secret = None
    user.last_login = now
    await db.flush()
    token = create_access_token({"userId": user.id, "mfa": True, "session_version": user.session_version})
    return VerifiedResponse(
        cookie=CookiePayload(accessToken=token),
        data={"id": user.id, "email": user.email, "name": user.name, "role": user.role},
        backup_codes=backup_codes,
    )


@router.post("/passkey/register/options")
async def passkey_register_options(
    current: CurrentUser, db: Annotated[AsyncSession, Depends(get_db)]
) -> dict[str, object]:
    rp_id, _ = _passkey_config()
    challenge = secrets.token_bytes(32)
    challenge_hash = mfa.digest(_b64encode(challenge))
    db.add(
        AuthPasskeyChallenge(
            challenge_hash=challenge_hash,
            user_id=current.id,
            purpose="register",
            expires=datetime.now(UTC) + timedelta(minutes=10),
        )
    )
    existing = (await db.execute(select(AuthPasskey).where(AuthPasskey.user_id == current.id))).scalars().all()
    options = generate_registration_options(
        rp_id=rp_id,
        rp_name="AMC",
        user_id=str(current.id).encode(),
        user_name=current.email,
        user_display_name=current.name,
        challenge=challenge,
        exclude_credentials=[
            PublicKeyCredentialDescriptor(id=_b64decode(item.credential_id)) for item in existing
        ],
    )
    await db.flush()
    return options_to_json_as_dict(options_to_json(options))


def options_to_json_as_dict(value: str) -> dict[str, object]:
    import json

    return json.loads(value)


@router.post("/passkey/register/verify")
async def passkey_register_verify(
    body: PasskeyChallengeRequest, current: CurrentUser, db: Annotated[AsyncSession, Depends(get_db)]
) -> dict[str, object]:
    rp_id, origins = _passkey_config()
    challenge_hash = mfa.digest(body.challenge)
    state = await db.get(AuthPasskeyChallenge, challenge_hash)
    now = datetime.now(UTC)
    if (
        state is None
        or state.user_id != current.id
        or state.purpose != "register"
        or state.expires.replace(tzinfo=UTC) <= now
    ):
        raise HTTPException(status_code=401, detail="Passkey-Anmeldung abgelaufen.")
    challenge = _b64decode(body.challenge)
    verified = verify_registration_response(
        credential=body.credential,
        expected_challenge=challenge,
        expected_rp_id=rp_id,
        expected_origin=origins,
        require_user_verification=True,
    )
    credential_id = _b64encode(verified.credential_id)
    now = datetime.now(UTC)
    existing = await db.scalar(select(AuthPasskey).where(AuthPasskey.credential_id == credential_id))
    if existing is not None:
        raise HTTPException(status_code=409, detail="Dieser Passkey ist bereits registriert.")
    db.add(
        AuthPasskey(
            user_id=current.id,
            credential_id=credential_id,
            public_key=_b64encode(verified.credential_public_key),
            sign_count=verified.sign_count,
            name="Passkey",
            createdAt=now,
            updatedAt=now,
        )
    )
    await db.delete(state)
    await db.flush()
    return {"message": "Passkey erfolgreich registriert"}


@router.post("/passkey/login/options")
async def passkey_login_options(db: Annotated[AsyncSession, Depends(get_db)]) -> dict[str, object]:
    rp_id, _ = _passkey_config()
    challenge = secrets.token_bytes(32)
    challenge_text = _b64encode(challenge)
    db.add(
        AuthPasskeyChallenge(
            challenge_hash=mfa.digest(challenge_text),
            user_id=None,
            purpose="login",
            expires=datetime.now(UTC) + timedelta(minutes=10),
        )
    )
    options = generate_authentication_options(
        rp_id=rp_id,
        challenge=challenge,
        user_verification=UserVerificationRequirement.REQUIRED,
    )
    await db.flush()
    return options_to_json_as_dict(options_to_json(options))


@router.post("/passkey/login/verify", response_model=VerifiedResponse)
async def passkey_login_verify(
    body: PasskeyChallengeRequest, response: Response, db: Annotated[AsyncSession, Depends(get_db)]
) -> VerifiedResponse:
    response.headers["Cache-Control"] = "no-store"
    rp_id, origins = _passkey_config()
    challenge_hash = mfa.digest(body.challenge)
    state = await db.get(AuthPasskeyChallenge, challenge_hash)
    now = datetime.now(UTC)
    if state is None or state.purpose != "login" or state.expires.replace(tzinfo=UTC) <= now:
        raise HTTPException(status_code=401, detail="Passkey-Anmeldung abgelaufen.")

    credential_id = body.credential.get("id")
    if not isinstance(credential_id, str):
        raise HTTPException(status_code=400, detail="Ungültige Passkey-Antwort.")
    passkey = await db.scalar(select(AuthPasskey).where(AuthPasskey.credential_id == credential_id))
    if passkey is None:
        raise HTTPException(status_code=401, detail="Passkey ist nicht registriert.")
    user = await db.get(User, passkey.user_id)
    if user is None:
        raise HTTPException(status_code=401, detail="Passkey ist keinem Benutzerkonto zugeordnet.")

    verified = verify_authentication_response(
        credential=body.credential,
        expected_challenge=_b64decode(body.challenge),
        expected_rp_id=rp_id,
        expected_origin=origins,
        credential_public_key=_b64decode(passkey.public_key),
        credential_current_sign_count=passkey.sign_count,
        require_user_verification=True,
    )
    passkey.sign_count = verified.new_sign_count
    passkey.updatedAt = now
    await db.delete(state)
    user.last_login = now
    await db.flush()
    token = create_access_token({"userId": user.id, "passkey": True, "session_version": user.session_version})
    return VerifiedResponse(
        cookie=CookiePayload(accessToken=token),
        data={"id": user.id, "email": user.email, "name": user.name, "role": user.role},
    )


@router.get("/passkeys")
async def passkey_list(current: CurrentUser, db: Annotated[AsyncSession, Depends(get_db)]) -> list[dict[str, object]]:
    rows = (await db.execute(select(AuthPasskey).where(AuthPasskey.user_id == current.id).order_by(AuthPasskey.createdAt))).scalars().all()
    return [{"id": item.id, "name": item.name, "createdAt": item.createdAt} for item in rows]


@router.delete("/passkeys/{passkey_id}")
async def passkey_delete(passkey_id: int, current: CurrentUser, db: Annotated[AsyncSession, Depends(get_db)]) -> dict[str, bool]:
    passkey = await db.get(AuthPasskey, passkey_id)
    if passkey is None or passkey.user_id != current.id:
        raise HTTPException(status_code=404, detail="Passkey nicht gefunden.")
    await db.delete(passkey)
    await db.flush()
    return {"deleted": True}


@router.post("/token")
async def login_for_access_token() -> None:
    raise HTTPException(status_code=403, detail="Bitte über die Anmeldung mit Zwei-Faktor-Authentifizierung anmelden.")


@router.get("/refreshToken", response_model=RetDataUser)
async def refresh_token(current: CurrentUser, original_token: Annotated[str, Depends(oauth2_scheme)]) -> RetDataUser:
    original = decode_access_token(original_token)
    if original.get("development_login") is True:
        auth_claim = {"development_login": True}
    elif original.get("passkey") is True:
        auth_claim = {"passkey": True}
    else:
        auth_claim = {"mfa": True}
    token = create_access_token({"userId": current.id, "session_version": current.session_version, **auth_claim})
    return RetDataUser(
        cookie=CookiePayload(accessToken=token),
        data={"id": current.id, "email": current.email, "name": current.name},
        message="Token refreshed",
        type="info",
    )
