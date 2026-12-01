"""Owner-scoped, durable evidence-link jobs. Experimental and default off."""
from __future__ import annotations

import json
from datetime import timedelta
from uuid import UUID, uuid4

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.errors import AppError
from app.models import (
    AttemptKind, AttemptOutcome, AttemptStatus, EvidenceLinkJob, ProviderAttempt,
    QuotaResource, TeamLlmConfig, Transcript, TranscriptStatus, User, utcnow,
)
from app.schemas.evidence_links import EvidenceLinkConsultationDetail, EvidenceReferenceDetail
from app.services.content_crypto import decrypt_json_for_owner, encrypt_json_for_owner
from app.services.evidence_link_policy import effective_evidence_links, release_enabled
from app.services.evidence_links import (
    classification_messages, filter_source, parse_classification,
    topic_messages, parse_topic_selection, parse_stored_classification,
)
from app.services.nice_reference_search import nice_search_enabled, resolve_topics, NiceSearchUnavailable
from app.services.llm_adapters import runtime as llm_runtime
from app.services.llm_execution import require_supported_execution_context
from app.services.provider_transport_telemetry import provider_attempt_execution
from app.services.quotas import (
    estimate_token_reservation, mark_provider_attempt_submitted, reserve_provider_attempt,
    settle_provider_attempt_tokens, settle_provider_attempt_unknown_tokens,
    settle_provider_attempt_timeout_waived,
)
from app.services.redaction import redact_transient_text
from app.services.templates import _apply_manual_pii_redaction, _invoke_frozen_llm, _resolve_generation_credential
from app.services.transcripts import (
    get_active_owner_transcript, transcript_draft_text, transcript_is_expired, working_note_detail,
)

STAGES = {"minute_1": 1, "minute_5": 2, "complete": 3}
ACTIVE = ("queued", "preparing", "submitted")
MAX_RAW_SOURCE_CHARS = 100_000
MAX_REDACTED_SOURCE_CHARS = 30_000
OUTPUT_TOKENS = 220
QUEUE_SECONDS = 900
PREPARE_SECONDS = 180
PROVIDER_SECONDS = 90


def cancel_evidence_jobs(db: Session, *, owner_id: UUID | None = None, team_id: UUID | None = None) -> None:
    """Suppress pending and submitted results; never cancel already billed usage."""
    if owner_id is None and team_id is None:
        raise ValueError("cancellation requires scope")
    statement = update(EvidenceLinkJob).where(EvidenceLinkJob.status.in_(ACTIVE))
    if owner_id is not None:
        statement = statement.where(EvidenceLinkJob.owner_user_id == owner_id)
    if team_id is not None:
        statement = statement.where(EvidenceLinkJob.team_id == team_id)
    db.execute(statement.values(status="cancelled", source_encrypted=None, completed_at=utcnow(),
                                error_code="evidence_links_disabled"))
    db.flush()


def _encrypt(db: Session, job: EvidenceLinkJob, field: str, value: dict) -> str:
    encrypted = encrypt_json_for_owner(db, owner_user_id=job.owner_user_id,
        table=job.__tablename__, field=field, record_id=job.id, plaintext=value)
    if not encrypted:
        raise AppError(500, "evidence_snapshot_unavailable", "Evidence snapshot unavailable")
    return encrypted


def _decrypt(db: Session, job: EvidenceLinkJob, field: str) -> dict:
    value = decrypt_json_for_owner(db, owner_user_id=job.owner_user_id,
        table=job.__tablename__, field=field, record_id=job.id, stored_value=getattr(job, field))
    if not isinstance(value, dict):
        raise AppError(500, "evidence_snapshot_unavailable", "Evidence snapshot unavailable")
    return value


