"""Bounded reconciliation and authorized projection of MDT recording evidence."""
from __future__ import annotations

from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session, load_only

from app.errors import AppError
from app.models import TranscriptIngestionJob, TranscriptIngestionJobStatus, User, utcnow
from app.models_mdt import MDTMeeting
from app.models_mdt_capture import MDTAudioReceipt, MDTSource
from app.models_mdt_coverage import MDTCaptureWindow
from app.models_mdt_coverage_warnings import MDTPatientCoverageWarning
from app.models_mdt_deletion import MDTContributionErasedAudioRange
from app.models_mdt_deletion import MDTContributionErasedRange
from app.models_mdt_results import MDTTranscriptionResult
from app.models_mdt_snapshots import MDTPatientSourceSnapshot
from app.models_mdt_timeline import MDTPatientSwitchEvent
from app.services.content_crypto import decrypt_text_for_owner, is_encrypted_envelope
from app.services.mdt_coverage_evidence import (
    MAX_PATIENT_SWITCHES, MAX_WINDOWS, CoverageBoundaryPair, CoverageProofCache,
    CaptureWindowEvidence, PatientSwitch, ReceiptPair, ReceiptSpan, ReceiptTiming,
    derive_capture_coverage, derive_snapshot_capture_coverage,
    intersect_gap_with_patient_timeline, _boundary, _verified_receipt,
)
from app.services.mdt_ingestion import _is_verified_timing_evidence_shape, _verify_timing_evidence_fingerprint
from app.services.mdt_rooms import _meeting_scope
from app.services.mdt_control import enforce_mdt_room_liveness

MAX_PROJECTION_WARNINGS = 64
MAX_PROCESSING_SOURCES = 64
MAX_SNAPSHOT_RECEIPTS = 256
MAX_SNAPSHOT_SPANS = 8192
MAX_PAGE_RECEIPT_BODIES = 256
MAX_PAGE_RECEIPT_SPANS = 8192
MAX_PAGE_SELECTED_RECEIPTS = 256
MAX_PAGE_SELECTED_SPANS = 8192
UTC = timezone.utc


def _window_evidence(row: MDTCaptureWindow) -> CaptureWindowEvidence:
    return CaptureWindowEvidence(
        window_id=row.id, transcript_id=row.transcript_id, meeting_id=row.meeting_id,
        source_id=row.source_id, capture_epoch=row.capture_epoch, authorized_at=row.authorized_at,
        first_receipt_id=row.first_receipt_id, first_sequence_no=row.first_sequence_no,
        first_sample_offset=row.first_sample_offset, first_frame=row.first_frame,
        last_receipt_id=row.last_receipt_id, last_sequence_no=row.last_sequence_no,
        last_sample_end=row.last_sample_end, last_frame=row.last_frame,
        ended_at=row.ended_at, end_observed_at=row.end_observed_at,
        clock_regressed=row.clock_regressed, terminal_reason=row.terminal_reason,
        finalization_outcome=row.finalization_outcome, finalized_at=row.finalized_at,
    )


def _receipt_timing(db: Session, *, owner_id: UUID, transcript_id: UUID,
                    row: MDTAudioReceipt, cache: dict[tuple[UUID, UUID], ReceiptTiming]) -> ReceiptTiming:
    cache_key = (owner_id, row.id)
    cached = cache.get(cache_key)
    if cached is not None:
        return cached
    spans: list[ReceiptSpan] = []
    valid_spans = row.timing_spans_json if isinstance(row.timing_spans_json, list) else []
    for span in valid_spans:
        if isinstance(span, dict):
            spans.append(ReceiptSpan(
                file_start_sample=span.get("file_start_sample", -1),
                file_end_sample=span.get("file_end_sample", -1),
                frame_start=span.get("timeline_start_frame", -1),
                frame_end=span.get("timeline_end_frame", -1),
            ))
    sealed = bool(_is_verified_timing_evidence_shape(row.timing_evidence_json)
                  and _verify_timing_evidence_fingerprint(db, owner_user_id=owner_id, receipt=row))
    receipt = ReceiptTiming(
        receipt_id=row.id, transcript_id=transcript_id, meeting_id=row.meeting_id,
        source_id=row.source_id, capture_epoch=row.capture_epoch,
        generation_id=row.capture_window_id, capture_window_id=row.capture_window_id,
        sequence_no=row.sequence_no, first_sample_offset=row.first_sample_offset,
        sample_count=row.sample_count, spans=tuple(spans),
        timing_evidence=row.timing_evidence_json, timing_seal_valid=sealed,
    )
    cache[cache_key] = receipt
    return receipt


