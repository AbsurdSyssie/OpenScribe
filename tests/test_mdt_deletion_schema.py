"""Schema contracts for content-free MDT contribution deletion records."""

import app.models  # noqa: F401
from app.models_mdt_capture import MDTAudioReceipt
from app.models_mdt_deletion import (
    MDTContributionDeletion,
    MDTContributionErasedAudioRange,
    MDTContributionErasedRange,
    MDTContributionSnapshotWarning,
)


def _constraint(table, name):
    return next((constraint for constraint in table.constraints if constraint.name == name), None)


def test_deletion_metadata_has_root_and_exact_source_scope_constraints():
    operation = MDTContributionDeletion.__table__
    ranges = MDTContributionErasedRange.__table__
    audio_ranges = MDTContributionErasedAudioRange.__table__
    warnings = MDTContributionSnapshotWarning.__table__
    receipts = MDTAudioReceipt.__table__

    assert _constraint(operation, "uq_mdt_contribution_deletion_meeting_request") is not None
    assert _constraint(operation, "fk_mdt_contribution_deletion_meeting_root") is not None
    assert _constraint(ranges, "fk_mdt_contribution_erased_range_result_scope") is not None
    assert _constraint(ranges, "fk_mdt_contribution_erased_range_source_scope") is not None
    assert _constraint(ranges, "uq_mdt_contribution_erased_range_operation_span") is not None
    assert _constraint(audio_ranges, "fk_mdt_contribution_erased_audio_receipt_scope") is not None
    assert _constraint(audio_ranges, "uq_mdt_contribution_erased_audio_operation_span") is not None
    assert _constraint(receipts, "uq_mdt_audio_receipts_id_source_meeting") is not None
    assert _constraint(warnings, "fk_mdt_contribution_warning_snapshot_scope") is not None
    assert _constraint(warnings, "uq_mdt_contribution_snapshot_warning") is not None

    assert {column.name for column in operation.columns} == {
        "id", "transcript_id", "meeting_id", "request_id", "selection_digest", "created_at",
    }
    assert {column.name for column in ranges.columns} == {
        "id", "operation_id", "transcript_id", "meeting_id", "result_id", "source_id",
        "start_offset", "end_offset", "created_at",
    }
    assert {column.name for column in warnings.columns} == {
        "id", "operation_id", "snapshot_id", "transcript_id", "meeting_id", "created_at",
    }
    assert {column.name for column in audio_ranges.columns} == {
        "id", "operation_id", "transcript_id", "meeting_id", "receipt_id", "source_id",
        "start_sample_offset", "end_sample_offset", "created_at",
    }
