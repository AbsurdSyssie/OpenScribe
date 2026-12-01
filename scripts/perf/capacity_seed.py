#!/usr/bin/env python3
"""Create disposable, synthetic accounts and sources for capacity measurements."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from urllib.parse import urlparse

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from pydantic import EmailStr, TypeAdapter, ValidationError

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from app.models import (  # noqa: E402
    LlmAdapterKind, LlmAuthMode, LlmConfigSetupStatus, LlmProviderPreset,
    PromptTemplate, TeamLlmConfig, TeamLlmProviderModelPolicy,
    TeamLlmSelection, TeamRole, TemplateMode, TemplateScope,
    User,
)
from app.schemas import TranscriptStart  # noqa: E402
from app.schemas.templates import (  # noqa: E402
    PromptTemplateUpsert, StructuredTemplateConfig, StructuredTemplateSectionConfig,
)
from app.services.content_crypto import ensure_user_dek  # noqa: E402
from app.services.local_demo import ensure_local_demo_team, ensure_local_demo_user  # noqa: E402
from app.services.templates import upsert_personal_template  # noqa: E402
from app.services.transcripts import commit_transcript_text, start_transcript  # noqa: E402

VERSION = "openscribe_capacity_seed_v1"
BENCH_MARKER_CONTENT = "openscribe_capacity_bench_v1"
DEFAULT_OUTPUT_MARKER = Path("/tmp/openscribe-capacity-seed-complete")
SYNTHETIC_TRANSCRIPT = (
    "Clinician: What would you like help with today?\n"
    "Patient: I have had a mild headache since yesterday. I have no weakness, "
    "confusion, fever, injury, or vision changes. I have no regular medicines.\n"
    "Clinician: Observations are stable. We discussed hydration, simple analgesia "
    "if suitable, and seeking urgent care for new neurological symptoms or worsening pain."
)


def _required(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise SystemExit(f"{name} is required")
    return value


def _guard() -> tuple[Path, Path]:
    if os.getenv("APP_ENV", "").strip().lower() not in {"local", "dev", "development"}:
        raise SystemExit("Capacity seeding is allowed only in a local/development app environment.")
    if os.getenv("CAPACITY_SEED_ENABLED", "").strip().lower() not in {"1", "true", "yes"}:
        raise SystemExit("CAPACITY_SEED_ENABLED=true is required.")
    bench_marker = Path(os.getenv("CAPACITY_BENCH_MARKER", "/app/.capacity/bench-owned"))
    try:
        marker_text = bench_marker.read_text(encoding="utf-8").strip()
    except OSError:
        marker_text = ""
    if marker_text != BENCH_MARKER_CONTENT:
        raise SystemExit("The disposable benchmark ownership marker is missing or invalid.")
    output_marker = Path(os.getenv("CAPACITY_SEED_MARKER", str(DEFAULT_OUTPUT_MARKER)))
    if not os.getenv("DATABASE_URL"):
        raise SystemExit("DATABASE_URL is required")
    _required("CAPACITY_PASSWORD")
    return bench_marker, output_marker


def main() -> None:
    _, output_marker = _guard()
    count = int(os.getenv("CAPACITY_USER_COUNT", "12"))
    if not 1 <= count <= 250:
        raise SystemExit("CAPACITY_USER_COUNT must be between 1 and 250")
    provider_url = _required("CAPACITY_PROVIDER_URL").rstrip("/")
    parsed_provider = urlparse(provider_url)
    if (parsed_provider.scheme != "http" or parsed_provider.hostname not in {"127.0.0.1", "localhost"}
            or parsed_provider.port != 9100 or parsed_provider.path != "/v1"
            or parsed_provider.username is not None or parsed_provider.password is not None):
        raise SystemExit("CAPACITY_PROVIDER_URL must be http://127.0.0.1:9100/v1 (or localhost equivalent).")
    password = os.environ["CAPACITY_PASSWORD"]
    # `example.com` is reserved for documentation and passes the app's EmailStr validation.
    domain = os.getenv("CAPACITY_EMAIL_DOMAIN", "capacity.example.com").strip().lower()
    try:
        email_adapter = TypeAdapter(EmailStr)
        for index in range(1, count + 1):
            email_adapter.validate_python(f"clinician-{index:03d}@{domain}")
    except ValidationError:
        raise SystemExit("CAPACITY_EMAIL_DOMAIN must produce valid synthetic account email addresses.") from None
    team_name = os.getenv("CAPACITY_TEAM_NAME", "OpenScribe Disposable Capacity Team")
    engine = create_engine(os.environ["DATABASE_URL"], future=True)
    with Session(engine) as db:
        if output_marker.exists():
            try:
                old = json.loads(output_marker.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                old = {}
            if old.get("version") == VERSION:
                print(json.dumps(old, sort_keys=True))
                return

        team = ensure_local_demo_team(db, name=team_name)
        users = []
        for index in range(1, count + 1):
            handle = f"clinician-{index:03d}"
            user = ensure_local_demo_user(
                db, full_name=f"Synthetic Clinician {index:03d}",
                email=f"{handle}@{domain}", password=password, team=team,
                team_role=TeamRole.user, is_system_admin=False,
            )
            ensure_user_dek(db, user=user)
            db.commit()
            template = db.scalar(select(PromptTemplate).where(
                PromptTemplate.scope == TemplateScope.user,
                PromptTemplate.owner_user_id == user.id,
                PromptTemplate.name == "Synthetic capacity note",
            ))
            if template is None:
                config = StructuredTemplateConfig(profile="emis", sections=[
                    StructuredTemplateSectionConfig(section_key=key, instruction=instruction, section_order=order)
                    for order, (key, instruction) in enumerate((
                        ("problem", "Summarise the presenting problem."),
                        ("history", "Summarise relevant history and negatives."),
                        ("tasks", "Summarise the agreed plan and safety net."),
                    ), start=1)
                ])
                template = upsert_personal_template(db, user, PromptTemplateUpsert(
                    scope=TemplateScope.user, name="Synthetic capacity note",
                    description="Synthetic benchmark fixture.",
                    prompt_text="Create a concise note using only the supplied synthetic sources.",
                    mode=TemplateMode.structured, config_json=config, is_active=True,
                ))
            transcript = start_transcript(db, user, TranscriptStart(
                title="Synthetic capacity consultation",
                current_draft_text_encrypted=f"Synthetic clinician handle: {handle}.\n{SYNTHETIC_TRANSCRIPT}",
            ))
            transcript = commit_transcript_text(db, user, transcript_id=transcript.id,
                                                plaintext=f"Synthetic clinician handle: {handle}.\n{SYNTHETIC_TRANSCRIPT}")
            users.append({"handle": handle, "email": user.email,
                          "user_id": str(user.id), "transcript_id": str(transcript.id),
                          "template_id": str(template.id)})

        config = db.scalar(select(TeamLlmConfig).where(
            TeamLlmConfig.team_id == team.id, TeamLlmConfig.label == "Synthetic Capacity Provider"
        ))
        creator = db.get(User, users[0]["user_id"])
        if creator is None:
            raise SystemExit("The synthetic provider owner account could not be loaded.")
        if config is None:
            config = TeamLlmConfig(
                team_id=team.id, label="Synthetic Capacity Provider",
                provider_preset=LlmProviderPreset.custom_openai_compatible.value,
                adapter_kind=LlmAdapterKind.openai_chat, base_url=provider_url,
                auth_mode=LlmAuthMode.none, model_name="capacity-synthetic",
                available_models_json=["capacity-synthetic"],
                provider_config_json={}, setup_status=LlmConfigSetupStatus.ready,
                vault_secret_ref="", is_active=True,
                created_by_user_id=creator.id,
                updated_by_user_id=creator.id,
            )
            db.add(config)
            db.flush()
        db.merge(TeamLlmProviderModelPolicy(
            llm_config_id=config.id, team_id=team.id,
            enabled_models_json=["capacity-synthetic"], default_model_name="capacity-synthetic",
            updated_by_user_id=creator.id,
        ))
        selection = db.scalar(select(TeamLlmSelection).where(TeamLlmSelection.team_id == team.id))
        if selection is None:
            db.add(TeamLlmSelection(
                team_id=team.id,
                llm_config_id=config.id,
                allowed_models_json=["capacity-synthetic"],
                selected_by_user_id=creator.id,
            ))
        else:
            selection.llm_config_id = config.id
            selection.allowed_models_json = ["capacity-synthetic"]
            selection.selected_by_user_id = creator.id
        db.commit()
        result = {"version": VERSION, "team_id": str(team.id),
                  "provider_config_id": str(config.id), "users": users}

    output_marker.parent.mkdir(parents=True, exist_ok=True)
    temporary = output_marker.with_suffix(output_marker.suffix + ".tmp")
    temporary.write_text(json.dumps(result, sort_keys=True) + "\n", encoding="utf-8")
    temporary.replace(output_marker)
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