def _room_window_context(db: Session, *, transcript_id: UUID, meeting_id: UUID) -> dict[str, object]:
    rows = db.scalars(select(MDTCaptureWindow).where(
        MDTCaptureWindow.transcript_id == transcript_id,
        MDTCaptureWindow.meeting_id == meeting_id,
        MDTCaptureWindow.authorized_at <= utcnow(),
    ).order_by(MDTCaptureWindow.authorized_at, MDTCaptureWindow.id).limit(MAX_WINDOWS + 1)).all()
    overflow = len(rows) > MAX_WINDOWS
    rows = rows[:MAX_WINDOWS]
    first_ids = {row.first_receipt_id for row in rows if row.first_receipt_id}
    first_rows = db.scalars(select(MDTAudioReceipt).options(load_only(
        MDTAudioReceipt.id, MDTAudioReceipt.coverage_predecessor_latest_at,
    )).where(MDTAudioReceipt.id.in_(first_ids))).all() if first_ids else []
    return {"rows": rows, "overflow": overflow,
            "first_by_id": {row.id: row for row in first_rows}}


def _load_snapshot_evaluation(db: Session, *, owner_id: UUID, header: MDTPatientSourceSnapshot,
                              receipt_cache: dict[tuple[UUID, UUID], ReceiptTiming] | None = None,
                              page_budget: dict[str, object] | None = None,
                              room_context: dict[str, object] | None = None):
    receipt_cache = receipt_cache if receipt_cache is not None else {}
    page_budget = page_budget if page_budget is not None else {
        "body_ids": set(), "body_rows": {}, "selected_receipt_ids": set(),
        "selected_span_keys": set(), "proof_cache": CoverageProofCache(),
    }
    cutoff = header.created_at.astimezone(UTC)
    # Load bounded lifecycle metadata, then choose the historical prefix plus
    # only the first accepted post-cutoff endpoint that can prove a crossing gap.
    current_version = db.scalar(select(MDTMeeting.capture_coverage_version).where(
        MDTMeeting.id == header.meeting_id,
        MDTMeeting.transcript_id == header.transcript_id,
    ))
    if current_version is None or current_version != header.recording_coverage_version:
        return [], True, ("legacy_or_changed_coverage_version",), ()
    room_context = room_context or _room_window_context(
        db, transcript_id=header.transcript_id, meeting_id=header.meeting_id,
    )
    window_rows = room_context["rows"]
    first_by_id = room_context["first_by_id"]
    bounds = bool(room_context["overflow"])
    by_source_epoch: dict[tuple[UUID, int], list[MDTCaptureWindow]] = {}
    for row in window_rows:
        by_source_epoch.setdefault((row.source_id, row.capture_epoch), []).append(row)
    selected_windows: list[MDTCaptureWindow] = []
    for _scope, rows in by_source_epoch.items():
        rows.sort(key=lambda row: (row.authorized_at, row.id.int))
        historical = [row for row in rows if row.authorized_at <= cutoff]
        selected_windows.extend(historical)
        if not historical:
            # A source or epoch first created after this snapshot cannot make its
            # historical prefix incomplete.
            continue
        future = [row for row in rows if row.authorized_at > cutoff]
        for row in future:
            selected_windows.append(row)
            endpoint = first_by_id.get(row.first_receipt_id)
            if endpoint is not None and endpoint.coverage_predecessor_latest_at is not None \
                    and endpoint.coverage_predecessor_latest_at < cutoff:
                break
            if endpoint is not None:
                break
    selected_windows.sort(key=lambda row: (row.authorized_at, row.id.int))
    window_ids = [row.id for row in selected_windows]
    windows = tuple(_window_evidence(row) for row in selected_windows)
    endpoint_ids = {row.first_receipt_id for row in selected_windows if row.first_receipt_id}
    endpoint_ids.update(row.last_receipt_id for row in selected_windows if row.last_receipt_id)
    candidate_meta = []
    if window_ids:
        receipt_scope = MDTAudioReceipt.capture_window_id.in_(window_ids)
        relevant = or_(
            and_(func.json_typeof(MDTAudioReceipt.gap_json) == "object",
                 MDTAudioReceipt.coverage_predecessor_latest_at < cutoff),
            and_(func.json_array_length(MDTAudioReceipt.timing_spans_json) > 1,
                 MDTAudioReceipt.coverage_first_earliest_at < cutoff),
        )
        candidate_meta = db.execute(select(
            MDTAudioReceipt.id, MDTAudioReceipt.source_id, MDTAudioReceipt.capture_epoch,
            MDTAudioReceipt.sequence_no, MDTAudioReceipt.capture_window_id,
            MDTAudioReceipt.coverage_first_earliest_at, MDTAudioReceipt.coverage_last_latest_at,
            MDTAudioReceipt.coverage_predecessor_latest_at,
            func.json_array_length(MDTAudioReceipt.timing_spans_json).label("span_count"),
            (func.json_typeof(MDTAudioReceipt.gap_json) == "object").label("has_gap"),
        ).where(receipt_scope, relevant)
            .order_by(MDTAudioReceipt.source_id, MDTAudioReceipt.capture_epoch,
                      MDTAudioReceipt.sequence_no).limit(MAX_SNAPSHOT_RECEIPTS + 1)).all()
    bounds = bounds or len(candidate_meta) > MAX_SNAPSHOT_RECEIPTS
    candidate_meta = candidate_meta[:MAX_SNAPSHOT_RECEIPTS]
    # Window endpoints are fetched only when their indexed audio bounds can
    # participate in a pre-cutoff boundary. They do not consume the candidate
    # query budget when their actual audio is entirely later.
    endpoint_meta = []
    if endpoint_ids:
        endpoint_meta = db.execute(select(
            MDTAudioReceipt.id, MDTAudioReceipt.source_id, MDTAudioReceipt.capture_epoch,
            MDTAudioReceipt.sequence_no, MDTAudioReceipt.capture_window_id,
            MDTAudioReceipt.coverage_first_earliest_at, MDTAudioReceipt.coverage_last_latest_at,
            MDTAudioReceipt.coverage_predecessor_latest_at,
            func.json_array_length(MDTAudioReceipt.timing_spans_json).label("span_count"),
            (func.json_typeof(MDTAudioReceipt.gap_json) == "object").label("has_gap"),
        ).where(
            MDTAudioReceipt.id.in_(endpoint_ids),
            or_(MDTAudioReceipt.coverage_first_earliest_at < cutoff,
                MDTAudioReceipt.coverage_predecessor_latest_at < cutoff),
        ).limit(MAX_SNAPSHOT_RECEIPTS + 1)).all()
    bounds = bounds or len(endpoint_meta) > MAX_SNAPSHOT_RECEIPTS
    endpoint_meta = endpoint_meta[:MAX_SNAPSHOT_RECEIPTS]
    span_count_by_id = {row.id: int(row.span_count) for row in (*candidate_meta, *endpoint_meta)}
    predecessor_ids: dict[UUID, UUID] = {}
    for meta in candidate_meta:
        if not meta.has_gap or meta.sequence_no <= 0 or meta.coverage_predecessor_latest_at is None \
                or meta.coverage_predecessor_latest_at >= cutoff:
            continue
        predecessor_row = db.execute(select(
            MDTAudioReceipt.id,
            func.json_array_length(MDTAudioReceipt.timing_spans_json).label("span_count"),
        ).where(
            MDTAudioReceipt.source_id == meta.source_id,
            MDTAudioReceipt.capture_epoch == meta.capture_epoch,
            MDTAudioReceipt.sequence_no < meta.sequence_no,
        ).order_by(MDTAudioReceipt.sequence_no.desc()).limit(1)).one_or_none()
        if predecessor_row is not None:
            predecessor_ids[meta.id] = predecessor_row.id
            span_count_by_id[predecessor_row.id] = int(predecessor_row.span_count)
    required_ids = list(dict.fromkeys([
        *(meta.id for meta in candidate_meta), *(meta.id for meta in endpoint_meta),
        *predecessor_ids.values(),
    ]))
    body_rows: dict[UUID, MDTAudioReceipt] = page_budget.setdefault("body_rows", {})
    new_ids = [rid for rid in required_ids if rid not in body_rows]
    available = max(0, MAX_PAGE_RECEIPT_BODIES - len(body_rows))
    current_span_count = sum(len(row.timing_spans_json) for row in body_rows.values()
                             if isinstance(row.timing_spans_json, list))
    new_span_count = sum(span_count_by_id.get(rid, 0) for rid in new_ids)
    if (len(new_ids) > available
            or current_span_count + new_span_count > MAX_PAGE_RECEIPT_SPANS
            or new_span_count > MAX_SNAPSHOT_SPANS):
        bounds = True
        # This cutoff is incomplete; do not materialize a partial evidence set.
        # Already cached rows may still support a fully covered cached-only read.
        new_ids = []
    if new_ids:
        loaded_rows = db.scalars(select(MDTAudioReceipt).where(MDTAudioReceipt.id.in_(new_ids))).all()
        body_rows.update({row.id: row for row in loaded_rows})
    receipt_by_id = {rid: body_rows[rid] for rid in required_ids if rid in body_rows}
    if any(len(row.timing_spans_json) != span_count_by_id.get(row.id)
           for row in receipt_by_id.values() if isinstance(row.timing_spans_json, list)):
        bounds = True
    page_budget["body_ids"].update(receipt_by_id)
    receipt_timings = {
        row.id: _receipt_timing(db, owner_id=owner_id, transcript_id=header.transcript_id,
                                row=row, cache=receipt_cache)
        for row in receipt_by_id.values()
    }
    boundary_pairs: dict[tuple[UUID, UUID, int, int], CoverageBoundaryPair] = {}
    # Candidate intra-receipt spans and indexed gap candidates.
    for current in tuple(receipt_by_id.values()):
        if current.capture_window_id not in window_ids:
            continue
        spans = current.timing_spans_json if isinstance(current.timing_spans_json, list) else []
        if current.coverage_first_earliest_at is not None and current.coverage_first_earliest_at < cutoff:
            candidate_proof = receipt_timings.get(current.id)
            if len(spans) > 1 and (candidate_proof is None or not candidate_proof.timing_seal_valid):
                bounds = True
                continue
            raw_bounds = current.timing_evidence_json.get("span_bounds") if isinstance(current.timing_evidence_json, dict) else None
            for index in range(1, len(spans)):
                if not isinstance(raw_bounds, list) or len(raw_bounds) != len(spans):
                    bounds = True
                    continue
                left_bound, right_bound = raw_bounds[index - 1], raw_bounds[index]
                left_last = left_bound.get("utc_latest") if isinstance(left_bound, dict) else None
                right_first = right_bound.get("utc_earliest") if isinstance(right_bound, dict) else None
                try:
                    possible_before_cutoff = (datetime.fromisoformat(left_last.replace("Z", "+00:00")) < cutoff
                        or datetime.fromisoformat(right_first.replace("Z", "+00:00")) < cutoff)
                except (AttributeError, TypeError, ValueError):
                    possible_before_cutoff = False
                    bounds = True
                if possible_before_cutoff:
                    boundary_pairs[(current.id, current.id, index - 1, index)] = CoverageBoundaryPair(
                        current.id, current.id, index - 1, index)
        predecessor_id = predecessor_ids.get(current.id)
        if (isinstance(current.gap_json, dict)
                and current.coverage_predecessor_latest_at is not None
                and current.coverage_predecessor_latest_at < cutoff and current.sequence_no > 0):
            predecessor = receipt_by_id.get(predecessor_id)
            if predecessor is not None and predecessor.coverage_last_latest_at is not None:
                if current.coverage_predecessor_latest_at != predecessor.coverage_last_latest_at:
                    bounds = True
                receipt_by_id[predecessor.id] = predecessor
                if len(receipt_by_id) > MAX_SNAPSHOT_RECEIPTS:
                    bounds = True
                previous_spans = predecessor.timing_spans_json if isinstance(predecessor.timing_spans_json, list) else []
                if spans and previous_spans:
                    pair = CoverageBoundaryPair(predecessor.id, current.id,
                                                len(previous_spans) - 1, 0)
                    boundary_pairs[(pair.previous_receipt_id, pair.current_receipt_id,
                                    pair.previous_span_index, pair.current_span_index)] = pair
            else:
                bounds = True
    # Reconnect endpoints are explicit first/last pointers. Empty intermediary
    # windows remain in `windows` for the pure helper's chain check.
    selected_by_scope: dict[tuple[UUID, int], list[MDTCaptureWindow]] = {}
    for row in selected_windows:
        selected_by_scope.setdefault((row.source_id, row.capture_epoch), []).append(row)
    for rows in selected_by_scope.values():
        rows.sort(key=lambda row: (row.authorized_at, row.id.int))
        # Pair neighboring receipt-bearing generations, not merely neighboring
        # window rows. Empty reconnect generations are lifecycle evidence the
        # pure helper checks in `windows`, but they have no receipt endpoint
        # from which to build a boundary pair themselves.
        receipt_bearing = [row for row in rows
                           if row.first_receipt_id is not None and row.last_receipt_id is not None]
        for left, right in zip(receipt_bearing, receipt_bearing[1:]):
            if left.last_receipt_id is None or right.first_receipt_id is None:
                continue
            left_receipt = receipt_by_id.get(left.last_receipt_id)
            right_receipt = receipt_by_id.get(right.first_receipt_id)
            if left_receipt is None or right_receipt is None:
                continue
            canonical_previous_id = db.scalar(select(MDTAudioReceipt.id).where(
                MDTAudioReceipt.source_id == right_receipt.source_id,
                MDTAudioReceipt.capture_epoch == right_receipt.capture_epoch,
                MDTAudioReceipt.sequence_no < right_receipt.sequence_no,
            ).order_by(MDTAudioReceipt.sequence_no.desc()).limit(1))
            if canonical_previous_id != left_receipt.id:
                bounds = True
                continue
            left_spans = left_receipt.timing_spans_json if isinstance(left_receipt.timing_spans_json, list) else []
            right_spans = right_receipt.timing_spans_json if isinstance(right_receipt.timing_spans_json, list) else []
            if left_spans and right_spans:
                pair = CoverageBoundaryPair(left_receipt.id, right_receipt.id,
                                            len(left_spans) - 1, 0)
                boundary_pairs[(pair.previous_receipt_id, pair.current_receipt_id,
                                pair.previous_span_index, pair.current_span_index)] = pair
    span_total = sum(len(row.timing_spans_json) for row in receipt_by_id.values()
                     if isinstance(row.timing_spans_json, list))
    bounds = bounds or len(receipt_by_id) > MAX_SNAPSHOT_RECEIPTS or span_total > MAX_SNAPSHOT_SPANS
    # Existing unhinted rows accepted before this immutable cutoff make the
    # relevant historical prefix unknown; later unhinted receipts do not.
    legacy_receipt = db.scalar(select(MDTAudioReceipt.id).where(
            MDTAudioReceipt.meeting_id == header.meeting_id,
            MDTAudioReceipt.created_at <= cutoff,
            or_(MDTAudioReceipt.capture_window_id.is_(None),
                and_(func.json_typeof(MDTAudioReceipt.gap_json) == "object",
                     MDTAudioReceipt.coverage_predecessor_latest_at.is_(None)),
                MDTAudioReceipt.coverage_first_earliest_at.is_(None),
                MDTAudioReceipt.coverage_last_latest_at.is_(None)),
        ).limit(1)) is not None
    bounds = bounds or legacy_receipt
    page_budget["body_ids"].update(receipt_by_id)
    window_by_id = {row.id: _window_evidence(row) for row in selected_windows}
    receipts = tuple(receipt_timings.values())
    selected_spans: dict[UUID, set[int]] = {}
    for pair in boundary_pairs.values():
        selected_spans.setdefault(pair.previous_receipt_id, set()).add(pair.previous_span_index)
        selected_spans.setdefault(pair.current_receipt_id, set()).add(pair.current_span_index)
    selected_receipt_ids = set(selected_spans)
    selected_span_keys = {(receipt_id, span_index)
                          for receipt_id, indices in selected_spans.items()
                          for span_index in indices}
    page_receipt_ids = page_budget["selected_receipt_ids"]
    page_span_keys = page_budget["selected_span_keys"]
    page_exceeded = (
        len(page_receipt_ids | selected_receipt_ids) > MAX_PAGE_SELECTED_RECEIPTS
        or len(page_span_keys | selected_span_keys) > MAX_PAGE_SELECTED_SPANS
    )
    if page_exceeded:
        bounds = True
    else:
        page_receipt_ids.update(selected_receipt_ids)
        page_span_keys.update(selected_span_keys)
    selected_by_id = {receipt.receipt_id: receipt for receipt in receipts}
    verified_by_id = {}
    if not bounds:
        for receipt_id, indices in selected_spans.items():
            timing = selected_by_id.get(receipt_id)
            window = window_by_id.get(timing.capture_window_id) if timing else None
            proof_cache = page_budget["proof_cache"]
            proof = (_verified_receipt(timing, window, selected_span_indices=frozenset(indices),
                                      proof_cache=proof_cache)
                     if timing is not None and window is not None else None)
            if proof is None:
                bounds = True
                continue
            verified_by_id[receipt_id] = proof
            row = receipt_by_id[receipt_id]
            last_index = len(timing.spans) - 1
            if 0 in indices:
                first_at = _boundary(proof, 0, first=True)
                if first_at is None or row.coverage_first_earliest_at != first_at:
                    bounds = True
            if last_index in indices:
                last_at = _boundary(proof, last_index, first=False)
                if last_at is None or row.coverage_last_latest_at != last_at:
                    bounds = True
        for pair in boundary_pairs.values():
            if pair.previous_receipt_id == pair.current_receipt_id:
                continue
            previous = verified_by_id.get(pair.previous_receipt_id)
            current = receipt_by_id.get(pair.current_receipt_id)
            if previous is None or current is None:
                bounds = True
                continue
            predecessor_at = _boundary(previous, pair.previous_span_index, first=False)
            if predecessor_at is None or current.coverage_predecessor_latest_at != predecessor_at:
                bounds = True
    if page_exceeded:
        bounds = True
        boundary_input = ()
        receipts = ()
    else:
        boundary_input = tuple(boundary_pairs.values())
    evaluation = derive_snapshot_capture_coverage(
        transcript_id=header.transcript_id, meeting_id=header.meeting_id,
        coverage_version=header.recording_coverage_version, windows=windows,
        receipts=receipts, boundary_pairs=boundary_input,
        snapshot_cutoff_at=cutoff, input_complete=not bounds,
        bounds_exceeded=bounds, proof_cache=page_budget["proof_cache"],
    )
    events_q = select(MDTPatientSwitchEvent.id, MDTPatientSwitchEvent.selected_at,
                      MDTPatientSwitchEvent.event_order, MDTPatientSwitchEvent.selected_patient_id).where(
        MDTPatientSwitchEvent.meeting_id == header.meeting_id,
        MDTPatientSwitchEvent.selected_at <= cutoff,
    ).order_by(MDTPatientSwitchEvent.event_order).limit(MAX_PATIENT_SWITCHES + 1)
    event_rows = db.execute(events_q).all()
    event_bounds = len(event_rows) > MAX_PATIENT_SWITCHES
    event_rows = event_rows[:MAX_PATIENT_SWITCHES]
    switches = tuple(PatientSwitch(event_id=r[0], at=r[1], event_order=r[2], patient_id=r[3]) for r in event_rows)
    # Timeline prefix validity is established by its contiguous event order.
    timeline_valid = not event_bounds and all(row.event_order == i + 1 for i, row in enumerate(event_rows))
    patient_warnings = []
    unknown_reasons = list(evaluation.unknown_reasons)
    fully_evaluated = evaluation.evaluation_complete and not event_bounds
    for gap in evaluation.findings:
        if gap.kind == "coverage_unknown":
            continue
        overlap = intersect_gap_with_patient_timeline(
            gap, switches=switches, timeline_valid=timeline_valid,
            snapshot_cutoff_at=cutoff, input_complete=not event_bounds,
            bounds_exceeded=event_bounds,
        )
        fully_evaluated = fully_evaluated and overlap.evaluation_complete
        unknown_reasons.extend(overlap.unknown_reasons)
        patient_warnings.extend(
            (warning, gap) for warning in overlap.warnings
            if warning.patient_id == header.patient_id
        )
    return patient_warnings, not fully_evaluated, tuple(dict.fromkeys(unknown_reasons)), evaluation.findings


