from uuid import uuid4

from app.models import LegalDocumentKind, ScribeTermsAcceptance
from tests.test_legal_content import _publish


def test_mdt_host_pages_require_session_and_scribe_terms(client, db_session, make_team, make_user):
    anonymous = client.get("/mdt", follow_redirects=False)
    assert anonymous.is_redirect
    assert anonymous.headers["location"].startswith("/login")

    team = make_team(name=f"Synthetic MDT host UI {uuid4()}")
    owner = make_user(email=f"mdt-host-{uuid4()}@example.com", team=team, mfa_required=False, mfa_enabled=False)
    admin = make_user(email=f"mdt-ui-admin-{uuid4()}@example.com", is_system_admin=True)
    terms = _publish(db_session, actor=admin, kind=LegalDocumentKind.terms)
    logged_in = client.post("/api/v1/auth/login", json={"email": owner.email, "password": "password-1"})
    assert logged_in.status_code == 200

    unaccepted = client.get("/mdt", follow_redirects=False)
    assert unaccepted.is_redirect and unaccepted.headers["location"] == "/workspace"

    db_session.add(ScribeTermsAcceptance(user_id=owner.id, version_no=terms.version_no))
    db_session.commit()
    for path in ("/mdt", f"/mdt/{uuid4()}/{uuid4()}"):
        host_page = client.get(path)
        assert host_page.status_code == 200
        assert host_page.headers["cache-control"] == "no-store"
        assert 'id="mdt-host-app"' in host_page.text
        assert "/static/js/mdt-host.js" in host_page.text
        assert 'name="patient_name"' not in host_page.text
        assert "Synthetic Patient" not in host_page.text