def _owner_and_transcript(db: Session, *, owner_id: UUID, transcript_id: UUID):
    owner = db.scalar(select(User).where(User.id == owner_id).execution_options(populate_existing=True).with_for_update())
    transcript = db.scalar(select(Transcript).where(Transcript.id == transcript_id).execution_options(populate_existing=True).with_for_update())
    if (owner is None or transcript is None or transcript.owner_user_id != owner_id
        or transcript.team_id != owner.team_id or transcript.is_example or transcript_is_expired(transcript)):
        return None, None
    return owner, transcript


def _working_text(db: Session, owner: User, transcript: Transcript) -> str:
    detail = working_note_detail(db, owner, transcript_id=transcript.id)
    structured = detail.get("structured_note")
    if isinstance(structured, dict):
        sections = structured.get("sections") or {}
        # Count only actual clinician-entered text, never empty section labels.
        return "\n".join(line for lines in sections.values() if isinstance(lines, list)
                         for line in lines if isinstance(line, str) and line.strip())
    return detail.get("freeform_text") or ""


def enqueue_evidence_job(db: Session, actor: User, *, transcript_id: UUID, checkpoint: str) -> bool:
    get_active_owner_transcript(db, actor, transcript_id=transcript_id)
    if checkpoint not in STAGES:
        return False
    if not release_enabled():
        return False
    owner, transcript = _owner_and_transcript(db, owner_id=actor.id, transcript_id=transcript_id)
    if owner is None or transcript is None:
        db.rollback()
        return False
    provider = effective_evidence_links(db, owner, lock=True)
    if provider is None:
        db.rollback()
        return False
    # Browser capture timing is advisory; server bounds a consultation to
    # three immutable stages and will not replay an earlier stage.
    now = utcnow()
    created = transcript.created_at
    if created.tzinfo is None:
        created = created.replace(tzinfo=now.tzinfo)
    if checkpoint != "complete" and (now - created).total_seconds() < (60 if checkpoint == "minute_1" else 300):
        db.rollback()
        return False
    if checkpoint == "complete" and transcript.status is TranscriptStatus.transcribing:
        db.rollback()
        return False
    previous = db.scalars(select(EvidenceLinkJob.checkpoint).where(EvidenceLinkJob.transcript_id == transcript.id)).all()
    if any(STAGES[stage] >= STAGES[checkpoint] for stage in previous):
        db.rollback()
        return False
    transcript_text = filter_source(transcript_draft_text(db, transcript=transcript) or "")
    working_text = filter_source(_working_text(db, owner, transcript))
    if not (transcript_text or working_text) or max(len(transcript_text), len(working_text)) > MAX_RAW_SOURCE_CHARS:
        db.rollback()
        return False
    job = EvidenceLinkJob(id=uuid4(), transcript_id=transcript.id, owner_user_id=owner.id,
        team_id=transcript.team_id, checkpoint=checkpoint, status="queued",
        llm_config_id=provider.config.id, model_name=provider.model_name, created_at=now,
        deadline_at=now + timedelta(seconds=QUEUE_SECONDS))
    snapshot = llm_runtime.build_provider_snapshot(config=provider.config, model=provider.model_name).to_dict()
    job.source_encrypted = _encrypt(db, job, "source_encrypted", {
        "transcript": transcript_text, "working_notes": working_text, "provider": snapshot,
    })
    db.add(job)
    db.commit()
    return True


def read_evidence_links(db: Session, actor: User, *, transcript_id: UUID) -> EvidenceLinkConsultationDetail:
    transcript = get_active_owner_transcript(db, actor, transcript_id=transcript_id)
    if transcript.is_example or transcript.team_id != actor.team_id or effective_evidence_links(db, actor) is None:
        return EvidenceLinkConsultationDetail()
    jobs = db.scalars(select(EvidenceLinkJob).where(EvidenceLinkJob.transcript_id == transcript.id,
        EvidenceLinkJob.owner_user_id == actor.id, EvidenceLinkJob.team_id == actor.team_id)).all()
    result = EvidenceLinkConsultationDetail(enabled=True, checkpoints={job.checkpoint: job.status for job in jobs})
    completed = [job for job in jobs if job.status == "completed" and job.result_encrypted]
    if completed:
        job = max(completed, key=lambda item: STAGES[item.checkpoint])
        try:
            parsed = parse_stored_classification(_decrypt(db, job, "result_encrypted"))
        except (AppError, ValueError):
            return result
        result.result_checkpoint = job.checkpoint
        result.outcome = parsed.status
        result.references = [EvidenceReferenceDetail(code=ref.code, topic=ref.topic, url=ref.url) for ref in parsed.references]
    return result


