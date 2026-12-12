"""Offline request-shape checks for MDT source completion."""
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.routes.mdt_transport_api import CaptureCompletionRequest, router


def test_completion_body_requires_exact_tail_positions_and_generation():
    payload = CaptureCompletionRequest.model_validate({
        "capture_epoch": 2,
        "source_generation_id": str(uuid4()),
        "last_receipt_id": str(uuid4()),
        "sequence_no": 7,
        "source_sample_end": 32_000,
        "final_frame": 48_000,
    })
    assert payload.sequence_no == 7
    assert payload.source_sample_end == 32_000
    with pytest.raises(ValidationError):
        CaptureCompletionRequest.model_validate({
            "capture_epoch": 2, "source_generation_id": str(uuid4()),
            "last_receipt_id": str(uuid4()), "sequence_no": 7,
            "source_sample_end": 32_000,
        })
    with pytest.raises(ValidationError):
        CaptureCompletionRequest.model_validate({
            "capture_epoch": 2, "source_generation_id": str(uuid4()),
            "last_receipt_id": str(uuid4()), "sequence_no": 7,
            "source_sample_end": 32_000, "final_frame": 48_000, "text": "forbidden",
        })


def test_completion_routes_exist_for_host_and_guest_source_paths():
    paths = {route.path for route in router.routes if "completion" in route.path}
    assert "/api/v1/mdt/meetings/{transcript_id}/{meeting_id}/sources/{source_id}/completion" in paths
    assert "/api/v1/mdt/access/meetings/{transcript_id}/{meeting_id}/sources/{source_id}/completion" in paths
