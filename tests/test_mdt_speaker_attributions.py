"""Receipt-scoped host speaker attribution and deletion projection tests."""
from uuid import uuid4

import pytest

from app.errors import AppError
from app.models import AttemptOutcome
from app.models_mdt_capture import MDTSource, MDTSourceRosterEntry
from app.models_mdt_speaker_attribution import MDTResultSpeakerAttribution
from app.services.content_crypto import encrypt_text_for_owner
from app.services.mdt_assignments import read_mdt_result_assignments
from app.services.mdt_contribution_deletion import delete_mdt_contribution
from app.services.mdt_control import acquire_host_controller
from app.services.mdt_results import persist_mdt_transcription_result, read_mdt_transcription_result
from app.services.mdt_speaker_attributions import (
    project_attribution_state_for_erasure, update_mdt_speaker_attribution,
)
from app.services.mdt_capture import MDTRosterInput, append_mdt_source_roster_entry, create_mdt_source
from app.services.mdt_access import authorize_guest, revoke_participant
from app.services.quotas import settle_provider_attempt_audio
from app.services.stt import SttSpeakerTurn, SttTranscriptResult
from tests.test_mdt_results import _accepted_receipt, _persist_args
from tests.test_mdt_access import _admit_guest


def test_erasure_projection_splits_original_overrides_and_prunes_labels():
    target = str(uuid4())
    state = {"version": 1, "mappings": [
        {"speaker_id": "speaker-1", "roster_entry_id": target},
        {"speaker_id": "speaker-2", "roster_entry_id": target},
    ], "overrides": [{"start": 2, "end": 12, "roster_entry_id": target}]}

    projected = project_attribution_state_for_erasure(
        state, surviving_speaker_ids={"speaker-1"},
        erased_original_ranges=[(4, 6), (8, 9)], has_surviving_text_or_turns=True,
    )
    assert projected["mappings"] == [{"speaker_id": "speaker-1", "roster_entry_id": target}]
    assert [(row["start"], row["end"]) for row in projected["overrides"]] == [
        (2, 4), (6, 8), (9, 12),
    ]
    fragmented = project_attribution_state_for_erasure(
        state, surviving_speaker_ids={"speaker-1"},
        erased_original_ranges=[(3, 4), (5, 6), (7, 8), (9, 10)],
        has_surviving_text_or_turns=True,
    )
    assert [(row["start"], row["end"]) for row in fragmented["overrides"]] == [
        (2, 3), (4, 5), (6, 7), (8, 9), (10, 12),
    ]
    successive = project_attribution_state_for_erasure(
        projected, surviving_speaker_ids={"speaker-1"},
        erased_original_ranges=[(4, 6), (8, 9), (2, 12)], has_surviving_text_or_turns=True,
    )
    assert successive["overrides"] == []
    assert project_attribution_state_for_erasure(
        successive, surviving_speaker_ids=set(), erased_original_ranges=[(0, 12)],
        has_surviving_text_or_turns=False,
    ) is None


