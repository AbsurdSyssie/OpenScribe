"""Live browser coverage for the shared MDT host shell and guest discussion view."""

import os
from pathlib import Path
from uuid import UUID
from uuid import uuid4

import pytest

from app.models import LegalDocumentKind, MDTMeeting, ScribeTermsAcceptance, TeamRole, Transcript
from tests.test_csrf_browser import live_server, playwright_sync
from tests.test_legal_content import _publish
from tests.test_mdt_draft_review import _draft


pytestmark = pytest.mark.real_db_connections


def _sign_in(page, email):
    page.goto("/login")
    page.locator('form[action="/login"] input[name="email"]').fill(email)
    page.locator('form[action="/login"] input[name="password"]').fill("password-1")
    page.get_by_role("button", name="Sign in").click()
    page.wait_for_url("**/workspace?transcript_id=*")


def test_host_and_guest_following_are_independent_in_real_browser(
    live_server, db_session, make_team, make_user
):
    team = make_team(name=f"Synthetic MDT browser {uuid4()}")
    host = make_user(
        email=f"mdt-{uuid4().hex[:12]}@example.test",
        full_name="Dr. Casey Example",
        password="password-1",
        team=team,
        team_role=TeamRole.user,
        mfa_required=False,
        mfa_enabled=False,
    )
    admin = make_user(email=f"mdt-browser-admin-{uuid4()}@example.test", is_system_admin=True)
    terms = _publish(db_session, actor=admin, kind=LegalDocumentKind.terms)
    db_session.add(ScribeTermsAcceptance(user_id=host.id, version_no=terms.version_no))
    db_session.commit()

    with playwright_sync.sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch()
        except playwright_sync.Error as exc:
            pytest.skip(f"Playwright browser unavailable: {exc}")
        try:
            host_context = browser.new_context(base_url=live_server, viewport={"width": 1440, "height": 960})
            host_page = host_context.new_page()
            artifact_dir = os.environ.get("MDT_BROWSER_ARTIFACT_DIR")
            target = Path(artifact_dir) if artifact_dir else None
            if target:
                target.mkdir(parents=True, exist_ok=True)
            _sign_in(host_page, host.email)
            host_page.goto("/mdt")

            sidebar = host_page.locator("#workspace-sidebar")
            assert sidebar.is_visible()
            mdt_link = sidebar.get_by_role("link", name="MDT meetings")
            assert mdt_link.is_visible()
            host_page.locator("[data-sidebar-collapse-toggle]").click()
            assert "workspace-sidebar--collapsed" in (sidebar.get_attribute("class") or "")
            host_page.locator("[data-sidebar-collapse-toggle]").click()
            assert "workspace-sidebar--collapsed" not in (sidebar.get_attribute("class") or "")

            # Exercise the same navigation in a phone sized viewport and return
            # through browser history to the meeting worklist.
            host_page.set_viewport_size({"width": 390, "height": 844})
            drawer_toggle = host_page.locator("[data-workspace-drawer-toggle]")
            drawer_toggle.click()
            assert drawer_toggle.get_attribute("aria-expanded") == "true"
            assert mdt_link.is_visible()
            host_page.locator("[data-drawer-dismiss]").click()
            assert drawer_toggle.get_attribute("aria-expanded") == "false"
            drawer_toggle.click()
            host_page.locator("#workspace-sidebar .workspace-nav__link[data-back-to-scribe]").click()
            host_page.wait_for_url("**/workspace*")
            host_page.go_back()
            host_page.wait_for_url("**/mdt")
            assert host_page.locator("#mdt-host-app").is_visible()
            host_page.set_viewport_size({"width": 1440, "height": 960})
            host_page.get_by_text("No MDT meetings yet. Create one to prepare an agenda.", exact=True).wait_for()

            create_toggle = host_page.locator(".meetings-bar").get_by_role("button", name="New meeting")
            create_toggle.locator("svg.lucide-plus").wait_for()
            create_dialog = host_page.get_by_role("dialog", name="New MDT meeting")
            create_toggle.click()
            assert create_dialog.is_visible()
            assert create_dialog.locator("#meeting-name").evaluate("field => field === document.activeElement")
            host_page.keyboard.press("Escape")
            assert create_dialog.is_hidden()
            assert create_toggle.evaluate("button => button === document.activeElement")

            create_toggle.click()
            create_dialog.locator("#create-meeting").click()
            assert create_dialog.is_visible()
            assert create_dialog.locator("#meeting-name").evaluate("field => field === document.activeElement")
            create_dialog.locator("#cancel-create").click()
            assert create_dialog.is_hidden()

            create_toggle.click()
            create_dialog.locator("#meeting-name").fill("Synthetic browser MDT")
            create_dialog.locator("#meeting-date").fill("2026-12-14")
            create_dialog.locator("#meeting-name").press("Enter")
            host_page.wait_for_url("**/mdt/*/*")
            host_page.locator("#meeting-detail").wait_for(state="visible")
            host_page.locator("#back-to-meetings").click()
            open_meeting = host_page.get_by_role("table").get_by_role("row").filter(has_text="Synthetic browser MDT")
            open_meeting.get_by_role("cell", name="Open", exact=True).wait_for()
            assert host_page.locator("#meeting-count").inner_text() == "1 meeting"
            open_meeting.get_by_role("button", name="Synthetic browser MDT", exact=True).click()
            host_page.locator("#meeting-detail").wait_for(state="visible")

            add_patient = host_page.locator("#add-patient-details > summary")
            assert host_page.locator("#patient-name").is_hidden()
            add_patient.click()
            for index, name in enumerate(
                ("Synthetic Patient One", "Synthetic Patient Two", "Synthetic Patient Three", "Synthetic Patient Four"), 1
            ):
                host_page.locator("#patient-name").fill(name)
                host_page.locator("#hospital-id").fill(f"DEMO-{index:03}")
                host_page.locator("#add-patient").click()
                host_page.locator("#agenda-list").get_by_text(name, exact=True).wait_for()
            add_patient.click()
            assert host_page.locator("#patient-name").is_hidden()
            meeting_id = UUID(host_page.locator("#mdt-host-app").get_attribute("data-meeting-id"))
            transcript_id = db_session.get(MDTMeeting, meeting_id).transcript_id
            stored_expiry = db_session.get(Transcript, transcript_id).retention_expires_at
            patient_ids = host_page.locator("#agenda-list [data-patient-id]").evaluate_all(
                "rows => rows.map(row => row.dataset.patientId)"
            )
            for version, body in ((1, "Synthetic saved draft version one"), (2, "Synthetic saved draft version two")):
                _draft(
                    db_session, host,
                    {"transcript_id": transcript_id, "meeting_id": meeting_id},
                    UUID(patient_ids[0]), version, body,
                )
            db_session.commit()

            host_page.locator("#connect-host").click()
            host_page.get_by_role("button", name="Host control connected").wait_for()
            assert host_page.locator("#discussion-patient-name").inner_text() in {
                "General discussion", "Discussion selection unavailable",
            }
            host_page.locator("#agenda-list").get_by_role("button", name="Discuss Synthetic Patient One").click()
            host_page.locator("#discussion-patient-name").get_by_text("Synthetic Patient One", exact=True).wait_for()
            assert host_page.locator(".host-capture-toolbar").bounding_box()["height"] < 110
            if target:
                dismiss = host_page.get_by_role("button", name="Dismiss", exact=True)
                if dismiss.is_visible():
                    dismiss.click()
                host_page.evaluate("window.scrollTo(0, 0)")
                host_page.screenshot(path=str(target / "mdt-host-desktop.png"), animations="disabled")
                host_page.set_viewport_size({"width": 390, "height": 844})
                assert host_page.evaluate("document.documentElement.scrollWidth === window.innerWidth")
                host_page.screenshot(path=str(target / "mdt-host-mobile.png"), full_page=True, animations="disabled")
                host_page.set_viewport_size({"width": 1440, "height": 960})
            host_page.locator("#agenda-list [data-patient-id]").first.get_by_role("button", name="Drafts").click()
            host_page.locator("#mdt-host-drafts [data-draft-output]").get_by_text(
                "Synthetic saved draft version two", exact=True,
            ).wait_for()
            assert host_page.locator("#host-tab-notes").get_attribute("aria-selected") == "true"
            assert host_page.evaluate("document.documentElement.scrollWidth === window.innerWidth")
            assert host_page.locator("#discussion-patient-name").inner_text() == "Synthetic Patient One"
            if target:
                host_page.screenshot(path=str(target / "mdt-host-notes.png"), full_page=True)
            host_page.locator("#host-tab-people").click()
            host_page.locator("#create-invite").click()
            invitation = host_page.locator("#invite-link")
            invitation.wait_for(state="visible")
            invite_url = invitation.input_value()
            assert invite_url.startswith(live_server + "/mdt/join#")

            guest_context = browser.new_context(viewport={"width": 1440, "height": 960})
            guest_page = guest_context.new_page()
            guest_page.goto(invite_url)
            guest_page.locator("#display-name").fill("Synthetic Guest")
            guest_page.locator("#join-button").click()
            guest_page.locator("#waiting-panel").wait_for(state="visible")

            host_page.locator("#refresh-waiting").click()
            waiting_guest = host_page.locator("#waiting-list").get_by_text("Synthetic Guest")
            waiting_guest.wait_for()
            host_page.locator("#waiting-list").get_by_role("button", name="Admit").click()
            guest_page.locator("#room-panel").wait_for(state="visible")
            guest_page.locator("#discussion-name").get_by_text("Synthetic Patient One", exact=True).wait_for()

            guest_page.locator("#agenda").get_by_role("button", name="View saved note").nth(1).click()
            guest_page.locator("#draft-review-heading").get_by_text("Drafts for Synthetic Patient Two", exact=True).wait_for()
            assert guest_page.locator("#view-mode-label").inner_text() == "VIEWING INDEPENDENTLY"
            host_page.locator("#host-tab-agenda").click()
            host_page.locator("#agenda-list").get_by_role("button", name="Discuss Synthetic Patient Two").click()
            host_page.locator("#discussion-patient-name").get_by_text("Synthetic Patient Two", exact=True).wait_for()
            # The discussion banner follows the host, while the draft pane stays
            # on the guest's independently selected patient until they return.
            assert guest_page.locator("#draft-review-heading").inner_text() == "Drafts for Synthetic Patient Two"
            assert guest_page.locator("#view-mode-label").inner_text() == "VIEWING INDEPENDENTLY"
            host_page.locator("#agenda-list").get_by_role("button", name="Discuss Synthetic Patient One").click()
            host_page.locator("#discussion-patient-name").get_by_text("Synthetic Patient One", exact=True).wait_for()
            guest_page.locator("#return-to-discussion").click()
            guest_page.locator("#discussion-name").get_by_text("Synthetic Patient One", exact=True).wait_for()
            guest_page.locator("#draft-document").get_by_text("Synthetic saved draft version two", exact=True).wait_for()

            if target:
                guest_page.evaluate("window.scrollTo(0, 0)")
                guest_page.screenshot(path=str(target / "mdt-guest-desktop.png"), animations="disabled")
            guest_page.locator("#toggle-agenda").click()
            assert guest_page.locator("#agenda-panel").is_hidden()
            guest_page.set_viewport_size({"width": 390, "height": 844})
            assert guest_page.evaluate("document.documentElement.scrollWidth === window.innerWidth")
            if target:
                guest_page.screenshot(
                    path=str(target / "mdt-guest-mobile-agenda-hidden.png"), full_page=True, animations="disabled"
                )
            guest_page.locator("#toggle-agenda").click()
            assert guest_page.locator("#agenda-panel").is_visible()

            host_page.on("dialog", lambda dialog: dialog.accept())
            host_page.locator("#close-meeting").click()
            host_page.locator("#meeting-state").get_by_text("Closed", exact=True).wait_for()
            assert invitation.is_hidden()
            assert host_page.locator("#create-invite").is_disabled()
            guest_page.locator("#ended-panel").wait_for(state="visible")
            assert guest_page.locator("#discussion-name").inner_text() == "Meeting details unavailable"
            assert guest_page.locator("#agenda .agenda-entry").count() == 0
            assert guest_page.locator("#draft-document").inner_text() == ""

            host_page.locator("#back-to-meetings").click()
            meetings = host_page.get_by_role("table")
            closed_meeting = meetings.get_by_role("row").filter(has_text="Synthetic browser MDT")
            closed_meeting.get_by_role("cell", name="Closed", exact=True).wait_for()
            assert [header.inner_text() for header in meetings.get_by_role("columnheader").all()] == [
                "Meeting", "Date", "Status", "Deletes on", "Actions",
            ]
            assert closed_meeting.locator("time").first.get_attribute("datetime") == "2026-12-14"
            expiry_time = closed_meeting.locator("time").nth(1)
            assert expiry_time.evaluate("node => Date.parse(node.dateTime)") == int(stored_expiry.timestamp() * 1000)
            date_column = meetings.get_by_role("columnheader", name="Date").bounding_box()
            date_cell = closed_meeting.get_by_role("cell").nth(1).bounding_box()
            assert abs(date_column["x"] - date_cell["x"]) < 1
            if target:
                host_page.evaluate("window.scrollTo(0, 0)")
                host_page.screenshot(path=str(target / "mdt-meetings-table.png"), animations="disabled")
                create_toggle.click()
                host_page.screenshot(path=str(target / "mdt-new-meeting-dialog.png"), animations="disabled")
                host_page.keyboard.press("Escape")
            host_page.set_viewport_size({"width": 390, "height": 844})
            assert host_page.evaluate("document.documentElement.scrollWidth === window.innerWidth")
            create_toggle.click()
            assert create_dialog.is_visible()
            assert create_dialog.bounding_box()["width"] <= 390
            host_page.keyboard.press("Escape")
            assert create_dialog.is_hidden()
            closed_meeting.get_by_role("button", name="Synthetic browser MDT", exact=True).focus()
            host_page.keyboard.press("Enter")
            host_page.locator("#meeting-detail").wait_for(state="visible")
            assert host_page.locator("#meeting-state").inner_text() == "Closed"

            host_page.locator("#back-to-meetings").click()
            delete_trigger = closed_meeting.get_by_role("button", name="Delete Synthetic browser MDT", exact=True)
            delete_trigger.locator("svg.lucide-trash-2").wait_for()
            delete_trigger.click()
            delete_dialog = host_page.get_by_role("dialog", name="Delete meeting?")
            assert delete_dialog.is_visible()
            assert delete_dialog.get_by_role("button", name="Cancel").evaluate(
                "button => button === document.activeElement"
            )
            assert "notes" in delete_dialog.inner_text().lower()
            if target:
                host_page.screenshot(path=str(target / "mdt-delete-meeting-dialog.png"), animations="disabled")
            delete_dialog.get_by_role("button", name="Cancel").click()
            assert delete_dialog.is_hidden()
            assert closed_meeting.is_visible()

            delete_trigger.click()
            with host_page.expect_response(
                lambda response: response.request.method == "DELETE"
                and response.url.endswith(f"/api/v1/mdt/meetings/{transcript_id}/{meeting_id}")
            ) as deletion:
                delete_dialog.get_by_role("button", name="Delete", exact=True).click()
            assert deletion.value.status == 204
            assert deletion.value.headers["cache-control"] == "no-store"
            host_page.get_by_text("No MDT meetings yet. Create one to prepare an agenda.", exact=True).wait_for()
            assert delete_dialog.is_hidden()
            assert closed_meeting.count() == 0
        finally:
            browser.close()
