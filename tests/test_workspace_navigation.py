import pytest
from sqlalchemy import select

from app.models import TeamRole, Transcript, TranscriptIngestionMode, utcnow
from app.schemas import TranscriptStart
from app.services.transcripts import start_transcript
from app.web.workspace import (
    WORKSPACE_SCRIBE,
    WORKSPACE_SECTION_PATHS,
    WORKSPACE_SECTION_TEMPLATES,
    build_workspace_shell_context,
    templates,
)
from app.web.presentation import (
    home_page_route_from_return_view,
    home_redirect_url,
    home_return_view_value,
)


def _login(client, user, password="Password123"):
    return client.post(
        "/login",
        data={"email": user.email, "password": password},
        follow_redirects=False,
    )


def test_workspace_scribe_and_personal_routes_load(client, make_team, make_user):
    anonymous_help = client.get("/workspace/help", follow_redirects=False)
    assert anonymous_help.status_code == 303
    assert anonymous_help.headers["location"] == "/login"
    team = make_team(name="Workspace Personal")
    user = make_user(email="workspace@example.com", password="Password123", team=team)
    _login(client, user)

    scribe = client.get("/workspace")
    account = client.get("/workspace/account")
    preferences = client.get("/workspace/preferences")
    help_page = client.get("/workspace/help")

    assert scribe.status_code == 200
    assert scribe.headers["Cache-Control"] == "no-store"
    assert 'data-workspace-section="scribe"' in scribe.text
    assert scribe.context["transcribe_route_base"] == "/workspace"
    assert account.status_code == 200
    assert account.headers["Cache-Control"] == "no-store"
    assert 'data-workspace-section="account"' in account.text
    assert 'class="settings-shell"' not in account.text
    assert 'data-settings-panel="account"' in account.text
    assert preferences.status_code == 200
    assert 'data-workspace-section="preferences"' in preferences.text
    assert 'data-settings-panel="preferences"' in preferences.text
    assert help_page.status_code == 200
    assert help_page.headers["Cache-Control"] == "no-store"
    assert 'data-workspace-section="help"' in help_page.text
    assert 'id="workspace-help-title"' in help_page.text
    assert 'href="/workspace/help"' in scribe.text
    assert 'data-start-guide' in scribe.text
    assert 'data-sidebar-step="-16"' in scribe.text
    assert 'data-sidebar-step="16"' in scribe.text
    assert 'data-sidebar-step="-16"' in help_page.text
    assert 'data-sidebar-step="16"' in help_page.text
    assert 'aria-current="page"' in help_page.text
    assert 'href="/workspace/help" aria-label="Help" data-recording-navigation' in scribe.text
    assert help_page.text.count('class="workspace-help__section"') == 13
    assert "13. Privacy, retention, account, and help" in help_page.text
    assert 'aria-label="The desktop workspace has a persistent sidebar' in help_page.text
    assert "alternate tab views, not panels shown together" in help_page.text
    for workflow_label in (
        "Delete selected consultations",
        "Review items",
        "Remove",
        "Delete working note permanently",
        "note-version rail",
        "Use template",
        "Dismiss",
        "Plans save automatically.",
        "to generate notes from the saved plan",
        "Record context",
        "Copy selected",
        "Fictional, non-clinical example",
    ):
        assert workflow_label in help_page.text


def test_workspace_library_routes_load_for_team_member(client, make_team, make_user):
    team = make_team(name="Workspace Library")
    user = make_user(email="library@example.com", password="Password123", team=team)
    _login(client, user)

    for path in (
        "/workspace/library/templates",
        "/workspace/library/quick-actions",
        "/workspace/library/smart-phrases",
    ):
        assert client.get(path).status_code == 200


def test_workspace_help_without_team_hides_library_links(db_session, make_user):
    user = make_user(email="help-no-team@example.com", password="Password123")
    user.team_id = None
    user.team_role = None
    db_session.commit()
    context = build_workspace_shell_context(
        db_session, current_user=user, active_section="help"
    )
    assert context["show_workspace_library"] is False
    help_article = templates.env.get_template("workspace/_help.html").render(
        show_workspace_library=context["show_workspace_library"]
    )
    assert 'href="/workspace/library/templates"' not in help_article
    assert 'href="/workspace/library/quick-actions"' not in help_article
    assert 'href="/workspace/library/smart-phrases"' not in help_article