def test_attribution_maps_turns_and_override_takes_precedence(db_session, make_user):
    owner = make_user(email=f"mdt-attribution-{uuid4()}@example.com")
    room, source, receipt, job, attempt = _accepted_receipt(db_session, owner, diarization_enabled=True)
    provider = SttTranscriptResult("Alpha beta", turns=(
        SttSpeakerTurn("Alpha", "speaker-1", 0, 250),
        SttSpeakerTurn("beta", "speaker-1", 260, 500),
    ))
    result, _ = persist_mdt_transcription_result(
        db_session, **_persist_args(room, source, receipt, job, result=provider),
    )
    settle_provider_attempt_audio(
        db_session, attempt_id=attempt.id, measured_audio_seconds=attempt.measured_audio_seconds,
        outcome=AttemptOutcome.succeeded,
    )
    roster = []
    for position, name in enumerate(("Ada", "Lin")):
        row_id = uuid4()
        roster.append(row_id)
        db_session.add(MDTSourceRosterEntry(
            id=row_id, source_id=source.id, meeting_id=room["meeting_id"],
            waiting_entry_id=None,
            display_name_encrypted=encrypt_text_for_owner(
                db_session, owner_user_id=owner.id, table="mdt_source_roster_entries",
                field="display_name_encrypted", record_id=row_id, plaintext=name,
            ), position=position,
        ))
    db_session.flush()
    scope = {key: room[key] for key in ("transcript_id", "meeting_id")}
    epoch = acquire_host_controller(db_session, actor_user_id=owner.id, **scope)["controller_epoch"]
    foreign_source_id = uuid4()
    db_session.add(MDTSource(
        id=foreign_source_id, meeting_id=room["meeting_id"], source_kind="host",
        owner_waiting_entry_id=None, label_encrypted=encrypt_text_for_owner(
            db_session, owner_user_id=owner.id, table="mdt_sources", field="label_encrypted",
            record_id=foreign_source_id, plaintext="Other microphone",
        ),
    ))
    foreign_roster_id = uuid4()
    db_session.add(MDTSourceRosterEntry(
        id=foreign_roster_id, source_id=foreign_source_id, meeting_id=room["meeting_id"],
        waiting_entry_id=None, display_name_encrypted=encrypt_text_for_owner(
            db_session, owner_user_id=owner.id, table="mdt_source_roster_entries",
            field="display_name_encrypted", record_id=foreign_roster_id, plaintext="Other attendee",
        ), position=0,
    ))
    db_session.flush()
    with pytest.raises(AppError) as wrong_source:
        update_mdt_speaker_attribution(
            db_session, actor_user_id=owner.id, **scope, result_id=result.id,
            controller_epoch=epoch, expected_attribution_revision=0,
            expected_assignment_revision=0, action="map_speaker", speaker_id="speaker-1",
            roster_entry_id=foreign_roster_id,
        )
    assert wrong_source.value.code == "mdt_speaker_roster_entry_invalid"
    with pytest.raises(AppError) as stale_assignment:
        update_mdt_speaker_attribution(
            db_session, actor_user_id=owner.id, **scope, result_id=result.id,
            controller_epoch=epoch, expected_attribution_revision=0,
            expected_assignment_revision=1, action="map_speaker", speaker_id="speaker-1",
            roster_entry_id=roster[0],
        )
    assert stale_assignment.value.code == "mdt_assignment_stale"
    stranger = make_user(
        email=f"mdt-attribution-stranger-{uuid4()}@example.com", team=owner.team,
    )
    with pytest.raises(AppError):
        update_mdt_speaker_attribution(
            db_session, actor_user_id=stranger.id, **scope, result_id=result.id,
            controller_epoch=epoch, expected_attribution_revision=0,
            expected_assignment_revision=0, action="map_speaker", speaker_id="speaker-1",
            roster_entry_id=roster[0],
        )
    updated = update_mdt_speaker_attribution(
        db_session, actor_user_id=owner.id, **scope, result_id=result.id,
        controller_epoch=epoch, expected_attribution_revision=0,
        expected_assignment_revision=0, action="map_speaker", speaker_id="speaker-1",
        roster_entry_id=roster[0],
    )
    assert [turn["effective_display_name"] for turn in updated["speaker_turns"]] == ["Ada", "Ada"]
    assert [turn["speaker_id"] for turn in updated["speaker_turns"]] == ["speaker-1", "speaker-1"]
    updated = update_mdt_speaker_attribution(
        db_session, actor_user_id=owner.id, **scope, result_id=result.id,
        controller_epoch=epoch, expected_attribution_revision=1,
        expected_assignment_revision=0, action="set_turn_override", start=6, end=10,
        roster_entry_id=roster[1],
    )
    assert updated["speaker_turns"][1]["effective_display_name"] == "Lin"
    assert updated["speaker_turns"][1]["attribution_kind"] == "override"
    updated = update_mdt_speaker_attribution(
        db_session, actor_user_id=owner.id, **scope, result_id=result.id,
        controller_epoch=epoch, expected_attribution_revision=2,
        expected_assignment_revision=0, action="clear_turn_override", start=6, end=10,
    )
    assert [turn["effective_display_name"] for turn in updated["speaker_turns"]] == ["Ada", "Ada"]
    updated = update_mdt_speaker_attribution(
        db_session, actor_user_id=owner.id, **scope, result_id=result.id,
        controller_epoch=epoch, expected_attribution_revision=3,
        expected_assignment_revision=0, action="clear_speaker", speaker_id="speaker-1",
    )
    assert [turn["effective_display_name"] for turn in updated["speaker_turns"]] == [None, None]
    assert updated["attribution_revision"] == 4
    with pytest.raises(AppError) as stale:
        update_mdt_speaker_attribution(
            db_session, actor_user_id=owner.id, **scope, result_id=result.id,
            controller_epoch=epoch, expected_attribution_revision=3,
            expected_assignment_revision=0, action="clear_speaker", speaker_id="speaker-1",
        )
    assert stale.value.code == "mdt_speaker_attribution_stale"
    remapped = update_mdt_speaker_attribution(
        db_session, actor_user_id=owner.id, **scope, result_id=result.id,
        controller_epoch=epoch, expected_attribution_revision=4,
        expected_assignment_revision=0, action="map_speaker", speaker_id="speaker-1",
        roster_entry_id=roster[0],
    )
    assert remapped["attribution_revision"] == 5
    tombstone = update_mdt_speaker_attribution(
        db_session, actor_user_id=owner.id, **scope, result_id=result.id,
        controller_epoch=epoch, expected_attribution_revision=5,
        expected_assignment_revision=0, action="clear_speaker", speaker_id="speaker-1",
    )
    assert tombstone["attribution_revision"] == 6
    assert tombstone["speaker_mappings"] == []
    update_mdt_speaker_attribution(
        db_session, actor_user_id=owner.id, **scope, result_id=result.id,
        controller_epoch=epoch, expected_attribution_revision=6,
        expected_assignment_revision=0, action="map_speaker", speaker_id="speaker-1",
        roster_entry_id=roster[0],
    )
    db_session.delete(db_session.get(MDTSourceRosterEntry, roster[0]))
    db_session.flush()
    stale_target = read_mdt_result_assignments(
        db_session, actor_user_id=owner.id, **scope, result_id=result.id,
    )
    assert stale_target["speaker_mappings"] == []
    assert stale_target["speaker_turns"][0]["attribution_kind"] == "unassigned"
    # Attribution never changes canonical speech or the patient assignment revision.
    canonical = read_mdt_transcription_result(db_session, actor_user_id=owner.id, **scope, result_id=result.id)
    assert canonical["text"] == "Alpha beta"
    assert [turn["speaker_id"] for turn in canonical["turns"]] == ["speaker-1", "speaker-1"]
    assert read_mdt_result_assignments(
        db_session, actor_user_id=owner.id, **scope, result_id=result.id,
    )["revision"] == 0