def _persist_snapshot_warnings(db: Session, *, header: MDTPatientSourceSnapshot, warnings) -> None:
    # PostgreSQL uniqueness makes retries safe without taking transaction ownership.
    if warnings:
        from sqlalchemy.dialects.postgresql import insert
        statement = insert(MDTPatientCoverageWarning).values([{
            "id": __import__("uuid").uuid4(), "snapshot_id": header.id,
            "transcript_id": header.transcript_id, "meeting_id": header.meeting_id,
            "source_id": item.source_id, "evidence_id": item.evidence_id,
            "kind": gap.kind,
            "interval_start": item.overlap_start, "interval_end": item.overlap_end,
            "confidence": gap.confidence, "created_at": utcnow(),
        } for item, gap in warnings[:MAX_PROJECTION_WARNINGS]]).on_conflict_do_nothing(
            constraint="uq_mdt_patient_coverage_warning_evidence")
        db.execute(statement)


def reconcile_snapshot_recording_coverage(db: Session, *, owner_id: UUID,
                                          header: MDTPatientSourceSnapshot) -> dict[str, object]:
    """Idempotently attach warnings for exactly one immutable snapshot prefix."""
    if header.recording_coverage_version is None:
        return {"unknown": True, "reasons": ["legacy_snapshot"]}
    warnings, unknown, reasons, _findings = _load_snapshot_evaluation(db, owner_id=owner_id, header=header)
    _persist_snapshot_warnings(db, header=header, warnings=warnings)
    return {"unknown": unknown or len(warnings) > MAX_PROJECTION_WARNINGS,
            "reasons": list(reasons)[:8]}


