"""Pure, conservative MDT recording-coverage evidence calculations.

The caller loads canonical, root-scoped rows and verifies each receipt's
``timing_evidence_fingerprint`` before constructing ``ReceiptTiming``. The
explicit ``timing_seal_valid`` bit records that external verification. This
module rechecks the bounded evidence shape and recomputes every UTC envelope;
it never treats arbitrary client timestamps as proof.

Outputs contain opaque IDs, warning kinds and conservative intervals only.
They never contain names, transcript text, audio, speaker labels or activity.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal
from uuid import UUID, NAMESPACE_URL, uuid5

from app.errors import AppError
from app.services.mdt_capture_clock import MDTClockAnchor, MDTUTCEnvelope, verify_mdt_turn_clock
from app.services.mdt_ingestion import _is_verified_timing_evidence_shape
from app.services.telehealth_audio import MAX_SPANS_PER_PART

MAX_WINDOWS = 4096
MAX_RECEIPTS = 65_536
MAX_RECEIPT_PAIRS = 65_536
MAX_SPANS_PER_RECEIPT = MAX_SPANS_PER_PART
MAX_PATIENT_SWITCHES = 256
MAX_FINDINGS = 16_384
_UTC = timezone.utc

FindingKind = Literal[
    "recording_gap", "source_unavailable", "capture_unconfirmed",
    "unconfirmed_tail", "coverage_unknown",
]
Confidence = Literal["certain", "unknown"]


@dataclass(frozen=True, slots=True)
class ReceiptSpan:
    """One accepted file-sample/frame mapping from sealed receipt metadata."""

    file_start_sample: int
    file_end_sample: int
    frame_start: int
    frame_end: int


@dataclass(frozen=True, slots=True)
class ReceiptTiming:
    """Bounded receipt fields plus evidence already seal-checked by the loader."""

    receipt_id: UUID
    transcript_id: UUID
    meeting_id: UUID
    source_id: UUID
    capture_epoch: int
    generation_id: UUID | None
    capture_window_id: UUID | None
    sequence_no: int
    first_sample_offset: int
    sample_count: int
    spans: tuple[ReceiptSpan, ...]
    timing_evidence: object
    timing_seal_valid: bool


@dataclass(frozen=True, slots=True)
class CaptureWindowEvidence:
    """Content-free lifecycle and accepted-position fields for one generation."""

    window_id: UUID
    transcript_id: UUID
    meeting_id: UUID
    source_id: UUID
    capture_epoch: int
    authorized_at: datetime
    first_receipt_id: UUID | None = None
    first_sequence_no: int | None = None
    first_sample_offset: int | None = None
    first_frame: int | None = None
    last_receipt_id: UUID | None = None
    last_sequence_no: int | None = None
    last_sample_end: int | None = None
    last_frame: int | None = None
    ended_at: datetime | None = None
    end_observed_at: datetime | None = None
    clock_regressed: bool = False
    terminal_reason: str | None = None
    finalization_outcome: str | None = None
    finalized_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class ReceiptPair:
    """An explicit canonical predecessor/current receipt relationship.

    The DB loader must construct these from indexed predecessor queries. The
    calculation never assumes that adjacent input list entries are neighbors.
    """

    previous_receipt_id: UUID
    current_receipt_id: UUID


@dataclass(frozen=True, slots=True)
class CoverageFinding:
    evidence_id: UUID
    kind: FindingKind
    confidence: Confidence
    transcript_id: UUID | None
    meeting_id: UUID | None
    source_id: UUID | None
    capture_epoch: int | None
    generation_ids: tuple[UUID, ...] = ()
    receipt_ids: tuple[UUID, ...] = ()
    span_indices: tuple[int, ...] = ()
    start_at: datetime | None = None
    end_at: datetime | None = None
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class CoverageEvaluation:
    """A complete evaluation says the supplied evidence scope was examined.

    It does not assert that recording itself was complete.
    """

    evaluation_complete: bool
    findings: tuple[CoverageFinding, ...]
    unknown_reasons: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class PatientSwitch:
    event_id: UUID
    at: datetime
    event_order: int
    patient_id: UUID | None


@dataclass(frozen=True, slots=True)
class PatientGapWarning:
    evidence_id: UUID
    coverage_evidence_id: UUID
    patient_id: UUID
    overlap_start: datetime
    overlap_end: datetime
    source_id: UUID


@dataclass(frozen=True, slots=True)
class PatientOverlapEvaluation:
    evaluation_complete: bool
    warnings: tuple[PatientGapWarning, ...]
    unknown_reasons: tuple[str, ...]


class CoverageProofCache:
    """A fresh authorized-request cache of deterministic clock calculations.

    This stores no authorization decisions or receipt-validity results. The
    evaluator still checks seal flags, scope and canonical saved bounds on
    every call. Do not retain this object across requests or sessions.
    """

    __slots__ = ("__clock_envelopes",)

    def __init__(self) -> None:
        self.__clock_envelopes: dict[tuple, MDTUTCEnvelope] = {}

    def _clock(self, **kwargs) -> MDTUTCEnvelope:
        # Type-tag values so bool/int equality cannot reuse a valid integer
        # calculation for malformed clock inputs. Anchor objects are frozen;
        # type-tag their fields as well rather than trusting dataclass equality.
        key_parts = []
        try:
            for name, value in sorted(kwargs.items()):
                original_type = type(value)
                if name == "anchors":
                    value = tuple((type(anchor), tuple((type(field), field) for field in (
                        anchor.source_id, anchor.capture_epoch, anchor.challenge_id,
                        anchor.issued_at, anchor.acknowledged_at, anchor.frame,
                    ))) for anchor in value)
                key_parts.append((name, original_type, value))
        except (AttributeError, TypeError):
            return verify_mdt_turn_clock(**kwargs)
        key = tuple(key_parts)
        try:
            cached = self.__clock_envelopes.get(key)
        except TypeError:
            # Malformed unhashable input must go through the real validator.
            return verify_mdt_turn_clock(**kwargs)
        if cached is None:
            cached = verify_mdt_turn_clock(**kwargs)
            self.__clock_envelopes[key] = cached
        return cached


def _clock_envelope(*, proof_cache: CoverageProofCache | None = None, **kwargs) -> MDTUTCEnvelope:
    # Never accept a caller-supplied mapping or an overriding subclass as proof.
    if type(proof_cache) is CoverageProofCache:
        return proof_cache._clock(**kwargs)
    return verify_mdt_turn_clock(**kwargs)


@dataclass(frozen=True, slots=True)
class _VerifiedReceipt:
    receipt: ReceiptTiming
    intake_at: datetime
    source_activated_at: datetime
    recording_started_at: datetime
    source_mute_boundary: datetime
    anchors: tuple[MDTClockAnchor, ...]
    envelopes: tuple[MDTUTCEnvelope | None, ...]
    proof_cache: CoverageProofCache | None = None


def _aware(value: object) -> datetime | None:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        return None
    try:
        return value.astimezone(_UTC)
    except (OverflowError, ValueError):
        return None


def _parse_iso(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return _aware(parsed)


def _finding_id(*parts: object) -> UUID:
    return uuid5(NAMESPACE_URL, "openscribe:mdt-coverage:" + ":".join(str(part) for part in parts))


def _unknown(
    *, reason: str, transcript_id: UUID | None, meeting_id: UUID | None,
    source_id: UUID | None = None, capture_epoch: int | None = None,
    generation_ids: tuple[UUID, ...] = (), receipt_ids: tuple[UUID, ...] = (),
    span_indices: tuple[int, ...] = (),
) -> CoverageFinding:
    return CoverageFinding(
        evidence_id=_finding_id("unknown", transcript_id, meeting_id, source_id,
                                capture_epoch, *generation_ids, *receipt_ids, *span_indices, reason),
        kind="coverage_unknown", confidence="unknown", transcript_id=transcript_id,
        meeting_id=meeting_id, source_id=source_id, capture_epoch=capture_epoch,
        generation_ids=generation_ids, receipt_ids=receipt_ids, span_indices=span_indices,
        reason=reason,
    )


def _valid_scope_uuid(value: object) -> bool:
    return isinstance(value, UUID)


def _verified_receipt(
    receipt: ReceiptTiming, window: CaptureWindowEvidence,
    *, selected_span_indices: frozenset[int] | None = None,
    proof_cache: CoverageProofCache | None = None,
) -> _VerifiedReceipt | None:
    if (not isinstance(receipt, ReceiptTiming) or type(receipt.timing_seal_valid) is not bool
            or receipt.timing_seal_valid is not True):
        return None
    if (receipt.transcript_id != window.transcript_id or receipt.meeting_id != window.meeting_id
            or receipt.source_id != window.source_id or receipt.capture_epoch != window.capture_epoch
            or receipt.generation_id != window.window_id or receipt.capture_window_id != window.window_id):
        return None
    evidence = receipt.timing_evidence
    if not _is_verified_timing_evidence_shape(evidence):
        return None
    if not isinstance(evidence, dict):
        return None
    if evidence.get("source_generation_id") != str(window.window_id):
        return None
    intake_at = _parse_iso(evidence.get("intake_at"))
    source_activated_at = _parse_iso(evidence.get("source_activated_at"))
    recording_started_at = _parse_iso(evidence.get("recording_started_at"))
    source_mute_boundary = _parse_iso(evidence.get("source_mute_boundary"))
    authorized_at = _aware(window.authorized_at)
    if (intake_at is None or source_activated_at is None or recording_started_at is None
            or source_mute_boundary is None or authorized_at is None or source_activated_at != authorized_at):
        return None
    raw_anchors = evidence.get("calibration_anchors")
    try:
        anchors = tuple(MDTClockAnchor(
            source_id=receipt.source_id,
            capture_epoch=receipt.capture_epoch,
            challenge_id=UUID(row["challenge_id"]),
            frame=row["frame"],
            issued_at=_parse_iso(row["issued_at"]),
            acknowledged_at=_parse_iso(row["acknowledged_at"]),
        ) for row in raw_anchors)
    except (ValueError, TypeError, KeyError, AttributeError):
        return None
    if any(anchor.issued_at is None or anchor.acknowledged_at is None for anchor in anchors):
        return None
    if (type(receipt.capture_epoch) is not int or receipt.capture_epoch < 1
            or type(receipt.sequence_no) is not int or receipt.sequence_no < 0
            or type(receipt.first_sample_offset) is not int or receipt.first_sample_offset < 0
            or type(receipt.sample_count) is not int or receipt.sample_count <= 0
            or not isinstance(receipt.spans, tuple) or not 1 <= len(receipt.spans) <= MAX_SPANS_PER_RECEIPT):
        return None
    raw_bounds = evidence.get("span_bounds")
    raw_possible = evidence.get("possible_utc_envelopes")
    if not isinstance(raw_bounds, list) or len(raw_bounds) != len(receipt.spans):
        return None
    if not isinstance(raw_possible, list) or len(raw_possible) != len(receipt.spans):
        return None
    latest_frame = max((span.frame_end for span in receipt.spans
                        if isinstance(span, ReceiptSpan) and type(span.frame_end) is int), default=-1)
    envelopes: list[MDTUTCEnvelope | None] = []
    prior_file_end = prior_frame_end = -1
    for index, (span, bound, possible) in enumerate(zip(receipt.spans, raw_bounds, raw_possible, strict=True)):
        if (not isinstance(span, ReceiptSpan)
                or any(type(value) is not int or value < 0 for value in (
                    span.file_start_sample, span.file_end_sample, span.frame_start, span.frame_end,
                ))
                or span.file_end_sample <= span.file_start_sample
                or span.file_end_sample > receipt.sample_count
                or span.frame_end <= span.frame_start
                or span.frame_end - span.frame_start != span.file_end_sample - span.file_start_sample
                or span.file_start_sample < prior_file_end or span.frame_start < prior_frame_end
                or not isinstance(bound, dict) or not isinstance(possible, dict)):
            return None
        prior_file_end, prior_frame_end = span.file_end_sample, span.frame_end
        if (bound.get("file_start_sample") != span.file_start_sample
                or bound.get("file_end_sample") != span.file_end_sample
                or bound.get("frame_start") != span.frame_start
                or bound.get("frame_end") != span.frame_end):
            return None
        if selected_span_indices is not None and index not in selected_span_indices:
            envelopes.append(None)
            continue
        try:
            envelope = _clock_envelope(
                proof_cache=proof_cache,
                source_id=receipt.source_id, capture_epoch=receipt.capture_epoch,
                anchors=anchors, turn_start_frame=span.frame_start,
                turn_end_frame=span.frame_end, recording_start_frame=0,
                recording_end_frame=latest_frame, intake_at=intake_at, now=intake_at,
            )
        except (AppError, TypeError, ValueError, OverflowError):
            return None
        if (bound.get("utc_earliest") != envelope.earliest.isoformat().replace("+00:00", "Z")
                or bound.get("utc_latest") != envelope.latest.isoformat().replace("+00:00", "Z")
                or possible != {"utc_earliest": bound.get("utc_earliest"), "utc_latest": bound.get("utc_latest")}):
            # Stored ISO fractions may be normalized differently; compare parsed
            # aware instants after checking the envelope pair's exact shape.
            stored_earliest = _parse_iso(bound.get("utc_earliest"))
            stored_latest = _parse_iso(bound.get("utc_latest"))
            if (stored_earliest != envelope.earliest or stored_latest != envelope.latest
                    or possible != {"utc_earliest": bound.get("utc_earliest"),
                                    "utc_latest": bound.get("utc_latest")}):
                return None
        if envelope.earliest <= recording_started_at or envelope.earliest <= source_mute_boundary:
            return None
        if source_activated_at is not None and envelope.earliest <= source_activated_at:
            return None
        envelopes.append(envelope)
    return _VerifiedReceipt(receipt, intake_at, source_activated_at,
                            recording_started_at, source_mute_boundary, anchors,
                            tuple(envelopes), proof_cache)


def _boundary(
    verified: _VerifiedReceipt, span_index: int, *, first: bool,
) -> datetime | None:
    envelope = _boundary_envelope(verified, span_index, first=first)
    if envelope is None:
        return None
    return envelope.earliest if first else envelope.latest


def _boundary_envelope(
    verified: _VerifiedReceipt, span_index: int, *, first: bool,
) -> MDTUTCEnvelope | None:
    span = verified.receipt.spans[span_index]
    frame = span.frame_start if first else span.frame_end - 1
    try:
        envelope = recompute_capture_boundary_envelope(
            source_id=verified.receipt.source_id,
            capture_epoch=verified.receipt.capture_epoch,
            anchors=verified.anchors, frame=frame,
            recording_end_frame=max(item.frame_end for item in verified.receipt.spans),
            intake_at=verified.intake_at, proof_cache=verified.proof_cache,
        )
    except (AppError, TypeError, ValueError, OverflowError):
        return None
    whole = verified.envelopes[span_index]
    if whole is None or envelope.earliest < whole.earliest or envelope.latest > whole.latest:
        return None
    return envelope


def _warning(
    *, kind: FindingKind, confidence: Confidence, transcript_id: UUID,
    meeting_id: UUID, source_id: UUID, capture_epoch: int,
    generation_ids: tuple[UUID, ...], receipt_ids: tuple[UUID, ...],
    span_indices: tuple[int, ...] = (), start_at: datetime | None = None,
    end_at: datetime | None = None, reason: str | None = None,
) -> CoverageFinding:
    identity = _finding_id(kind, transcript_id, meeting_id, source_id, capture_epoch,
                           *generation_ids, *receipt_ids, *span_indices)
    return CoverageFinding(identity, kind, confidence, transcript_id, meeting_id,
                           source_id, capture_epoch, generation_ids, receipt_ids,
                           span_indices, start_at, end_at, reason)


def _window_clock_valid(window: CaptureWindowEvidence) -> bool:
    authorized = _aware(window.authorized_at)
    ended = _aware(window.ended_at) if window.ended_at is not None else None
    observed = _aware(window.end_observed_at) if window.end_observed_at is not None else None
    if (type(window.clock_regressed) is not bool or window.clock_regressed
            or authorized is None
            or (window.ended_at is not None and ended is None)
            or (window.end_observed_at is not None and observed is None)):
        return False
    if ended is not None and ended < authorized:
        return False
    if (window.terminal_reason is None) != (ended is None):
        return False
    if window.terminal_reason is not None and observed is None:
        return False
    return True


def _window_positions_match(window: CaptureWindowEvidence, receipts: list[ReceiptTiming]) -> bool:
    if not receipts:
        return all(value is None for value in (
            window.first_receipt_id, window.first_sequence_no, window.first_sample_offset, window.first_frame,
            window.last_receipt_id, window.last_sequence_no, window.last_sample_end, window.last_frame,
        ))
    first = min(receipts, key=lambda item: (item.sequence_no, item.receipt_id.int))
    last = max(receipts, key=lambda item: (item.sequence_no, item.receipt_id.int))
    first_frame = min((span.frame_start for span in first.spans if isinstance(span, ReceiptSpan)), default=None)
    last_frame = max((span.frame_end for span in last.spans if isinstance(span, ReceiptSpan)), default=None)
    return (
        window.first_receipt_id == first.receipt_id
        and window.first_sequence_no == first.sequence_no
        and window.first_sample_offset == first.first_sample_offset
        and window.first_frame == first_frame
        and window.last_receipt_id == last.receipt_id
        and window.last_sequence_no == last.sequence_no
        and window.last_sample_end == last.first_sample_offset + last.sample_count
        and window.last_frame == last_frame
    )


def derive_capture_coverage(
    *, transcript_id: UUID, meeting_id: UUID, coverage_version: int | None,
    windows: tuple[CaptureWindowEvidence, ...], receipts: tuple[ReceiptTiming, ...],
    receipt_pairs: tuple[ReceiptPair, ...], input_complete: bool,
    bounds_exceeded: bool, now: datetime | None = None,
    proof_cache: CoverageProofCache | None = None,
) -> CoverageEvaluation:
    """Derive only explicit gaps supported by sealed source timing evidence.

    ``input_complete`` is a loader assertion for this bounded evaluation scope,
    never a claim that recording completed. ``now`` is accepted for stable API
    symmetry but sealed ``intake_at`` is the clock helper's authoritative now.
    """
    del now
    if (not isinstance(transcript_id, UUID) or not isinstance(meeting_id, UUID)
            or type(input_complete) is not bool or type(bounds_exceeded) is not bool
            or not isinstance(windows, tuple) or not isinstance(receipts, tuple)
            or not isinstance(receipt_pairs, tuple)):
        return CoverageEvaluation(False, (_unknown(reason="invalid_input", transcript_id=None,
            meeting_id=None),), ("invalid_input",))
    if (len(windows) > MAX_WINDOWS or len(receipts) > MAX_RECEIPTS
            or len(receipt_pairs) > MAX_RECEIPT_PAIRS or bounds_exceeded):
        finding = _unknown(reason="coverage_bound_exceeded", transcript_id=transcript_id,
                           meeting_id=meeting_id)
        return CoverageEvaluation(False, (finding,), ("coverage_bound_exceeded",))
    findings: list[CoverageFinding] = []
    unknown_reasons: set[str] = set()
    if coverage_version is None:
        findings.append(_unknown(reason="legacy_history", transcript_id=transcript_id,
                                  meeting_id=meeting_id))
        return CoverageEvaluation(False, tuple(findings), ("legacy_history",))
    if type(coverage_version) is not int or coverage_version != 1:
        findings.append(_unknown(reason="unsupported_coverage_version", transcript_id=transcript_id,
                                  meeting_id=meeting_id))
        return CoverageEvaluation(False, tuple(findings), ("unsupported_coverage_version",))
    if not input_complete:
        unknown_reasons.add("input_incomplete")
        findings.append(_unknown(reason="input_incomplete", transcript_id=transcript_id,
                                  meeting_id=meeting_id))

    by_window: dict[UUID, CaptureWindowEvidence] = {}
    window_receipts: dict[UUID, list[ReceiptTiming]] = {}
    for window in windows:
        if (not isinstance(window, CaptureWindowEvidence) or window.transcript_id != transcript_id
                or window.meeting_id != meeting_id or not isinstance(window.window_id, UUID)
                or not isinstance(window.source_id, UUID) or type(window.capture_epoch) is not int
                or window.capture_epoch < 1 or window.window_id in by_window):
            unknown_reasons.add("invalid_window_scope")
            findings.append(_unknown(reason="invalid_window_scope", transcript_id=transcript_id,
                                     meeting_id=meeting_id))
            continue
        by_window[window.window_id] = window
        window_receipts[window.window_id] = []

    verified_by_id: dict[UUID, _VerifiedReceipt] = {}
    for receipt in receipts:
        if (not isinstance(receipt, ReceiptTiming) or receipt.transcript_id != transcript_id
                or receipt.meeting_id != meeting_id or not isinstance(receipt.receipt_id, UUID)
                or receipt.receipt_id in verified_by_id):
            unknown_reasons.add("invalid_receipt_scope")
            findings.append(_unknown(reason="invalid_receipt_scope", transcript_id=transcript_id,
                                     meeting_id=meeting_id))
            continue
        window = by_window.get(receipt.capture_window_id)
        verified = _verified_receipt(receipt, window, proof_cache=proof_cache) if window is not None else None
        if verified is None:
            unknown_reasons.add("timing_unverified")
            findings.append(_unknown(
                reason="timing_unverified", transcript_id=transcript_id, meeting_id=meeting_id,
                source_id=receipt.source_id, capture_epoch=receipt.capture_epoch,
                generation_ids=((receipt.generation_id,) if isinstance(receipt.generation_id, UUID) else ()),
                receipt_ids=(receipt.receipt_id,),
            ))
            if window is not None:
                window_receipts[window.window_id].append(receipt)
            continue
        verified_by_id[receipt.receipt_id] = verified
        window_receipts[window.window_id].append(receipt)

    for window in by_window.values():
        associated = window_receipts.get(window.window_id, [])
        if not _window_clock_valid(window):
            unknown_reasons.add("clock_regressed")
            findings.append(_unknown(
                reason="clock_regressed", transcript_id=transcript_id, meeting_id=meeting_id,
                source_id=window.source_id, capture_epoch=window.capture_epoch,
                generation_ids=(window.window_id,),
            ))
            continue
        # No startup gap is inferred from authorization to the first receipt:
        # microphone permission and calibration may still be pending.
        if not _window_positions_match(window, associated):
            unknown_reasons.add("window_positions_incomplete")
            findings.append(_unknown(
                reason="window_positions_incomplete", transcript_id=transcript_id,
                meeting_id=meeting_id, source_id=window.source_id,
                capture_epoch=window.capture_epoch, generation_ids=(window.window_id,),
                receipt_ids=tuple(item.receipt_id for item in associated),
            ))
        if not associated and window.terminal_reason is not None:
            findings.append(_warning(
                kind="capture_unconfirmed", confidence="certain", transcript_id=transcript_id,
                meeting_id=meeting_id, source_id=window.source_id,
                capture_epoch=window.capture_epoch, generation_ids=(window.window_id,),
                receipt_ids=(), start_at=_aware(window.ended_at),
                reason="no_accepted_audio",
            ))
        elif associated and window.terminal_reason is not None:
            confirmed = _confirmed_tail(window, associated)
            if confirmed is False:
                unknown_reasons.add("completion_position_mismatch")
                findings.append(_unknown(
                    reason="completion_position_mismatch", transcript_id=transcript_id,
                    meeting_id=meeting_id, source_id=window.source_id,
                    capture_epoch=window.capture_epoch, generation_ids=(window.window_id,),
                    receipt_ids=(window.last_receipt_id,) if window.last_receipt_id else (),
                ))
            elif not confirmed:
                findings.append(_warning(
                    kind="unconfirmed_tail", confidence="certain", transcript_id=transcript_id,
                    meeting_id=meeting_id, source_id=window.source_id,
                    capture_epoch=window.capture_epoch, generation_ids=(window.window_id,),
                    receipt_ids=(window.last_receipt_id,) if window.last_receipt_id else (),
                    start_at=_aware(window.ended_at), reason="terminal_tail_unconfirmed",
                ))
        if window.finalization_outcome == "confirmed" and window.terminal_reason is None:
            unknown_reasons.add("invalid_completion_state")
            findings.append(_unknown(
                reason="invalid_completion_state", transcript_id=transcript_id,
                meeting_id=meeting_id, source_id=window.source_id,
                capture_epoch=window.capture_epoch, generation_ids=(window.window_id,),
            ))
        for receipt in associated:
            verified = verified_by_id.get(receipt.receipt_id)
            if verified is None:
                continue
            for index, (previous, current) in enumerate(zip(receipt.spans, receipt.spans[1:])):
                _append_boundary_result(
                    findings, unknown_reasons, transcript_id=transcript_id,
                    meeting_id=meeting_id, source_id=window.source_id,
                    capture_epoch=window.capture_epoch, previous=verified,
                    previous_span_index=index, current=verified,
                    current_span_index=index + 1,
                    previous_receipt_id=receipt.receipt_id,
                    current_receipt_id=receipt.receipt_id,
                    generation_ids=(window.window_id,),
                )

    receipts_by_id = {item.receipt_id: item for item in receipts if isinstance(item, ReceiptTiming)}
    for pair in receipt_pairs:
        if not isinstance(pair, ReceiptPair):
            unknown_reasons.add("invalid_receipt_pair")
            findings.append(_unknown(reason="invalid_receipt_pair", transcript_id=transcript_id,
                                     meeting_id=meeting_id))
            continue
        previous = verified_by_id.get(pair.previous_receipt_id)
        current = verified_by_id.get(pair.current_receipt_id)
        previous_row = receipts_by_id.get(pair.previous_receipt_id)
        current_row = receipts_by_id.get(pair.current_receipt_id)
        if (previous is None or current is None or previous_row is None or current_row is None
                or previous_row.receipt_id == current_row.receipt_id):
            unknown_reasons.add("adjacent_receipt_missing")
            findings.append(_unknown(
                reason="adjacent_receipt_missing", transcript_id=transcript_id,
                meeting_id=meeting_id,
                source_id=previous_row.source_id if previous_row is not None else None,
                capture_epoch=previous_row.capture_epoch if previous_row is not None else None,
                receipt_ids=(pair.previous_receipt_id, pair.current_receipt_id),
            ))
            continue
        previous_window = by_window.get(previous_row.capture_window_id)
        current_window = by_window.get(current_row.capture_window_id)
        same_source_epoch = (previous_row.source_id == current_row.source_id
                             and previous_row.capture_epoch == current_row.capture_epoch)
        same_window = previous_row.capture_window_id == current_row.capture_window_id
        cross_reconnect = False
        reconnect_chain: tuple[CaptureWindowEvidence, ...] = ()
        if not same_window and same_source_epoch and previous_window is not None and current_window is not None:
            ordered_windows = sorted(
                (item for item in by_window.values()
                 if item.source_id == previous_row.source_id
                 and item.capture_epoch == previous_row.capture_epoch),
                key=lambda item: (_aware(item.authorized_at) or datetime.min.replace(tzinfo=_UTC), item.window_id.int),
            )
            positions = {item.window_id: index for index, item in enumerate(ordered_windows)}
            previous_position = positions.get(previous_window.window_id)
            current_position = positions.get(current_window.window_id)
            if (previous_position is None or current_position is None
                    or current_position <= previous_position):
                unknown_reasons.add("reconnect_window_chain_invalid")
                findings.append(_unknown(
                    reason="reconnect_window_chain_invalid", transcript_id=transcript_id,
                    meeting_id=meeting_id, source_id=previous_row.source_id,
                    capture_epoch=previous_row.capture_epoch,
                    receipt_ids=(previous_row.receipt_id, current_row.receipt_id),
                ))
                continue
            reconnect_chain = tuple(ordered_windows[previous_position:current_position + 1])
            if not input_complete:
                unknown_reasons.add("reconnect_window_chain_incomplete")
                findings.append(_unknown(
                    reason="reconnect_window_chain_incomplete", transcript_id=transcript_id,
                    meeting_id=meeting_id, source_id=previous_row.source_id,
                    capture_epoch=previous_row.capture_epoch,
                    generation_ids=tuple(item.window_id for item in reconnect_chain),
                    receipt_ids=(previous_row.receipt_id, current_row.receipt_id),
                ))
                continue
            if any(not _window_clock_valid(item) for item in reconnect_chain):
                unknown_reasons.add("reconnect_window_clock_unknown")
                findings.append(_unknown(
                    reason="reconnect_window_clock_unknown", transcript_id=transcript_id,
                    meeting_id=meeting_id, source_id=previous_row.source_id,
                    capture_epoch=previous_row.capture_epoch,
                    generation_ids=tuple(item.window_id for item in reconnect_chain),
                    receipt_ids=(previous_row.receipt_id, current_row.receipt_id),
                ))
                continue
            middle_windows = reconnect_chain[1:-1]
            if any(window_receipts.get(item.window_id) for item in middle_windows):
                unknown_reasons.add("reconnect_receipt_chain_incomplete")
                findings.append(_unknown(
                    reason="reconnect_receipt_chain_incomplete", transcript_id=transcript_id,
                    meeting_id=meeting_id, source_id=previous_row.source_id,
                    capture_epoch=previous_row.capture_epoch,
                    generation_ids=tuple(item.window_id for item in reconnect_chain),
                    receipt_ids=(previous_row.receipt_id, current_row.receipt_id),
                ))
                continue
            if any(item.terminal_reason in _BARRIER_REASONS for item in reconnect_chain[:-1]):
                # An explicit pause/mute/lifecycle barrier breaks recording
                # continuity. Its source-unavailable interval is represented
                # separately below, never as a recording gap.
                continue
            cross_reconnect = all(
                item.terminal_reason == "reconnected" for item in reconnect_chain[:-1]
            )
        if not same_source_epoch or (not same_window and not cross_reconnect):
            # Epoch changes and explicit pause/mute/lifecycle barriers are
            # never converted into source recording gaps.
            if same_source_epoch and previous_window is not None and current_window is not None:
                _append_source_unavailable(
                    findings, previous_window, current_window,
                )
            continue
        if same_window and (current_row.sequence_no <= previous_row.sequence_no
                or current_row.first_sample_offset < previous_row.first_sample_offset + previous_row.sample_count):
            unknown_reasons.add("receipt_position_regressed")
            findings.append(_unknown(
                reason="receipt_position_regressed", transcript_id=transcript_id,
                meeting_id=meeting_id, source_id=previous_row.source_id,
                capture_epoch=previous_row.capture_epoch,
                generation_ids=(previous_row.generation_id, current_row.generation_id)
                if previous_row.generation_id and current_row.generation_id else (),
                receipt_ids=(previous_row.receipt_id, current_row.receipt_id),
            ))
            continue
        previous_index = len(previous_row.spans) - 1
        if previous_index < 0 or not current_row.spans:
            unknown_reasons.add("receipt_boundary_missing")
            findings.append(_unknown(
                reason="receipt_boundary_missing", transcript_id=transcript_id,
                meeting_id=meeting_id, source_id=previous_row.source_id,
                capture_epoch=previous_row.capture_epoch,
                receipt_ids=(previous_row.receipt_id, current_row.receipt_id),
            ))
            continue
        if cross_reconnect:
            _append_reconnect_boundary_result(
                findings, unknown_reasons, transcript_id=transcript_id,
                meeting_id=meeting_id, source_id=previous_row.source_id,
                capture_epoch=previous_row.capture_epoch, previous=previous,
                previous_span_index=previous_index, current=current,
                current_span_index=0, previous_receipt_id=previous_row.receipt_id,
                current_receipt_id=current_row.receipt_id,
                generation_ids=tuple(item.window_id for item in reconnect_chain),
            )
        else:
            _append_boundary_result(
                findings, unknown_reasons, transcript_id=transcript_id,
                meeting_id=meeting_id, source_id=previous_row.source_id,
                capture_epoch=previous_row.capture_epoch, previous=previous,
                previous_span_index=previous_index, current=current,
                current_span_index=0, previous_receipt_id=previous_row.receipt_id,
                current_receipt_id=current_row.receipt_id,
                generation_ids=tuple(dict.fromkeys((previous_row.generation_id,
                                                   current_row.generation_id))),
            )
        if (same_window and current_row.sequence_no > previous_row.sequence_no + 1
                and previous_row.spans[-1].frame_end == current_row.spans[0].frame_start
                and previous_row.first_sample_offset + previous_row.sample_count
                < current_row.first_sample_offset):
            unknown_reasons.add("sequence_or_sample_gap_without_frame_gap")
            findings.append(_unknown(
                reason="sequence_or_sample_gap_without_frame_gap",
                transcript_id=transcript_id, meeting_id=meeting_id,
                source_id=previous_row.source_id, capture_epoch=previous_row.capture_epoch,
                generation_ids=tuple(dict.fromkeys((previous_row.generation_id,
                                                   current_row.generation_id))),
                receipt_ids=(previous_row.receipt_id, current_row.receipt_id),
            ))

    # Explicitly surface source-unavailable intervals between terminal
    # lifecycle barriers. They are not recording-gap evidence.
    grouped_windows: dict[UUID, list[CaptureWindowEvidence]] = {}
    for window in by_window.values():
        grouped_windows.setdefault(window.source_id, []).append(window)
    for rows in grouped_windows.values():
        rows.sort(key=lambda item: (_aware(item.authorized_at) or datetime.min.replace(tzinfo=_UTC), item.window_id.int))
        for previous_window, next_window in zip(rows, rows[1:]):
            if (previous_window.capture_epoch == next_window.capture_epoch
                    and previous_window.terminal_reason in _BARRIER_REASONS):
                _append_source_unavailable(findings, previous_window, next_window)

    if not input_complete:
        # A supplied incomplete page may still yield certain local findings,
        # but it cannot be represented as a complete evaluation.
        pass
    # Keep deterministic order and bounded output. Identity de-duplication
    # merges the same adjacent boundary encountered through multiple paths.
    unique = {finding.evidence_id: finding for finding in findings}
    ordered = tuple(sorted(unique.values(), key=lambda item: (
        item.source_id.int if item.source_id else 0,
        item.start_at or datetime.min.replace(tzinfo=_UTC), item.evidence_id.int,
    )))
    if len(ordered) > MAX_FINDINGS:
        ordered = ordered[:MAX_FINDINGS]
        unknown_reasons.add("finding_bound_exceeded")
    evaluation_complete = input_complete and not bounds_exceeded and not unknown_reasons
    return CoverageEvaluation(evaluation_complete, ordered, tuple(sorted(unknown_reasons)))


_BARRIER_REASONS = frozenset({
    "paused", "stopped", "closed", "host_disconnected", "muted", "revoked",
    "lease_expired", "source_removed",
})


def _confirmed_tail(window: CaptureWindowEvidence, receipts: list[ReceiptTiming]) -> bool | None:
    if window.finalization_outcome != "confirmed":
        return None
    if (window.finalized_at is None or _aware(window.finalized_at) is None
            or window.last_receipt_id is None or window.last_sequence_no is None
            or window.last_sample_end is None or window.last_frame is None):
        return False
    receipt = next((item for item in receipts if item.receipt_id == window.last_receipt_id), None)
    if receipt is None or receipt.generation_id != window.window_id:
        return False
    last_frame = max((span.frame_end for span in receipt.spans if isinstance(span, ReceiptSpan)), default=None)
    return (receipt.sequence_no == window.last_sequence_no
            and receipt.first_sample_offset + receipt.sample_count == window.last_sample_end
            and last_frame == window.last_frame)


def _append_source_unavailable(
    findings: list[CoverageFinding], previous: CaptureWindowEvidence,
    current: CaptureWindowEvidence,
) -> None:
    start, end = _aware(previous.ended_at), _aware(current.authorized_at)
    if (previous.clock_regressed or start is None or end is None or end <= start
            or previous.terminal_reason not in _BARRIER_REASONS):
        return
    findings.append(_warning(
        kind="source_unavailable", confidence="certain",
        transcript_id=previous.transcript_id, meeting_id=previous.meeting_id,
        source_id=previous.source_id, capture_epoch=previous.capture_epoch,
        generation_ids=(previous.window_id, current.window_id), receipt_ids=(),
        start_at=start, end_at=end, reason=previous.terminal_reason,
    ))


def _append_boundary_result(
    findings: list[CoverageFinding], unknown_reasons: set[str], *,
    transcript_id: UUID, meeting_id: UUID, source_id: UUID, capture_epoch: int,
    previous: _VerifiedReceipt, previous_span_index: int,
    current: _VerifiedReceipt, current_span_index: int,
    previous_receipt_id: UUID, current_receipt_id: UUID,
    generation_ids: tuple[UUID, ...],
) -> None:
    previous_span = previous.receipt.spans[previous_span_index]
    current_span = current.receipt.spans[current_span_index]
    frame_gap = current_span.frame_start - previous_span.frame_end
    sample_gap = current.receipt.first_sample_offset - (
        previous.receipt.first_sample_offset + previous.receipt.sample_count
    )
    sequence_gap = current.receipt.sequence_no - previous.receipt.sequence_no
    if frame_gap <= 0:
        if frame_gap < 0:
            reason = "frame_overlap_or_regression"
        elif sample_gap > 0 or sequence_gap > 1:
            reason = "sequence_or_sample_gap_without_frame_gap"
        else:
            return
        unknown_reasons.add(reason)
        findings.append(_unknown(
            reason=reason, transcript_id=transcript_id, meeting_id=meeting_id,
            source_id=source_id, capture_epoch=capture_epoch,
            generation_ids=generation_ids,
            receipt_ids=(previous_receipt_id, current_receipt_id),
            span_indices=(previous_span_index, current_span_index),
        ))
        return
    # Frame discontinuity is necessary but not sufficient. The last possible
    # instant in the preceding captured sample and first possible instant in
    # the next captured sample bound the certain uncovered interval.
    left = _boundary(previous, previous_span_index, first=False)
    right = _boundary(current, current_span_index, first=True)
    if left is None or right is None or right <= left:
        reason = "uncertain_gap_boundary"
        unknown_reasons.add(reason)
        findings.append(_unknown(
            reason=reason, transcript_id=transcript_id, meeting_id=meeting_id,
            source_id=source_id, capture_epoch=capture_epoch,
            generation_ids=generation_ids,
            receipt_ids=(previous_receipt_id, current_receipt_id),
            span_indices=(previous_span_index, current_span_index),
        ))
        return
    findings.append(_warning(
        kind="recording_gap", confidence="certain", transcript_id=transcript_id,
        meeting_id=meeting_id, source_id=source_id, capture_epoch=capture_epoch,
        generation_ids=generation_ids,
        receipt_ids=(previous_receipt_id, current_receipt_id),
        span_indices=(previous_span_index, current_span_index),
        start_at=left, end_at=right, reason="explicit_frame_discontinuity",
    ))


def _append_reconnect_boundary_result(
    findings: list[CoverageFinding], unknown_reasons: set[str], *,
    transcript_id: UUID, meeting_id: UUID, source_id: UUID, capture_epoch: int,
    previous: _VerifiedReceipt, previous_span_index: int,
    current: _VerifiedReceipt, current_span_index: int,
    previous_receipt_id: UUID, current_receipt_id: UUID,
    generation_ids: tuple[UUID, ...],
) -> None:
    """Compare independent UTC envelopes across a fully-known reconnect chain.

    Device frame counters may reset or overlap at reconnect. Only the
    recomputed latest instant of the last prior sample and earliest instant of
    the first next sample are comparable across generations.
    """
    left = _boundary_envelope(previous, previous_span_index, first=False)
    right = _boundary_envelope(current, current_span_index, first=True)
    if left is None or right is None:
        reason = "uncertain_reconnect_boundary"
        unknown_reasons.add(reason)
        findings.append(_unknown(
            reason=reason, transcript_id=transcript_id, meeting_id=meeting_id,
            source_id=source_id, capture_epoch=capture_epoch,
            generation_ids=generation_ids,
            receipt_ids=(previous_receipt_id, current_receipt_id),
        ))
        return
    if right.earliest <= left.latest:
        # Independent clock envelopes overlap or touch: there may be a gap,
        # but its existence cannot be established for a patient warning.
        reason = "uncertain_reconnect_boundary"
        unknown_reasons.add(reason)
        findings.append(_unknown(
            reason=reason, transcript_id=transcript_id, meeting_id=meeting_id,
            source_id=source_id, capture_epoch=capture_epoch,
            generation_ids=generation_ids,
            receipt_ids=(previous_receipt_id, current_receipt_id),
        ))
        return
    findings.append(_warning(
        kind="recording_gap", confidence="certain", transcript_id=transcript_id,
        meeting_id=meeting_id, source_id=source_id, capture_epoch=capture_epoch,
        generation_ids=generation_ids,
        receipt_ids=(previous_receipt_id, current_receipt_id),
        start_at=left.latest, end_at=right.earliest,
        reason="explicit_reconnect_time_discontinuity",
    ))


def intersect_gap_with_patient_timeline(
    gap: CoverageFinding, *, switches: tuple[PatientSwitch, ...],
    timeline_valid: bool, snapshot_cutoff_at: datetime,
    input_complete: bool = True, bounds_exceeded: bool = False,
) -> PatientOverlapEvaluation:
    """Find certain patient discussion overlaps before an immutable cutoff.

    Events after ``snapshot_cutoff_at`` do not affect this evaluation. A later
    discovered gap can still warn an earlier snapshot when its interval
    intersects discussion that occurred before that cutoff.
    """
    cutoff = _aware(snapshot_cutoff_at)
    if (not isinstance(gap, CoverageFinding) or cutoff is None
            or type(timeline_valid) is not bool or type(input_complete) is not bool
            or type(bounds_exceeded) is not bool):
        return PatientOverlapEvaluation(False, (), ("invalid_timeline_input",))
    if (len(switches) > MAX_PATIENT_SWITCHES or bounds_exceeded):
        return PatientOverlapEvaluation(False, (), ("timeline_bound_exceeded",))
    if not input_complete or not timeline_valid:
        return PatientOverlapEvaluation(False, (), ("timeline_unknown",))
    if gap.kind != "recording_gap" or gap.confidence != "certain" or gap.start_at is None or gap.end_at is None:
        return PatientOverlapEvaluation(True, (), ())
    gap_start, gap_end = _aware(gap.start_at), _aware(gap.end_at)
    if gap_start is None or gap_end is None or gap_end <= gap_start:
        return PatientOverlapEvaluation(False, (), ("invalid_gap_interval",))
    # A validated empty timeline means no patient had been selected yet.
    # This is a known no-patient interval, not a malformed or unknown timeline.
    if not switches:
        return PatientOverlapEvaluation(True, (), ())
    rows = []
    for switch in switches:
        at = _aware(switch.at) if isinstance(switch, PatientSwitch) else None
        if (at is None or not isinstance(switch.event_id, UUID)
                or type(switch.event_order) is not int or switch.event_order < 1
                or (switch.patient_id is not None and not isinstance(switch.patient_id, UUID))):
            return PatientOverlapEvaluation(False, (), ("timeline_malformed",))
        if at <= cutoff:
            rows.append((switch, at))
    rows.sort(key=lambda item: (item[0].event_order, item[1], item[0].event_id.int))
    if not rows:
        return PatientOverlapEvaluation(True, (), ())
    if any(
        switch.event_order != index + 1 or (index and at < rows[index - 1][1])
        for index, (switch, at) in enumerate(rows)
    ):
        return PatientOverlapEvaluation(False, (), ("timeline_malformed_or_incomplete",))
    clipped_start, clipped_end = gap_start, min(gap_end, cutoff)
    if clipped_end <= clipped_start:
        return PatientOverlapEvaluation(True, (), ())
    warnings = []
    for index, (switch, interval_start) in enumerate(rows):
        interval_end = rows[index + 1][1] if index + 1 < len(rows) else cutoff
        if interval_end <= interval_start or switch.patient_id is None:
            continue
        overlap_start = max(clipped_start, interval_start)
        overlap_end = min(clipped_end, interval_end)
        if overlap_end <= overlap_start:
            continue
        warnings.append(PatientGapWarning(
            evidence_id=_finding_id("patient-gap", gap.evidence_id, switch.event_id,
                                    switch.patient_id, overlap_start.isoformat(), overlap_end.isoformat()),
            coverage_evidence_id=gap.evidence_id, patient_id=switch.patient_id,
            overlap_start=overlap_start, overlap_end=overlap_end,
            source_id=gap.source_id,
        ))
    return PatientOverlapEvaluation(True, tuple(warnings), ())


@dataclass(frozen=True, slots=True)
class CoverageBoundaryPair:
    """One candidate gap: adjacent spans or canonical receipt neighbors.

    For distinct receipts the loader proves the current receipt's real
    same-source/epoch predecessor. For one receipt indices must be adjacent.
    The candidate list, not the supplied receipts, is the completeness scope.
    """

    previous_receipt_id: UUID
    current_receipt_id: UUID
    previous_span_index: int
    current_span_index: int


def derive_snapshot_capture_coverage(
    *, transcript_id: UUID, meeting_id: UUID, coverage_version: int | None,
    windows: tuple[CaptureWindowEvidence, ...], receipts: tuple[ReceiptTiming, ...],
    boundary_pairs: tuple[CoverageBoundaryPair, ...], snapshot_cutoff_at: datetime,
    input_complete: bool, bounds_exceeded: bool,
    proof_cache: CoverageProofCache | None = None,
) -> CoverageEvaluation:
    """Evaluate a complete *candidate boundary* scope before one cutoff.

    Caller proves root/legacy/null-history scope, canonical cheap window
    positions, canonical receipt predecessors, and completeness of all
    potentially relevant candidates and intervening source/epoch windows.
    Selection hints are indexes only. Referenced receipts require a real HMAC
    verification flag and referenced spans are recomputed here. Unreferenced
    receipts and spans do not supply proof and cannot change this evaluation.

    Unlike whole-room evaluation this never asserts complete window contents
    or emits lifecycle/tail findings. A window's later last receipt, terminal
    state or completion is not a requirement for its historical prefix.
    """
    cutoff = _aware(snapshot_cutoff_at)
    def unknown(reason: str) -> CoverageEvaluation:
        return CoverageEvaluation(False, (_unknown(reason=reason,
            transcript_id=transcript_id, meeting_id=meeting_id),), (reason,))
    if (cutoff is None or not isinstance(transcript_id, UUID) or not isinstance(meeting_id, UUID)
            or type(input_complete) is not bool or type(bounds_exceeded) is not bool
            or not isinstance(windows, tuple) or not isinstance(receipts, tuple)
            or not isinstance(boundary_pairs, tuple)):
        return unknown("invalid_input")
    if coverage_version is None:
        return unknown("legacy_history")
    if type(coverage_version) is not int or coverage_version != 1:
        return unknown("unsupported_coverage_version")
    if (bounds_exceeded or len(windows) > MAX_WINDOWS or len(receipts) > MAX_RECEIPTS
            or len(boundary_pairs) > MAX_RECEIPT_PAIRS):
        return unknown("coverage_bound_exceeded")
    by_window = {}
    for window in windows:
        if (not isinstance(window, CaptureWindowEvidence) or window.transcript_id != transcript_id
                or window.meeting_id != meeting_id or not isinstance(window.window_id, UUID)
                or not isinstance(window.source_id, UUID) or type(window.capture_epoch) is not int
                or window.capture_epoch < 1 or _aware(window.authorized_at) is None
                or window.window_id in by_window):
            return unknown("invalid_window_scope")
        by_window[window.window_id] = window
    by_receipt = {}
    for receipt in receipts:
        if not isinstance(receipt, ReceiptTiming) or receipt.receipt_id in by_receipt:
            return unknown("invalid_receipt_scope")
        by_receipt[receipt.receipt_id] = receipt
    selected: dict[UUID, set[int]] = {}
    for pair in boundary_pairs:
        if (not isinstance(pair, CoverageBoundaryPair)
                or type(pair.previous_span_index) is not int or pair.previous_span_index < 0
                or type(pair.current_span_index) is not int or pair.current_span_index < 0):
            return unknown("invalid_receipt_pair")
        selected.setdefault(pair.previous_receipt_id, set()).add(pair.previous_span_index)
        selected.setdefault(pair.current_receipt_id, set()).add(pair.current_span_index)
    verified = {}
    findings: list[CoverageFinding] = []
    reasons: set[str] = set()
    if not input_complete:
        reasons.add("input_incomplete")
    for receipt_id, indices in selected.items():
        row = by_receipt.get(receipt_id)
        window = by_window.get(row.capture_window_id) if row is not None else None
        proof = (_verified_receipt(row, window, selected_span_indices=frozenset(indices),
                                   proof_cache=proof_cache)
                 if window is not None and indices and max(indices) < len(row.spans) else None)
        if proof is None:
            reasons.add("timing_unverified")
            findings.append(_unknown(reason="timing_unverified", transcript_id=transcript_id,
                meeting_id=meeting_id, receipt_ids=(receipt_id,)))
        else:
            verified[receipt_id] = proof
    # Build one index for all candidate chains; do not repeatedly sort history.
    grouped: dict[tuple[UUID, int], list[CaptureWindowEvidence]] = {}
    for window in by_window.values():
        grouped.setdefault((window.source_id, window.capture_epoch), []).append(window)
    positions = {}
    for key, rows in grouped.items():
        rows.sort(key=lambda row: (row.authorized_at, row.window_id.int))
        positions[key] = {row.window_id: index for index, row in enumerate(rows)}
    for pair in boundary_pairs:
        previous, current = verified.get(pair.previous_receipt_id), verified.get(pair.current_receipt_id)
        if previous is None or current is None:
            continue
        left, right = previous.receipt, current.receipt
        same_receipt = left.receipt_id == right.receipt_id
        if (left.source_id != right.source_id or left.capture_epoch != right.capture_epoch):
            # Capture epochs are intentional recording boundaries.
            continue
        if (same_receipt and pair.current_span_index != pair.previous_span_index + 1
                or not same_receipt and (pair.previous_span_index != len(left.spans) - 1
                                        or pair.current_span_index != 0
                                        or right.sequence_no <= left.sequence_no
                                        or right.first_sample_offset < left.first_sample_offset + left.sample_count)):
            reasons.add("invalid_receipt_pair")
            continue
        generation_ids = (left.generation_id,)
        cross = left.generation_id != right.generation_id
        if cross:
            key = (left.source_id, left.capture_epoch)
            rows = grouped[key]
            a, b = positions[key][left.generation_id], positions[key][right.generation_id]
            if b <= a or not input_complete:
                reasons.add("reconnect_window_chain_incomplete")
                continue
            chain = rows[a:b + 1]
            if any(row.terminal_reason in _BARRIER_REASONS or row.terminal_reason == "completed"
                   for row in chain[:-1]):
                continue
            if any(row.terminal_reason != "reconnected" or not _window_clock_valid(row)
                   for row in chain[:-1]):
                reasons.add("reconnect_window_chain_incomplete")
                continue
            # Canonical cheap positions prove no intermediate accepted audio
            # was skipped, without loading unrelated complete window bodies.
            if any(row.first_receipt_id is not None or row.last_receipt_id is not None
                   for row in chain[1:-1]):
                reasons.add("reconnect_receipt_chain_incomplete")
                continue
            generation_ids = tuple(row.window_id for row in chain)
        before = len(findings)
        append = _append_reconnect_boundary_result if cross else _append_boundary_result
        append(findings, reasons, transcript_id=transcript_id, meeting_id=meeting_id,
            source_id=left.source_id, capture_epoch=left.capture_epoch, previous=previous,
            previous_span_index=pair.previous_span_index, current=current,
            current_span_index=pair.current_span_index, previous_receipt_id=left.receipt_id,
            current_receipt_id=right.receipt_id, generation_ids=generation_ids)
        findings[before:] = [finding for finding in findings[before:]
                            if not (finding.kind == "recording_gap"
                                    and finding.start_at >= cutoff)]
    unique = {row.evidence_id: row for row in findings}
    ordered = tuple(sorted(unique.values(), key=lambda row: row.evidence_id.int))
    if len(ordered) > MAX_FINDINGS:
        return unknown("finding_bound_exceeded")
    return CoverageEvaluation(input_complete and not reasons, ordered, tuple(sorted(reasons)))


def recompute_capture_boundary_envelope(
    *, source_id: UUID, capture_epoch: int, anchors: tuple[MDTClockAnchor, ...],
    frame: int, recording_end_frame: int, intake_at: datetime,
    proof_cache: CoverageProofCache | None = None,
) -> MDTUTCEnvelope:
    """Shared one-sample clock math for intake hints and coverage verification.

    Use first_span.frame_start for a first boundary and last_span.frame_end-1
    for a last boundary. This is math, not authorization: callers must verify
    canonical receipt/window binding and the real timing HMAC before using
    persisted inputs. Intake may use freshly verified canonical clock inputs.
    Import locally from ingestion to avoid its module-initialization cycle.
    """
    return _clock_envelope(
        proof_cache=proof_cache,
        source_id=source_id, capture_epoch=capture_epoch, anchors=anchors,
        turn_start_frame=frame, turn_end_frame=frame + 1,
        recording_start_frame=0, recording_end_frame=recording_end_frame,
        intake_at=intake_at, now=intake_at,
    )
