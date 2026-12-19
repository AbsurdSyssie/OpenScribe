import base64
import binascii
import hashlib
import re
import secrets
from datetime import datetime, timedelta
from uuid import UUID, uuid4

import pyotp
import segno
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.errors import AppError
from app.models import (
    AuthEmailToken,
    MfaMethodType,
    SessionAuthLevel,
    SessionStatus,
    User,
    UserMfaMethod,
    UserOnboardingState,
    UserRecoveryCode,
    UserSession,
    UserTrustedDevice,
    UserStatus,
    utcnow,
)
from app.normalization import normalize_email
from app.services.content_crypto import decrypt_text_for_owner, encrypt_text_for_owner, ensure_user_dek, is_encrypted_envelope
from app.services.passwords import hash_password, password_needs_rehash, verify_password


SESSION_COOKIE_NAME = "openscribe_session"
TRUSTED_DEVICE_COOKIE_NAME = "openscribe_trusted_device"
SESSION_LIFETIME = timedelta(hours=12)
TRUSTED_DEVICE_LIFETIME = timedelta(days=30)
MFA_FRESHNESS_WINDOW = timedelta(days=1)
RECOVERY_CODE_COUNT = 8
TOTP_SECRET_MAX_LENGTH = 128
TOTP_SECRET_PATTERN = re.compile(r"^[A-Za-z2-7]+={0,6}$")
TOTP_SECRET_TABLE = "user_mfa_methods"
TOTP_SECRET_FIELD = "secret"
DUMMY_PASSWORD_HASH = hash_password(secrets.token_urlsafe(32))


def opaque_token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def session_token_hash(token: str) -> str:
    return opaque_token_hash(token)


def recovery_code_hash(code: str) -> str:
    return hashlib.sha256(code.encode("utf-8")).hexdigest()


def trusted_device_token_hash(token: str) -> str:
    return opaque_token_hash(token)


def get_user_by_id(db: Session, user_id: UUID) -> User | None:
    stmt = (
        select(User)
        .options(joinedload(User.team), joinedload(User.mfa_methods))
        .where(User.id == user_id)
    )
    return db.scalar(stmt)


def determine_auth_level(user: User) -> SessionAuthLevel:
    if user.onboarding_state is UserOnboardingState.complete:
        return SessionAuthLevel.full
    return SessionAuthLevel.onboarding


def active_primary_totp_method(user: User) -> UserMfaMethod | None:
    for method in user.mfa_methods:
        if method.method_type is MfaMethodType.totp and method.is_primary and method.is_active:
            return method
    return None


def authenticate_user(db: Session, email: str, password: str, *, commit: bool = True) -> User:
    normalized_email = normalize_email(email)
    stmt = (
        select(User)
        .options(joinedload(User.team), joinedload(User.mfa_methods))
        .where(User.email == normalized_email)
        .with_for_update(of=User, key_share=True)
        .execution_options(populate_existing=True)
    )
    user = db.scalar(stmt)
    password_hash = user.password_hash if user is not None else DUMMY_PASSWORD_HASH
    password_valid = verify_password(password, password_hash)
    if user is None or not password_valid:
        raise AppError(401, "unauthorized", "Invalid email or password")
    if user.status is not UserStatus.active:
        raise AppError(403, "forbidden", "User account is not active", {"status": user.status.value})
    if (
        user.must_change_password
        and user.temporary_password_expires_at is not None
        and user.temporary_password_expires_at <= utcnow()
    ):
        raise AppError(
            403,
            "temporary_password_expired",
            "Temporary password has expired. Ask your team leader or administrator to generate a new recovery password.",
        )
    if password_needs_rehash(user.password_hash):
        user.password_hash = hash_password(password)
    user.last_login_at = utcnow()
    db.add(user)
    if commit:
        db.commit()
        db.refresh(user)
    else:
        db.flush()
    return user


def create_session(
    db: Session,
    user: User,
    *,
    auth_level: SessionAuthLevel | None = None,
    previous_session: UserSession | None = None,
) -> str:
    token = secrets.token_urlsafe(32)
    session = UserSession(
        user_id=user.id,
        session_token_hash=session_token_hash(token),
        auth_level=auth_level or determine_auth_level(user),
        status=SessionStatus.active,
        expires_at=utcnow() + SESSION_LIFETIME,
    )
    # New authenticated sessions pin the currently published Terms. Existing
    # sessions with a NULL snapshot resolve once on first Scribe access.
    if previous_session is None:
        from app.services.scribe_terms import current_scribe_terms_version_no

        scribe_terms_version_no = current_scribe_terms_version_no(db) or 0
    else:
        # Flush staged revocations and copy the latest Terms snapshot within
        # the same transaction as the replacement session.
        db.flush()
        db.refresh(previous_session, attribute_names=["scribe_terms_version_no"])
        scribe_terms_version_no = previous_session.scribe_terms_version_no
    session.scribe_terms_version_no = scribe_terms_version_no
    db.add(session)
    db.commit()
    return token


