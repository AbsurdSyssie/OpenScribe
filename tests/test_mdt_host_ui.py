import hashlib
from pathlib import Path
from uuid import uuid4

from app.models import LegalDocumentKind, ScribeTermsAcceptance
from tests.test_legal_content import _publish


def test_finish_discussion_remains_available_while_paused():
    script = (Path(__file__).parents[1] / "app/static/js/mdt-host.js").read_text()
    assert 'nodes.finishDiscussion.disabled = !connected || controllerSyncPending || captureActionPending;' in script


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
        html = host_page.text
        assert 'id="mdt-host-app"' in html
        assert html.count('id="workspace-sidebar"') == 1
        assert 'data-workspace-section="mdt"' in html
        assert 'href="/mdt" aria-label="MDT meetings" data-recording-navigation aria-current="page"' in html
        assert 'data-workspace-drawer-toggle' in html
        assert 'id="new-session-form"' in html
        for ext in ("css", "js"):
            asset = f"/static/{ext}/mdt-host.{ext}"
            content = (Path(__file__).parents[1] / "app" / asset.lstrip("/")).read_bytes()
            assert f'{asset}?v={hashlib.sha256(content).hexdigest()[:16]}"' in html
        assert 'id="patient-row"' in html
        assert "/static/js/workspace/app.js" in html
        assert "data-workspace-scribe-shell" not in html
        assert "/static/js/settings/app.js" not in html
        assert 'name="patient_name"' not in html
        assert "Synthetic Patient" not in html