def test_workspace_team_routes_require_leader(client, make_team, make_user):
    team = make_team(name="Workspace Team Guard")
    member = make_user(email="member@example.com", password="Password123", team=team)
    _login(client, member)
    team_paths = (
        "/workspace/team/ai-services",
        "/workspace/team/members",
        "/workspace/team/account-requests",
    )

    for path in team_paths:
        assert client.get(path).status_code == 403

    client.post("/logout", follow_redirects=False)
    leader = make_user(
        email="leader@example.com",
        password="Password123",
        team=team,
        team_role=TeamRole.leader,
    )
    _login(client, leader)
    for path in team_paths:
        assert client.get(path).status_code == 200


def test_workspace_routes_keep_system_admin_separate(client, make_user):
    admin = make_user(
        email="workspace-admin@example.com",
        password="Password123",
        is_system_admin=True,
    )
    _login(client, admin)

    for path in ("/workspace", "/workspace/account", "/workspace/team/members", "/workspace/help"):
        response = client.get(path, follow_redirects=False)
        assert response.status_code == 303
        assert response.headers["location"] == "/admin"


def test_scribe_workspace_shell_context_lists_only_owner_consultations(
    db_session, make_team, make_user
):
    team = make_team(name="Workspace Ownership")
    owner = make_user(email="owner@example.com", team=team)
    other = make_user(email="other@example.com", team=team)
    owned = start_transcript(db_session, owner, TranscriptStart(title="Owned consultation"))
    foreign = start_transcript(db_session, other, TranscriptStart(title="Foreign consultation"))

    context = build_workspace_shell_context(
        db_session,
        current_user=owner,
        active_section=WORKSPACE_SCRIBE,
    )

    listed_ids = {str(item.id) for item in context["workspace_recent_transcripts"]}
    assert str(owned.id) in listed_ids
    assert str(foreign.id) not in listed_ids
    assert context["active_transcript_id"] is None
    assert context["workspace_content_template"] is None


@pytest.mark.parametrize(
    "active_section",
    tuple(
        section
        for section in WORKSPACE_SECTION_PATHS
        if section != WORKSPACE_SCRIBE
    ),
)
def test_non_scribe_workspace_shell_does_not_load_transcript_history(
    monkeypatch,
    db_session,
    make_user,
    active_section,
):
    user = make_user(email=f"no-history-{active_section}@example.com")

    def fail_if_called(*args, **kwargs):
        raise AssertionError("non-Scribe workspace loaded transcript history")

    monkeypatch.setattr(
        "app.web.workspace.list_transcript_history_page",
        fail_if_called,
    )

    context = build_workspace_shell_context(
        db_session,
        current_user=user,
        active_section=active_section,
    )

    assert context["workspace_recent_transcripts"] == []
    assert context["workspace_recent_has_more"] is False
    assert (
        context["workspace_content_template"]
        == WORKSPACE_SECTION_TEMPLATES[active_section]
    )


def test_workspace_shell_context_rejects_untrusted_section(db_session, make_user):
    user = make_user(email="unknown-section@example.com")

    try:
        build_workspace_shell_context(
            db_session,
            current_user=user,
            active_section="../../admin",
        )
    except ValueError as exc:
        assert str(exc) == "Unknown workspace section"
    else:
        raise AssertionError("Untrusted workspace section accepted")


def test_workspace_does_not_expose_foreign_consultation(
    client, db_session, make_team, make_user
):
    team = make_team(name="Workspace Foreign Guard")
    owner = make_user(email="guard-owner@example.com", password="Password123", team=team)
    other = make_user(email="guard-other@example.com", team=team)
    foreign = start_transcript(
        db_session, other, TranscriptStart(title="Foreign confidential consultation")
    )
    _login(client, owner)

    response = client.get(f"/workspace?transcript_id={foreign.id}")

    assert response.status_code == 200
    assert "Foreign confidential consultation" not in response.text