def _warning_projection(db: Session, *, owner_id: UUID, snapshot_ids: list[UUID]) -> dict[UUID, dict[str, object]]:
    result = {sid: {"recording_coverage_status_unknown": False,
                    "recording_coverage_warnings": [],
                    "recording_coverage_warnings_truncated": False}
              for sid in snapshot_ids}
    if not snapshot_ids:
        return result
    headers = db.scalars(select(MDTPatientSourceSnapshot).where(
        MDTPatientSourceSnapshot.id.in_(snapshot_ids))).all()
    receipt_cache: dict[tuple[UUID, UUID], ReceiptTiming] = {}
    page_budget: dict[str, object] = {
        "body_ids": set(), "body_rows": {}, "selected_receipt_ids": set(),
        "selected_span_keys": set(), "proof_cache": CoverageProofCache(),
    }
    room_context = _room_window_context(
        db, transcript_id=headers[0].transcript_id, meeting_id=headers[0].meeting_id,
    )
    for header in sorted(headers, key=lambda item: item.created_at):
        if header.recording_coverage_version is None:
            result[header.id]["recording_coverage_status_unknown"] = True
            continue
        warnings, state_unknown, reasons, _findings = _load_snapshot_evaluation(
            db, owner_id=owner_id, header=header, receipt_cache=receipt_cache,
            page_budget=page_budget, room_context=room_context,
        )
        _persist_snapshot_warnings(db, header=header, warnings=warnings)
        state = {"unknown": state_unknown, "reasons": reasons}
        result[header.id]["recording_coverage_status_unknown"] = state["unknown"]
        if len(warnings) > MAX_PROJECTION_WARNINGS:
            result[header.id]["recording_coverage_warnings_truncated"] = True
    for sid in snapshot_ids:
        rows = db.execute(select(MDTPatientCoverageWarning, MDTSource.label_encrypted).join(
            MDTSource, (MDTSource.id == MDTPatientCoverageWarning.source_id)
            & (MDTSource.meeting_id == MDTPatientCoverageWarning.meeting_id),
        ).where(MDTPatientCoverageWarning.snapshot_id == sid)
          .order_by(MDTPatientCoverageWarning.interval_start, MDTPatientCoverageWarning.id)
          .limit(MAX_PROJECTION_WARNINGS + 1)).all()
        projection = result[sid]
        for count, (warning, encrypted_label) in enumerate(rows, start=1):
            if count > MAX_PROJECTION_WARNINGS:
                projection["recording_coverage_warnings_truncated"] = True
                continue
            if not is_encrypted_envelope(encrypted_label):
                raise AppError(500, "mdt_content_encryption_invalid", "Encrypted source label is unavailable")
            label = decrypt_text_for_owner(db, owner_user_id=owner_id, table="mdt_sources",
                                           field="label_encrypted", record_id=warning.source_id,
                                           stored_value=encrypted_label)
            projection["recording_coverage_warnings"].append({
                "evidence_id": warning.evidence_id, "source_id": warning.source_id,
                "source_label": label, "kind": warning.kind,
                "interval_start": warning.interval_start, "interval_end": warning.interval_end,
                "confidence": warning.confidence,
            })
    return result


