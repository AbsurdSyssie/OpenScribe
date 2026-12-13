import re
from contextlib import contextmanager

from httpx import Cookies

import pyotp
import pytest
from sqlalchemy import select

from app.models import SessionAuthLevel, SessionStatus, UserOnboardingState, UserRecoveryCode, UserSession, utcnow
from app.services.admin import reset_user_password_to_temporary
from app.services.auth import (
    SESSION_COOKIE_NAME, create_session, finish_onboarding_recovery, session_token_hash, verify_totp_enrollment,
)


PROTECTED_API_ROUTE = "/api/v1/app-preferences"


@contextmanager
def _session(client, cookies):
    previous = client.cookies
    client.cookies = cookies
    try:
        yield
    finally:
        client.cookies = previous


def _login(client, *, email, password, interface):
    if interface == "browser":
        return client.post("/login", data={"email": email, "password": password}, follow_redirects=False)
    return client.post("/api/v1/auth/login", json={"email": email, "password": password})


def _verify_enrollment(client, *, interface, code):
    if interface == "browser":
        return client.post("/onboarding/totp/verify", data={"code": code})
    return client.post("/api/v1/onboarding/totp/verify", json={"code": code})


def _finish(client, *, interface, action):
    route = "/onboarding/recovery-codes" if action == "generate" else "/onboarding/skip-recovery-codes"
    if interface == "browser":
        return client.post(route, follow_redirects=False)
    return client.post(f"/api/v1{route}")


def _assert_access(client):
    assert client.get(PROTECTED_API_ROUTE).status_code == 200


@pytest.mark.parametrize("interface", ["api", "browser"])
@pytest.mark.parametrize("action", ["generate", "skip"])
def test_onboarding_proof_is_bound_to_session(client, db_session, make_user, interface, action):
    user = make_user(
        email=f"onboarding-authority-{interface}-{action}@example.com",
        password="temporary-password-1",
        mfa_enabled=False,
        onboarding_state=UserOnboardingState.pending_totp_enrollment,
    )
    assert _login(client, email=user.email, password="temporary-password-1", interface=interface).status_code in {200, 303}
    proving_cookies = Cookies(client.cookies)

    client.cookies.clear()
    assert _login(client, email=user.email, password="temporary-password-1", interface="api").status_code == 200
    sibling_cookies = Cookies(client.cookies)

    with _session(client, proving_cookies):
        if interface == "browser":
            started = client.post("/onboarding/totp/start")
            match = re.search(r"<strong>([A-Z2-7]+)</strong>", started.text)
            assert match is not None
            secret = match.group(1)
        else:
            started = client.post("/api/v1/onboarding/totp/start")
            secret = started.json()["secret"]
        assert started.status_code == 200

        verified = _verify_enrollment(client, interface=interface, code=pyotp.TOTP(secret).now())
        assert verified.status_code == 200
        blocked_before_completion = client.get(PROTECTED_API_ROUTE)
        assert blocked_before_completion.status_code == 403
        assert blocked_before_completion.json()["error"]["code"] == "onboarding_incomplete"

        with _session(client, sibling_cookies):
            for path in ("/api/v1/onboarding/recovery-codes", "/api/v1/onboarding/skip-recovery-codes"):
                rejected = client.post(path)
                assert rejected.status_code == 403
                assert rejected.json()["error"]["code"] == "fresh_mfa_required"

        completed = _finish(client, interface=interface, action=action)
        assert completed.status_code in {200, 303}
        _assert_access(client)

    with _session(client, sibling_cookies):
        blocked = client.get(PROTECTED_API_ROUTE)
        assert blocked.status_code == 401
        sibling_row = db_session.scalar(
            select(UserSession).where(UserSession.session_token_hash == session_token_hash(sibling_cookies[SESSION_COOKIE_NAME]))
        )
        assert sibling_row.status is SessionStatus.revoked


def test_lookup_cannot_upgrade_legacy_onboarding_session(client, db_session, make_user):
    user = make_user(email="legacy-onboarding@example.com", onboarding_state=UserOnboardingState.complete)
    token = create_session(db_session, user, auth_level=SessionAuthLevel.onboarding)
    client.cookies.set(SESSION_COOKIE_NAME, token)
    assert client.get("/api/v1/auth/me").json()["auth_level"] == "onboarding"
    assert client.get(PROTECTED_API_ROUTE).status_code == 401