def test_contribution_deletion_clips_attribution_in_original_coordinates(db_session, make_user):
    owner = make_user(email=f"mdt-attribution-delete-{uuid4()}@example.com")
    room, source, receipt, job, attempt = _accepted_receipt(db_session, owner, diarization_enabled=True)
    result, _ = persist_mdt_transcription_result(db_session, **_persist_args(
        room, source, receipt, job,
        result=SttTranscriptResult("Alpha beta", turns=(
            SttSpeakerTurn("Alpha", "speaker-1", 0, 250),
            SttSpeakerTurn("beta", "speaker-1", 260, 500),
        )),
    ))
    settle_provider_attempt_audio(
        db_session, attempt_id=attempt.id, measured_audio_seconds=attempt.measured_audio_seconds,
        outcome=AttemptOutcome.succeeded,
    )
    roster_id = uuid4()
    db_session.add(MDTSourceRosterEntry(
        id=roster_id, source_id=source.id, meeting_id=room["meeting_id"], waiting_entry_id=None,
        display_name_encrypted=encrypt_text_for_owner(
            db_session, owner_user_id=owner.id, table="mdt_source_roster_entries",
            field="display_name_encrypted", record_id=roster_id, plaintext="Ada",
        ), position=0,
    ))
    db_session.flush()
    scope = {key: room[key] for key in ("transcript_id", "meeting_id")}
    epoch = acquire_host_controller(db_session, actor_user_id=owner.id, **scope)["controller_epoch"]
    update_mdt_speaker_attribution(
        db_session, actor_user_id=owner.id, **scope, result_id=result.id,
        controller_epoch=epoch, expected_attribution_revision=0,
        expected_assignment_revision=0, action="set_turn_override", start=0, end=5,
        roster_entry_id=roster_id,
    )
    db_session.commit()

    deleted = delete_mdt_contribution(
        db_session, actor_user_id=owner.id, **scope, controller_epoch=epoch,
        request_id=uuid4(), selections=[{"result_id": result.id, "expected_revision": 0,
                                        "ranges": [(2, 3)]}],
    )
    assert deleted["result_revisions"] == [{"result_id": result.id, "revision": 1}]
    db_session.commit()
    canonical = read_mdt_transcription_result(db_session, actor_user_id=owner.id, **scope, result_id=result.id)
    assert canonical["text"] == "Alha beta"
    assert [turn["speaker_id"] for turn in canonical["turns"]] == ["speaker-1"] * 3
    detail = read_mdt_result_assignments(db_session, actor_user_id=owner.id, **scope, result_id=result.id)
    # The override remains attached only to its surviving original-coordinate pieces.
    assert [turn["effective_display_name"] for turn in detail["speaker_turns"]] == ["Ada", "Ada", None]
    assert detail["attribution_revision"] == 2

    # Full erasure removes the current attribution row after prior partial splits.
    delete_mdt_contribution(
        db_session, actor_user_id=owner.id, **scope, controller_epoch=epoch,
        request_id=uuid4(), selections=[{"result_id": result.id, "expected_revision": 1,
                                        "ranges": [(0, len(canonical["text"]))]}],
    )
    db_session.commit()
    assert db_session.get(MDTResultSpeakerAttribution, result.id) is None
    assert read_mdt_transcription_result(
        db_session, actor_user_id=owner.id, **scope, result_id=result.id,
    )["text"] == ""