def trusted_device_fresh_until(device: UserTrustedDevice) -> datetime:
    return device.last_mfa_verified_at + MFA_FRESHNESS_WINDOW


def revoke_session_by_token(db: Session, token: str, *, reason: str) -> None:
    session = db.scalar(select(UserSession).where(UserSession.session_token_hash == session_token_hash(token)))
    if session is None or session.status is not SessionStatus.active:
        return
    session.status = SessionStatus.revoked
    session.revoked_at = utcnow()
    session.revoke_reason = reason
    db.add(session)
    db.commit()


def lock_user_credentials(db: Session, user: User) -> User:
    """Serialize credentials without blocking audit foreign-key KEY SHARE locks."""
    locked = db.scalar(
        select(User).where(User.id == user.id).with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    )
    if locked is None:
        raise AppError(404, "not_found", "User not found")
    # These may already have been loaded by the authentication dependency.
    db.expire(locked, ["mfa_methods", "recovery_codes"])
    return locked


def require_onboarding_session(db: Session, user: User, current_token: str) -> UserSession:
    session = db.scalar(
        select(UserSession).where(UserSession.session_token_hash == session_token_hash(current_token))
        .with_for_update().execution_options(populate_existing=True)
    )
    if (
        user.status is not UserStatus.active
        or session is None
        or session.user_id != user.id
        or session.status is not SessionStatus.active
        or session.expires_at <= utcnow()
    ):
        raise AppError(401, "unauthorized", "Session is no longer active")
    if session.auth_level is not SessionAuthLevel.onboarding:
        raise AppError(403, "onboarding_session_required", "An onboarding session is required for this action")
    return session


def invalidate_auth_email_tokens(db: Session, user: User) -> None:
    now = utcnow()
    for token in db.scalars(select(AuthEmailToken).where(
        AuthEmailToken.user_id == user.id, AuthEmailToken.used_at.is_(None)
    )):
        token.used_at = now
        db.add(token)


def revoke_credential_authority(db: Session, user: User, *, reason: str, keep_session_id: UUID | None = None) -> None:
    """Stage invalidation and revocation in the credential mutation transaction."""
    invalidate_auth_email_tokens(db, user)
    revoke_sessions_for_user(db, user, reason=reason, commit=False, keep_session_id=keep_session_id)
    revoke_trusted_devices_for_user(db, user, reason=reason, commit=False)


def revoke_sessions_for_user(db: Session, user: User, *, reason: str, commit: bool = True, keep_session_id: UUID | None = None) -> None:
    sessions = db.scalars(
        select(UserSession).where(UserSession.user_id == user.id, UserSession.status == SessionStatus.active)
    )
    touched = False
    for session in sessions:
        if session.id == keep_session_id:
            continue
        session.status = SessionStatus.revoked
        session.revoked_at = utcnow()
        session.revoke_reason = reason
        db.add(session)
        touched = True
    if touched and commit:
        db.commit()


def revoke_trusted_devices_for_user(db: Session, user: User, *, reason: str, commit: bool = True) -> None:
    devices = db.scalars(
        select(UserTrustedDevice).where(UserTrustedDevice.user_id == user.id, UserTrustedDevice.revoked_at.is_(None))
    )
    touched = False
    for device in devices:
        device.revoked_at = utcnow()
        device.revoke_reason = reason
        db.add(device)
        touched = True
    if touched and commit:
        db.commit()


def resolve_authenticated_session(db: Session, raw_token: str) -> tuple[User, UserSession] | None:
    stmt = (
        select(UserSession)
        .options(joinedload(UserSession.user).joinedload(User.team), joinedload(UserSession.user).joinedload(User.mfa_methods))
        .where(UserSession.session_token_hash == session_token_hash(raw_token))
    )
    session = db.scalar(stmt)
    if session is None:
        return None
    if session.status is not SessionStatus.active or session.expires_at <= utcnow():
        if session.status is SessionStatus.active:
            session.status = SessionStatus.expired
            session.revoked_at = utcnow()
            session.revoke_reason = "expired"
            db.add(session)
            db.commit()
        return None

    user = session.user
    if user.status is not UserStatus.active:
        revoke_sessions_for_user(db, user, reason=f"user_{user.status.value}")
        revoke_trusted_devices_for_user(db, user, reason=f"user_{user.status.value}")
        return None

    # Session authority is a ceiling stored at authentication time. Account
    # state may force a downgrade, but can never promote an older session.
    expected_auth_level = determine_auth_level(user)
    if expected_auth_level is SessionAuthLevel.onboarding and session.auth_level is SessionAuthLevel.full:
        session.auth_level = SessionAuthLevel.onboarding

    session.last_seen_at = utcnow()
    db.add(session)
    db.commit()
    db.refresh(user)
    db.refresh(session)
    return user, session