def _processing_projection(db: Session, *, owner_id: UUID, meeting_id: UUID) -> tuple[list[dict[str, object]], bool]:
    # Restrict the aggregate to receipts owned by this meeting; result/job payload
    # columns are not loaded and erased receipts are excluded.
    pending = func.count(MDTAudioReceipt.id).filter(TranscriptIngestionJob.status.in_(
        [TranscriptIngestionJobStatus.queued, TranscriptIngestionJobStatus.processing],
    ))
    failed = func.count(MDTAudioReceipt.id).filter(
        TranscriptIngestionJob.status == TranscriptIngestionJobStatus.failed,
    )
    rows = db.execute(select(MDTAudioReceipt.source_id, MDTSource.label_encrypted,
                             pending.label("pending_count"), failed.label("failed_count"))
        .join(MDTSource, (MDTSource.id == MDTAudioReceipt.source_id)
              & (MDTSource.meeting_id == MDTAudioReceipt.meeting_id))
        .join(TranscriptIngestionJob, TranscriptIngestionJob.id == MDTAudioReceipt.ingestion_job_id)
        .where(MDTAudioReceipt.meeting_id == meeting_id,
               TranscriptIngestionJob.status.in_([TranscriptIngestionJobStatus.queued,
                   TranscriptIngestionJobStatus.processing, TranscriptIngestionJobStatus.failed]),
               ~select(MDTContributionErasedAudioRange.id).where(
                   MDTContributionErasedAudioRange.receipt_id == MDTAudioReceipt.id).exists())
        .where(~select(MDTContributionErasedRange.id)
            .join(MDTTranscriptionResult, MDTTranscriptionResult.id == MDTContributionErasedRange.result_id)
            .where(MDTTranscriptionResult.receipt_id == MDTAudioReceipt.id).exists())
        .group_by(MDTAudioReceipt.source_id, MDTSource.label_encrypted)
        .order_by(MDTAudioReceipt.source_id).limit(MAX_PROCESSING_SOURCES + 1)).all()
    truncated = len(rows) > MAX_PROCESSING_SOURCES
    output = []
    for source_id, encrypted_label, pending_count, failed_count in rows[:MAX_PROCESSING_SOURCES]:
        if not is_encrypted_envelope(encrypted_label):
            raise AppError(500, "mdt_content_encryption_invalid", "Encrypted source label is unavailable")
        label = decrypt_text_for_owner(
            db, owner_user_id=owner_id, table="mdt_sources", field="label_encrypted",
            record_id=source_id, stored_value=encrypted_label)
        output.append({"source_id": source_id, "source_label": label,
                       "pending_count": int(pending_count), "failed_count": int(failed_count)})
    return output, truncated