def _terminal(job: EvidenceLinkJob, status: str, code: str | None = None) -> None:
    job.status = status
    job.error_code = code
    job.source_encrypted = None
    job.completed_at = utcnow()


def _lock_job(db: Session, identity: EvidenceLinkJob):
    owner, transcript = _owner_and_transcript(db, owner_id=identity.owner_user_id, transcript_id=identity.transcript_id)
    provider = effective_evidence_links(db, owner, lock=True) if owner is not None else None
    job = db.scalar(select(EvidenceLinkJob).where(EvidenceLinkJob.id == identity.id).execution_options(populate_existing=True).with_for_update())
    if job is None or owner is None or transcript is None or job.team_id != transcript.team_id:
        return job, None
    if provider is None or provider.config.id != job.llm_config_id or provider.model_name != job.model_name:
        return job, None
    return job, provider


def _bounded_redacted(value: str) -> str:
    value = filter_source(value)
    if len(value) <= MAX_REDACTED_SOURCE_CHARS:
        return value
    half = MAX_REDACTED_SOURCE_CHARS // 2
    return value[:half] + "\n[Middle omitted due to length]\n" + value[-half:]


def _prepare(db: Session, job: EvidenceLinkJob, payload: dict, *, live_search: bool = False):
    # Redact each source independently, then apply manual protections to both.
    transcript_text = payload["transcript"]
    working_text = payload["working_notes"]
    if not isinstance(transcript_text, str) or not isinstance(working_text, str):
        raise ValueError("invalid source")
    first = redact_transient_text(db, transcript_text, team_id=job.team_id, start_index=1) if transcript_text else {"redacted_text": "", "phi_index": []}
    index = 1 + len(first.get("phi_index") or [])
    second = redact_transient_text(db, working_text, team_id=job.team_id, start_index=index) if working_text else {"redacted_text": "", "phi_index": []}
    safe_transcript, safe_notes, _ = _apply_manual_pii_redaction(db, transcript_id=job.transcript_id,
        owner_user_id=job.owner_user_id, transcript_text=first["redacted_text"], dictation_text=second["redacted_text"],
        start_index=index + len(second.get("phi_index") or []))
    safe_transcript, safe_notes = _bounded_redacted(safe_transcript), _bounded_redacted(safe_notes)
    if not (safe_transcript or safe_notes):
        return None
    builder = topic_messages if live_search else classification_messages
    return builder(redacted_transcript=safe_transcript, redacted_working_notes=safe_notes)


def _fail_preparation(db: Session, job_id: UUID, code: str) -> None:
    db.rollback()
    # No attempt has been submitted; conditionally clear the encrypted source.
    db.execute(update(EvidenceLinkJob).where(EvidenceLinkJob.id == job_id,
        EvidenceLinkJob.status == "preparing").values(status="failed", error_code=code,
        source_encrypted=None, completed_at=utcnow()))
    db.commit()