def rotate_session(db: Session, current_token: str, user: User, *, auth_level: SessionAuthLevel | None = None) -> str:
    user = lock_user_credentials(db, user)
    current = db.scalar(select(UserSession).where(
        UserSession.session_token_hash == session_token_hash(current_token)
    ).execution_options(populate_existing=True))
    if current is None or current.user_id != user.id or current.status is not SessionStatus.active or current.expires_at <= utcnow():
        raise AppError(401, "unauthorized", "Session is no longer active")
    current.status = SessionStatus.revoked
    current.revoked_at = utcnow()
    current.revoke_reason = "rotated"
    db.add(current)
    return create_session(db, user, auth_level=auth_level, previous_session=current)


def resolve_trusted_device(db: Session, user: User, raw_token: str | None, *, commit: bool = True) -> UserTrustedDevice | None:
    if not raw_token:
        return None
    device = db.scalar(
        select(UserTrustedDevice).where(
            UserTrustedDevice.user_id == user.id,
            UserTrustedDevice.device_token_hash == trusted_device_token_hash(raw_token),
        )
    )
    if device is None:
        return None
    if device.revoked_at is not None or device.expires_at <= utcnow():
        if device.revoked_at is None:
            device.revoked_at = utcnow()
            device.revoke_reason = "expired"
            db.add(device)
            if commit:
                db.commit()
        return None
    device.last_seen_at = utcnow()
    db.add(device)
    if commit:
        db.commit()
    return device


def user_requires_login_mfa(user: User) -> bool:
    return (
        user.onboarding_state is UserOnboardingState.complete
        and user.mfa_required
        and user.mfa_enabled
        and active_primary_totp_method(user) is not None
    )


def trusted_device_satisfies_mfa(device: UserTrustedDevice | None) -> bool:
    if device is None:
        return False
    return trusted_device_fresh_until(device) > utcnow()


def login_auth_level(user: User, trusted_device: UserTrustedDevice | None) -> SessionAuthLevel:
    baseline = determine_auth_level(user)
    if baseline is not SessionAuthLevel.full:
        return baseline
    if user_requires_login_mfa(user) and not trusted_device_satisfies_mfa(trusted_device):
        return SessionAuthLevel.pending_mfa
    return SessionAuthLevel.full


def update_password_for_onboarding(db: Session, user: User, *, new_password_hash: str, current_token: str) -> User:
    user = lock_user_credentials(db, user)
    current = require_onboarding_session(db, user, current_token)
    if user.onboarding_state is not UserOnboardingState.pending_password_change:
        raise AppError(409, "conflict", "Password change is not pending for this user")
    user.password_hash = new_password_hash
    user.first_use_activation_eligible = False
    user.must_change_password = False
    user.temporary_password_expires_at = None
    user.recovery_mode = None
    user.recovery_started_at = None
    user.recovery_started_by_user_id = None
    retained_factor = active_primary_totp_method(user) is not None
    if retained_factor:
        user.mfa_enabled = True
        user.onboarding_state = UserOnboardingState.complete
        current.auth_level = SessionAuthLevel.pending_mfa
    else:
        user.onboarding_state = UserOnboardingState.pending_totp_enrollment
    db.add(user)
    revoke_credential_authority(db, user, reason="onboarding_password_changed", keep_session_id=current.id)
    db.commit()
    db.refresh(user)
    return user


def _validated_totp_secret(value: str) -> str:
    if not value or len(value) > TOTP_SECRET_MAX_LENGTH or TOTP_SECRET_PATTERN.fullmatch(value) is None:
        raise AppError(500, "mfa_secret_unreadable", "The authenticator configuration could not be read")
    padded = value if "=" in value else value + "=" * ((8 - len(value) % 8) % 8)
    try:
        decoded = base64.b32decode(padded, casefold=True)
    except (binascii.Error, ValueError) as exc:
        raise AppError(500, "mfa_secret_unreadable", "The authenticator configuration could not be read") from exc
    if not decoded:
        raise AppError(500, "mfa_secret_unreadable", "The authenticator configuration could not be read")
    return value


