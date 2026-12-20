"""Live browser coverage for the shared MDT host shell and guest discussion view."""

import os
from pathlib import Path
from uuid import UUID
from uuid import uuid4

import pytest

from app.models import (
    AttemptOutcome, GeneratedDocument, GeneratedDocumentStatus, LegalDocumentKind,
    MDTMeeting, ScribeTermsAcceptance, TeamRole, Transcript, utcnow,
)
from app.models_mdt_control import MDTControlState
from app.services.mdt_assignments import reassign_mdt_text_range
from app.services.mdt_results import persist_mdt_transcription_result
from app.services.mdt_snapshots import create_mdt_patient_source_snapshot
from app.services.quotas import settle_provider_attempt_audio
from app.services.templates import set_generated_document_text
from tests.test_csrf_browser import live_server, playwright_sync
from tests.test_legal_content import _publish
from tests.test_mdt_results import _accepted_receipt, _persist_args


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
            assert host_page.locator("#meeting-state").inner_text() == "Preparing"

            # The host guide is disclosure content. Opening and dismissing it
            # must not change the selected meeting or its agenda.
            host_guide_trigger = host_page.locator(".meeting-summary").get_by_role("button", name="Guide")
            host_guide = host_page.get_by_role("dialog", name="Host an MDT meeting")
            host_guide_trigger.click()
            assert host_guide.is_visible()
            assert host_guide.get_by_role("heading", name="Host an MDT meeting").is_visible()
            assert host_page.locator("#meeting-heading").inner_text() == "Synthetic browser MDT"
            host_page.keyboard.press("Escape")
            assert host_guide.is_hidden()
            assert host_guide_trigger.evaluate("button => button === document.activeElement")
            assert host_page.locator("#meeting-heading").inner_text() == "Synthetic browser MDT"

            add_patient = host_page.get_by_role("button", name="Add patient", exact=True)
            assert host_page.locator("#patient-name").is_hidden()
            add_patient.click()
            form = host_page.locator("#agenda-list #patient-form")
            assert form.is_visible()
            assert host_page.locator("#patient-name").evaluate("field => field === document.activeElement")
            host_page.locator("#hospital-id").fill("Discard me")
            host_page.keyboard.press("Escape")
            assert form.is_hidden()
            assert host_page.locator("#agenda-empty").is_visible()
            for index, name in enumerate(
                ("Synthetic Patient One", "Synthetic Patient Two", "Synthetic Patient Three", "Synthetic Patient Four"), 1
            ):
                add_patient.click()
                assert host_page.locator("#hospital-id").input_value() == ""
                host_page.locator("#patient-name").fill(name)
                host_page.locator("#hospital-id").fill(f"DEMO-{index:03}")
                host_page.locator("#add-patient").click()
                host_page.locator("#agenda-list").get_by_text(name, exact=True).wait_for()
            add_patient.click()
            if target:
                form.locator("#patient-name").focus()
                host_page.locator("#host-panel-agenda").screenshot(path=str(target / "agenda.png"))
                host_page.set_viewport_size({"width": 390, "height": 844})
                assert host_page.evaluate("document.documentElement.scrollWidth === window.innerWidth")
                host_page.locator("#patient-row").screenshot(path=str(target / "agenda-mobile.png"), animations="disabled")
                host_page.set_viewport_size({"width": 1440, "height": 960})
            form.locator("#patient-name").press("Enter")
            unnamed = host_page.locator("#agenda-list [data-patient-id]").filter(has_text="Patient 5")
            unnamed.get_by_role("button", name="Edit Patient 5").click()
            assert host_page.locator("#agenda-list .edit-fields input").first.input_value() == ""
            host_page.locator("#agenda-list .edit-fields input").first.fill("Synthetic Fifth")
            host_page.get_by_role("button", name="Save changes", exact=True).click()
            host_page.get_by_role("button", name="Edit Synthetic Fifth").click()
            host_page.locator("#agenda-list .edit-fields input").first.fill("")
            host_page.get_by_role("button", name="Save changes", exact=True).click()
            unnamed.get_by_role("button", name="Edit Patient 5").wait_for()
            assert host_page.locator("#patient-name").is_hidden()
            host_page.locator("#open-meeting").click()
            host_page.get_by_role("button", name="Host control connected").wait_for()
            assert host_page.locator("#meeting-state").inner_text() == "Open"
            meeting_id = UUID(host_page.locator("#mdt-host-app").get_attribute("data-meeting-id"))
            opened_meeting = db_session.get(MDTMeeting, meeting_id)
            assert opened_meeting.is_new_room is False and opened_meeting.opened_at is not None
            transcript_id = opened_meeting.transcript_id
            opened_root = db_session.get(Transcript, transcript_id)
            assert opened_root.retention_days_applied == host.team.default_retention_days
            stored_expiry = opened_root.retention_expires_at
            patient_ids = host_page.locator("#agenda-list [data-patient-id]").evaluate_all(
                "rows => rows.map(row => row.dataset.patientId)"
            )
            # Materialize the seeded drafts from a real, assigned synthetic
            # result. Review projections intentionally fail closed for a
            # snapshot whose source payload or attribution cannot be verified.
            control = db_session.query(MDTControlState).filter_by(meeting_id=meeting_id).one()
            room_keys = {"transcript_id": transcript_id, "meeting_id": meeting_id}
            source_room, source, receipt, job, attempt = _accepted_receipt(
                db_session, host, room=room_keys,
            )
            speech = "Synthetic assigned browser source."
            result, _ = persist_mdt_transcription_result(
                db_session, **_persist_args(source_room, source, receipt, job, result=speech),
            )
            settle_provider_attempt_audio(
                db_session, attempt_id=attempt.id,
                measured_audio_seconds=attempt.measured_audio_seconds,
                outcome=AttemptOutcome.succeeded,
            )
            reassign_mdt_text_range(
                db_session, actor_user_id=host.id, transcript_id=transcript_id,
                meeting_id=meeting_id, result_id=result.id,
                controller_epoch=control.controller_epoch, start=0, end=len(speech),
                new_label=UUID(patient_ids[0]), expected_revision=0,
            )
            for version, body in ((1, "Synthetic saved draft version one"), (2, "Synthetic saved draft version two")):
                snapshot = create_mdt_patient_source_snapshot(
                    db_session, actor_user_id=host.id, transcript_id=transcript_id,
                    meeting_id=meeting_id, patient_id=UUID(patient_ids[0]),
                )
                root = db_session.get(Transcript, transcript_id)
                document = GeneratedDocument(
                    id=uuid4(), owner_user_id=host.id, team_id=host.team_id,
                    transcript_id=transcript_id,
                    mdt_patient_source_snapshot_id=snapshot["id"],
                    source_template_name="Synthetic template", title="Synthetic draft",
                    status=GeneratedDocumentStatus.ready,
                    retention_expires_at=root.retention_expires_at, completed_at=utcnow(),
                    prompt_snapshot_text="Synthetic private prompt",
                )
                set_generated_document_text(
                    db_session, document=document,
                    field="original_output_text_encrypted", plaintext=body,
                )
                set_generated_document_text(
                    db_session, document=document,
                    field="edited_output_text_encrypted", plaintext="",
                )
                db_session.add(document)
            db_session.commit()
            draft_list_path = (
                f"/api/v1/mdt/meetings/{transcript_id}/{meeting_id}/patients/{patient_ids[0]}/drafts"
            )
            draft_list = host_page.evaluate(
                """async (path) => {
                  const response = await fetch(path, { credentials: "same-origin" });
                  return { status: response.status, body: await response.json() };
                }""",
                draft_list_path,
            )
            error = draft_list["body"].get("error", {})
            assert draft_list["status"] == 200, {
                "status": draft_list["status"], "code": error.get("code"),
                "message": error.get("message"),
            }
            assert [row["version"] for row in draft_list["body"]["items"]] == [2, 1]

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
            host_page.locator("#agenda-list [data-patient-id]").first.get_by_role(
                "button", name="View drafts for Synthetic Patient One",
            ).click()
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
            invitation_pin = host_page.locator("#invite-pin").input_value()
            assert len(invitation_pin) == 6 and invitation_pin.isdigit()

            guest_context = browser.new_context(viewport={"width": 1440, "height": 960})
            guest_page = guest_context.new_page()
            guest_page.goto(invite_url)
            guest_page.locator("#invitation-pin").fill(invitation_pin)
            guest_page.locator("#join-button").click()
            guest_page.locator("#guest-role").wait_for(state="visible")
            guest_page.locator("#guest-role").select_option(label="GP")
            guest_page.locator("#display-name").fill("Synthetic Guest")
            guest_page.locator("#join-button").click()
            guest_page.locator("#waiting-panel").wait_for(state="visible")

            host_page.locator("#refresh-waiting").click()
            waiting_guest = host_page.locator("#waiting-list").get_by_text("Synthetic Guest")
            waiting_guest.wait_for()
            host_page.locator("#waiting-list").get_by_role("button", name="Admit").click()
            guest_page.locator("#room-panel").wait_for(state="visible")
            guest_page.locator("#discussion-name").get_by_text("Synthetic Patient One", exact=True).wait_for()

            guest_guide_trigger = guest_page.locator(".guest-header").get_by_role("button", name="Guide")
            guest_guide = guest_page.get_by_role("dialog", name="Join an MDT meeting")
            guest_guide_trigger.click()
            assert guest_guide.is_visible()
            assert guest_guide.get_by_role("heading", name="Join an MDT meeting").is_visible()
            guest_page.set_viewport_size({"width": 320, "height": 700})
            guide_bounds = guest_guide.bounding_box()
            assert guide_bounds and guide_bounds["width"] <= 320
            assert guest_page.evaluate("document.documentElement.scrollWidth === window.innerWidth")
            guest_guide.get_by_role("button", name="Close guide").click()
            assert guest_guide.is_hidden()
            assert guest_guide_trigger.evaluate("button => button === document.activeElement")
            assert guest_page.locator("#discussion-name").inner_text() == "Synthetic Patient One"
            guest_page.set_viewport_size({"width": 1440, "height": 960})

            guest_page.locator("#agenda").get_by_text("Patient 5", exact=True).wait_for()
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