def process_next_evidence_job(db: Session) -> None:
    # The database is the durable queue. Never retry an ambiguous submission.
    now = utcnow()
    db.execute(update(EvidenceLinkJob).where(EvidenceLinkJob.status.in_(ACTIVE),
        EvidenceLinkJob.deadline_at <= now).values(status="failed", source_encrypted=None,
        completed_at=now, error_code="evidence_job_expired"))
    db.commit()
    if not release_enabled():
        return
    identity = db.scalar(select(EvidenceLinkJob).where(EvidenceLinkJob.status == "queued")
        .order_by(EvidenceLinkJob.created_at, EvidenceLinkJob.id).limit(1))
    if identity is None:
        return
    job, provider = _lock_job(db, identity)
    if job is None or job.status != "queued":
        db.rollback()
        return
    if provider is None:
        _terminal(job, "cancelled", "evidence_links_unavailable")
        db.commit()
        return
    job_id = job.id
    try:
        payload = _decrypt(db, job, "source_encrypted")
        llm_runtime.validate_provider_snapshot_for_config(payload["provider"], config=provider.config, expected_model=job.model_name)
        job.status = "preparing"
        job.deadline_at = utcnow() + timedelta(seconds=PREPARE_SECONDS)
        db.commit()
    except Exception:
        db.rollback()
        db.execute(update(EvidenceLinkJob).where(EvidenceLinkJob.id == job_id,
            EvidenceLinkJob.status == "queued").values(status="failed", source_encrypted=None,
            completed_at=utcnow(), error_code="evidence_snapshot_invalid"))
        db.commit()
        return
    try:
        live_search = nice_search_enabled()
        messages = _prepare(db, job, payload, live_search=live_search)
        if messages is None:
            # Redaction removed the meaningful content: no LLM or quota attempt.
            locked, provider = _lock_job(db, job)
            if locked is not None and locked.status == "preparing":
                if provider is None:
                    _terminal(locked, "cancelled", "evidence_links_unavailable")
                else:
                    locked.result_encrypted = _encrypt(db, locked, "result_encrypted",
                        {"status": "no_meaningful_content", "codes": []})
                    _terminal(locked, "completed")
            db.commit()
            return
        config = db.get(TeamLlmConfig, job.llm_config_id)
        if config is None:
            raise ValueError("provider unavailable")
        snapshot = llm_runtime.validate_provider_snapshot_for_config(payload["provider"], config=config, expected_model=job.model_name)
        credential = _resolve_generation_credential(config)
        system, user = messages
        request_body = llm_runtime.generation_request_snapshot(adapter_kind=config.adapter_kind,
            model=job.model_name, user_id=job.owner_user_id, system_message=system, user_message=user,
            output_token_cap=OUTPUT_TOKENS, temperature=0.0)
        cap = llm_runtime.request_output_token_cap(request_body)
        if not isinstance(cap, int) or cap <= 0:
            raise ValueError("output cap unavailable")
        require_supported_execution_context()
        # Final owner/team/model fence, after deidentification and immediately
        # before quota submission. Both opt-out routes serialize against it.
        locked, current = _lock_job(db, job)
        if locked is None or locked.status != "preparing":
            db.rollback()
            return
        if current is None or locked.deadline_at <= utcnow():
            _terminal(locked, "cancelled", "evidence_links_unavailable")
            db.commit()
            return
        llm_runtime.validate_provider_snapshot_for_config(snapshot, config=current.config, expected_model=locked.model_name)
        now = utcnow()
        attempt = reserve_provider_attempt(db, team_id=locked.team_id, owner_user_id=locked.owner_user_id,
            resource=QuotaResource.tokens, attempt_kind=AttemptKind.llm_evidence_links,
            correlation_id=locked.id, attempt_number=1,
            reserved_units=estimate_token_reservation((system, user), max_completion_tokens=cap),
            reservation_valid_until=now + timedelta(seconds=PROVIDER_SECONDS + 30),
            authorized_at=now, transcript_id=locked.transcript_id,
            provider_adapter=current.config.adapter_kind.value, provider_model=locked.model_name)
        mark_provider_attempt_submitted(db, attempt_id=attempt.id,
            deadline_at=now + timedelta(seconds=PROVIDER_SECONDS), now=now)
        attempt_id = attempt.id
        frozen_adapter_kind = current.config.adapter_kind
        locked.status = "submitted"
        locked.deadline_at = now + timedelta(seconds=PROVIDER_SECONDS)
        locked.source_encrypted = None
        db.commit()
    except Exception:
        _fail_preparation(db, job_id, "evidence_preparation_failed")
        return
    parsed, usage, timed_out = None, None, False
    try:
        with provider_attempt_execution(db, attempt_id=attempt_id, maximum_seconds=PROVIDER_SECONDS):
            raw, usage = _invoke_frozen_llm(config=config, adapter_kind=frozen_adapter_kind,
                base_url=snapshot["base_url"], provider_config=snapshot["provider_config"],
                credential=credential, request_body=request_body)
        parsed = parse_topic_selection(raw) if live_search else parse_classification(raw)
    except AppError as exc:
        timed_out = exc.code == "llm_provider_timeout"
    except Exception:
        pass
    try:
        locked, current = _lock_job(db, job)
        attempt = db.scalar(select(ProviderAttempt).where(ProviderAttempt.id == attempt_id).execution_options(populate_existing=True).with_for_update())
        if attempt is None or attempt.status is not AttemptStatus.submitted:
            db.rollback()
            return
        if timed_out:
            settle_provider_attempt_timeout_waived(db, attempt_id=attempt_id)
        elif isinstance(usage, dict) and type(usage.get("total_tokens")) is int:
            settle_provider_attempt_tokens(db, attempt_id=attempt_id, reported_total_tokens=usage["total_tokens"],
                reported_input_tokens=usage.get("input_tokens"), reported_output_tokens=usage.get("output_tokens"),
                outcome=AttemptOutcome.succeeded if parsed is not None else AttemptOutcome.failed)
        else:
            settle_provider_attempt_unknown_tokens(db, attempt_id=attempt_id, allow_timeout_waiver=parsed is None)
        if locked is not None and locked.status == "submitted":
            if current is None or locked.deadline_at <= utcnow():
                _terminal(locked, "cancelled", "evidence_result_unavailable")
            elif parsed is None:
                _terminal(locked, "failed", "evidence_provider_failed")
            elif live_search and parsed.status == "matched":
                # Settle the LLM attempt before any external reference lookup.
                # A later NICE failure must never trigger another LLM call.
                locked.deadline_at = utcnow() + timedelta(seconds=60)
                db.commit()
                _resolve_live_references(db, job, parsed.topics)
                return
            else:
                result = ({"status": parsed.status, "references": []} if live_search
                          else {"status": parsed.status, "codes": [ref.code for ref in parsed.references]})
                locked.result_encrypted = _encrypt(db, locked, "result_encrypted", result)
                _terminal(locked, "completed")
        db.commit()
    except Exception:
        db.rollback()
        # Existing quota lifecycle handles any unresolved submitted attempt.
        # The queue deadline sweeper marks the job failed without resubmission.
        return


