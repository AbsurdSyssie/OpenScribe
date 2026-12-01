"""Team policy and dedicated evidence model selection.

No clinical content, credentials or provider calls. Dispatch integration must
recheck policy under the established locks immediately before submission.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.errors import AppError
from app.models import (
    LlmConfigSetupStatus, Team, TeamEvidenceLinkPolicy, TeamLlmConfig,
    TeamStatus, User, UserStatus,
)
from app.schemas.evidence_links import EvidenceLinkPolicyDetail, EvidenceLinkPolicyUpsert
from app.services.evidence_links import eligible
from app.services.llm_model_policy import get_provider_model_policy, model_allowed_for_provider
from app.services.preferences import evidence_links_preference_enabled
from app.services.security_audit import record_security_event


@dataclass(frozen=True, slots=True)
class EvidenceProvider:
    config: TeamLlmConfig
    model_name: str


def release_enabled() -> bool:
    return os.getenv("EVIDENCE_LINKS_ENABLED", "false").lower() in {"1", "true", "yes"}


def _admin_team(db: Session, actor: User, team_id: UUID, *, lock: bool = False) -> Team:
    if not actor.is_system_admin:
        raise AppError(403, "forbidden", "System administrator access required")
    query = select(Team).where(Team.id == team_id).execution_options(populate_existing=True)
    if lock:
        query = query.with_for_update()
    team = db.scalar(query)
    if team is None:
        raise AppError(404, "not_found", "Team not found")
    return team


def _provider(db: Session, *, team_id: UUID, config_id: UUID | None,
              model_name: str | None, lock: bool = False) -> EvidenceProvider | None:
    if config_id is None or not model_name:
        return None
    query = select(TeamLlmConfig).where(
        TeamLlmConfig.id == config_id,
        TeamLlmConfig.team_id == team_id,
        TeamLlmConfig.revision_of_config_id.is_(None),
        TeamLlmConfig.is_active.is_(True),
        TeamLlmConfig.setup_status == LlmConfigSetupStatus.ready,
    ).execution_options(populate_existing=True)
    if lock:
        query = query.with_for_update()
    config = db.scalar(query)
    if config is None:
        return None
    if lock:
        get_provider_model_policy(db, config=config, lock=True)
    if not model_allowed_for_provider(db, config=config, model_name=model_name):
        return None
    return EvidenceProvider(config, model_name)


def _detail(db: Session, team: Team, row: TeamEvidenceLinkPolicy | None) -> EvidenceLinkPolicyDetail:
    if row is None:
        return EvidenceLinkPolicyDetail(team_id=team.id, enabled=False, release_enabled=release_enabled())
    provider = _provider(db, team_id=team.id, config_id=row.llm_config_id, model_name=row.model_name)
    return EvidenceLinkPolicyDetail(
        team_id=team.id, enabled=row.enabled, llm_config_id=row.llm_config_id,
        model_name=row.model_name, provider_available=provider is not None,
        release_enabled=release_enabled(),
    )


def read_team_policy(db: Session, actor: User, *, team_id: UUID) -> EvidenceLinkPolicyDetail:
    team = _admin_team(db, actor, team_id)
    return _detail(db, team, db.get(TeamEvidenceLinkPolicy, team_id, populate_existing=True))


def set_team_policy(db: Session, actor: User, payload: EvidenceLinkPolicyUpsert) -> EvidenceLinkPolicyDetail:
    # Serialize first insert and changes through the existing team root.
    team = _admin_team(db, actor, payload.team_id, lock=True)
    row = db.get(TeamEvidenceLinkPolicy, team.id, populate_existing=True)
    model_name = payload.model_name.strip() if payload.model_name else None
    config_id = payload.llm_config_id
    # A disable-only request retains the existing model choice.
    if not payload.enabled and row is not None and not ({"llm_config_id", "model_name"} & payload.model_fields_set):
        config_id, model_name = row.llm_config_id, row.model_name
    elif config_id is not None or model_name is not None or payload.enabled:
        if _provider(db, team_id=team.id, config_id=config_id, model_name=model_name, lock=True) is None:
            raise AppError(422, "business_rule_violation", "Choose an enabled evidence-link model for this team")
    if payload.enabled and team.status != TeamStatus.active:
        raise AppError(422, "business_rule_violation", "Cannot enable evidence links for an inactive team")
    if row is None:
        row = TeamEvidenceLinkPolicy(team_id=team.id)
    if not payload.enabled or (row.llm_config_id, row.model_name) != (config_id, model_name):
        from app.services.evidence_link_jobs import cancel_evidence_jobs
        cancel_evidence_jobs(db, team_id=team.id)
    row.enabled, row.llm_config_id, row.model_name = payload.enabled, config_id, model_name
    db.add(row)
    db.commit()
    record_security_event(db, action="evidence_link_policy_set", actor=actor, team_id=team.id,
                          details={"category": "provider", "outcome": "success",
                                   "object_type": "team_evidence_link_policy", "object_id": str(team.id)})
    return _detail(db, team, row)


def effective_evidence_links(db: Session, actor: User, *, lock: bool = False) -> EvidenceProvider | None:
    """Read-only capability; never use this alone as a dispatch authorization."""
    if not release_enabled() or actor.is_system_admin or actor.team_id is None or actor.status != UserStatus.active:
        return None
    team_query = select(Team).where(Team.id == actor.team_id).execution_options(populate_existing=True)
    if lock:
        team_query = team_query.with_for_update()
    team = db.scalar(team_query)
    if team is None or team.status != TeamStatus.active:
        return None
    row = db.get(TeamEvidenceLinkPolicy, actor.team_id, populate_existing=True)
    if row is None or not row.enabled or not evidence_links_preference_enabled(db, actor):
        return None
    provider = _provider(db, team_id=team.id, config_id=row.llm_config_id, model_name=row.model_name, lock=lock)
    if not eligible(team_enabled=row.enabled, user_enabled=True,
                    provider_configured=provider is not None, release_enabled=True):
        return None
    return provider