def test_new_consultation_from_settings_keeps_workspace_sidebar(
    client, make_team, make_user
):
    team = make_team(name="Workspace Create")
    user = make_user(email="workspace-create@example.com", password="Password123", team=team)
    _login(client, user)

    settings = client.get("/workspace/preferences")
    assert settings.status_code == 200
    assert 'form="new-session-form"' in settings.text
    assert '<form id="new-session-form" method="post" action="/workspace"' in settings.text

    response = client.post(
        "/workspace",
        data={"ingestion_mode": "whole_file"},
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert response.headers["location"].startswith("/workspace?transcript_id=")
    scribe = client.get(response.headers["location"])
    assert scribe.status_code == 200
    assert 'id="workspace-sidebar"' in scribe.text
    assert '<form id="new-session-form" method="post" action="/workspace"' in scribe.text

    blocked = client.post("/workspace", data={"ingestion_mode": "whole_file"})
    assert blocked.status_code == 409
    assert blocked.url.path == "/workspace"
    assert 'id="workspace-sidebar"' in blocked.text
    assert "Finish or delete the current empty session before creating a new one" in blocked.text
    assert client.post("/transcribe/sessions").status_code == 404


def test_scribe_opens_first_blank_consultation_through_empty_only_post(
    client, db_session, make_team, make_user, make_user_app_preference
):
    team = make_team(name="Empty Scribe")
    user = make_user(email="empty-scribe@example.com", password="Password123", team=team)
    make_user_app_preference(user=user, preferences_json={"preferred_recording_mode": "live_chunked"})
    expired = start_transcript(db_session, user, TranscriptStart(title="Expired consultation"))
    expired.retention_expires_at = utcnow()
    db_session.commit()
    _login(client, user)

    settings = client.get("/workspace/preferences")
    assert 'name="start_if_empty"' not in settings.text
    scribe = client.get(f"/workspace?transcript_id={expired.id}&open_recent=1")
    assert 'name="start_if_empty"' in scribe.text
    assert 'name="ingestion_mode" value="live_chunked"' in scribe.text
    assert db_session.scalars(select(Transcript).where(Transcript.owner_user_id == user.id)).all() == [expired]

    def open_empty_workspace():
        return client.post(
            "/workspace?open_recent=1",
            data={"start_if_empty": "true", "ingestion_mode": "live_chunked"},
            follow_redirects=False,
        )

    opened = open_empty_workspace()
    assert opened.status_code == 303
    active = client.get(opened.headers["location"])
    transcript_id = active.context["active_transcript_id"]
    assert transcript_id and transcript_id != str(expired.id)
    assert opened.headers["location"] == f"/workspace?transcript_id={transcript_id}&open_recent=1"
    assert active.context["active_transcript"].ingestion_mode == TranscriptIngestionMode.live_chunked
    assert 'name="start_if_empty"' not in active.text
    assert open_empty_workspace().headers["location"] == opened.headers["location"]
    assert len(db_session.scalars(select(Transcript).where(Transcript.owner_user_id == user.id)).all()) == 2


def test_transcribe_compatibility_redirect_preserves_only_transcript_id(raw_client):
    transcript_id = "11111111-1111-1111-1111-111111111111"
    response = raw_client.get(
        f"/transcribe?transcript_id={transcript_id}&tab=followups&next=https://evil.example",
        follow_redirects=False,
    )

    assert response.status_code == 307
    assert response.headers["location"] == f"/workspace?transcript_id={transcript_id}"


@pytest.mark.parametrize(
    ("tab", "destination"),
    [
        ("account", "/workspace/account"),
        ("preferences", "/workspace/preferences"),
        ("templates", "/workspace/library/templates"),
        ("quick-actions", "/workspace/library/quick-actions"),
        ("smart-phrases", "/workspace/library/smart-phrases"),
        ("ai-services", "/workspace/team/ai-services"),
        ("team-members", "/workspace/team/members"),
        ("team-management", "/workspace/team/members"),
        ("account-requests", "/workspace/team/account-requests"),
        (None, "/workspace/preferences"),
        ("unknown", "/workspace/preferences"),
    ],
)
def test_settings_compatibility_redirect_uses_closed_tab_map(raw_client, tab, destination):
    query = f"?tab={tab}&next=https://evil.example" if tab else "?next=https://evil.example"
    response = raw_client.get(f"/settings{query}", follow_redirects=False)

    assert response.status_code == 307
    assert response.headers["location"] == destination


def test_settings_compatibility_preserves_only_valid_editor_selection(raw_client):
    template_id = "11111111-1111-1111-1111-111111111111"
    response = raw_client.get(
        f"/settings?tab=templates&scope=team&template_id={template_id}&next=https://evil.example",
        follow_redirects=False,
    )
    invalid = raw_client.get(
        "/settings?tab=templates&scope=team&template_id=../../admin",
        follow_redirects=False,
    )

    assert response.headers["location"] == (
        f"/workspace/library/templates?scope=team&template_id={template_id}"
    )
    assert invalid.headers["location"] == "/workspace/library/templates"


def test_workspace_return_view_helpers_are_closed_and_canonical():
    assert home_return_view_value("workspace") == "workspace"
    assert home_page_route_from_return_view("workspace") == "/workspace/preferences"
    assert home_redirect_url(return_view="workspace", return_tab="templates") == "/workspace/library/templates"
    assert home_redirect_url(return_view="workspace", return_tab="team-management") == "/workspace/team/members"
    assert home_redirect_url(return_view="workspace", return_tab="unknown") == "/workspace/preferences"