def _load_host_room_evaluation(db: Session, *, owner_id: UUID, transcript_id: UUID,
                               meeting_id: UUID, coverage_version: int | None,
                               proof_cache: CoverageProofCache):
    windows_rows = db.scalars(select(MDTCaptureWindow).where(
        MDTCaptureWindow.transcript_id == transcript_id,
        MDTCaptureWindow.meeting_id == meeting_id,
    ).order_by(MDTCaptureWindow.authorized_at, MDTCaptureWindow.id)
        .limit(MAX_WINDOWS + 1)).all()
    bounds = len(windows_rows) > MAX_WINDOWS
    windows_rows = windows_rows[:MAX_WINDOWS]
    untracked_history = db.scalar(select(MDTAudioReceipt.id).where(
        MDTAudioReceipt.meeting_id == meeting_id,
        MDTAudioReceipt.created_at <= utcnow(),
        or_(MDTAudioReceipt.capture_window_id.is_(None),
            MDTAudioReceipt.coverage_first_earliest_at.is_(None),
            MDTAudioReceipt.coverage_last_latest_at.is_(None),
            and_(func.json_typeof(MDTAudioReceipt.gap_json) == "object",
                 MDTAudioReceipt.coverage_predecessor_latest_at.is_(None))),
    ).limit(1)) is not None
    bounds = bounds or untracked_history
    ids = [row.id for row in windows_rows]
    endpoints = {value for row in windows_rows for value in (row.first_receipt_id, row.last_receipt_id) if value}
    candidate_meta = db.execute(select(
        MDTAudioReceipt.id, MDTAudioReceipt.source_id,
        MDTAudioReceipt.capture_epoch, MDTAudioReceipt.sequence_no,
        func.json_array_length(MDTAudioReceipt.timing_spans_json).label("span_count"),
    ).where(
        MDTAudioReceipt.capture_window_id.in_(ids),
        or_(func.json_typeof(MDTAudioReceipt.gap_json) == "object",
            func.json_array_length(MDTAudioReceipt.timing_spans_json) > 1,
            MDTAudioReceipt.id.in_(endpoints) if endpoints else False),
    ).order_by(MDTAudioReceipt.source_id, MDTAudioReceipt.capture_epoch,
               MDTAudioReceipt.sequence_no).limit(MAX_SNAPSHOT_RECEIPTS + 1)).all() if ids else []
    bounds = bounds or len(candidate_meta) > MAX_SNAPSHOT_RECEIPTS
    candidate_meta = candidate_meta[:MAX_SNAPSHOT_RECEIPTS]
    predecessor_ids: dict[UUID, UUID] = {}
    body_span_counts = {row.id: int(row.span_count) for row in candidate_meta}
    for current in candidate_meta:
        if current.sequence_no <= 0:
            continue
        previous_row = db.execute(select(
            MDTAudioReceipt.id,
            func.json_array_length(MDTAudioReceipt.timing_spans_json).label("span_count"),
        ).where(
            MDTAudioReceipt.source_id == current.source_id,
            MDTAudioReceipt.capture_epoch == current.capture_epoch,
            MDTAudioReceipt.sequence_no < current.sequence_no,
        ).order_by(MDTAudioReceipt.sequence_no.desc()).limit(1)).one_or_none()
        if previous_row is None:
            bounds = True
            continue
        predecessor_ids[current.id] = previous_row.id
        body_span_counts[previous_row.id] = int(previous_row.span_count)
    body_ids = list(dict.fromkeys([*(row.id for row in candidate_meta), *predecessor_ids.values()]))
    if (len(body_ids) > MAX_SNAPSHOT_RECEIPTS
            or sum(body_span_counts.get(rid, 0) for rid in body_ids) > MAX_SNAPSHOT_SPANS):
        bounds = True
        body_ids = []
    body_rows = db.scalars(select(MDTAudioReceipt).where(MDTAudioReceipt.id.in_(body_ids))).all() if body_ids else []
    receipt_by_id = {row.id: row for row in body_rows}
    receipt_pairs = [ReceiptPair(previous_id, current_id)
                     for current_id, previous_id in predecessor_ids.items()
                     if current_id in receipt_by_id and previous_id in receipt_by_id]
    receipt_cache: dict[tuple[UUID, UUID], ReceiptTiming] = {}
    receipts = tuple(_receipt_timing(db, owner_id=owner_id, transcript_id=transcript_id,
                                    row=row, cache=receipt_cache)
                     for row in receipt_by_id.values())
    result = derive_capture_coverage(
        transcript_id=transcript_id, meeting_id=meeting_id,
        coverage_version=coverage_version,
        windows=tuple(_window_evidence(row) for row in windows_rows),
        receipts=receipts, receipt_pairs=tuple(receipt_pairs),
        input_complete=not bounds, bounds_exceeded=bounds, now=utcnow(),
        proof_cache=proof_cache,
    )
    return result