def test_invalid_erasure_override_bounds_fail_closed():
    with pytest.raises(AppError):
        from app.services.mdt_speaker_attributions import _read_state
        _read_state({"version": 1, "mappings": [], "overrides": [
            {"start": -1, "end": 1, "roster_entry_id": str(uuid4())},
        ]})


def test_plaintext_roster_name_is_rejected_before_decryption(db_session, make_user):
    owner = make_user(email=f"mdt-attribution-plaintext-{uuid4()}@example.com")
    room, source, _receipt, _job, _attempt = _accepted_receipt(db_session, owner)
    row_id = uuid4()
    db_session.add(MDTSourceRosterEntry(
        id=row_id, source_id=source.id, meeting_id=room["meeting_id"], waiting_entry_id=None,
        display_name_encrypted="plaintext must never be read", position=0,
    ))
    db_session.flush()
    from app.services.mdt_speaker_attributions import _roster_choices
    with pytest.raises(AppError) as invalid:
        _roster_choices(db_session, owner_user_id=owner.id, source_id=source.id)
    assert invalid.value.code == "mdt_content_encryption_invalid"


def test_role_and_name_resolve_only_from_same_source_roster(db_session, make_user):
    from app.models_mdt_roles import MDTLocalAttendee, MDTMeetingRole
    from app.services.mdt_speaker_attributions import _roster_identity_details

    owner = make_user(email=f"mdt-attribution-role-{uuid4()}@example.com")
    room, source, _receipt, _job, _attempt = _accepted_receipt(db_session, owner)
    role_id, attendee_id, roster_id = uuid4(), uuid4(), uuid4()
    db_session.add(MDTMeetingRole(
        id=role_id, meeting_id=room["meeting_id"],
        label_encrypted=encrypt_text_for_owner(
            db_session, owner_user_id=owner.id, table="mdt_meeting_roles",
            field="label_encrypted", record_id=role_id, plaintext="Consultant",
        ),
    ))
    db_session.flush()
    db_session.add(MDTLocalAttendee(
        id=attendee_id, meeting_id=room["meeting_id"], role_id=role_id,
        name_encrypted=encrypt_text_for_owner(
            db_session, owner_user_id=owner.id, table="mdt_local_attendees",
            field="name_encrypted", record_id=attendee_id, plaintext="Synthetic attendee",
        ),
    ))
    db_session.flush()
    db_session.add(MDTSourceRosterEntry(
        id=roster_id, source_id=source.id, meeting_id=room["meeting_id"],
        waiting_entry_id=None, local_attendee_id=attendee_id,
        display_name_encrypted=encrypt_text_for_owner(
            db_session, owner_user_id=owner.id, table="mdt_source_roster_entries",
            field="display_name_encrypted", record_id=roster_id, plaintext="Consultant · Synthetic attendee",
        ), position=0,
    ))
    db_session.flush()
    identities = _roster_identity_details(
        db_session, owner_user_id=owner.id, source_id=source.id,
    )
    assert identities[str(roster_id)] == {
        "role": "Consultant", "name": "Synthetic attendee",
    }