def _encrypt_totp_secret(db: Session, *, user: User, method_id: UUID, plaintext_secret: str) -> str:
    try:
        stored_secret = encrypt_text_for_owner(
            db,
            owner_user_id=user.id,
            table=TOTP_SECRET_TABLE,
            field=TOTP_SECRET_FIELD,
            record_id=method_id,
            plaintext=_validated_totp_secret(plaintext_secret),
        )
    except AppError as exc:
        if exc.code.startswith("vault_"):
            raise AppError(
                503,
                "mfa_service_unavailable",
                "Authenticator verification is temporarily unavailable",
            ) from exc
        raise
    if stored_secret is None:
        raise AppError(500, "mfa_secret_unreadable", "The authenticator configuration could not be read")
    return stored_secret


def totp_secret_for_method(db: Session, *, user: User, method: UserMfaMethod) -> str:
    stored_secret = method.secret
    encrypted = is_encrypted_envelope(stored_secret)
    if not encrypted:
        # A JSON-like value may be a damaged or unsupported envelope and must
        # never be interpreted as a legacy Base32 seed.
        if stored_secret.lstrip().startswith("{"):
            raise AppError(500, "mfa_secret_unreadable", "The authenticator configuration could not be read")
        return _validated_totp_secret(stored_secret)
    try:
        plaintext_secret = decrypt_text_for_owner(
            db,
            owner_user_id=user.id,
            table=TOTP_SECRET_TABLE,
            field=TOTP_SECRET_FIELD,
            record_id=method.id,
            stored_value=stored_secret,
        )
    except AppError as exc:
        if exc.code.startswith("vault_"):
            raise AppError(
                503,
                "mfa_service_unavailable",
                "Authenticator verification is temporarily unavailable",
            ) from exc
        if exc.code in {"content_crypto_invalid", "content_crypto_missing_key"}:
            raise AppError(500, "mfa_secret_unreadable", "The authenticator configuration could not be read") from exc
        raise
    if plaintext_secret is None:
        raise AppError(500, "mfa_secret_unreadable", "The authenticator configuration could not be read")
    return _validated_totp_secret(plaintext_secret)


def verify_active_totp_for_user(db: Session, user: User, *, code: str) -> None:
    method = active_primary_totp_method(user)
    if method is None:
        raise AppError(403, "fresh_mfa_required", "A verified TOTP method is required for this action")

    totp = pyotp.TOTP(totp_secret_for_method(db, user=user, method=method))
    if not totp.verify(code, valid_window=1):
        raise AppError(422, "business_rule_violation", "Invalid TOTP code")


def verify_login_totp(
    db: Session,
    user: User,
    *,
    code: str,
    remember_device: bool,
    device_label: str | None = None,
    current_session_id: UUID | None = None,
    commit: bool = True,
) -> tuple[User, str | None]:
    user = lock_user_credentials(db, user)
    if current_session_id is not None:
        current = db.scalar(select(UserSession).where(UserSession.id == current_session_id)
                            .execution_options(populate_existing=True))
        if current is None or current.user_id != user.id or current.status is not SessionStatus.active or current.expires_at <= utcnow():
            raise AppError(401, "unauthorized", "Session is no longer active")
    method = active_primary_totp_method(user)
    if method is None:
        raise AppError(409, "conflict", "TOTP challenge is not available for this user")

    totp = pyotp.TOTP(totp_secret_for_method(db, user=user, method=method))
    if not totp.verify(code, valid_window=1):
        raise AppError(422, "business_rule_violation", "Invalid TOTP code")

    trusted_device_token: str | None = None
    if remember_device:
        trusted_device_token = secrets.token_urlsafe(32)
        device = UserTrustedDevice(
            user_id=user.id,
            device_token_hash=trusted_device_token_hash(trusted_device_token),
            label=device_label,
            expires_at=utcnow() + TRUSTED_DEVICE_LIFETIME,
            last_mfa_verified_at=utcnow(),
        )
        db.add(device)
    if commit:
        db.commit()
    else:
        db.flush()
    refreshed = get_user_by_id(db, user.id) or user
    return refreshed, trusted_device_token


def touch_trusted_device_seen(db: Session, device: UserTrustedDevice, *, commit: bool = True) -> None:
    device.last_seen_at = utcnow()
    db.add(device)
    if commit:
        db.commit()


