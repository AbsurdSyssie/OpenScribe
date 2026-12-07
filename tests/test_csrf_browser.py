import socket
import threading
from datetime import timedelta
from urllib.parse import urlparse

import pytest
from sqlalchemy import update
from sqlalchemy.orm import sessionmaker

playwright_sync = pytest.importorskip("playwright.sync_api")
expect = playwright_sync.expect

pytestmark = pytest.mark.real_db_connections

from app.db import get_db
from app.main import app
from app.models import (
    GeneratedDocument,
    GeneratedDocumentGeneratorType,
    GeneratedDocumentStatus,
    TeamRole,
    TemplateMode,
    Transcript,
    TranscriptIngestionMode,
    TranscriptStatus,
    TranscriptVersion,
    UserSession,
    utcnow,
)
from app.schemas.transcripts import TranscriptStart
from app.services.redaction import DeidentificationDetectionResult, Span
from app.services.transcripts import start_transcript


@pytest.fixture
def live_server(db_session):
    uvicorn = pytest.importorskip("uvicorn")
    browser_session_factory = sessionmaker(
        bind=db_session.get_bind(),
        autoflush=False,
        autocommit=False,
        future=True,
    )

    def override_get_db():
        request_db = browser_session_factory()
        try:
            yield request_db
        finally:
            request_db.close()

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        host, port = sock.getsockname()

    app.dependency_overrides[get_db] = override_get_db
    original_session_factory = getattr(app.state, "db_session_factory", None)
    app.state.db_session_factory = browser_session_factory

    config = uvicorn.Config(app, host=host, port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        if not thread.is_alive():
            pytest.fail("Browser test server failed to start")
        thread.join(0.01)

    try:
        yield f"http://{host}:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=5)
        app.state.db_session_factory = original_session_factory
        app.dependency_overrides.clear()


def test_browser_transcribe_start_sends_csrf_header(live_server, db_session, make_team, make_user):
    team = make_team(name="Browser CSRF Clinic")
    user = make_user(
        email="browser-csrf@example.com",
        password="password-1",
        team=team,
        team_role=TeamRole.user,
        mfa_required=False,
        mfa_enabled=False,
    )
    start_transcript(
        db_session, user, TranscriptStart(title="Saved consultation", current_draft_text_encrypted="Synthetic text")
    )

    try:
        playwright = playwright_sync.sync_playwright().start()
        browser = playwright.chromium.launch()
    except Exception as exc:
        pytest.skip(f"Playwright browser unavailable: {exc}")

    try:
        context = browser.new_context(base_url=live_server)
        page = context.new_page()
        page.goto("/login")
        page.locator('form[action="/login"] input[name="email"]').fill("browser-csrf@example.com")
        page.locator('form[action="/login"] input[name="password"]').fill("password-1")
        page.get_by_role("button", name="Sign in").click()
        page.wait_for_url("**/workspace")

        page.goto("/transcribe")
        csrf_cookie_before = next(
            (cookie["value"] for cookie in context.cookies() if cookie["name"] == "openscribe_csrf"),
            "",
        )
        with page.expect_request(lambda request: request.method == "POST" and request.url.endswith("/api/v1/transcripts/start")) as request_info:
            page.locator("[data-new-session-button]").click()
        request = request_info.value
        response = request.response()

        assert csrf_cookie_before
        if request.headers.get("x-csrf-token") != csrf_cookie_before:
            pytest.fail("Browser sent a CSRF token different from the pre-request session token")
        assert response is not None
        assert response.status == 201
        page.wait_for_url("**/workspace?transcript_id=*")
        csrf_cookie_after = next(
            (cookie["value"] for cookie in context.cookies() if cookie["name"] == "openscribe_csrf"),
            "",
        )
        if csrf_cookie_after != csrf_cookie_before:
            pytest.fail("Authenticated navigation rotated the per-session CSRF token")
    finally:
        browser.close()
        playwright.stop()


@pytest.mark.parametrize("show_transfer_notice", [False, True], ids=["empty", "transfer-notice"])
def test_browser_opens_blank_consultation_on_entering_empty_scribe(
    live_server, make_user, monkeypatch, show_transfer_notice
):
    user = make_user(email="browser-empty-scribe@example.com", mfa_required=False, mfa_enabled=False)
    user_id = user.id
    notice = {"old_team_name": "Synthetic previous team", "new_team_name": "Synthetic new team", "new_role": "user"}

    def consume_notice(_db, *, owner_user_id):
        nonlocal notice
        if owner_user_id != user_id:
            return None
        consumed, notice = notice, None
        return consumed

    if show_transfer_notice:
        monkeypatch.setattr("app.web.workspace.consume_team_transfer_notice", consume_notice)

    with playwright_sync.sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch()
        except playwright_sync.Error as exc:
            pytest.skip(f"Playwright browser unavailable: {exc}")

        try:
            page = browser.new_page(base_url=live_server)
            if show_transfer_notice:
                page.clock.install()
            page.goto("/login")
            page.locator('form[action="/login"] input[name="email"]').fill(user.email)
            page.locator('form[action="/login"] input[name="password"]').fill("password-1")
            sign_in = page.get_by_role("button", name="Sign in")

            def is_startup_request(request):
                return request.method == "POST" and request.url.endswith("/workspace")

            startup_requests = []

            def track_startup(request):
                if is_startup_request(request):
                    startup_requests.append(request)

            page.on("request", track_startup)
            if show_transfer_notice:
                sign_in.click()
                page.wait_for_url("**/workspace")
                dialog = page.get_by_role("dialog", name="Your team has changed")
                expect(dialog).to_be_visible()
                page.clock.run_for(1_000)
                assert startup_requests == []
                with page.expect_response(lambda response: is_startup_request(response.request)) as startup:
                    dialog.get_by_role("button", name="Continue to workspace").click()
            else:
                with page.expect_response(lambda response: is_startup_request(response.request)) as startup:
                    sign_in.click()
            assert startup.value.status == 303
            page.wait_for_url("**/workspace?transcript_id=*")
            expect(page.locator("[data-transcript-title-input]")).to_have_value("Untitled session")
            active_transcript_id = page.locator("body").get_attribute("data-active-transcript-id")

            page.goto("/workspace/preferences")
            page.goto("/workspace")
            expect(page.locator("body")).to_have_attribute("data-active-transcript-id", active_transcript_id)
            expect(page.locator('[name="start_if_empty"]')).to_have_count(0)
            assert len(startup_requests) == 1
        finally:
            browser.close()


@pytest.mark.parametrize("trigger", ["tab_focus", "workspace_action"])
def test_browser_returns_to_login_after_session_expires(live_server, db_session, make_user, trigger):
    user = make_user(
        email="browser-expiry@example.com",
        password="password-1",
        mfa_required=False,
        mfa_enabled=False,
    )

    with playwright_sync.sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch()
        except playwright_sync.Error as exc:
            pytest.skip(f"Playwright browser unavailable: {exc}")

        try:
            page = browser.new_page(base_url=live_server)
            page.goto("/login")
            page.locator('form[action="/login"] input[name="email"]').fill(user.email)
            page.locator('form[action="/login"] input[name="password"]').fill("password-1")
            page.get_by_role("button", name="Sign in").click()
            page.wait_for_url("**/workspace?transcript_id=*")
            workspace_url = page.url

            if trigger == "tab_focus":
                with page.expect_response("**/api/v1/auth/me") as session_check:
                    page.evaluate("window.dispatchEvent(new Event('focus'))")
                assert session_check.value.status == 200
            else:
                assert page.evaluate("async () => (await fetch('/api/v1/users')).status") == 403
                page.route(
                    "**/api/v1/app-preferences",
                    lambda route: route.fulfill(status=401, json={"error": {"code": "unauthorized"}}),
                )
                with page.expect_response("**/api/v1/auth/me") as session_check:
                    status_code = page.evaluate("async () => (await fetch('/api/v1/app-preferences')).status")
                assert status_code == 401
                assert session_check.value.status == 200
            assert page.url == workspace_url

            db_session.execute(
                update(UserSession)
                .where(UserSession.user_id == user.id)
                .values(expires_at=utcnow() - timedelta(seconds=1))
            )
            db_session.commit()

            if trigger == "tab_focus":
                page.evaluate("window.dispatchEvent(new Event('focus'))")
            else:
                with page.expect_response("**/api/v1/transcripts/start") as action_response:
                    page.locator("[data-new-session-button]").click()
                assert action_response.value.status == 401

            page.wait_for_url(f"{live_server}/login")
            expect(page.get_by_role("button", name="Sign in")).to_be_visible()
        finally:
            browser.close()


def test_first_save_moves_open_consultation_in_sidebar(live_server, db_session, make_user):
    owner = make_user(
        email="browser-sidebar-date@example.com",
        password="password-1",
        mfa_required=False,
        mfa_enabled=False,
    )
    newer = start_transcript(
        db_session, owner, TranscriptStart(title="Already saved", current_draft_text_encrypted="Synthetic transcript.")
    )
    selected = start_transcript(db_session, owner, TranscriptStart(title="First save pending"))
    newer.created_at = newer.first_content_at = utcnow() - timedelta(days=1)
    selected.created_at = utcnow() - timedelta(days=2)
    db_session.commit()

    with playwright_sync.sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch()
        except playwright_sync.Error as exc:
            pytest.skip(f"Playwright browser unavailable: {exc}")

        try:
            page = browser.new_page(base_url=live_server, timezone_id="UTC")
            page.goto("/login")
            page.locator('form[action="/login"] input[name="email"]').fill(owner.email)
            page.locator('form[action="/login"] input[name="password"]').fill("password-1")
            page.get_by_role("button", name="Sign in").click()
            page.wait_for_url("**/workspace")
            page.goto(f"/workspace?transcript_id={selected.id}&open_recent=1")

            panel = page.locator("[data-session-panel]")
            expect(panel).to_have_attribute("aria-hidden", "false")
            rows = panel.locator(".session-item")
            expect(rows.locator(".session-title")).to_have_text(["Already saved", "First save pending"])
            for row in rows.all():
                row.locator("[data-session-select]").check()
            active = panel.locator(".session-item.active")
            expect(active.locator(".session-title")).to_have_text("First save pending")
            workspace_url = page.url

            saved_status = page.evaluate(
                """async (id) => {
                    const response = await window.OpenScribeCSRF.fetch(`/api/v1/transcripts/${id}/working-note`, {
                        method: 'PATCH',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ mode: 'freeform', freeform_text: 'Synthetic first Working note.' }),
                    });
                    return response.status;
                }""",
                str(selected.id),
            )
            assert saved_status == 200
            db_session.refresh(selected)
            assert selected.first_content_at is not None
            # A direct API save reaches this idle tab through the five-second stream refresh.
            expect(rows.locator(".session-title")).to_have_text(
                ["First save pending", "Already saved"], timeout=12_000
            )
            expect(active.locator(".session-title")).to_have_text("First save pending")
            expect(panel.locator("[data-session-select]:checked")).to_have_count(2)
            expect(active.locator("[data-session-created-at]")).to_have_text(selected.first_content_at.strftime("%H:%M"))
            expect(panel.locator(".session-date-divider").first).to_have_text(selected.first_content_at.strftime("%d/%m/%Y"))
            assert page.url == workspace_url
        finally:
            browser.close()


def test_first_scribe_visit_opens_editable_fictional_example(live_server, db_session, make_team, make_user):
    """The pending first-use flow opens the saved example through the real browser client."""
    team = make_team(name="Browser Example Clinic")
    user = make_user(
        email="browser-example@example.com",
        password="password-1",
        team=team,
        team_role=TeamRole.user,
        mfa_required=False,
        mfa_enabled=False,
    )
    user.example_consultation_pending = True
    db_session.commit()

    try:
        playwright = playwright_sync.sync_playwright().start()
        browser = playwright.chromium.launch()
    except Exception as exc:
        pytest.skip(f"Playwright browser unavailable: {exc}")

    try:
        context = browser.new_context(base_url=live_server)
        page = context.new_page()
        page_errors = []
        example_requests = []
        session_start_requests = []
        page.on("pageerror", lambda error: page_errors.append(str(error)))

        def track_request(request):
            if request.method != "POST":
                return
            if request.url.endswith("/api/v1/transcribe/example-consultation"):
                example_requests.append(request)
            elif request.url.endswith(("/api/v1/transcripts/start", "/workspace")):
                session_start_requests.append(request)

        page.on("request", track_request)
        page.goto("/login")
        page.locator('form[action="/login"] input[name="email"]').fill(user.email)
        page.locator('form[action="/login"] input[name="password"]').fill("password-1")
        page.get_by_role("button", name="Sign in").click()
        page.locator("[data-example-consultation-banner]").wait_for(state="visible")
        page.wait_for_url("**/workspace?transcript_id=*")
        assert len(example_requests) == 1
        example_response = example_requests[0].response()
        assert example_response is not None and example_response.status == 200

        title = page.locator("[data-session-title-display]")
        expect(title).to_have_text("Example consultation")
        example_url = page.url
        assert "This is a fictional example." in page.locator("[data-example-consultation-banner]").inner_text()
        assert page.locator("[data-generated-structured-section]").count() > 0

        working_note = page.locator('[data-document-id^="working:"][data-document-kind="note"]')
        working_note.click()
        working_note_line = page.locator("[data-structured-line-input]").first
        expect(working_note_line).to_be_visible()
        assert "Dry cough" in working_note_line.input_value()

        page.get_by_role("tab", name="Follow Ups").click()
        followup = page.locator("[data-latest-followup-output] textarea")
        expect(followup).to_be_visible()
        assert "cough can continue" in followup.input_value()

        page.get_by_role("tab", name="Clinical Note").click()
        dictation_preview = page.locator("[data-dictation-compact-body]")
        assert "Working plan" in dictation_preview.inner_text()
        page.locator("[data-dictation-cta]").click()
        dictation_editor = page.locator("[data-dictation-combined-input]")
        expect(dictation_editor).to_be_visible()
        assert "Working plan" in dictation_editor.input_value()
        dictation_editor.fill(dictation_editor.input_value() + " Example edit.")
        assert page.url == example_url
        assert len(example_requests) == 1
        assert session_start_requests == []
        assert page_errors == []
    finally:
        browser.close()
        playwright.stop()


def test_followup_context_accepts_typed_input_when_generation_is_available(
    client,
    live_server,
    make_team,
    make_user,
    make_llm_config,
    make_llm_selection,
):
    """The steering field must remain a usable text control, not just look enabled."""
    team = make_team(name="Browser Follow-up Context Clinic")
    admin = make_user(
        email="browser-followup-context-admin@example.com",
        password="password-1",
        is_system_admin=True,
        mfa_required=False,
        mfa_enabled=False,
    )
    leader = make_user(
        email="browser-followup-context-leader@example.com",
        password="password-2",
        team=team,
        team_role=TeamRole.leader,
        mfa_required=False,
        mfa_enabled=False,
    )
    member = make_user(
        email="browser-followup-context-member@example.com",
        password="password-3",
        team=team,
        team_role=TeamRole.user,
        mfa_required=False,
        mfa_enabled=False,
    )
    config = make_llm_config(
        team=team,
        actor=admin,
        label="Browser Follow-up LLM",
        model_name="gpt-4o-mini",
        available_models_json=["gpt-4o-mini"],
    )
    make_llm_selection(config=config, actor=leader, model_name_override="gpt-4o-mini")

    client.post(
        "/login",
        data={"email": member.email, "password": "password-3"},
        follow_redirects=False,
    )
    transcript_response = client.post(
        "/api/v1/transcripts/start",
        json={
            "title": "Browser follow-up context",
            "ingestion_mode": "whole_file",
            "current_draft_text_encrypted": "",
        },
    )
    assert transcript_response.status_code == 201
    transcript_id = transcript_response.json()["id"]
    working_note_response = client.patch(
        f"/api/v1/transcripts/{transcript_id}/working-note",
        json={"mode": "freeform", "freeform_text": "Synthetic working note."},
    )
    assert working_note_response.status_code == 200

    try:
        playwright = playwright_sync.sync_playwright().start()
        browser = playwright.chromium.launch()
    except Exception as exc:
        pytest.skip(f"Playwright browser unavailable: {exc}")

    try:
        context = browser.new_context(base_url=live_server)
        page = context.new_page()
        page.goto("/login")
        page.locator('form[action="/login"] input[name="email"]').fill(member.email)
        page.locator('form[action="/login"] input[name="password"]').fill("password-3")
        page.get_by_role("button", name="Sign in").click()
        page.wait_for_url("**/workspace")

        page.goto(f"/transcribe?transcript_id={transcript_id}")
        page.get_by_role("tab", name="Follow Ups").click()
        steering = page.locator("[data-quick-action-context-input]")

        assert steering.is_enabled()
        steering.click()
        assert steering.evaluate("element => document.activeElement === element")
        page.keyboard.type("Use a concise tone.")
        assert steering.input_value() == "Use a concise tone."
    finally:
        browser.close()
        playwright.stop()


def test_followup_history_menu_paints_above_the_workspace(
    live_server,
    db_session,
    make_team,
    make_user,
):
    """Verify the history menu and saved-request editor in the rendered workspace."""
    team = make_team(name="Browser Follow-up History Menu Clinic")
    member = make_user(
        email="browser-followup-history-menu@example.com",
        password="password-1",
        team=team,
        team_role=TeamRole.user,
        mfa_required=False,
        mfa_enabled=False,
    )
    transcript = Transcript(
        owner_user_id=member.id,
        team_id=team.id,
        title="Browser follow-up history menu",
        current_draft_text_encrypted="Synthetic transcript.",
        ingestion_mode=TranscriptIngestionMode.whole_file,
        status=TranscriptStatus.ready,
        retention_days_applied=30,
        retention_expires_at=utcnow() + timedelta(days=30),
    )
    db_session.add(transcript)
    db_session.flush()
    transcript_version = TranscriptVersion(
        transcript_id=transcript.id,
        version_no=1,
        text_encrypted=transcript.current_draft_text_encrypted,
    )
    db_session.add(transcript_version)
    db_session.flush()
    followup_document = GeneratedDocument(
        owner_user_id=member.id,
        team_id=team.id,
        transcript_id=transcript.id,
        transcript_version_id=transcript_version.id,
        generator_type=GeneratedDocumentGeneratorType.followup,
        source_template_name="Follow-up",
        status=GeneratedDocumentStatus.ready,
        title="Custom follow-up",
        document_mode=TemplateMode.freeform,
        follow_up_prompt_text="Write a short message.\nInclude the next appointment.",
        original_output_text_encrypted="Synthetic follow-up.",
        edited_output_text_encrypted="Synthetic follow-up.",
        retention_expires_at=transcript.retention_expires_at,
    )
    db_session.add(followup_document)
    db_session.commit()

    try:
        playwright = playwright_sync.sync_playwright().start()
        browser = playwright.chromium.launch()
    except Exception as exc:
        pytest.skip(f"Playwright browser unavailable: {exc}")

    try:
        context = browser.new_context(base_url=live_server, viewport={"width": 1440, "height": 900})
        page = context.new_page()
        page.goto("/login")
        page.locator('form[action="/login"] input[name="email"]').fill(member.email)
        page.locator('form[action="/login"] input[name="password"]').fill("password-1")
        page.get_by_role("button", name="Sign in").click()
        page.wait_for_url("**/workspace")

        page.add_init_script(
            f"""
            (() => {{
              const originalFetch = window.fetch.bind(window);
              let releaseWorkspaceRefresh;
              const workspaceGate = new Promise((resolve) => {{ releaseWorkspaceRefresh = resolve; }});
              window.__releaseWorkspaceRefresh = () => releaseWorkspaceRefresh();
              document.addEventListener('transcribe:followup-history-rendered', () => {{
                if (document.documentElement.dataset.workspaceRefreshComplete === 'true') {{
                  document.documentElement.dataset.workspaceRefreshRendered = 'true';
                }}
              }});
              window.fetch = async (input, init) => {{
                const url = typeof input === 'string' ? input : input.url;
                if (!window.__workspaceRefreshHeld
                  && url.includes('/api/v1/transcribe/workspace')
                  && url.includes('transcript_id={transcript.id}')) {{
                  window.__workspaceRefreshHeld = true;
                  document.documentElement.dataset.workspaceRefreshHeld = 'true';
                  await workspaceGate;
                  const response = await originalFetch(input, init);
                  document.documentElement.dataset.workspaceRefreshComplete = 'true';
                  return response;
                }}
                return originalFetch(input, init);
              }};
            }})();
            """
        )
        page.goto(f"/transcribe?transcript_id={transcript.id}&tab=followups")
        page.locator('html[data-workspace-refresh-held="true"]').wait_for()
        page.get_by_role("tab", name="Follow Ups").click()

        menu_trigger = page.locator("[data-followup-history-menu] > summary")
        menu_trigger.click()
        menu = page.locator('[data-followup-history-menu][open] > [role="menu"]')
        expect(menu).to_be_visible()
        followup_document.updated_at = utcnow() + timedelta(seconds=1)
        db_session.commit()
        page.evaluate("window.__releaseWorkspaceRefresh()")
        page.locator('html[data-workspace-refresh-rendered="true"]').wait_for()
        expect(menu).to_be_visible()
        expect(menu_trigger).to_be_focused()

        # Checking the viewport alone misses stacking-context bugs: a hidden menu
        # can retain a valid layout box. Hit testing its centre proves it paints
        # above the output pane and receives pointer interaction.
        menu_box = menu.bounding_box()
        assert menu_box is not None
        assert menu_box["width"] > 0
        assert menu_box["height"] > 0
        assert menu_box["x"] >= 0
        assert menu_box["y"] >= 0
        assert menu_box["x"] + menu_box["width"] <= page.viewport_size["width"]
        assert menu_box["y"] + menu_box["height"] <= page.viewport_size["height"]
        assert menu.evaluate(
            """
            (element) => {
              const rect = element.getBoundingClientRect();
              const topmost = document.elementFromPoint(
                rect.left + (rect.width / 2),
                rect.top + (rect.height / 2),
              );
              return topmost === element || element.contains(topmost);
            }
            """
        )

        # Retain the menu's keyboard and screen-reader semantics as part of the
        # same regression contract.
        expect(menu).to_have_attribute("role", "menu")
        expect(menu.locator('[data-followup-copy]')).to_have_attribute("role", "menuitem")
        menu_edit = menu.get_by_role("menuitem", name="Edit instructions")
        expect(menu_edit).to_be_visible()
        expect(menu.locator('[data-followup-delete]')).to_have_attribute("role", "menuitem")
        page.keyboard.press("Escape")
        expect(menu_trigger).to_be_focused()
        expect(menu).to_be_hidden()

        page.locator("[data-browser-storage-dismiss]").click()
        output = page.get_by_role("region", name="Generated follow-up")
        instructions = page.get_by_text("Follow-up instructions", exact=True)
        expect(instructions).to_be_visible()
        output_box = output.bounding_box()
        instructions_box = instructions.bounding_box()
        assert output_box is not None and instructions_box is not None
        assert 0 <= instructions_box["y"] - (output_box["y"] + output_box["height"]) <= 32
        assert output_box["height"] < 200
        expect(page.get_by_text("Include the next appointment.", exact=False)).to_be_hidden()
        instructions.click()
        expect(page.get_by_text("Include the next appointment.", exact=False)).to_be_visible()

        page.locator("[data-followup-history-menu] > summary").click()
        menu_edit.click()
        request = page.locator("[data-followup-request-input]")
        expect(request).to_have_value("Write a short message.\nInclude the next appointment.")
        expect(request).to_be_focused()
        expect(instructions).to_be_hidden()
        page.get_by_role("button", name="Cancel edit").click()

        page.set_viewport_size({"width": 390, "height": 844})
        page.locator('[data-mobile-destination="followups"]').click()
        header = page.locator(".followup-output-actions-v2")
        edit_request = header.get_by_role("button", name="Edit instructions")
        edit_request.click()
        expect(request).to_have_value("Write a short message.\nInclude the next appointment.")
        expect(request).to_be_focused()
        request.fill("Rewrite the message as two sentences.")
        generate = header.get_by_role("button", name="Generate", exact=True)
        expect(generate).to_be_enabled()
        page.get_by_role("button", name="Cancel edit").click()
        expect(request).to_be_hidden()
        expect(edit_request).to_be_focused()

        edit_request.click()
        expect(request).to_have_value("Write a short message.\nInclude the next appointment.")
        request.fill("Rewrite the message as two sentences.")
        regenerate_path = f"/api/v1/generated-documents/{followup_document.id}/regenerate"
        page.route(f"**{regenerate_path}", lambda route: route.fulfill(status=409))
        with page.expect_request(f"**{regenerate_path}") as regenerated:
            generate.click()
        assert regenerated.value.post_data_json == {
            "follow_up_prompt_text": "Rewrite the message as two sentences.",
            "steering_text": None,
        }
        expect(generate).to_be_enabled()
        expect(request).to_have_value("Rewrite the message as two sentences.")
    finally:
        browser.close()
        playwright.stop()


def test_workspace_styles_apply_under_strict_style_attribute_csp(live_server, make_team, make_user):
    team = make_team(name="Browser CSP Clinic")
    make_user(
        email="browser-csp@example.com",
        password="password-1",
        team=team,
        team_role=TeamRole.user,
        mfa_required=False,
        mfa_enabled=False,
    )

    try:
        playwright = playwright_sync.sync_playwright().start()
        browser = playwright.chromium.launch()
    except Exception as exc:
        pytest.skip(f"Playwright browser unavailable: {exc}")

    try:
        context = browser.new_context(base_url=live_server)
        page = context.new_page()
        csp_errors = []
        page.on(
            "console",
            lambda message: csp_errors.append(message.text)
            if "content security policy" in message.text.lower()
            else None,
        )

        page.goto("/login")
        page.locator('form[action="/login"] input[name="email"]').fill("browser-csp@example.com")
        page.locator('form[action="/login"] input[name="password"]').fill("password-1")
        page.get_by_role("button", name="Sign in").click()
        page.wait_for_url("**/workspace?transcript_id=*")

        response = page.goto("/workspace")
        assert response is not None
        assert "style-src-attr 'none'" in response.headers["content-security-policy"]
        assert page.locator("[data-workspace-scribe-main]").evaluate(
            "element => getComputedStyle(element).display"
        ) == "flex"
        assert csp_errors == []
    finally:
        browser.close()
        playwright.stop()


def test_dynamic_cssom_mutations_work_under_strict_style_attribute_csp(live_server, make_team, make_user):
    team = make_team(name="Browser Dynamic CSP Clinic")
    make_user(
        email="browser-dynamic-csp@example.com",
        password="password-1",
        team=team,
        team_role=TeamRole.user,
        mfa_required=False,
        mfa_enabled=False,
    )
    make_user(
        email="browser-dynamic-csp-admin@example.com",
        password="password-2",
        is_system_admin=True,
        mfa_required=False,
        mfa_enabled=False,
    )

    try:
        playwright = playwright_sync.sync_playwright().start()
        browser = playwright.chromium.launch()
    except Exception as exc:
        pytest.skip(f"Playwright browser unavailable: {exc}")

    try:
        context = browser.new_context(base_url=live_server)
        page = context.new_page()
        csp_errors = []
        page.on(
            "console",
            lambda message: csp_errors.append(message.text)
            if "content security policy" in message.text.lower()
            else None,
        )

        page.goto("/login")
        page.locator('form[action="/login"] input[name="email"]').fill("browser-dynamic-csp@example.com")
        page.locator('form[action="/login"] input[name="password"]').fill("password-1")
        page.get_by_role("button", name="Sign in").click()
        page.wait_for_url("**/workspace?transcript_id=*")
        transcribe_response = page.goto("/transcribe")

        assert transcribe_response is not None
        assert "style-src-attr 'none'" in transcribe_response.headers["content-security-policy"]
        transcribe_styles = page.evaluate(
            """
            () => {
              const shell = document.querySelector('[data-workspace-endpoint]');
              const menu = document.createElement('div');
              const textarea = document.querySelector('[data-structured-line-input], [data-freeform-note-input]') || document.createElement('textarea');
              const visualizer = document.querySelector('[data-mic-visualizer]');
              const bar = document.createElement('span');
              const highlight = document.querySelector('[data-tour-highlight]');
              if (!textarea.isConnected) document.body.appendChild(textarea);
              menu.className = 'smart-phrase-menu';
              document.body.appendChild(menu);

              shell.style.setProperty('--split-ratio', '61');
              document.body.style.cursor = 'col-resize';
              document.body.style.userSelect = 'none';
              menu.style.left = '23px';
              menu.style.top = '31px';
              menu.style.width = '260px';
              textarea.style.height = 'auto';
              textarea.style.height = `${Math.max(textarea.scrollHeight, 22)}px`;
              bar.className = 'mic-visualizer__bar';
              bar.style.setProperty('--level', '0.72');
              visualizer.appendChild(bar);
              highlight.style.top = '11px';
              highlight.style.left = '13px';
              highlight.style.width = '150px';
              highlight.style.height = '44px';

              return {
                splitRatio: getComputedStyle(shell).getPropertyValue('--split-ratio').trim(),
                bodyCursor: getComputedStyle(document.body).cursor,
                bodyUserSelect: getComputedStyle(document.body).userSelect,
                menuLeft: getComputedStyle(menu).left,
                menuTop: getComputedStyle(menu).top,
                menuWidth: getComputedStyle(menu).width,
                textareaHeight: getComputedStyle(textarea).height,
                visualizerLevel: getComputedStyle(bar).getPropertyValue('--level').trim(),
                highlightTop: getComputedStyle(highlight).top,
                highlightLeft: getComputedStyle(highlight).left,
                highlightWidth: getComputedStyle(highlight).width,
                highlightHeight: getComputedStyle(highlight).height,
              };
            }
            """
        )

        assert transcribe_styles["splitRatio"] == "61"
        assert transcribe_styles["bodyCursor"] == "col-resize"
        assert transcribe_styles["bodyUserSelect"] == "none"
        assert transcribe_styles["menuLeft"] == "23px"
        assert transcribe_styles["menuTop"] == "31px"
        assert transcribe_styles["menuWidth"] == "260px"
        assert transcribe_styles["textareaHeight"].endswith("px")
        assert transcribe_styles["visualizerLevel"] == "0.72"
        assert transcribe_styles["highlightTop"] == "11px"
        assert transcribe_styles["highlightLeft"] == "13px"
        assert transcribe_styles["highlightWidth"] == "150px"
        assert transcribe_styles["highlightHeight"] == "44px"

        context.clear_cookies()
        page.goto("/login")
        page.locator('form[action="/login"] input[name="email"]').fill("browser-dynamic-csp-admin@example.com")
        page.locator('form[action="/login"] input[name="password"]').fill("password-2")
        page.get_by_role("button", name="Sign in").click()
        # System-admin login canonically lands on /admin, then the default
        # admin tab redirects to /admin/usage. Accept either route while
        # asserting the subsequent request reaches an authorized page.
        page.wait_for_url(lambda url: urlparse(url).path in {"/admin", "/admin/usage"})
        admin_response = page.goto("/admin")
        assert admin_response is not None
        assert admin_response.status == 200
        assert "style-src-attr 'none'" in admin_response.headers["content-security-policy"]
        admin_chart_width = page.evaluate(
            """
            () => {
              const bar = document.querySelector('[data-style-width-pct]') || document.createElement('div');
              if (!bar.isConnected) document.body.appendChild(bar);
              bar.style.width = '37%';
              return getComputedStyle(bar).width;
            }
            """
        )

        assert admin_chart_width != "0px"
        assert csp_errors == []
    finally:
        browser.close()
        playwright.stop()


def test_browser_pastes_first_transcript_and_saves_edits_on_blur(
    live_server, make_team, make_user, monkeypatch
):
    def detect_synthetic_name(_db, *, provider, text, **_kwargs):
        name = "Sample Person"
        start = text.index(name)
        return DeidentificationDetectionResult(
            spans=[Span(start, start + len(name), "PERSON", 0.99)],
            api_provider=provider.label,
        )

    monkeypatch.setattr("app.services.redaction._detect_phi", detect_synthetic_name)
    team = make_team(name="Typed Transcript Clinic")
    make_user(
        email="typed-transcript@example.com",
        password="password-1",
        team=team,
        team_role=TeamRole.user,
        mfa_required=False,
        mfa_enabled=False,
    )
    with playwright_sync.sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch()
        except playwright_sync.Error as exc:
            pytest.skip(f"Playwright browser unavailable: {exc}")
        try:
            context = browser.new_context(
                base_url=live_server, permissions=["clipboard-read", "clipboard-write"]
            )
            page = context.new_page()

            # Exercise first-input recovery when automatic startup has not opened a consultation.
            def leave_workspace_empty(route):
                if route.request.method == "POST":
                    route.fulfill(status=204)
                else:
                    route.continue_()

            page.route("**/workspace", leave_workspace_empty)
            page.goto("/login")
            page.locator('form[action="/login"] input[name="email"]').fill("typed-transcript@example.com")
            page.locator('form[action="/login"] input[name="password"]').fill("password-1")
            with page.expect_response(
                lambda response: response.request.method == "POST" and response.url.endswith("/workspace")
            ):
                page.get_by_role("button", name="Sign in").click()
            page.wait_for_url("**/workspace")
            transcript_tab = page.get_by_role("tab", name="Transcript")
            transcript_tab.click()

            field = page.get_by_role("textbox", name="Transcript", exact=True, include_hidden=True)
            prompt = page.get_by_text("Start a recording or type here", exact=True)
            expect(prompt).to_be_visible()
            field.focus()
            expect(prompt).to_be_hidden()
            field.fill("  ")
            transcript_tab.focus()
            expect(prompt).to_be_visible()
            assert "transcript_id=" not in page.url

            original = "Synthetic consultation with Sample Person.\nDiscussed the knee."
            page.evaluate("(text) => navigator.clipboard.writeText(text)", original)
            field.focus()
            page.keyboard.press("Control+a")
            page.keyboard.press("Control+v")
            expect(field).to_have_value(original)
            with page.expect_response(lambda response: response.request.method == "PATCH" and response.url.endswith("/draft")) as initial_draft, page.expect_response(
                lambda response: response.request.method == "POST"
                and response.url.endswith("/api/v1/transcripts/start")
            ) as first_save:
                transcript_tab.focus()
            assert first_save.value.status == 201
            assert "current_draft_text_encrypted" not in first_save.value.request.post_data_json
            assert initial_draft.value.ok
            assert initial_draft.value.request.post_data_json["text"] == original
            assert initial_draft.value.request.post_data_json["expected_revision"] == 0
            page.wait_for_url("**/workspace?transcript_id=*")
            expect(field).to_be_editable()
            expect(field).to_have_value(original)
            assert page.locator("[data-active-draft] + [data-turn-save-status]").count() == 1

            with page.expect_response(
                lambda response: response.request.method == "POST" and response.url.endswith("/redaction-preview"),
                timeout=20_000,
            ) as preview:
                expect(page.locator("[data-pii-status]")).to_have_text("Redaction check complete.", timeout=20_000)
            assert preview.value.ok
            assert preview.value.request.post_data_json == {"expected_revision": 1}
            entity_value = page.locator("[data-pii-table-wrap] .pii-value")
            expect(entity_value).to_have_text("Sample Person")

            page.get_by_role("button", name="Hide PII", exact=True).click()
            expect(field).to_be_hidden()
            assert field.input_value() == ""
            assert "Sample Person" not in page.locator("[data-active-draft]").inner_html()
            assert "Sample Person" not in page.locator("[data-pii-table-wrap]").inner_html()
            page.get_by_role("button", name="Show PII", exact=True).click()
            expect(field).to_have_value(original)

            copy_button = page.get_by_role("button", name="Copy redacted transcript", exact=True)
            with page.expect_response(
                lambda response: "/copy-redacted?expected_revision=1" in response.url
            ) as redacted_copy:
                copy_button.click()
            assert redacted_copy.value.ok
            assert "Sample Person" not in redacted_copy.value.json()["text"]

            revised = original + "\nPlan reviewed."
            field.fill(revised)
            expect(entity_value).to_have_count(0)
            copy_button.dispatch_event("click")
            expect(page.locator(".toast__message").filter(
                has_text="Wait for the transcript to save and the redaction check to finish before copying.",
            )).to_be_visible()
            with page.expect_response(
                lambda response: response.request.method == "PATCH" and response.url.endswith("/draft")
            ) as second_save:
                transcript_tab.focus()
            assert second_save.value.ok
            assert second_save.value.request.post_data_json["expected_revision"] == 1
            expect(page.get_by_text("Transcript saved", exact=True)).to_be_visible()

            page.reload()
            transcript_tab.click()
            expect(field).to_have_value(revised)
            expect(prompt).to_be_hidden()
        finally:
            browser.close()