def _resolve_live_references(db: Session, identity: EvidenceLinkJob, topics: tuple[str, ...]) -> None:
    """Recheck authorization before each lookup and discard results on opt-out."""
    def authorized() -> bool:
        try:
            locked, provider = _lock_job(db, identity)
            allowed = bool(locked is not None and locked.status == "submitted"
                           and locked.deadline_at > utcnow() and provider is not None
                           and nice_search_enabled())
            db.commit()
            return allowed
        except Exception:
            db.rollback()
            return False

    try:
        references = resolve_topics(db, topics, authorize=authorized)
        result = {"status": "matched" if references else "no_matching_reference",
                  "references": [{"code": ref.code, "topic": ref.topic} for ref in references]}
    except NiceSearchUnavailable:
        result = None
    except Exception:
        db.rollback()
        result = None
    try:
        locked, provider = _lock_job(db, identity)
        if locked is not None and locked.status == "submitted":
            if provider is None or not nice_search_enabled() or locked.deadline_at <= utcnow():
                _terminal(locked, "cancelled", "evidence_result_unavailable")
            elif result is None:
                _terminal(locked, "failed", "nice_search_unavailable")
            else:
                locked.result_encrypted = _encrypt(db, locked, "result_encrypted", result)
                _terminal(locked, "completed")
        db.commit()
    except Exception:
        db.rollback()