def start_totp_enrollment(db: Session, user: User, *, current_token: str) -> UserMfaMethod:
    user = lock_user_credentials(db, user)
    current_session = require_onboarding_session(db, user, current_token)
    if user.onboarding_state is not UserOnboardingState.pending_totp_enrollment:
        raise AppError(409, "conflict", "TOTP enrollment is not pending for this user")

    try:
        ensure_user_dek(db, user=user)
        existing_methods = db.scalars(
            select(UserMfaMethod).where(UserMfaMethod.user_id == user.id, UserMfaMethod.method_type == MfaMethodType.totp)
        )
        for method in existing_methods:
            db.delete(method)

        method_id = uuid4()
        plaintext_secret = pyotp.random_base32()
        method = UserMfaMethod(
            id=method_id,
            user_id=user.id,
            method_type=MfaMethodType.totp,
            secret=_encrypt_totp_secret(db, user=user, method_id=method_id, plaintext_secret=plaintext_secret),
            is_primary=True,
            is_active=False,
        )
        db.add(method)
        current_session.totp_enrollment_verified_at = None
        db.add(current_session)
        db.commit()
    except AppError as exc:
        db.rollback()
        if exc.code.startswith("vault_"):
            raise AppError(
                503,
                "mfa_service_unavailable",
                "Authenticator verification is temporarily unavailable",
            ) from exc
        raise
    except Exception:
        db.rollback()
        raise
    db.refresh(method)
    return method


def current_pending_totp_method(db: Session, user: User) -> UserMfaMethod | None:
    return db.scalar(
        select(UserMfaMethod).where(
            UserMfaMethod.user_id == user.id,
            UserMfaMethod.method_type == MfaMethodType.totp,
            UserMfaMethod.is_primary.is_(True),
            UserMfaMethod.is_active.is_(False),
        )
    )


def provisioning_uri(*, user: User, plaintext_secret: str) -> str:
    totp = pyotp.TOTP(_validated_totp_secret(plaintext_secret))
    return totp.provisioning_uri(name=user.email, issuer_name="OpenScribe")


def provisioning_qr_svg_data_uri(uri: str) -> str:
    return segno.make(uri).svg_data_uri(scale=4)


def verify_totp_enrollment(db: Session, user: User, *, code: str, current_token: str) -> User:
    user = lock_user_credentials(db, user)
    current_session = require_onboarding_session(db, user, current_token)
    if user.onboarding_state not in {UserOnboardingState.pending_totp_enrollment, UserOnboardingState.pending_recovery_codes}:
        raise AppError(409, "conflict", "TOTP enrollment is not pending for this user")

    method = active_primary_totp_method(user) if user.onboarding_state is UserOnboardingState.pending_recovery_codes else current_pending_totp_method(db, user)
    if method is None:
        raise AppError(409, "conflict", "TOTP enrollment has not been started")

    totp = pyotp.TOTP(totp_secret_for_method(db, user=user, method=method))
    if not totp.verify(code, valid_window=1):
        raise AppError(422, "business_rule_violation", "Invalid TOTP code")

    if user.onboarding_state is UserOnboardingState.pending_totp_enrollment:
        method.is_active = True
        method.verified_at = utcnow()
        user.mfa_enabled = True
        user.onboarding_state = UserOnboardingState.pending_recovery_codes
        db.add(method)
    current_session.totp_enrollment_verified_at = utcnow()
    db.add(current_session)
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def finish_onboarding_recovery(
    db: Session,
    user: User,
    *,
    current_token: str,
    generate_codes: bool,
) -> tuple[list[str], User, str]:
    """Complete recovery onboarding only from this session's verified proof."""
    user = lock_user_credentials(db, user)
    session = require_onboarding_session(db, user, current_token)
    if user.onboarding_state is not UserOnboardingState.pending_recovery_codes:
        raise AppError(409, "conflict", "Recovery-code step is not pending for this user")
    if session.totp_enrollment_verified_at is None or active_primary_totp_method(user) is None:
        raise AppError(403, "fresh_mfa_required", "Verify the authenticator in this session before completing onboarding")

    plain_codes: list[str] = []
    if generate_codes:
        for existing in db.scalars(select(UserRecoveryCode).where(UserRecoveryCode.user_id == user.id)):
            db.delete(existing)
        for _ in range(RECOVERY_CODE_COUNT):
            code = secrets.token_hex(4)
            plain_codes.append(code)
            db.add(UserRecoveryCode(user_id=user.id, code_hash=recovery_code_hash(code)))
    user.onboarding_state = UserOnboardingState.complete
    revoke_sessions_for_user(db, user, reason="onboarding_completed", commit=False, keep_session_id=session.id)
    session.status = SessionStatus.revoked
    session.revoked_at = utcnow()
    session.revoke_reason = "rotated"
    db.add(session)
    token = create_session(db, user, auth_level=SessionAuthLevel.full, previous_session=session)
    return plain_codes, user, token
