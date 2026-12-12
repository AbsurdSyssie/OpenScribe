"""Pure contract checks for content-free bounded capture windows."""
from app.models_mdt_coverage import MDTCaptureWindow
from app.models_mdt_capture import MDTAudioReceipt
from app.services.mdt_capture_windows import MAX_CAPTURE_WINDOWS_PER_MEETING
from app.services.mdt_capture_windows import window_for_generation
from app.services.mdt_capture_windows import _tail_positions_match
from types import SimpleNamespace
from uuid import uuid4


def test_capture_window_evidence_is_bounded_and_content_free():
    assert MAX_CAPTURE_WINDOWS_PER_MEETING == 4096
    columns = set(MDTCaptureWindow.__table__.columns.keys())
    assert {
        "id", "transcript_id", "meeting_id", "source_id", "capture_epoch",
        "authorized_at", "first_receipt_id", "last_receipt_id", "first_sequence_no",
        "last_sequence_no", "first_sample_offset", "last_sample_end", "first_frame",
        "last_frame", "ended_at", "end_observed_at", "clock_regressed", "terminal_reason",
        "finalization_outcome", "finalized_at",
    } == columns
    assert not columns.intersection({"text", "audio", "speaker_name", "speech_detected", "level"})


def test_capture_window_has_same_room_root_and_source_scoped_foreign_keys():
    constraints = list(MDTCaptureWindow.__table__.foreign_key_constraints)
    targets = {constraint.name: tuple(element.target_fullname for element in constraint.elements) for constraint in constraints}
    assert targets["fk_mdt_capture_windows_meeting_root"] == (
        "mdt_meetings.id", "mdt_meetings.transcript_id",
    )
    assert targets["fk_mdt_capture_windows_source_room"] == (
        "mdt_sources.id", "mdt_sources.meeting_id",
    )
    receipt_window_fk = next(
        constraint for constraint in MDTAudioReceipt.__table__.foreign_key_constraints
        if constraint.name == "fk_mdt_audio_receipts_window_scope"
    )
    assert tuple(element.target_fullname for element in receipt_window_fk.elements) == (
        "mdt_capture_windows.id", "mdt_capture_windows.source_id",
        "mdt_capture_windows.meeting_id", "mdt_capture_windows.capture_epoch",
    )


def test_locked_window_read_refreshes_preloaded_identity_map_state():
    row = object()

    class Session:
        def scalar(self, statement):
            assert statement._execution_options.get("populate_existing") is True
            assert statement._for_update_arg is not None
            return row

    assert window_for_generation(
        Session(), generation_id=uuid4(), source_id=uuid4(), meeting_id=uuid4(),
    ) is row


def test_completion_tail_rejects_wrong_receipt_identity():
    receipt_id = uuid4()
    window = SimpleNamespace(last_receipt_id=receipt_id, last_sequence_no=4,
                             last_sample_end=1600, last_frame=2400)
    receipt = SimpleNamespace(id=receipt_id, sequence_no=4, first_sample_offset=800,
                              sample_count=800, timing_spans_json=[{"timeline_end_frame": 2400}])
    assert _tail_positions_match(window, receipt, receipt_id=receipt_id, sequence_no=4,
                                 sample_end=1600, final_frame=2400)
    assert not _tail_positions_match(window, receipt, receipt_id=uuid4(), sequence_no=4,
                                     sample_end=1600, final_frame=2400)