def test_closed_owner_can_correct_attribution_with_expected_revision(db_session, make_user):
    from app.models_mdt_roles import MDTLocalAttendee, MDTMeetingRole
    from app.services.mdt_control import close_mdt_meeting

    owner = make_user(email=f"mdt-closed-attribution-{uuid4()}@example.com")
    room, source, receipt, job, attempt = _accepted_receipt(db_session, owner, diarization_enabled=True)
    phrase = "Synthetic phrase."
    result, _ = persist_mdt_transcription_result(
        db_session, **_persist_args(room, source, receipt, job, result=SttTranscriptResult(
            phrase, turns=(SttSpeakerTurn(phrase, "speaker-1", 0, 200),),
        )),
    )
    settle_provider_attempt_audio(
        db_session, attempt_id=attempt.id, measured_audio_seconds=attempt.measured_audio_seconds,
        outcome=AttemptOutcome.succeeded,
    )
    role_id, attendee_id, roster_id = uuid4(), uuid4(), uuid4()
    db_session.add(MDTMeetingRole(
        id=role_id, meeting_id=room["meeting_id"],
        label_encrypted=encrypt_text_for_owner(
            db_session, owner_user_id=owner.id, table="mdt_meeting_roles",
            field="label_encrypted", record_id=role_id, plaintext="Consultant",
        ),
    ))
    db_session.flush()
    db_session.add(MDTLocalAttendee(
        id=attendee_id, meeting_id=room["meeting_id"], role_id=role_id,
        name_encrypted=encrypt_text_for_owner(
            db_session, owner_user_id=owner.id, table="mdt_local_attendees",
            field="name_encrypted", record_id=attendee_id, plaintext="Synthetic attendee",
        ),
    ))
    db_session.flush()
    db_session.add(MDTSourceRosterEntry(
        id=roster_id, source_id=source.id, meeting_id=room["meeting_id"],
        waiting_entry_id=None, local_attendee_id=attendee_id,
        display_name_encrypted=encrypt_text_for_owner(
            db_session, owner_user_id=owner.id, table="mdt_source_roster_entries",
            field="display_name_encrypted", record_id=roster_id, plaintext="Consultant · Synthetic attendee",
        ), position=0,
    ))
    scope = {key: room[key] for key in ("transcript_id", "meeting_id")}
    epoch = acquire_host_controller(db_session, actor_user_id=owner.id, **scope)["controller_epoch"]
    close_mdt_meeting(db_session, actor_user_id=owner.id, **scope, controller_epoch=epoch)
    db_session.commit()

    saved = update_mdt_speaker_attribution(
        db_session, actor_user_id=owner.id, **scope, result_id=result.id,
        controller_epoch=None, closed_owner=True,
        expected_attribution_revision=0, expected_assignment_revision=0,
        action="set_turn_override", roster_entry_id=roster_id, start=0, end=len(phrase),
    )
    assert saved["attribution_revision"] == 1
    assert saved["speaker_turns"][0]["effective_role"] == "Consultant"
    with pytest.raises(AppError) as stale:
        update_mdt_speaker_attribution(
            db_session, actor_user_id=owner.id, **scope, result_id=result.id,
            controller_epoch=None, closed_owner=True,
            expected_attribution_revision=0, expected_assignment_revision=0,
            action="clear_turn_override", start=0, end=len(phrase),
        )
    assert stale.value.code == "mdt_speaker_attribution_stale"