def host_recording_coverage(db: Session, *, owner: User, transcript_id: UUID,
                            meeting_id: UUID) -> dict[str, object]:
    root, meeting = _meeting_scope(db, owner=owner, transcript_id=transcript_id, lock=False)
    if meeting.id != meeting_id:
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    # Evaluate current source history directly, including rooms with no draft.
    cutoff = utcnow()
    room_evaluation = _load_host_room_evaluation(
        db, owner_id=owner.id, transcript_id=transcript_id,
        meeting_id=meeting_id, coverage_version=meeting.capture_coverage_version,
        proof_cache=CoverageProofCache(),
    )
    unknown, reasons, findings = (not room_evaluation.evaluation_complete,
                                  room_evaluation.unknown_reasons, room_evaluation.findings)
    source_ids = {finding.source_id for finding in findings if finding.source_id is not None}
    source_rows = db.execute(select(MDTSource.id, MDTSource.label_encrypted).where(
        MDTSource.meeting_id == meeting_id, MDTSource.id.in_(source_ids or {UUID(int=0)}),
    )).all()
    labels: dict[UUID, str] = {}
    for source_id, encrypted_label in source_rows:
        if not is_encrypted_envelope(encrypted_label):
            raise AppError(500, "mdt_content_encryption_invalid", "Encrypted source label is unavailable")
        labels[source_id] = decrypt_text_for_owner(
            db, owner_user_id=owner.id, table="mdt_sources", field="label_encrypted",
            record_id=source_id, stored_value=encrypted_label,
        )
    all_warnings = [{
        "evidence_id": finding.evidence_id, "source_id": finding.source_id,
        "source_label": labels[finding.source_id], "kind": finding.kind,
        "interval_start": finding.start_at, "interval_end": finding.end_at,
        "confidence": finding.confidence,
    } for finding in findings if finding.source_id in labels]
    warnings = all_warnings[:MAX_PROJECTION_WARNINGS]
    processing, processing_truncated = _processing_projection(db, owner_id=owner.id, meeting_id=meeting_id)
    result = {"status_unknown": unknown, "warnings": warnings,
              "warnings_truncated": len(all_warnings) > MAX_PROJECTION_WARNINGS,
              "unknown_reasons": list(reasons)[:8],
              "processing": processing, "processing_truncated": processing_truncated}
    # Recheck canonical ownership, active role, root retention and room liveness
    # after bounded crypto/proof work and immediately before returning labels.
    fresh_root, fresh_meeting = _meeting_scope(
        db, owner=owner, transcript_id=transcript_id, lock=True,
    )
    if fresh_meeting.id != meeting_id or fresh_root.owner_user_id != owner.id:
        raise AppError(404, "mdt_room_not_found", "Meeting was not found")
    enforce_mdt_room_liveness(db, transcript_id=transcript_id, meeting_id=meeting_id)
    return result


def draft_recording_coverage(db: Session, *, owner_id: UUID, snapshot_ids: list[UUID]) -> dict[UUID, dict[str, object]]:
    return _warning_projection(db, owner_id=owner_id, snapshot_ids=snapshot_ids)