def test_failed_onboarding_rotation_preserves_proof_and_sibling(db_session, make_user, make_totp_method, monkeypatch):
    user = make_user(email="interrupted@example.com", onboarding_state=UserOnboardingState.pending_recovery_codes)
    _, secret = make_totp_method(user=user, verified_at=utcnow())
    proving = create_session(db_session, user)
    create_session(db_session, user)
    verify_totp_enrollment(db_session, user, current_token=proving, code=pyotp.TOTP(secret).now())

    def fail_commit():
        db_session.flush()
        raise RuntimeError("simulated commit failure")

    with monkeypatch.context() as patch:
        patch.setattr(db_session, "commit", fail_commit)
        with pytest.raises(RuntimeError, match="simulated commit failure"):
            finish_onboarding_recovery(db_session, user, current_token=proving, generate_codes=True)
    db_session.rollback()
    assert user.onboarding_state is UserOnboardingState.pending_recovery_codes
    sessions = db_session.scalars(select(UserSession).where(UserSession.user_id == user.id)).all()
    assert len(sessions) == 2
    assert all(session.status is SessionStatus.active for session in sessions)
    assert sum(session.totp_enrollment_verified_at is not None for session in sessions) == 1
    assert db_session.scalar(select(UserRecoveryCode.id).where(UserRecoveryCode.user_id == user.id)) is None
    codes, _, _ = finish_onboarding_recovery(db_session, user, current_token=proving, generate_codes=True)
    assert codes


@pytest.mark.parametrize("interface", ["api", "browser"])
def test_fresh_session_reproves_totp_when_recovery_codes_are_pending(
    client, make_user, make_totp_method, db_session, interface,
):
    user = make_user(
        email=f"onboarding-resume-{interface}@example.com",
        password="password-1",
        mfa_enabled=False,
        onboarding_state=UserOnboardingState.pending_totp_enrollment,
    )
    method, secret = make_totp_method(user=user, verified_at=utcnow())
    user.mfa_enabled = True
    user.onboarding_state = UserOnboardingState.pending_recovery_codes
    db_session.add(user)
    db_session.commit()

    assert _login(client, email=user.email, password="password-1", interface=interface).status_code in {200, 303}
    first_proof = _verify_enrollment(client, interface=interface, code=pyotp.TOTP(secret).now())
    assert first_proof.status_code == 200
    client.post("/logout" if interface == "browser" else "/api/v1/auth/logout", follow_redirects=False)

    client.cookies.clear()
    login = _login(client, email=user.email, password="password-1", interface=interface)
    assert login.status_code in {200, 303}
    if interface == "api":
        assert login.json()["auth_level"] == "onboarding"
    else:
        assert login.headers["location"] == "/onboarding"

        page = client.get("/onboarding")
        assert 'action="/onboarding/totp/verify"' in page.text
        assert secret not in page.text
        assert 'action="/onboarding/skip-recovery-codes"' not in page.text
    reproved = _verify_enrollment(client, interface=interface, code=pyotp.TOTP(secret).now())
    assert reproved.status_code == 200
    assert db_session.get(type(method), method.id) is not None
    assert _finish(client, interface=interface, action="skip").status_code in {200, 303}
    _assert_access(client)


@pytest.mark.parametrize("interface", ["api", "browser"])
def test_break_glass_password_only_recovery_requires_retained_totp(
    client, db_session, make_user, make_totp_method, interface,
):
    actor = make_user(email=f"recovery-admin-{interface}@example.com", is_system_admin=True)
    user = make_user(
        email=f"password-only-recovery-{interface}@example.com",
        password="old-password-1",
        mfa_enabled=True,
        onboarding_state=UserOnboardingState.complete,
    )
    method, secret = make_totp_method(user=user, verified_at=utcnow())
    temporary_password, _ = reset_user_password_to_temporary(
        db_session, user, actor=actor, break_glass=True,
    )

    assert _login(client, email=user.email, password=temporary_password, interface=interface).status_code in {200, 303}
    if interface == "browser":
        changed = client.post("/onboarding/password", data={"new_password": "NewPassword123"}, follow_redirects=False)
        assert changed.status_code == 303
        assert changed.headers["location"] == "/mfa/challenge"
        protected_page = client.get("/workspace", follow_redirects=False)
        assert protected_page.status_code == 303
        assert protected_page.headers["location"] == "/mfa/challenge"
    else:
        changed = client.post("/api/v1/onboarding/password", json={"new_password": "NewPassword123"})
        assert changed.status_code == 200
        assert changed.json()["auth_level"] == "pending_mfa"

    first_protected = client.get(PROTECTED_API_ROUTE)
    assert first_protected.status_code == 403
    assert first_protected.json()["error"]["code"] == "mfa_required"

    if interface == "browser":
        challenge = client.post(
            "/mfa/challenge", data={"code": pyotp.TOTP(secret).now()}, follow_redirects=False,
        )
        assert challenge.status_code == 303
        assert challenge.headers["location"] == "/workspace"
    else:
        challenge = client.post("/api/v1/auth/mfa/totp", json={"code": pyotp.TOTP(secret).now()})
        assert challenge.status_code == 200

    _assert_access(client)
    assert db_session.get(type(method), method.id) is not None