def test_same_anonymous_label_is_isolated_between_receipts(db_session, make_user):
    owner = make_user(email=f"mdt-attribution-receipts-{uuid4()}@example.com")
    first_room, first_source, first_receipt, first_job, first_attempt = _accepted_receipt(
        db_session, owner, diarization_enabled=True,
    )
    second_room, second_source, second_receipt, second_job, second_attempt = _accepted_receipt(
        db_session, owner, diarization_enabled=True, room=first_room,
        source=first_source, sequence_no=1,
    )
    provider = SttTranscriptResult("hello", turns=(SttSpeakerTurn("hello", "speaker-1", 0, 200),))
    first_result, _ = persist_mdt_transcription_result(db_session, **_persist_args(
        first_room, first_source, first_receipt, first_job, result=provider,
    ))
    second_result, _ = persist_mdt_transcription_result(db_session, **_persist_args(
        second_room, second_source, second_receipt, second_job, result=provider,
    ))
    for attempt in (first_attempt, second_attempt):
        settle_provider_attempt_audio(
            db_session, attempt_id=attempt.id, measured_audio_seconds=attempt.measured_audio_seconds,
            outcome=AttemptOutcome.succeeded,
        )
    first_roster_id = uuid4()
    db_session.add(MDTSourceRosterEntry(
        id=first_roster_id, source_id=first_source.id, meeting_id=first_room["meeting_id"],
        waiting_entry_id=None, display_name_encrypted=encrypt_text_for_owner(
            db_session, owner_user_id=owner.id, table="mdt_source_roster_entries",
            field="display_name_encrypted", record_id=first_roster_id, plaintext="Ada",
        ), position=0,
    ))
    db_session.flush()
    first_scope = {key: first_room[key] for key in ("transcript_id", "meeting_id")}
    epoch = acquire_host_controller(db_session, actor_user_id=owner.id, **first_scope)["controller_epoch"]
    update_mdt_speaker_attribution(
        db_session, actor_user_id=owner.id, **first_scope, result_id=first_result.id,
        controller_epoch=epoch, expected_attribution_revision=0,
        expected_assignment_revision=0, action="map_speaker", speaker_id="speaker-1",
        roster_entry_id=first_roster_id,
    )
    second_scope = {key: second_room[key] for key in ("transcript_id", "meeting_id")}
    second_detail = read_mdt_result_assignments(
        db_session, actor_user_id=owner.id, **second_scope, result_id=second_result.id,
    )
    assert second_detail["attribution_revision"] == 0
    assert second_detail["speaker_turns"][0]["effective_roster_entry_id"] is None


def test_host_roster_append_is_bounded_and_rejects_stale_controller(db_session, make_user):
    owner = make_user(email=f"mdt-roster-cap-{uuid4()}@example.com")
    room, source, _receipt, _job, _attempt = _accepted_receipt(db_session, owner)
    scope = {key: room[key] for key in ("transcript_id", "meeting_id")}
    epoch = acquire_host_controller(db_session, actor_user_id=owner.id, **scope)["controller_epoch"]
    with pytest.raises(AppError):
        append_mdt_source_roster_entry(
            db_session, **scope, source_id=source.id, actor_user_id=owner.id,
            controller_epoch=epoch + 1, display_name="Stale",
        )
    for position in range(64):
        saved = append_mdt_source_roster_entry(
            db_session, **scope, source_id=source.id, actor_user_id=owner.id,
            controller_epoch=epoch, display_name=f"Attendee {position}",
        )
    assert saved["display_name"] == "Attendee 63"
    with pytest.raises(AppError) as full:
        append_mdt_source_roster_entry(
            db_session, **scope, source_id=source.id, actor_user_id=owner.id,
            controller_epoch=epoch, display_name="Attendee 64",
        )
    assert full.value.code == "mdt_source_roster_limit"


def test_host_can_append_roster_to_historical_participant_source(db_session, make_user):
    owner = make_user(email=f"mdt-roster-participant-{uuid4()}@example.com")
    room, _host_source, _receipt, _job, _attempt = _accepted_receipt(db_session, owner)
    scope = {key: room[key] for key in ("transcript_id", "meeting_id")}
    epoch = acquire_host_controller(db_session, actor_user_id=owner.id, **scope)["controller_epoch"]
    browser = f"roster-{uuid4()}"
    waiting, grant = _admit_guest(
        db_session, owner, room, display_name="Former guest", browser=browser,
    )
    guest = authorize_guest(
        db_session, **scope, selector=grant.selector, token=grant.token,
        browser_binding=browser,
    )
    created = create_mdt_source(
        db_session, **scope, source_kind="participant", source_label="Former guest microphone",
        guest=guest, roster=(MDTRosterInput("Former guest", waiting.waiting_entry_id),),
    )
    revoke_participant(
        db_session, actor_user_id=owner.id, **scope,
        waiting_entry_id=waiting.waiting_entry_id,
    )
    appended = append_mdt_source_roster_entry(
        db_session, **scope, source_id=created["source_id"], actor_user_id=owner.id,
        controller_epoch=epoch, display_name="Additional speaker",
    )
    assert appended["display_name"] == "Additional speaker"
