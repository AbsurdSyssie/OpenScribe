import logging
import os

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.pool import NullPool

from tests.db_utils import ensure_database_exists, ensure_safe_test_database_url


TEST_DATABASE_URL = ensure_safe_test_database_url()
ensure_database_exists(TEST_DATABASE_URL)
engine = create_engine(TEST_DATABASE_URL, future=True, poolclass=NullPool)


def alembic_config() -> Config:
    os.environ["ALEMBIC_DATABASE_URL"] = TEST_DATABASE_URL
    config = Config("alembic.ini")
    config.set_main_option("sqlalchemy.url", TEST_DATABASE_URL)
    return config


def reset_public_schema() -> None:
    engine.dispose()
    with engine.connect() as connection:
        connection = connection.execution_options(isolation_level="AUTOCOMMIT")
        connection.execute(text("DROP SCHEMA IF EXISTS public CASCADE"))
        connection.execute(text("CREATE SCHEMA public AUTHORIZATION CURRENT_USER"))
        connection.execute(text("GRANT ALL ON SCHEMA public TO CURRENT_USER"))


def current_tables() -> set[str]:
    inspector = inspect(engine)
    return set(inspector.get_table_names())


def _seed_problem_plan_owner(connection) -> dict[str, str]:
    ids = {
        "team": "00000000-0000-0000-0000-000000009201",
        "owner": "00000000-0000-0000-0000-000000009202",
        "transcript": "00000000-0000-0000-0000-000000009203",
        "plan": "00000000-0000-0000-0000-000000009204",
    }
    connection.execute(text("""
        INSERT INTO teams (id, name, name_key, status, default_retention_days, created_at, updated_at)
        VALUES (:id, 'Problem plan migration team', 'problem plan migration team', 'active', 30, NOW(), NOW())
    """), {"id": ids["team"]})
    connection.execute(text("""
        INSERT INTO users (
            id, full_name, email, password_hash, team_id, team_role, is_system_admin, status,
            must_change_password, onboarding_state, mfa_required, mfa_enabled,
            example_consultation_pending, created_at, updated_at
        ) VALUES (
            :id, 'Problem plan migration owner', 'problem-plan-migration@example.test', 'synthetic-hash',
            :team_id, 'user', false, 'active', false, 'complete', true, false, false, NOW(), NOW()
        )
    """), {"id": ids["owner"], "team_id": ids["team"]})
    connection.execute(text("""
        INSERT INTO transcripts (
            id, owner_user_id, team_id, title, ingestion_mode, status,
            next_live_chunk_sequence_no_applied, retention_days_applied,
            retention_expires_at, created_at, multiple_problems, is_example
        ) VALUES (
            :id, :owner_id, :team_id, 'Synthetic migration transcript', 'whole_file', 'ready',
            1, 30, NOW() + INTERVAL '30 days', NOW(), false, false
        )
    """), {"id": ids["transcript"], "owner_id": ids["owner"], "team_id": ids["team"]})
    return ids


def _insert_problem_plan(connection, ids: dict[str, str]) -> None:
    connection.execute(text("""
        INSERT INTO consultation_problem_plans (
            id, owner_user_id, team_id, transcript_id, retention_expires_at,
            plan_encrypted, created_at, updated_at
        ) VALUES (
            :id, :owner_id, :team_id, :transcript_id, NOW() + INTERVAL '30 days',
            'synthetic encrypted plan', NOW(), NOW()
        )
    """), {
        "id": ids["plan"], "owner_id": ids["owner"], "team_id": ids["team"],
        "transcript_id": ids["transcript"],
    })


def _assert_integrity_error(
    connection,
    statement: str,
    params: dict[str, object],
    *,
    expected_constraint: str,
) -> None:
    with pytest.raises(IntegrityError) as exc_info:
        with connection.begin_nested():
            connection.execute(text(statement), params)
    assert exc_info.value.orig.diag.constraint_name == expected_constraint


@pytest.mark.migration
def test_consultation_first_content_migration_keeps_legacy_dates():
    reset_public_schema()
    config = alembic_config()
    command.upgrade(config, "02b3c4d5e6f7")
    with engine.begin() as connection:
        ids = _seed_problem_plan_owner(connection)

    command.upgrade(config, "03c4d5e6f7a8")
    with engine.begin() as connection:
        legacy = connection.execute(text("""
            SELECT track_first_content_at, first_content_at, created_at, retention_expires_at
            FROM transcripts WHERE id = :id
        """), {"id": ids["transcript"]}).one()
        assert legacy.track_first_content_at is False
        assert legacy.first_content_at is None
        new_id = "00000000-0000-0000-0000-000000009205"
        new = connection.execute(text("""
            INSERT INTO transcripts (
                id, owner_user_id, team_id, title, ingestion_mode, status,
                next_live_chunk_sequence_no_applied, retention_days_applied,
                retention_expires_at, created_at, multiple_problems, is_example
            )
            SELECT :new_id, owner_user_id, team_id, 'New synthetic transcript', ingestion_mode, status,
                next_live_chunk_sequence_no_applied, retention_days_applied,
                retention_expires_at, created_at, multiple_problems, is_example
            FROM transcripts WHERE id = :legacy_id
            RETURNING track_first_content_at, first_content_at
        """), {"legacy_id": ids["transcript"], "new_id": new_id}).one()
        assert new.track_first_content_at is True
        assert new.first_content_at is None
        _assert_integrity_error(
            connection,
            "UPDATE transcripts SET first_content_at = now() WHERE id = :id",
            {"id": ids["transcript"]},
            expected_constraint="ck_transcripts_first_content_tracking",
        )
        assert "ix_transcripts_owner_sidebar_timestamp" in {
            index["name"] for index in inspect(connection).get_indexes("transcripts")
        }

    command.downgrade(config, "02b3c4d5e6f7")
    with engine.connect() as connection:
        columns = {column["name"] for column in inspect(connection).get_columns("transcripts")}
        assert {"track_first_content_at", "first_content_at"}.isdisjoint(columns)
        original_dates = connection.execute(text("""
            SELECT created_at, retention_expires_at FROM transcripts WHERE id = :id
        """), {"id": ids["transcript"]}).one()
        assert original_dates == (legacy.created_at, legacy.retention_expires_at)


@pytest.mark.migration
def test_standalone_terms_revision_repairs_first_content_schema_without_losing_evidence():
    reset_public_schema()
    config = alembic_config()
    command.upgrade(config, "04d5e6f7a8b9")
    with engine.begin() as connection:
        # Reproduce the standalone branch's schema: it applied the actual 04
        # Terms migration directly after 02, so the 03-owned transcript schema
        # is absent while the Alembic stamp and acceptance table remain real.
        connection.execute(text("DROP INDEX ix_transcripts_owner_sidebar_timestamp"))
        connection.execute(text(
            "ALTER TABLE transcripts DROP CONSTRAINT ck_transcripts_first_content_tracking"
        ))
        connection.execute(text(
            "ALTER TABLE transcripts DROP COLUMN track_first_content_at, DROP COLUMN first_content_at"
        ))
        ids = _seed_problem_plan_owner(connection)
        connection.execute(text("""
            INSERT INTO scribe_terms_acceptances (id, user_id, version_no, accepted_at)
            VALUES (
                '00000000-0000-0000-0000-000000009206',
                :user_id,
                7,
                TIMESTAMPTZ '2026-11-20 10:11:12+00'
            )
        """), {"user_id": ids["owner"]})

    command.upgrade(config, "head")
    with engine.begin() as connection:
        acceptance = connection.execute(text("""
            SELECT version_no, accepted_at FROM scribe_terms_acceptances
            WHERE user_id = :user_id
        """), {"user_id": ids["owner"]}).one()
        legacy = connection.execute(text("""
            SELECT track_first_content_at, first_content_at, created_at, source_revision, draft_last_ack_encrypted
            FROM transcripts WHERE id = :id
        """), {"id": ids["transcript"]}).one()
        assert acceptance.version_no == 7
        assert acceptance.accepted_at.isoformat() == "2026-11-20T10:11:12+00:00"
        assert legacy.track_first_content_at is False
        assert legacy.first_content_at is None
        assert legacy.source_revision == 0
        assert legacy.draft_last_ack_encrypted is None

        new = connection.execute(text("""
            INSERT INTO transcripts (
                id, owner_user_id, team_id, title, ingestion_mode, status,
                next_live_chunk_sequence_no_applied, retention_days_applied,
                retention_expires_at, created_at, multiple_problems, is_example
            )
            SELECT '00000000-0000-0000-0000-000000009207', owner_user_id, team_id,
                'New synthetic transcript', ingestion_mode, status,
                next_live_chunk_sequence_no_applied, retention_days_applied,
                retention_expires_at, created_at, multiple_problems, is_example
            FROM transcripts WHERE id = :legacy_id
            RETURNING track_first_content_at, first_content_at
        """), {"legacy_id": ids["transcript"]}).one()
        assert new.track_first_content_at is True
        assert new.first_content_at is None
        _assert_integrity_error(
            connection,
            "UPDATE transcripts SET first_content_at = now() WHERE id = :id",
            {"id": ids["transcript"]},
            expected_constraint="ck_transcripts_first_content_tracking",
        )
        assert "ix_transcripts_owner_sidebar_timestamp" in {
            index["name"] for index in inspect(connection).get_indexes("transcripts")
        }
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == (
            ScriptDirectory.from_config(config).get_current_head()
        )

    # On the canonical path, 03 already exists before 04. The reconciliation
    # must leave a real first-content timestamp untouched.
    reset_public_schema()
    command.upgrade(config, "04d5e6f7a8b9")
    with engine.begin() as connection:
        canonical_ids = _seed_problem_plan_owner(connection)
        first_content_at = connection.execute(text("""
            UPDATE transcripts
            SET first_content_at = TIMESTAMPTZ '2026-11-21 09:08:07+00'
            WHERE id = :id
            RETURNING first_content_at
        """), {"id": canonical_ids["transcript"]}).scalar_one()

    command.upgrade(config, "head")
    with engine.connect() as connection:
        retained_first_content_at = connection.execute(text("""
            SELECT first_content_at FROM transcripts WHERE id = :id
        """), {"id": canonical_ids["transcript"]}).scalar_one()
    assert retained_first_content_at == first_content_at


@pytest.mark.migration
def test_team_quota_defaults_migration_backfills_teams_without_changing_user_limits():
    reset_public_schema()
    config = alembic_config()
    command.upgrade(config, "e8f9a0b1c2d3")

    team_id = "00000000-0000-0000-0000-000000000981"
    user_id = "00000000-0000-0000-0000-000000000982"
    with engine.begin() as connection:
        connection.execute(text(
            "INSERT INTO teams (id, name, name_key, status, default_retention_days, created_at, updated_at) "
            "VALUES (:id, 'Quota defaults migration', 'quota defaults migration', 'active', 30, NOW(), NOW())"
        ), {"id": team_id})
        connection.execute(text(
            "INSERT INTO users (id, email, password_hash, team_id, team_role, is_system_admin, status, "
            "must_change_password, onboarding_state, mfa_required, mfa_enabled, example_consultation_pending, created_at, updated_at, "
            "daily_token_limit, monthly_token_limit, daily_audio_seconds_limit, monthly_audio_seconds_limit) "
            "VALUES (:id, 'quota-migration@example.test', 'test-hash', :team_id, 'user', FALSE, 'active', "
            "FALSE, 'complete', FALSE, TRUE, FALSE, NOW(), NOW(), NULL, NULL, NULL, NULL)"
        ), {"id": user_id, "team_id": team_id})

    command.upgrade(config, "head")
    with engine.connect() as connection:
        team_values = connection.execute(text(
            "SELECT default_daily_token_limit, default_monthly_token_limit, "
            "default_daily_audio_seconds_limit, default_monthly_audio_seconds_limit FROM teams WHERE id = :id"
        ), {"id": team_id}).one()
        user_values = connection.execute(text(
            "SELECT daily_token_limit, monthly_token_limit, daily_audio_seconds_limit, monthly_audio_seconds_limit "
            "FROM users WHERE id = :id"
        ), {"id": user_id}).one()
        team_columns = {column["name"]: column for column in inspect(connection).get_columns("teams")}
        team_checks = {constraint["name"] for constraint in inspect(connection).get_check_constraints("teams")}

    assert tuple(team_values) == (100_000, 1_000_000, 28_800, 259_200)
    assert tuple(user_values) == (None, None, None, None)
    assert all(team_columns[name]["nullable"] is False for name in team_columns if name.startswith("default_") and "limit" in name)
    assert {
        "ck_teams_default_daily_token_limit_range",
        "ck_teams_default_monthly_token_limit_range",
        "ck_teams_default_daily_audio_seconds_limit_range",
        "ck_teams_default_monthly_audio_seconds_limit_range",
    } <= team_checks


@pytest.mark.migration
def test_split_intent_dispatch_migration_round_trips_metadata_and_preserves_enum_labels():
    reset_public_schema()
    config = alembic_config()
    command.upgrade(config, "a8b9c0d1e2f4")
    columns = {column["name"] for column in inspect(engine).get_columns("consultation_split_intents")}
    assert {"error_code", "completed_at"} <= columns
    checks = {check["name"] for check in inspect(engine).get_check_constraints("consultation_split_intents")}
    assert "ck_consultation_split_intents_error_code_length" in checks
    with engine.connect() as connection:
        for enum_name, label in (
            ("taskdispatchkind", "consultation_split_intent"),
            ("taskdispatchsourcekind", "consultation_split_intent"),
            ("consultationsplitintentstatus", "failed"),
        ):
            labels = connection.execute(text(
                "SELECT enumlabel FROM pg_enum JOIN pg_type ON pg_enum.enumtypid = pg_type.oid "
                "WHERE pg_type.typname = :enum_name"
            ), {"enum_name": enum_name}).scalars().all()
            assert label in labels
    command.downgrade(config, "z7c8d9e0f1a2")
    columns = {column["name"] for column in inspect(engine).get_columns("consultation_split_intents")}
    assert not {"error_code", "completed_at"} & columns
    # Append-only enum labels survive downgrade; re-upgrade must tolerate them.
    command.upgrade(config, "a8b9c0d1e2f4")
    columns = {column["name"] for column in inspect(engine).get_columns("consultation_split_intents")}
    assert {"error_code", "completed_at"} <= columns


@pytest.mark.migration
def test_alembic_upgrade_keeps_application_loggers_enabled():
    reset_public_schema()
    stt_logger = logging.getLogger("openscribe.stt")
    stt_logger.disabled = False

    command.upgrade(alembic_config(), "head")

    assert stt_logger.disabled is False


@pytest.mark.migration
def test_llm_model_policy_migration_preserves_effective_choices_and_manual_roots():
    reset_public_schema()
    config = alembic_config()
    command.upgrade(config, "h1i2j3k4l5m6")
    team_id = "00000000-0000-0000-0000-000000000991"
    nullable_checker_team_id = "00000000-0000-0000-0000-000000001001"
    admin_id = "00000000-0000-0000-0000-000000000992"
    manual_id = "00000000-0000-0000-0000-000000000993"
    restricted_id = "00000000-0000-0000-0000-000000000994"
    nullable_checker_config_id = "00000000-0000-0000-0000-000000001002"
    with engine.begin() as connection:
        connection.execute(text(
            "INSERT INTO teams (id, name, name_key, status, default_retention_days, created_at, updated_at) "
            "VALUES (:id, 'Provider policy migration', 'provider policy migration', 'active', 30, NOW(), NOW())"
        ), {"id": team_id})
        connection.execute(text(
            "INSERT INTO teams (id, name, name_key, status, default_retention_days, created_at, updated_at) "
            "VALUES (:id, 'Nullable checker migration', 'nullable checker migration', 'active', 30, NOW(), NOW())"
        ), {"id": nullable_checker_team_id})
        connection.execute(text(
            "INSERT INTO users (id, full_name, email, password_hash, team_id, team_role, is_system_admin, status, "
            "must_change_password, onboarding_state, mfa_required, mfa_enabled, example_consultation_pending, created_at, updated_at) "
            "VALUES (:id, 'Policy Admin', 'policy-migration@example.test', 'test-hash', NULL, NULL, true, 'active', "
            "false, 'complete', true, true, false, NOW(), NOW())"
        ), {"id": admin_id})
        connection.execute(text("""
            INSERT INTO team_llm_configs (
                id, team_id, label, provider_preset, adapter_kind, base_url, auth_mode, model_name,
                available_models_json, inspection_metadata_json, provider_config_json, setup_status, vault_secret_ref,
                is_active, created_by_user_id, updated_by_user_id, created_at, updated_at
            ) VALUES
                (:manual, :team, 'Manual root', 'openai', 'openai_chat', 'https://provider.example/v1', 'bearer',
                 'manual-v1', '[]'::json, '{}'::json, '{}'::json, 'ready', 'secret:manual', true, :admin, :admin, NOW(), NOW()),
                (:restricted, :team, 'Restricted root', 'openai', 'openai_chat', 'https://provider.example/v1', 'bearer',
                 'model-a', '["model-a", "model-b"]'::json, '{}'::json, '{}'::json, 'ready', 'secret:restricted', true, :admin, :admin, NOW(), NOW()),
                (:nullable_checker, :nullable_checker_team, 'Nullable checker root', 'openai', 'openai_chat', 'https://provider.example/v1', 'bearer',
                 'checker-config-model', '["checker-config-model"]'::json, '{}'::json, '{}'::json, 'ready', 'secret:nullable-checker', true, :admin, :admin, NOW(), NOW())
        """), {"manual": manual_id, "restricted": restricted_id, "team": team_id, "nullable_checker": nullable_checker_config_id, "nullable_checker_team": nullable_checker_team_id, "admin": admin_id})
        connection.execute(text("""
            INSERT INTO team_llm_selections (id, team_id, llm_config_id, allowed_models_json, model_name_override, selected_by_user_id)
            VALUES (:id, :team, :restricted, '["model-b"]'::json, 'model-a', :admin)
        """), {"id": "00000000-0000-0000-0000-000000000996", "team": team_id, "restricted": restricted_id, "admin": admin_id})
        connection.execute(text("""
            INSERT INTO team_llm_backup_selections (team_id, llm_config_id, model_name, created_at, updated_at)
            VALUES (:team, :restricted, 'backup-pinned', NOW(), NOW())
        """), {"team": team_id, "restricted": restricted_id})
        connection.execute(text("""
            INSERT INTO team_hallucination_check_selections (
                id, team_id, llm_config_id, model_name_override, selected_by_user_id, created_at, updated_at
            ) VALUES (:id, :team, :restricted, 'checker-pinned', :admin, NOW(), NOW())
        """), {"id": "00000000-0000-0000-0000-000000000995", "team": team_id, "restricted": restricted_id, "admin": admin_id})
        connection.execute(text("""
            INSERT INTO team_hallucination_check_selections (
                id, team_id, llm_config_id, model_name_override, selected_by_user_id, created_at, updated_at
            ) VALUES (:id, :team, :config, NULL, :admin, NOW(), NOW())
        """), {"id": "00000000-0000-0000-0000-000000001003", "team": nullable_checker_team_id, "config": nullable_checker_config_id, "admin": admin_id})

    command.upgrade(config, "head")
    with engine.connect() as connection:
        manual_catalog, manual_models, manual_default = connection.execute(text("""
            SELECT config.available_models_json, policy.enabled_models_json, policy.default_model_name
            FROM team_llm_configs AS config
            JOIN team_llm_provider_model_policies AS policy ON policy.llm_config_id = config.id
            WHERE config.id = :id
        """), {"id": manual_id}).one()
        enabled, default, checker_default = connection.execute(text("""
            SELECT policy.enabled_models_json, policy.default_model_name, checker.model_name_override
            FROM team_llm_provider_model_policies AS policy
            JOIN team_hallucination_check_selections AS checker ON checker.llm_config_id = policy.llm_config_id
            WHERE policy.llm_config_id = :id
        """), {"id": restricted_id}).one()
        nullable_checker_default, nullable_checker_policy_enabled = connection.execute(text("""
            SELECT checker.model_name_override, policy.enabled_models_json
            FROM team_hallucination_check_selections AS checker
            JOIN team_llm_provider_model_policies AS policy ON policy.llm_config_id = checker.llm_config_id
            WHERE checker.llm_config_id = :id
        """), {"id": nullable_checker_config_id}).one()

    assert manual_catalog == ["manual-v1"]
    assert manual_models == ["manual-v1"]
    assert manual_default == "manual-v1"
    assert enabled == ["model-b", "backup-pinned", "checker-pinned"]
    assert default == "model-b"
    assert checker_default == "checker-pinned"
    assert nullable_checker_default == "checker-config-model"
    assert nullable_checker_policy_enabled == ["checker-config-model"]


@pytest.mark.migration
def test_alembic_upgrade_head_creates_expected_schema_and_provider_config_revisions():
    reset_public_schema()

    command.upgrade(alembic_config(), "head")

    assert current_tables() == {
        "alembic_version",
        "auth_email_tokens",
        "account_requests",
        "operator_legal_profiles",
        "oidc_authorization_requests",
        "legal_document_roots",
        "legal_document_versions",
        "legal_document_version_holds",
        "mdt_meetings",
        "mdt_patient_agenda_entries",
        "mdt_invitations",
        "mdt_waiting_entries",
        "mdt_room_credentials",
        "mdt_control_states",
        "mdt_sources",
        "mdt_source_roster_entries",
        "mdt_audio_receipts",
        "mdt_selection_timelines",
        "mdt_patient_switch_events",
        "mdt_transcription_results",
        "mdt_result_speaker_attributions",
        "mdt_result_assignment_revisions",
        "mdt_patient_source_snapshots",
        "mdt_patient_snapshot_segments",
        "mdt_patient_snapshot_payloads",
        "mdt_patient_coverage_warnings",
        "mdt_capture_clock_anchors",
        "mdt_source_connections",
        "mdt_capture_windows",
        "mdt_meeting_template_preferences",
        "mdt_patient_template_preferences",
        "mdt_contribution_deletions",
        "mdt_contribution_erased_ranges",
        "mdt_contribution_erased_audio_ranges",
        "mdt_contribution_snapshot_warnings",
        "mdt_contribution_audio_cleanup_links",
        "mdt_generation_intents",
        "mdt_local_attendees",
        "mdt_meeting_roles",
        "mdt_team_roles",
        "capture_activity_leases",
        "clinical_entities",
        "clinical_entity_runs",
        "consultation_former_teams",
        "consultation_split_analyses",
        "consultation_split_intents",
        "consultation_problem_plans",
        "consultation_split_batches",
        "consultation_split_batch_topics",
        "consultation_split_drafts",
        "consultation_split_draft_topics",
        "consultation_split_executions",
        "consultation_split_topic_outcomes",
        "default_quick_actions",
        "default_quick_action_versions",
        "default_templates",
        "default_template_versions",
        "deidentification_providers",
        "detected_pii_dismissals",
        "generated_document_sections",
        "generated_documents",
        "generation_trace_events",
        "post_consultation_dictation_segments",
        "post_consultation_dictations",
        "provider_attempts",
        "provider_secret_cleanup_jobs",
        "provider_usage_events",
        "quick_actions",
        "quick_action_versions",
        "redaction_entities",
        "redaction_runs",
        "security_audit_events",
        "security_audit_event_holds",
        "scribe_terms_acceptances",
        "smart_phrases",
        "transcript_manual_pii_entities",
        "transcript_capture_settings",
        "transcript_stream_sessions",
        "transcript_stream_windows",
        "transcript_stream_deliveries",
        "telehealth_capture_sessions",
        "telehealth_capture_parts",
        "teams",
        "team_deidentification_provider_assignments",
        "team_deidentification_selections",
        "team_clinical_nlp_selections",
        "team_llm_configs",
        "team_llm_provider_model_policies",
        "team_hallucination_check_selections",
        "team_llm_selections",
        "team_llm_backup_selections",
        "team_stt_configs",
        "team_stt_selections",
        "team_transfer_requests",
        "template_versions",
        "templates",
        "template_suggestion_jobs",
        "users",
        "user_llm_preferences",
        "user_oidc_identities",
        "user_encryption_keys",
        "user_app_preferences",
        "user_quota_policy_events",
        "user_trusted_devices",
        "user_sessions",
        "user_mfa_methods",
        "user_recovery_codes",
        "transcripts",
        "transcript_audio_cleanup_jobs",
        "transcript_ingestion_jobs",
        "transcript_versions",
        "task_dispatch_outbox",
    }


@pytest.mark.migration
def test_mdt_snapshot_attribution_migration_round_trips_from_e_to_f():
    reset_public_schema()
    config = alembic_config()
    command.upgrade(config, "mdt20261217e")

    before_snapshots = {column["name"] for column in inspect(engine).get_columns("mdt_patient_source_snapshots")}
    before_segments = {column["name"] for column in inspect(engine).get_columns("mdt_patient_snapshot_segments")}
    before_payloads = {column["name"] for column in inspect(engine).get_columns("mdt_patient_snapshot_payloads")}
    assert "attribution_style" not in before_snapshots
    assert "attribution_revision" not in before_segments
    assert "attribution_encrypted" not in before_payloads

    command.upgrade(config, "mdt20261217f")
    assert "attribution_style" in {column["name"] for column in inspect(engine).get_columns("mdt_patient_source_snapshots")}
    assert "attribution_revision" in {column["name"] for column in inspect(engine).get_columns("mdt_patient_snapshot_segments")}
    assert "attribution_encrypted" in {column["name"] for column in inspect(engine).get_columns("mdt_patient_snapshot_payloads")}

    command.downgrade(config, "mdt20261217e")
    assert "attribution_style" not in {column["name"] for column in inspect(engine).get_columns("mdt_patient_source_snapshots")}
    assert "attribution_revision" not in {column["name"] for column in inspect(engine).get_columns("mdt_patient_snapshot_segments")}
    assert "attribution_encrypted" not in {column["name"] for column in inspect(engine).get_columns("mdt_patient_snapshot_payloads")}

    command.upgrade(config, "mdt20261217f")
    assert "attribution_encrypted" in {column["name"] for column in inspect(engine).get_columns("mdt_patient_snapshot_payloads")}
    audit_indexes = {index["name"] for index in inspect(engine).get_indexes("security_audit_events")}
    assert "ix_security_audit_events_created_at" in audit_indexes
    inspector = inspect(engine)
    mdt_flag = next(column for column in inspector.get_columns("transcripts") if column["name"] == "is_mdt")
    assert mdt_flag["nullable"] is False
    assert mdt_flag["default"] == "false"
    for table, parent in (("mdt_meetings", "transcripts"), ("mdt_patient_agenda_entries", "mdt_meetings")):
        root_fk = next(fk for fk in inspector.get_foreign_keys(table) if fk["referred_table"] == parent)
        assert root_fk["options"]["ondelete"] == "CASCADE"
    capture_window_columns = {column["name"]: column for column in inspector.get_columns("mdt_capture_windows")}
    assert capture_window_columns["capture_epoch"]["nullable"] is False
    assert capture_window_columns["clock_regressed"]["nullable"] is False
    assert capture_window_columns["clock_regressed"]["default"] == "false"
    assert capture_window_columns["finalization_outcome"]["nullable"] is True
    coverage_marker = next(column for column in inspector.get_columns("mdt_meetings")
                           if column["name"] == "capture_coverage_version")
    assert coverage_marker["nullable"] is True and coverage_marker["default"] is None
    for constraint_name, parent in (
        ("fk_mdt_capture_windows_meeting_root", "mdt_meetings"),
        ("fk_mdt_capture_windows_source_room", "mdt_sources"),
        ("fk_mdt_capture_windows_transcript", "transcripts"),
    ):
        window_fk = next(fk for fk in inspector.get_foreign_keys("mdt_capture_windows") if fk["name"] == constraint_name)
        assert window_fk["referred_table"] == parent
        assert window_fk["options"]["ondelete"] == "CASCADE"
    receipt_window_fk = next(fk for fk in inspector.get_foreign_keys("mdt_audio_receipts")
                             if fk["name"] == "fk_mdt_audio_receipts_window_scope")
    assert receipt_window_fk["constrained_columns"] == ["capture_window_id", "source_id", "meeting_id", "capture_epoch"]
    assert receipt_window_fk["referred_columns"] == ["id", "source_id", "meeting_id", "capture_epoch"]
    assert "generation_trace_enabled" in {column["name"] for column in inspector.get_columns("users")}
    trace_checks = {item["name"] for item in inspector.get_check_constraints("generation_trace_events")}
    assert {"ck_generation_trace_state", "ck_generation_trace_lifetime", "ck_generation_trace_ordinal"} <= trace_checks
    account_request_indexes = {index["name"]: index for index in inspector.get_indexes("account_requests")}
    pending_request_index = account_request_indexes["uq_account_requests_pending_email_team"]
    assert pending_request_index["unique"] is True
    assert "status = 'pending'" in pending_request_index["dialect_options"]["postgresql_where"]
    for table in ("team_stt_configs", "team_llm_configs"):
        assert "revision_of_config_id" in {column["name"] for column in inspector.get_columns(table)}
        indexes = {index["name"]: index for index in inspector.get_indexes(table)}
        assert indexes[f"uq_{table}_team_label_lower"]["unique"] is True
        assert "revision_of_config_id IS NULL" in indexes[f"uq_{table}_team_label_lower"]["dialect_options"]["postgresql_where"]
        assert indexes[f"uq_{table}_pending_revision"]["unique"] is True
        assert "revision_of_config_id IS NOT NULL" in indexes[f"uq_{table}_pending_revision"]["dialect_options"]["postgresql_where"]
    provider_cleanup_columns = {column["name"] for column in inspector.get_columns("provider_secret_cleanup_jobs")}
    provider_cleanup_fks = inspector.get_foreign_keys("provider_secret_cleanup_jobs")
    provider_cleanup_indexes = inspector.get_indexes("provider_secret_cleanup_jobs")
    assert {
        "id",
        "secret_ref",
        "kind",
        "attempt_count",
        "last_error_code",
        "next_attempt_at",
        "created_at",
        "updated_at",
    } == provider_cleanup_columns
    assert provider_cleanup_fks == []
    assert any(item["name"] == "ix_provider_secret_cleanup_jobs_next_attempt_at" for item in provider_cleanup_indexes)
    team_llm_columns = {column["name"]: column for column in inspector.get_columns("team_llm_configs")}
    policy_columns = {column["name"] for column in inspector.get_columns("team_llm_provider_model_policies")}
    assert {"llm_config_id", "team_id", "enabled_models_json", "default_model_name", "updated_by_user_id"} <= policy_columns
    generated_document_columns = {column["name"]: column for column in inspector.get_columns("generated_documents")}
    assert {"hallucination_check_selection_snapshot_encrypted", "hallucination_check_selection_config_id"} <= set(generated_document_columns)
    split_checker_columns = {column["name"] for column in inspector.get_columns("consultation_split_batches")}
    assert {"hallucination_check_selection_snapshot_encrypted", "hallucination_check_selection_config_id"} <= split_checker_columns
    assert any(index["name"] == "ix_split_batches_checker_selection_config" for index in inspector.get_indexes("consultation_split_batches"))
    assert team_llm_columns["provider_config_json"]["nullable"] is False
    assert team_llm_columns["provider_config_json"]["default"] is None
    assert generated_document_columns["llm_provider_config_json"]["nullable"] is True
    assert {
        "parent_generated_document_id",
        "regeneration_lineage_id",
        "regeneration_revision_no",
        "regeneration_source_output_encrypted",
    } <= set(generated_document_columns)
    generated_document_fks = {item["name"]: item for item in inspector.get_foreign_keys("generated_documents")}
    parent_document_fk = generated_document_fks["fk_generated_documents_regeneration_parent"]
    assert parent_document_fk["constrained_columns"] == ["parent_generated_document_id"]
    assert parent_document_fk["referred_table"] == "generated_documents"
    assert parent_document_fk.get("options", {}).get("ondelete") == "SET NULL"
    generated_document_uniques = {
        item["name"]: item for item in inspector.get_unique_constraints("generated_documents")
    }
    assert generated_document_uniques[
        "uq_generated_documents_regeneration_lineage_revision"
    ]["column_names"] == ["regeneration_lineage_id", "regeneration_revision_no"]
    assert "uq_generated_documents_consultation_split_batch_topic" not in generated_document_uniques
    generated_document_indexes = {
        item["name"]: item for item in inspector.get_indexes("generated_documents")
    }
    assert generated_document_indexes[
        "ix_generated_documents_consultation_split_batch_topic"
    ]["column_names"] == ["consultation_split_batch_topic_id"]
    active_regeneration_index = generated_document_indexes[
        "uq_generated_documents_active_regeneration_lineage"
    ]
    assert active_regeneration_index["unique"] is True
    active_regeneration_predicate = active_regeneration_index["dialect_options"][
        "postgresql_where"
    ]
    assert "regeneration_lineage_id IS NOT NULL" in active_regeneration_predicate
    assert "queued" in active_regeneration_predicate
    assert "processing" in active_regeneration_predicate
    with engine.connect() as connection:
        stt_auth_modes = connection.execute(
            text(
                """
                SELECT enumlabel
                FROM pg_enum
                JOIN pg_type ON pg_type.oid = pg_enum.enumtypid
                WHERE pg_type.typname = 'sttauthmode'
                ORDER BY enumsortorder
                """
            )
        ).scalars().all()
        llm_auth_modes = connection.execute(
            text(
                """
                SELECT enumlabel
                FROM pg_enum
                JOIN pg_type ON pg_type.oid = pg_enum.enumtypid
                WHERE pg_type.typname = 'llmauthmode'
                ORDER BY enumsortorder
                """
            )
        ).scalars().all()
        llm_adapter_kinds = connection.execute(
            text(
                """
                SELECT enumlabel
                FROM pg_enum
                JOIN pg_type ON pg_type.oid = pg_enum.enumtypid
                WHERE pg_type.typname = 'llmadapterkind'
                ORDER BY enumsortorder
                """
            )
        ).scalars().all()
    assert stt_auth_modes == ["bearer", "none"]
    assert llm_auth_modes == ["bearer", "none", "google_adc", "google_service_account"]
    assert llm_adapter_kinds == ["openai_chat", "ollama_chat", "bedrock_chat", "gemini_enterprise"]


@pytest.mark.migration
def test_oidc_identity_migration_creates_constrained_owner_and_transaction_tables():
    reset_public_schema()
    command.upgrade(alembic_config(), "head")

    inspector = inspect(engine)
    assert {column["name"] for column in inspector.get_columns("user_oidc_identities")} == {
        "id",
        "user_id",
        "provider_key",
        "issuer",
        "issuer_hash",
        "subject_hash",
        "created_at",
        "last_used_at",
    }
    assert {column["name"] for column in inspector.get_columns("oidc_authorization_requests")} == {
        "id",
        "provider_key",
        "state_hash",
        "nonce",
        "code_verifier_hash",
        "purpose",
        "user_id",
        "user_session_id",
        "expires_at",
        "created_at",
    }
    transaction_columns = {
        column["name"]: column
        for column in inspector.get_columns("oidc_authorization_requests")
    }
    assert transaction_columns["provider_key"]["nullable"] is False
    identity_uniques = {
        constraint["name"] for constraint in inspector.get_unique_constraints("user_oidc_identities")
    }
    assert {
        "uq_user_oidc_identities_issuer_subject_hash",
        "uq_user_oidc_identities_user_provider",
    } <= identity_uniques
    transaction_uniques = {
        constraint["name"]
        for constraint in inspector.get_unique_constraints("oidc_authorization_requests")
    }
    assert "uq_oidc_authorization_requests_state_hash" in transaction_uniques
    transaction_checks = {
        constraint["name"] for constraint in inspector.get_check_constraints("oidc_authorization_requests")
    }
    assert {
        "ck_oidc_authorization_requests_binding",
        "ck_oidc_authorization_requests_purpose",
    } <= transaction_checks
    for table_name in ("user_oidc_identities", "oidc_authorization_requests"):
        foreign_keys = inspector.get_foreign_keys(table_name)
        assert foreign_keys
        assert all(
            foreign_key["options"].get("ondelete") == "CASCADE"
            for foreign_key in foreign_keys
        )


@pytest.mark.migration
def test_operator_legal_content_migration_creates_retained_legal_schema():
    reset_public_schema()

    command.upgrade(alembic_config(), "a8b9c0d1e2f3")

    inspector = inspect(engine)
    assert {
        "operator_legal_profiles",
        "legal_document_roots",
        "legal_document_versions",
        "legal_document_version_holds",
    } <= set(inspector.get_table_names())

    profile_columns = {column["name"]: column for column in inspector.get_columns("operator_legal_profiles")}
    root_columns = {column["name"] for column in inspector.get_columns("legal_document_roots")}
    version_columns = {column["name"] for column in inspector.get_columns("legal_document_versions")}
    hold_columns = {column["name"] for column in inspector.get_columns("legal_document_version_holds")}
    assert {
        "singleton_key",
        "legal_name",
        "display_name",
        "company_number",
        "public_url",
        "privacy_email",
        "complaints_email",
        "security_contact",
        "postal_address",
        "cookie_banner_summary",
        "revision",
        "created_at",
        "updated_at",
    } == set(profile_columns)
    assert profile_columns["singleton_key"]["nullable"] is False
    assert profile_columns["revision"]["nullable"] is False
    assert {"id", "kind", "created_at", "updated_at"} == root_columns
    assert {
        "id",
        "document_root_id",
        "version_no",
        "state",
        "effective_on",
        "blocks_json",
        "revision",
        "author_user_id",
        "published_by_user_id",
        "superseded_by_user_id",
        "created_at",
        "updated_at",
        "published_at",
        "superseded_at",
    } == version_columns
    assert {
        "id",
        "legal_document_version_id",
        "reason",
        "created_by_user_id",
        "created_at",
        "released_by_user_id",
        "released_at",
    } == hold_columns

    root_constraints = {item["name"] for item in inspector.get_unique_constraints("legal_document_roots")}
    version_constraints = {item["name"] for item in inspector.get_unique_constraints("legal_document_versions")}
    assert "uq_legal_document_roots_kind" in root_constraints
    assert "uq_legal_document_versions_root_version" in version_constraints

    version_indexes = {item["name"]: item for item in inspector.get_indexes("legal_document_versions")}
    hold_indexes = {item["name"]: item for item in inspector.get_indexes("legal_document_version_holds")}
    assert version_indexes["uq_legal_document_versions_one_published"]["unique"] is True
    assert "state = 'published'" in version_indexes["uq_legal_document_versions_one_published"]["dialect_options"]["postgresql_where"]
    assert "state = 'superseded'" in version_indexes["ix_legal_document_versions_superseded_retention"]["dialect_options"]["postgresql_where"]
    assert "state = 'draft'" in version_indexes["ix_legal_document_versions_draft_retention"]["dialect_options"]["postgresql_where"]
    assert hold_indexes["uq_legal_document_version_holds_active"]["unique"] is True
    assert "released_at IS NULL" in hold_indexes["uq_legal_document_version_holds_active"]["dialect_options"]["postgresql_where"]

    version_checks = {item["name"]: item["sqltext"] for item in inspector.get_check_constraints("legal_document_versions")}
    hold_checks = {item["name"]: item["sqltext"] for item in inspector.get_check_constraints("legal_document_version_holds")}
    profile_checks = {item["name"]: item["sqltext"] for item in inspector.get_check_constraints("operator_legal_profiles")}
    assert "singleton_key IS TRUE" in profile_checks["ck_operator_legal_profiles_singleton"]
    assert "revision > 0" in profile_checks["ck_operator_legal_profiles_revision_positive"]
    assert "version_no > 0" in version_checks["ck_legal_document_versions_version_positive"]
    assert "revision > 0" in version_checks["ck_legal_document_versions_revision_positive"]
    assert "state = 'published'" in version_checks["ck_legal_document_versions_state_timestamps"]
    reason_length_check = hold_checks["ck_legal_document_version_holds_reason_length"]
    assert "char_length(btrim(reason" in reason_length_check
    assert ">= 1" in reason_length_check
    assert "<= 500" in reason_length_check
    assert "released_at IS NULL OR released_at >= created_at" in hold_checks["ck_legal_document_version_holds_release_order"]

    version_fks = inspector.get_foreign_keys("legal_document_versions")
    hold_fks = inspector.get_foreign_keys("legal_document_version_holds")
    assert any(
        fk["referred_table"] == "legal_document_roots"
        and fk["constrained_columns"] == ["document_root_id"]
        and fk.get("options", {}).get("ondelete") == "RESTRICT"
        for fk in version_fks
    )
    for column in ("author_user_id", "published_by_user_id", "superseded_by_user_id"):
        assert any(
            fk["referred_table"] == "users"
            and fk["constrained_columns"] == [column]
            and fk.get("options", {}).get("ondelete") == "SET NULL"
            for fk in version_fks
        )
    assert any(
        fk["referred_table"] == "legal_document_versions"
        and fk["constrained_columns"] == ["legal_document_version_id"]
        and fk.get("options", {}).get("ondelete") == "CASCADE"
        for fk in hold_fks
    )
    for column in ("created_by_user_id", "released_by_user_id"):
        assert any(
            fk["referred_table"] == "users"
            and fk["constrained_columns"] == [column]
            and fk.get("options", {}).get("ondelete") == "SET NULL"
            for fk in hold_fks
        )

    with engine.connect() as connection:
        enum_values = {
            enum_name: connection.execute(
                text(
                    """
                    SELECT enumlabel
                    FROM pg_enum
                    JOIN pg_type ON pg_type.oid = pg_enum.enumtypid
                    WHERE pg_type.typname = :enum_name
                    ORDER BY enumsortorder
                    """
                ),
                {"enum_name": enum_name},
            ).scalars().all()
            for enum_name in ("legaldocumentkind", "legaldocumentversionstate")
        }
    assert enum_values["legaldocumentkind"] == ["privacy", "cookie_storage", "terms"]
    assert enum_values["legaldocumentversionstate"] == ["draft", "published", "superseded"]


@pytest.mark.migration
def test_accessibility_legal_kind_survives_additive_migration_downgrade_and_reupgrade():
    reset_public_schema()
    config = alembic_config()

    command.upgrade(config, "head")
    command.downgrade(config, "b9c0d1e2f3a6")
    command.upgrade(config, "head")

    with engine.connect() as connection:
        values = connection.execute(
            text(
                "SELECT enumlabel FROM pg_enum JOIN pg_type ON pg_type.oid = pg_enum.enumtypid "
                "WHERE pg_type.typname = 'legaldocumentkind' ORDER BY enumsortorder"
            )
        ).scalars().all()
    assert values == ["privacy", "cookie_storage", "terms", "accessibility"]


@pytest.mark.migration
def test_operator_legal_content_downgrade_refuses_retained_legal_rows():
    reset_public_schema()
    command.upgrade(alembic_config(), "a8b9c0d1e2f3")

    with engine.begin() as connection:
        connection.execute(
            text(
                """
                INSERT INTO operator_legal_profiles (singleton_key, revision, created_at, updated_at)
                VALUES (TRUE, 1, NOW(), NOW())
                """
            )
        )

    with pytest.raises(RuntimeError, match="retained legal records exist"):
        command.downgrade(alembic_config(), "f7a8b9c0d1e3")

    with engine.connect() as connection:
        assert inspect(connection).has_table("operator_legal_profiles")


@pytest.mark.migration
def test_dspt_retention_controls_migration_backfills_and_enforces_schema():
    reset_public_schema()
    command.upgrade(alembic_config(), "a8b9c0d1e2f3")

    with engine.begin() as connection:
        connection.execute(
            text(
                """
                INSERT INTO teams (id, name, name_key, status, default_retention_days, created_at, updated_at)
                VALUES ('00000000-0000-0000-0000-000000000801', 'Retention migration', 'retention migration', 'active', 30, NOW(), NOW())
                """
            )
        )
        connection.execute(
            text(
                """
                INSERT INTO users (
                    id, full_name, email, password_hash, team_id, team_role, is_system_admin, status,
                    must_change_password, onboarding_state, mfa_required, mfa_enabled, created_at, updated_at, last_login_at
                )
                VALUES (
                    '00000000-0000-0000-0000-000000000802', 'Retention owner', 'retention-owner@example.com', 'hash',
                    '00000000-0000-0000-0000-000000000801', 'user', false, 'active', false, 'complete', true, false,
                    NOW(), NOW(), NULL
                )
                """
            )
        )
        connection.execute(
            text(
                """
                INSERT INTO transcripts (
                    id, owner_user_id, team_id, ingestion_mode, status, next_live_chunk_sequence_no_applied,
                    retention_days_applied, retention_expires_at, created_at
                )
                VALUES (
                    '00000000-0000-0000-0000-000000000803',
                    '00000000-0000-0000-0000-000000000802',
                    '00000000-0000-0000-0000-000000000801',
                    'whole_file', 'recording', 1, 30, NOW() + INTERVAL '30 days', NOW() - INTERVAL '2 hours'
                )
                """
            )
        )
        connection.execute(
            text(
                """
                INSERT INTO transcript_ingestion_jobs (
                    id, transcript_id, owner_user_id, team_id, job_kind, source_filename, status,
                    source_audio_vault_ref, created_at, updated_at
                )
                VALUES (
                    '00000000-0000-0000-0000-000000000804',
                    '00000000-0000-0000-0000-000000000803',
                    '00000000-0000-0000-0000-000000000802',
                    '00000000-0000-0000-0000-000000000801',
                    'audio_file', 'source.wav', 'queued', 'secret:openscribe/test/audio',
                    NOW() - INTERVAL '2 hours', NOW()
                )
                """
            )
        )

    command.upgrade(alembic_config(), "b9c0d1e2f3a4")

    inspector = inspect(engine)
    job_columns = {column["name"] for column in inspector.get_columns("transcript_ingestion_jobs")}
    hold_columns = {column["name"] for column in inspector.get_columns("security_audit_event_holds")}
    assert {"source_audio_expires_at", "source_audio_expired_at"} <= job_columns
    assert {
        "id",
        "security_audit_event_id",
        "reason",
        "reference",
        "owner_user_id",
        "created_at",
        "approved_at",
        "review_at",
        "expires_at",
        "renewal_count",
        "released_by_user_id",
        "released_at",
    } == hold_columns

    job_checks = {item["name"]: item["sqltext"] for item in inspector.get_check_constraints("transcript_ingestion_jobs")}
    hold_checks = {item["name"]: item["sqltext"] for item in inspector.get_check_constraints("security_audit_event_holds")}
    assert "source_audio_expires_at IS NOT NULL" in job_checks["ck_transcript_ingestion_jobs_source_expiry"]
    assert "source_audio_expired_at IS NULL OR source_audio_expires_at IS NOT NULL" in job_checks["ck_transcript_ingestion_jobs_expired_has_deadline"]
    assert {
        "ck_security_audit_event_holds_approval_order",
        "ck_security_audit_event_holds_review_order",
        "ck_security_audit_event_holds_expiry_order",
        "ck_security_audit_event_holds_max_duration",
        "ck_security_audit_event_holds_review_before_expiry",
        "ck_security_audit_event_holds_renewal_nonnegative",
        "ck_security_audit_event_holds_release_order",
        "ck_security_audit_event_holds_active_owner",
    } == set(hold_checks)
    assert "90 days" in hold_checks["ck_security_audit_event_holds_max_duration"]

    job_indexes = {item["name"]: item for item in inspector.get_indexes("transcript_ingestion_jobs")}
    hold_indexes = {item["name"]: item for item in inspector.get_indexes("security_audit_event_holds")}
    source_expiry_predicate = job_indexes["ix_transcript_ingestion_jobs_source_audio_expiry"]["dialect_options"]["postgresql_where"]
    assert "source_audio_vault_ref IS NOT NULL" in source_expiry_predicate
    assert "source_audio_blob IS NOT NULL" in source_expiry_predicate
    assert hold_indexes["uq_security_audit_event_holds_unreleased"]["unique"] is True
    assert "released_at IS NULL" in hold_indexes["uq_security_audit_event_holds_unreleased"]["dialect_options"]["postgresql_where"]
    assert hold_indexes["ix_security_audit_event_holds_expiry"]["column_names"] == ["expires_at"]

    hold_fks = inspector.get_foreign_keys("security_audit_event_holds")
    assert any(
        fk["referred_table"] == "security_audit_events"
        and fk["constrained_columns"] == ["security_audit_event_id"]
        and fk.get("options", {}).get("ondelete") == "CASCADE"
        for fk in hold_fks
    )
    for column in ("owner_user_id", "released_by_user_id"):
        assert any(
            fk["referred_table"] == "users"
            and fk["constrained_columns"] == [column]
            and fk.get("options", {}).get("ondelete") == "SET NULL"
            for fk in hold_fks
        )

    with engine.connect() as connection:
        expiry = connection.execute(
            text(
                """
                SELECT source_audio_expires_at - created_at
                FROM transcript_ingestion_jobs
                WHERE id = '00000000-0000-0000-0000-000000000804'
                """
            )
        ).scalar_one()
        hold_reasons = connection.execute(
            text(
                """
                SELECT enumlabel
                FROM pg_enum
                JOIN pg_type ON pg_type.oid = pg_enum.enumtypid
                WHERE pg_type.typname = 'securityauditholdreason'
                ORDER BY enumsortorder
                """
            )
        ).scalars().all()
    assert expiry.total_seconds() == 24 * 60 * 60
    assert hold_reasons == ["incident", "contractual_investigation", "legal_hold", "legal_duty", "dispute"]

    with pytest.raises(RuntimeError, match="source-audio retention records exist"):
        command.downgrade(alembic_config(), "a8b9c0d1e2f3")

    with engine.connect() as connection:
        assert "source_audio_expires_at" in {column["name"] for column in inspect(connection).get_columns("transcript_ingestion_jobs")}


@pytest.mark.migration
def test_dspt_retention_controls_downgrade_refuses_security_audit_holds():
    reset_public_schema()
    command.upgrade(alembic_config(), "b9c0d1e2f3a4")

    with engine.begin() as connection:
        connection.execute(
            text(
                """
                INSERT INTO security_audit_events (id, action, details_json, created_at)
                VALUES ('00000000-0000-0000-0000-000000000805', 'migration_test', '{}'::json, NOW())
                """
            )
        )
        connection.execute(
            text(
                """
                INSERT INTO security_audit_event_holds (
                    id, security_audit_event_id, reason, created_at, approved_at, review_at, expires_at,
                    released_at
                )
                VALUES (
                    '00000000-0000-0000-0000-000000000806',
                    '00000000-0000-0000-0000-000000000805',
                    'legal_hold', NOW(), NOW(), NOW() + INTERVAL '1 day', NOW() + INTERVAL '2 days',
                    NOW()
                )
                """
            )
        )

    with pytest.raises(RuntimeError, match="security-audit holds exist"):
        command.downgrade(alembic_config(), "a8b9c0d1e2f3")

    with engine.connect() as connection:
        assert inspect(connection).has_table("security_audit_event_holds")


@pytest.mark.migration
def test_generation_snapshot_downgrade_refuses_encrypted_inputs():
    reset_public_schema()
    command.upgrade(alembic_config(), "c0d1e2f3a4b5")

    with engine.begin() as connection:
        connection.execute(
            text(
                """
                INSERT INTO teams (id, name, name_key, status, default_retention_days, created_at, updated_at)
                VALUES ('00000000-0000-0000-0000-000000000811', 'Snapshot downgrade', 'snapshot downgrade', 'active', 30, NOW(), NOW())
                """
            )
        )
        connection.execute(
            text(
                """
                INSERT INTO users (
                    id, full_name, email, password_hash, team_id, team_role, is_system_admin, status,
                    must_change_password, onboarding_state, mfa_required, mfa_enabled, created_at, updated_at, last_login_at
                )
                VALUES (
                    '00000000-0000-0000-0000-000000000812', 'Snapshot owner', 'snapshot-downgrade@example.com', 'hash',
                    '00000000-0000-0000-0000-000000000811', 'user', false, 'active', false, 'complete', true, false,
                    NOW(), NOW(), NULL
                )
                """
            )
        )
        connection.execute(
            text(
                """
                INSERT INTO transcripts (
                    id, owner_user_id, team_id, title, current_draft_text_encrypted, ingestion_mode, status,
                    retention_days_applied, retention_expires_at, created_at, next_live_chunk_sequence_no_applied
                )
                VALUES (
                    '00000000-0000-0000-0000-000000000813',
                    '00000000-0000-0000-0000-000000000812',
                    '00000000-0000-0000-0000-000000000811',
                    'Snapshot downgrade visit', 'synthetic', 'whole_file', 'ready', 30, NOW() + INTERVAL '30 days', NOW(), 1
                )
                """
            )
        )
        connection.execute(
            text(
                """
                INSERT INTO transcript_versions (id, transcript_id, version_no, text_encrypted, created_at)
                VALUES (
                    '00000000-0000-0000-0000-000000000814',
                    '00000000-0000-0000-0000-000000000813', 1, 'synthetic', NOW()
                )
                """
            )
        )
        connection.execute(
            text(
                """
                INSERT INTO generated_documents (
                    id, owner_user_id, team_id, transcript_id, transcript_version_id, generator_type,
                    source_template_name, prompt_snapshot_text, dictation_snapshot_encrypted, status, title, document_mode,
                    original_output_text_encrypted, edited_output_text_encrypted, is_edited,
                    retention_expires_at, created_at, updated_at
                )
                VALUES (
                    '00000000-0000-0000-0000-000000000815',
                    '00000000-0000-0000-0000-000000000812',
                    '00000000-0000-0000-0000-000000000811',
                    '00000000-0000-0000-0000-000000000813',
                    '00000000-0000-0000-0000-000000000814',
                    'template', 'Snapshot', 'synthetic', 'encrypted-synthetic-input', 'ready', 'Snapshot document', 'freeform',
                    'synthetic', 'synthetic', false, NOW() + INTERVAL '30 days', NOW(), NOW()
                )
                """
            )
        )

    with pytest.raises(RuntimeError, match="encrypted generation inputs exist"):
        command.downgrade(alembic_config(), "b9c0d1e2f3a4")

    with engine.connect() as connection:
        columns = {column["name"] for column in inspect(connection).get_columns("generated_documents")}
    assert {"dictation_snapshot_encrypted", "generation_steering_text_encrypted"} <= columns


@pytest.mark.migration
def test_provider_revision_downgrade_blocks_while_pending_rows_hold_vault_refs():
    reset_public_schema()
    command.upgrade(alembic_config(), "w4x5y6z7a8b9")

    isolated_engine = create_engine(TEST_DATABASE_URL, future=True, poolclass=NullPool)
    with isolated_engine.begin() as connection:
        connection.execute(
            text(
                """
                INSERT INTO teams (id, name, name_key, status, default_retention_days, created_at, updated_at)
                VALUES ('00000000-0000-0000-0000-000000000701', 'Revision Rollback', 'revision rollback', 'active', 30, NOW(), NOW())
                """
            )
        )
        connection.execute(
            text(
                """
                INSERT INTO users (
                    id, full_name, email, password_hash, team_id, team_role, is_system_admin, status,
                    must_change_password, onboarding_state, mfa_required, mfa_enabled, created_at, updated_at, last_login_at
                )
                VALUES (
                    '00000000-0000-0000-0000-000000000702', 'Rollback Admin', 'rollback-admin@example.com', 'hash',
                    NULL, NULL, true, 'active', false, 'complete', true, true, NOW(), NOW(), NULL
                )
                """
            )
        )
        connection.execute(
            text(
                """
                INSERT INTO team_stt_configs (
                    id, team_id, revision_of_config_id, label, provider_preset, adapter_kind, base_url,
                    transcribe_path, auth_mode, available_models_json, file_field_name, response_text_path,
                    extra_form_fields_json, vault_secret_ref, setup_status, is_active,
                    created_by_user_id, updated_by_user_id, created_at, updated_at
                )
                VALUES
                (
                    '00000000-0000-0000-0000-000000000711', '00000000-0000-0000-0000-000000000701', NULL,
                    'Clinic STT', 'custom_rest_openapi', 'openai_compatible_rest', 'http://127.0.0.1:7000',
                    '/v1/audio/transcriptions', 'bearer', '[]'::json, 'file', 'text', '{}'::json,
                    'secret:stt-root', 'ready', true, '00000000-0000-0000-0000-000000000702',
                    '00000000-0000-0000-0000-000000000702', NOW(), NOW()
                ),
                (
                    '00000000-0000-0000-0000-000000000712', '00000000-0000-0000-0000-000000000701',
                    '00000000-0000-0000-0000-000000000711', 'Clinic STT', 'custom_rest_openapi',
                    'openai_compatible_rest', 'http://127.0.0.1:7001', '/v1/audio/transcriptions', 'bearer',
                    '[]'::json, 'file', 'text', '{}'::json, 'secret:stt-draft', 'pending', true,
                    '00000000-0000-0000-0000-000000000702', '00000000-0000-0000-0000-000000000702', NOW(), NOW()
                )
                """
            )
        )
        connection.execute(
            text(
                """
                INSERT INTO team_llm_configs (
                    id, team_id, revision_of_config_id, label, provider_preset, adapter_kind, base_url,
                    auth_mode, available_models_json, inspection_metadata_json, setup_status, vault_secret_ref,
                    is_active, created_by_user_id, updated_by_user_id, created_at, updated_at
                )
                VALUES
                (
                    '00000000-0000-0000-0000-000000000721', '00000000-0000-0000-0000-000000000701', NULL,
                    'Clinic LLM', 'openai', 'openai_chat', 'https://api.openai.com/v1', 'bearer', '[]'::json,
                    '{}'::json, 'ready', 'secret:llm-root', true, '00000000-0000-0000-0000-000000000702',
                    '00000000-0000-0000-0000-000000000702', NOW(), NOW()
                ),
                (
                    '00000000-0000-0000-0000-000000000722', '00000000-0000-0000-0000-000000000701',
                    '00000000-0000-0000-0000-000000000721', 'Clinic LLM', 'openai', 'openai_chat',
                    'https://api.openai.com/v1', 'bearer', '[]'::json, '{}'::json, 'pending', 'secret:llm-draft',
                    true, '00000000-0000-0000-0000-000000000702', '00000000-0000-0000-0000-000000000702', NOW(), NOW()
                )
                """
            )
        )

    with pytest.raises(RuntimeError, match="contains pending revisions"):
        command.downgrade(alembic_config(), "v3w4x5y6z7a8")

    with isolated_engine.begin() as connection:
        inspector = inspect(connection)
        for table in ("team_stt_configs", "team_llm_configs"):
            assert "revision_of_config_id" in {column["name"] for column in inspector.get_columns(table)}
            assert connection.execute(text(f"SELECT count(*) FROM {table}")).scalar_one() == 2


@pytest.mark.migration
def test_stt_no_auth_downgrade_blocks_while_configs_use_none():
    reset_public_schema()
    command.upgrade(alembic_config(), "x5y6z7a8b9c0")

    isolated_engine = create_engine(TEST_DATABASE_URL, future=True, poolclass=NullPool)
    with isolated_engine.begin() as connection:
        connection.execute(text("""
            INSERT INTO teams (id, name, name_key, status, default_retention_days, created_at, updated_at)
            VALUES ('00000000-0000-0000-0000-000000000731', 'No Auth Rollback', 'no auth rollback', 'active', 30, NOW(), NOW())
        """))
        connection.execute(text("""
            INSERT INTO users (
                id, full_name, email, password_hash, team_id, team_role, is_system_admin, status,
                must_change_password, onboarding_state, mfa_required, mfa_enabled, created_at, updated_at, last_login_at
            ) VALUES (
                '00000000-0000-0000-0000-000000000732', 'Rollback Admin', 'no-auth-rollback@example.com', 'hash',
                NULL, NULL, true, 'active', false, 'complete', true, true, NOW(), NOW(), NULL
            )
        """))
        connection.execute(text("""
            INSERT INTO team_stt_configs (
                id, team_id, revision_of_config_id, label, provider_preset, adapter_kind, base_url,
                transcribe_path, auth_mode, available_models_json, file_field_name, response_text_path,
                extra_form_fields_json, vault_secret_ref, setup_status, is_active,
                created_by_user_id, updated_by_user_id, created_at, updated_at
            ) VALUES (
                '00000000-0000-0000-0000-000000000733', '00000000-0000-0000-0000-000000000731', NULL,
                'Local no auth', 'custom_rest_openapi', 'openai_compatible_rest', 'http://127.0.0.1:7000',
                '/v1/audio/transcriptions', 'none', '[]'::json, 'file', 'text', '{}'::json, '', 'ready', true,
                '00000000-0000-0000-0000-000000000732', '00000000-0000-0000-0000-000000000732', NOW(), NOW()
            )
        """))

    with pytest.raises(RuntimeError, match="auth_mode='none'"):
        command.downgrade(alembic_config(), "w4x5y6z7a8b9")


@pytest.mark.migration
def test_provider_cleanup_downgrade_blocks_while_jobs_retain_vault_refs():
    reset_public_schema()
    command.upgrade(alembic_config(), "b9c0d1e2f3a5")

    isolated_engine = create_engine(TEST_DATABASE_URL, future=True, poolclass=NullPool)
    with isolated_engine.begin() as connection:
        connection.execute(text("""
            INSERT INTO provider_secret_cleanup_jobs (id, secret_ref, kind)
            VALUES (
                '00000000-0000-0000-0000-000000000741',
                'secret:openscribe/llm/team/00000000-0000-0000-0000-000000000742/config/00000000-0000-0000-0000-000000000743',
                'llm'
            )
        """))

    with pytest.raises(RuntimeError, match="pending jobs retain Vault references"):
        command.downgrade(alembic_config(), "y6z7a8b9c0d1")

    with isolated_engine.connect() as connection:
        assert inspect(connection).has_table("provider_secret_cleanup_jobs")
        assert connection.execute(text("SELECT count(*) FROM provider_secret_cleanup_jobs")).scalar_one() == 1


@pytest.mark.migration
def test_audio_cleanup_downgrade_blocks_while_jobs_retain_vault_refs():
    reset_public_schema()
    command.upgrade(alembic_config(), "y6z7a8b9c0d1")

    isolated_engine = create_engine(TEST_DATABASE_URL, future=True, poolclass=NullPool)
    with isolated_engine.begin() as connection:
        connection.execute(text("""
            INSERT INTO transcript_audio_cleanup_jobs (id, secret_ref)
            VALUES (
                '00000000-0000-0000-0000-000000000751',
                'secret:openscribe/transcript-ingestion/00000000-0000-0000-0000-000000000752/source-audio'
            )
        """))

    with pytest.raises(RuntimeError, match="pending jobs retain Vault references"):
        command.downgrade(alembic_config(), "x5y6z7a8b9c0")

    with isolated_engine.connect() as connection:
        assert inspect(connection).has_table("transcript_audio_cleanup_jobs")
        assert connection.execute(text("SELECT count(*) FROM transcript_audio_cleanup_jobs")).scalar_one() == 1


@pytest.mark.migration
def test_security_audit_event_user_and_team_references_set_null_on_delete():
    reset_public_schema()
    command.upgrade(alembic_config(), "head")

    isolated_engine = create_engine(TEST_DATABASE_URL, future=True, poolclass=NullPool)
    with isolated_engine.begin() as connection:
        connection.execute(
            text(
                """
                INSERT INTO teams (id, name, name_key, status, default_retention_days, created_at, updated_at)
                VALUES (
                    '00000000-0000-0000-0000-000000000101',
                    'Audit Delete Team',
                    'audit delete team',
                    'active',
                    30,
                    NOW(),
                    NOW()
                )
                """
            )
        )
        connection.execute(
            text(
                """
                INSERT INTO users (
                    id, email, password_hash, full_name, team_id, team_role,
                    is_system_admin, status, must_change_password, onboarding_state,
                    mfa_required, mfa_enabled, created_at, updated_at, last_login_at,
                    example_consultation_pending
                )
                VALUES (
                    '00000000-0000-0000-0000-000000000102',
                    'audit-delete@example.com',
                    'hash',
                    'Audit Delete',
                    '00000000-0000-0000-0000-000000000101',
                    'user',
                    false,
                    'active',
                    false,
                    'complete',
                    false,
                    false,
                    NOW(),
                    NOW(),
                    NULL,
                    false
                )
                """
            )
        )
        connection.execute(
            text(
                """
                INSERT INTO security_audit_events (
                    id, action, actor_user_id, target_user_id, team_id, details_json, created_at
                )
                VALUES (
                    '00000000-0000-0000-0000-000000000103',
                    'account_deleted',
                    '00000000-0000-0000-0000-000000000102',
                    '00000000-0000-0000-0000-000000000102',
                    '00000000-0000-0000-0000-000000000101',
                    '{}'::jsonb,
                    NOW()
                )
                """
            )
        )
        connection.execute(text("DELETE FROM users WHERE id = '00000000-0000-0000-0000-000000000102'"))
        connection.execute(text("DELETE FROM teams WHERE id = '00000000-0000-0000-0000-000000000101'"))
        audit_row = connection.execute(
            text(
                """
                SELECT actor_user_id, target_user_id, team_id
                FROM security_audit_events
                WHERE id = '00000000-0000-0000-0000-000000000103'
                """
            )
        ).mappings().one()

    assert audit_row["actor_user_id"] is None
    assert audit_row["target_user_id"] is None
    assert audit_row["team_id"] is None


@pytest.mark.migration
def test_alembic_head_uses_normalized_uniqueness_rules():
    reset_public_schema()
    command.upgrade(alembic_config(), "head")

    isolated_engine = create_engine(TEST_DATABASE_URL, future=True, poolclass=NullPool)
    with isolated_engine.begin() as connection:
        connection.execute(
            text(
                """
                INSERT INTO teams (id, name, name_key, status, default_retention_days, created_at, updated_at)
                VALUES (
                    '00000000-0000-0000-0000-000000000001',
                    'Clinic North',
                    'clinic north',
                    'active',
                    30,
                    NOW(),
                    NOW()
                )
                """
            )
        )
        connection.execute(
            text(
                """
                INSERT INTO users (
                    id, full_name, email, password_hash, team_id, team_role, is_system_admin, status,
                    must_change_password, onboarding_state, mfa_required, mfa_enabled, created_at, updated_at, last_login_at,
                    example_consultation_pending
                )
                SELECT
                    '00000000-0000-0000-0000-000000000002',
                    'Mixed Case',
                    'mixed.case@example.com',
                    'hash',
                    id,
                    'user',
                    false,
                    'active',
                    false,
                    'complete',
                    true,
                    true,
                    NOW(),
                    NOW(),
                    NULL,
                    false
                FROM teams
                LIMIT 1
                """
            )
        )

        teams_uniques = inspect(connection).get_unique_constraints("teams")
        users_indexes = inspect(connection).get_indexes("users")

        assert any(item["name"] == "uq_teams_name_key" for item in teams_uniques)
        assert not any(item["name"] == "teams_name_key" and item["column_names"] == ["name"] for item in teams_uniques)
        assert any(item["name"] == "uq_users_email_lower" for item in users_indexes)
        assert not any(item["name"] == "users_email_key" for item in users_indexes)


@pytest.mark.migration
def test_alembic_head_adds_onboarding_and_session_tables():
    reset_public_schema()
    command.upgrade(alembic_config(), "head")

    isolated_engine = create_engine(TEST_DATABASE_URL, future=True, poolclass=NullPool)
    inspector = inspect(isolated_engine)

    user_columns = {column["name"] for column in inspector.get_columns("users")}
    session_columns = {column["name"] for column in inspector.get_columns("user_sessions")}
    trusted_device_columns = {column["name"] for column in inspector.get_columns("user_trusted_devices")}
    request_columns = {column["name"] for column in inspector.get_columns("account_requests")}
    stt_columns = {column["name"] for column in inspector.get_columns("team_stt_configs")}
    stt_selection_columns = {column["name"] for column in inspector.get_columns("team_stt_selections")}
    llm_columns = {column["name"] for column in inspector.get_columns("team_llm_configs")}
    hallucination_check_selection_columns = {column["name"] for column in inspector.get_columns("team_hallucination_check_selections")}
    llm_selection_columns = {column["name"] for column in inspector.get_columns("team_llm_selections")}
    deidentification_provider_columns = {column["name"] for column in inspector.get_columns("deidentification_providers")}
    deidentification_assignment_columns = {column["name"] for column in inspector.get_columns("team_deidentification_provider_assignments")}
    deidentification_selection_columns = {column["name"] for column in inspector.get_columns("team_deidentification_selections")}
    clinical_nlp_selection_columns = {column["name"] for column in inspector.get_columns("team_clinical_nlp_selections")}
    user_llm_preference_columns = {column["name"] for column in inspector.get_columns("user_llm_preferences")}
    user_app_preference_columns = {column["name"] for column in inspector.get_columns("user_app_preferences")}
    template_indexes = inspector.get_indexes("templates")
    template_columns = {column["name"] for column in inspector.get_columns("templates")}
    template_version_columns = {column["name"] for column in inspector.get_columns("template_versions")}
    default_template_indexes = inspector.get_indexes("default_templates")
    default_template_columns = {column["name"] for column in inspector.get_columns("default_templates")}
    default_template_version_columns = {column["name"] for column in inspector.get_columns("default_template_versions")}
    quick_action_indexes = inspector.get_indexes("quick_actions")
    quick_action_columns = {column["name"] for column in inspector.get_columns("quick_actions")}
    quick_action_version_columns = {column["name"] for column in inspector.get_columns("quick_action_versions")}
    default_quick_action_indexes = inspector.get_indexes("default_quick_actions")
    default_quick_action_columns = {column["name"] for column in inspector.get_columns("default_quick_actions")}
    default_quick_action_version_columns = {column["name"] for column in inspector.get_columns("default_quick_action_versions")}
    generated_document_columns = {column["name"] for column in inspector.get_columns("generated_documents")}
    generated_document_section_columns = {column["name"] for column in inspector.get_columns("generated_document_sections")}
    post_consultation_dictation_columns = {column["name"] for column in inspector.get_columns("post_consultation_dictations")}
    post_consultation_dictation_segment_columns = {
        column["name"] for column in inspector.get_columns("post_consultation_dictation_segments")
    }
    provider_usage_event_columns = {column["name"] for column in inspector.get_columns("provider_usage_events")}
    redaction_run_columns = {column["name"] for column in inspector.get_columns("redaction_runs")}
    redaction_entity_columns = {column["name"] for column in inspector.get_columns("redaction_entities")}
    detected_pii_dismissal_columns = {column["name"] for column in inspector.get_columns("detected_pii_dismissals")}
    detected_pii_dismissal_indexes = inspector.get_indexes("detected_pii_dismissals")
    detected_pii_dismissal_checks = inspector.get_check_constraints("detected_pii_dismissals")
    clinical_entity_run_columns = {column["name"] for column in inspector.get_columns("clinical_entity_runs")}
    clinical_entity_columns = {column["name"] for column in inspector.get_columns("clinical_entities")}
    clinical_entity_run_fks = inspector.get_foreign_keys("clinical_entity_runs")
    manual_pii_columns = {column["name"] for column in inspector.get_columns("transcript_manual_pii_entities")}
    transcript_columns = {column["name"] for column in inspector.get_columns("transcripts")}
    transcript_audio_cleanup_columns = {column["name"] for column in inspector.get_columns("transcript_audio_cleanup_jobs")}
    transcript_audio_cleanup_fks = inspector.get_foreign_keys("transcript_audio_cleanup_jobs")
    transcript_audio_cleanup_indexes = inspector.get_indexes("transcript_audio_cleanup_jobs")
    transcript_ingestion_job_columns = {column["name"] for column in inspector.get_columns("transcript_ingestion_jobs")}
    user_encryption_key_columns = {column["name"] for column in inspector.get_columns("user_encryption_keys")}
    auth_email_token_columns = {column["name"] for column in inspector.get_columns("auth_email_tokens")}
    smart_phrase_columns = {column["name"] for column in inspector.get_columns("smart_phrases")}
    smart_phrase_indexes = inspector.get_indexes("smart_phrases")
    smart_phrase_checks = inspector.get_check_constraints("smart_phrases")
    smart_phrase_fks = inspector.get_foreign_keys("smart_phrases")

    assert {"full_name", "must_change_password", "onboarding_state"} <= user_columns
    assert {
        "id",
        "transcript_id",
        "transcript_version_id",
        "owner_user_id",
        "team_id",
        "source_start_index",
        "source_end_index",
        "source_text_encrypted",
        "created_at",
    } <= detected_pii_dismissal_columns
    assert any(item["name"] == "ix_detected_pii_dismissals_owner_version" for item in detected_pii_dismissal_indexes)
    assert {"ck_detected_pii_dismissal_start_nonnegative", "ck_detected_pii_dismissal_span_positive"} <= {
        item["name"] for item in detected_pii_dismissal_checks
    }
    assert {"id", "secret_ref", "attempt_count", "last_error_code", "next_attempt_at", "created_at", "updated_at"} == transcript_audio_cleanup_columns
    assert transcript_audio_cleanup_fks == []
    assert any(item["name"] == "ix_transcript_audio_cleanup_jobs_next_attempt_at" for item in transcript_audio_cleanup_indexes)
    assert {"session_token_hash", "auth_level", "status", "revoke_reason"} <= session_columns
    assert {"device_token_hash", "last_mfa_verified_at", "expires_at", "revoke_reason"} <= trusted_device_columns
    assert {"requested_name", "requested_email", "requested_team_name", "status"} <= request_columns
    assert {
        "team_id",
        "provider_preset",
        "adapter_kind",
        "base_url",
        "transcribe_path",
        "vault_secret_ref",
        "response_text_path",
        "available_models_json",
        "model_field_name",
        "language_field_name",
        "segments_path",
        "segment_text_field",
        "segment_start_field",
        "segment_end_field",
        "segment_speaker_field",
        "credential_status",
        "credential_fingerprint",
        "inspection_metadata_json",
        "setup_status",
    } <= stt_columns
    stt_indexes = inspector.get_indexes("team_stt_configs")
    assert any(item["name"] == "uq_team_stt_configs_team_label_lower" for item in stt_indexes)
    with isolated_engine.connect() as connection:
        stt_adapter_values = set(
            connection.execute(
                text(
                    """
                    SELECT enumlabel
                    FROM pg_enum
                    JOIN pg_type ON pg_enum.enumtypid = pg_type.oid
                    WHERE pg_type.typname = 'sttadapterkind'
                    """
                )
            ).scalars()
        )
    assert "elevenlabs_speech_to_text" in stt_adapter_values
    assert {"team_id", "purpose", "stt_config_id", "model_name_override", "language_override", "selected_by_user_id"} <= stt_selection_columns
    llm_indexes = inspector.get_indexes("team_llm_configs")
    assert {"team_id", "provider_preset", "adapter_kind", "base_url", "vault_secret_ref", "available_models_json", "inspection_metadata_json", "setup_status"} <= llm_columns
    assert any(item["name"] == "ix_team_llm_configs_setup_status" for item in llm_indexes)
    assert any(item["name"] == "uq_team_llm_configs_team_label_lower" for item in llm_indexes)
    assert {"team_id", "llm_config_id", "model_name_override", "selected_by_user_id"} <= hallucination_check_selection_columns
    assert {"team_id", "llm_config_id", "allowed_models_json", "model_name_override", "selected_by_user_id"} <= llm_selection_columns
    assert {
        "label",
        "adapter_kind",
        "base_url",
        "detect_path",
        "auth_mode",
        "request_text_field",
        "response_entities_path",
        "response_start_field",
        "response_end_field",
        "response_type_field",
        "entity_type_map_json",
        "vault_secret_ref",
        "clinical_detection_enabled",
        "clinical_detection_allow_unredacted",
        "is_active",
        "is_builtin",
    } <= deidentification_provider_columns
    assert {"team_id", "provider_id", "assigned_by_user_id"} <= deidentification_assignment_columns
    assert {"team_id", "provider_id", "selected_by_user_id"} <= deidentification_selection_columns
    assert {"team_id", "provider_id", "selected_by_user_id"} <= clinical_nlp_selection_columns
    assert {"user_id", "preferred_model_name"} <= user_llm_preference_columns
    assert {"user_id", "preferences_json"} <= user_app_preference_columns
    assert {"user_id", "purpose", "token_hash", "expires_at", "used_at", "created_by_user_id"} <= auth_email_token_columns
    assert {"owner_user_id", "trigger", "expansion_text", "description", "last_used_at", "times_used"} <= smart_phrase_columns
    assert any(item["name"] == "uq_smart_phrases_owner_trigger_lower" for item in smart_phrase_indexes)
    assert any(item["name"] == "ck_smart_phrases_trigger_format" for item in smart_phrase_checks)
    assert any(item["name"] == "ck_smart_phrases_expansion_length" for item in smart_phrase_checks)
    assert any(
        fk["referred_table"] == "users"
        and fk["constrained_columns"] == ["owner_user_id"]
        and fk.get("options", {}).get("ondelete") == "CASCADE"
        for fk in smart_phrase_fks
    )
    assert any(item["name"] == "uq_templates_team_name_lower" for item in template_indexes)
    assert any(item["name"] == "uq_templates_owner_name_lower" for item in template_indexes)
    assert {"scope", "owner_user_id", "team_id", "name", "created_by_user_id"} <= template_columns
    assert {"template_id", "version_no", "mode", "prompt_text", "config_json"} <= template_version_columns
    assert any(item["name"] == "uq_default_templates_name_lower" for item in default_template_indexes)
    assert {"name", "description", "is_active", "created_by_user_id"} <= default_template_columns
    assert {"default_template_id", "version_no", "mode", "prompt_text", "config_json"} <= default_template_version_columns
    assert any(item["name"] == "uq_quick_actions_team_name_lower" for item in quick_action_indexes)
    assert any(item["name"] == "uq_quick_actions_owner_name_lower" for item in quick_action_indexes)
    assert {"scope", "owner_user_id", "team_id", "name", "created_by_user_id"} <= quick_action_columns
    assert {"quick_action_id", "version_no", "mode", "prompt_text"} <= quick_action_version_columns
    assert any(item["name"] == "uq_default_quick_actions_name_lower" for item in default_quick_action_indexes)
    assert {"name", "description", "is_active", "created_by_user_id"} <= default_quick_action_columns
    assert {"default_quick_action_id", "version_no", "mode", "prompt_text"} <= default_quick_action_version_columns
    assert {
        "owner_user_id",
        "team_id",
        "transcript_id",
        "transcript_version_id",
        "redaction_run_id",
        "template_version_id",
        "quick_action_version_id",
        "llm_config_id",
        "source_template_name",
        "source_quick_action_name",
        "follow_up_prompt_text",
        "prompt_snapshot_text",
        "structured_context_json",
        "generation_snapshot_json",
        "dictation_snapshot_encrypted",
        "generation_steering_text_encrypted",
        "structured_section_definitions_json",
        "llm_request_payload_json_encrypted",
        "original_output_text_encrypted",
        "llm_adapter_kind",
        "llm_base_url",
        "celery_task_id",
        "input_token_count",
        "output_token_count",
        "total_token_count",
        "estimated_cost_usd",
        "duration_ms",
        "provider_duration_ms",
        "error_code",
        "provider_error_code",
        "provider_http_status",
        "error_message",
        "failed_provider_output_redacted_encrypted",
        "hallucination_check_debug_json_encrypted",
        "hallucination_check_status",
        "hallucination_check_llm_config_id",
        "hallucination_check_model_name",
        "hallucination_check_provider_snapshot_json",
        "hallucination_check_completed_at",
        "hallucination_check_applied_edit_count",
        "worker_received_at",
        "started_at",
        "completed_at",
    } <= generated_document_columns
    assert {
        "generated_document_id",
        "section_key",
        "section_label",
        "section_order",
        "original_text_encrypted",
        "edited_text_encrypted",
        "is_edited",
    } <= generated_document_section_columns
    assert {
        "transcript_id",
        "owner_user_id",
        "team_id",
        "combined_edited_text_encrypted",
        "is_combined_text_user_edited",
        "latest_appended_at",
        "created_at",
        "updated_at",
    } <= post_consultation_dictation_columns
    assert {
        "post_consultation_dictation_id",
        "owner_user_id",
        "team_id",
        "sequence_no",
        "asr_text_encrypted",
        "created_at",
    } <= post_consultation_dictation_segment_columns
    assert {
        "team_id",
        "owner_user_id",
        "generated_document_id",
        "consultation_split_execution_id",
        "transcript_id",
        "llm_config_id",
        "feature_type",
        "event_type",
        "provider_adapter",
        "model_name",
        "status",
        "prompt_tokens",
        "completion_tokens",
        "total_tokens",
        "estimated_cost_usd",
        "duration_ms",
        "provider_duration_ms",
        "error_code",
        "provider_error_code",
        "provider_http_status",
        "created_at",
    } <= provider_usage_event_columns
    assert {
        "transcript_id",
        "transcript_version_id",
        "owner_user_id",
        "team_id",
        "status",
        "redacted_text_encrypted",
        "mapping_hash",
        "entity_count",
        "api_provider",
        "api_model_or_version",
        "error_code",
        "created_at",
        "updated_at",
        "failed_at",
    } <= redaction_run_columns
    assert {
        "redaction_run_id",
        "entity_order",
        "entity_type",
        "placeholder",
        "original_value_encrypted",
        "normalized_value_hash",
        "occurrence_count",
        "created_at",
    } <= redaction_entity_columns
    assert {
        "transcript_id",
        "transcript_version_id",
        "redaction_run_id",
        "owner_user_id",
        "team_id",
        "provider_id",
        "status",
        "source_text_redacted",
        "entity_count",
        "api_provider",
        "error_code",
        "created_at",
    } <= clinical_entity_run_columns
    provider_fk = next(item for item in clinical_entity_run_fks if item["referred_table"] == "deidentification_providers")
    assert provider_fk["options"].get("ondelete") == "SET NULL"
    assert {
        "clinical_entity_run_id",
        "entity_order",
        "entity_type",
        "value_encrypted",
        "normalized_value_hash",
        "occurrence_count",
        "score",
        "created_at",
    } <= clinical_entity_columns
    assert {
        "transcript_id",
        "owner_user_id",
        "team_id",
        "entity_type",
        "original_value_encrypted",
        "normalized_value_hash",
        "occurrence_count",
        "created_at",
        "updated_at",
    } <= manual_pii_columns
    assert {"owner_user_id", "team_id", "current_draft_text_encrypted", "structured_context_json", "ingestion_mode", "next_live_chunk_sequence_no_applied"} <= transcript_columns
    assert {
        "transcript_id",
        "owner_user_id",
        "team_id",
        "job_kind",
        "chunk_sequence_no",
        "status",
        "celery_task_id",
        "source_audio_blob",
        "source_audio_vault_ref",
        "source_audio_size_bytes",
        "source_audio_duration_seconds",
        "request_idempotency_key",
        "active_attempt_number",
        "automatic_retry_count",
        "next_retry_at",
        "declared_duration_seconds",
        "result_text_encrypted",
        "stt_config_id",
        "stt_provider_preset",
        "stt_adapter_kind",
        "stt_base_url",
        "stt_transcribe_path",
        "stt_model_name",
        "stt_model_field_name",
        "stt_language",
        "stt_language_field_name",
        "stt_file_field_name",
        "stt_response_text_path",
        "stt_segments_path",
        "stt_segment_text_field",
        "stt_segment_start_field",
        "stt_segment_end_field",
        "stt_segment_speaker_field",
        "stt_extra_form_fields_json",
        "worker_received_at",
    } <= transcript_ingestion_job_columns
    assert {
        "user_id",
        "dek_version",
        "wrapped_dek",
        "kek_mount",
        "kek_key_name",
        "kek_key_version",
        "is_active",
        "created_at",
        "rotated_at",
    } <= user_encryption_key_columns


@pytest.mark.migration
def test_alembic_head_adds_post_consultation_dictation_constraints_and_cascades():
    reset_public_schema()
    command.upgrade(alembic_config(), "head")

    isolated_engine = create_engine(TEST_DATABASE_URL, future=True, poolclass=NullPool)
    inspector = inspect(isolated_engine)

    dictation_uniques = inspector.get_unique_constraints("post_consultation_dictations")
    segment_uniques = inspector.get_unique_constraints("post_consultation_dictation_segments")
    dictation_fks = inspector.get_foreign_keys("post_consultation_dictations")
    segment_fks = inspector.get_foreign_keys("post_consultation_dictation_segments")

    assert any(
        item["name"] == "uq_post_consultation_dictations_transcript"
        and item["column_names"] == ["transcript_id"]
        for item in dictation_uniques
    )
    assert any(
        item["name"] == "uq_post_consultation_dictation_segments_sequence"
        and item["column_names"] == ["post_consultation_dictation_id", "sequence_no"]
        for item in segment_uniques
    )
    assert any(
        item["referred_table"] == "transcripts"
        and item["constrained_columns"] == ["transcript_id"]
        and item.get("options", {}).get("ondelete") == "CASCADE"
        for item in dictation_fks
    )
    assert any(
        item["referred_table"] == "post_consultation_dictations"
        and item["constrained_columns"] == ["post_consultation_dictation_id"]
        and item.get("options", {}).get("ondelete") == "CASCADE"
        for item in segment_fks
    )


@pytest.mark.migration
def test_alembic_head_supports_multiple_stt_selection_purposes_per_team():
    reset_public_schema()
    command.upgrade(alembic_config(), "head")

    isolated_engine = create_engine(TEST_DATABASE_URL, future=True, poolclass=NullPool)
    with isolated_engine.begin() as connection:
        connection.execute(
            text(
                """
                INSERT INTO users (
                    id, full_name, email, password_hash, team_id, team_role, is_system_admin, status,
                    must_change_password, onboarding_state, mfa_required, mfa_enabled, created_at, updated_at, last_login_at,
                    example_consultation_pending
                )
                VALUES (
                    '00000000-0000-0000-0000-000000000401',
                    'Admin User',
                    'admin-purpose@example.com',
                    'hash',
                    NULL,
                    NULL,
                    true,
                    'active',
                    false,
                    'complete',
                    true,
                    false,
                    NOW(),
                    NOW(),
                    NULL,
                    false
                )
                """
            )
        )
        connection.execute(
            text(
                """
                INSERT INTO teams (id, name, name_key, status, default_retention_days, created_at, updated_at)
                VALUES (
                    '00000000-0000-0000-0000-000000000402',
                    'Clinic Purpose',
                    'clinic purpose',
                    'active',
                    30,
                    NOW(),
                    NOW()
                )
                """
            )
        )
        connection.execute(
            text(
                """
                INSERT INTO team_stt_configs (
                    id, team_id, label, adapter_kind, base_url, transcribe_path, auth_mode, model_name,
                    available_models_json, file_field_name, language, response_text_path, extra_form_fields_json, vault_secret_ref,
                    is_active, created_by_user_id, updated_by_user_id, created_at, updated_at
                )
                VALUES
                (
                    '00000000-0000-0000-0000-000000000403',
                    '00000000-0000-0000-0000-000000000402',
                    'Conversation STT',
                    'openai_compatible_rest',
                    'http://127.0.0.1:7000',
                    '/v1/audio/transcriptions',
                    'bearer',
                    'whisper-1',
                    '[]'::json,
                    'file',
                    'en',
                    'text',
                    '{}'::json,
                    'secret:openscribe/stt/team/402/config/403',
                    true,
                    '00000000-0000-0000-0000-000000000401',
                    '00000000-0000-0000-0000-000000000401',
                    NOW(),
                    NOW()
                ),
                (
                    '00000000-0000-0000-0000-000000000404',
                    '00000000-0000-0000-0000-000000000402',
                    'Dictation STT',
                    'openai_compatible_rest',
                    'http://127.0.0.1:7001',
                    '/v1/audio/transcriptions',
                    'bearer',
                    'gpt-4o-mini-transcribe',
                    '[]'::json,
                    'file',
                    'en',
                    'text',
                    '{}'::json,
                    'secret:openscribe/stt/team/402/config/404',
                    true,
                    '00000000-0000-0000-0000-000000000401',
                    '00000000-0000-0000-0000-000000000401',
                    NOW(),
                    NOW()
                )
                """
            )
        )
        connection.execute(
            text(
                """
                INSERT INTO team_stt_selections (
                    id, team_id, purpose, stt_config_id, model_name_override, language_override, selected_by_user_id, created_at, updated_at
                )
                VALUES
                (
                    '00000000-0000-0000-0000-000000000405',
                    '00000000-0000-0000-0000-000000000402',
                    'conversation',
                    '00000000-0000-0000-0000-000000000403',
                    NULL,
                    NULL,
                    '00000000-0000-0000-0000-000000000401',
                    NOW(),
                    NOW()
                ),
                (
                    '00000000-0000-0000-0000-000000000406',
                    '00000000-0000-0000-0000-000000000402',
                    'post_consultation_dictation',
                    '00000000-0000-0000-0000-000000000404',
                    NULL,
                    NULL,
                    '00000000-0000-0000-0000-000000000401',
                    NOW(),
                    NOW()
                )
                """
            )
        )

        count = connection.execute(
            text(
                """
                SELECT COUNT(*)
                FROM team_stt_selections
                WHERE team_id = '00000000-0000-0000-0000-000000000402'
                """
            )
        ).scalar_one()

    assert count == 2


@pytest.mark.migration
def test_unique_asset_name_migration_dedupes_existing_rows_before_indexes():
    reset_public_schema()
    command.upgrade(alembic_config(), "aa7c8d9e0f1a")

    isolated_engine = create_engine(TEST_DATABASE_URL, future=True, poolclass=NullPool)
    with isolated_engine.begin() as connection:
        connection.execute(
            text(
                """
                INSERT INTO teams (id, name, name_key, status, default_retention_days, created_at, updated_at)
                VALUES (
                    '00000000-0000-0000-0000-000000000101',
                    'Clinic Dedupe',
                    'clinic dedupe',
                    'active',
                    30,
                    NOW(),
                    NOW()
                )
                """
            )
        )
        connection.execute(
            text(
                """
                INSERT INTO users (
                    id, full_name, email, password_hash, team_id, team_role, is_system_admin, status,
                    must_change_password, onboarding_state, mfa_required, mfa_enabled, created_at, updated_at, last_login_at
                )
                VALUES (
                    '00000000-0000-0000-0000-000000000102',
                    'Dedupe User',
                    'dedupe@example.com',
                    'hash',
                    '00000000-0000-0000-0000-000000000101',
                    'user',
                    false,
                    'active',
                    false,
                    'complete',
                    true,
                    true,
                    NOW(),
                    NOW(),
                    NULL
                )
                """
            )
        )
        connection.execute(
            text(
                """
                INSERT INTO templates (id, scope, owner_user_id, team_id, name, description, is_active, created_by_user_id, created_at, updated_at)
                VALUES
                ('00000000-0000-0000-0000-000000000111', 'user', '00000000-0000-0000-0000-000000000102', NULL, 'Test Name', NULL, true, '00000000-0000-0000-0000-000000000102', NOW(), NOW()),
                ('00000000-0000-0000-0000-000000000112', 'user', '00000000-0000-0000-0000-000000000102', NULL, ' test name ', NULL, true, '00000000-0000-0000-0000-000000000102', NOW(), NOW())
                """
            )
        )
        connection.execute(
            text(
                """
                INSERT INTO quick_actions (id, scope, owner_user_id, team_id, name, description, is_active, created_by_user_id, created_at, updated_at)
                VALUES
                ('00000000-0000-0000-0000-000000000121', 'user', '00000000-0000-0000-0000-000000000102', NULL, 'Test Action', NULL, true, '00000000-0000-0000-0000-000000000102', NOW(), NOW()),
                ('00000000-0000-0000-0000-000000000122', 'user', '00000000-0000-0000-0000-000000000102', NULL, 'test action', NULL, true, '00000000-0000-0000-0000-000000000102', NOW(), NOW())
                """
            )
        )

    command.upgrade(alembic_config(), "head")

    isolated_engine = create_engine(TEST_DATABASE_URL, future=True, poolclass=NullPool)
    with isolated_engine.begin() as connection:
        template_names = connection.execute(
            text(
                """
                SELECT name
                FROM templates
                WHERE owner_user_id = '00000000-0000-0000-0000-000000000102'
                ORDER BY name
                """
            )
        ).scalars().all()
        quick_action_names = connection.execute(
            text(
                """
                SELECT name
                FROM quick_actions
                WHERE owner_user_id = '00000000-0000-0000-0000-000000000102'
                ORDER BY name
                """
            )
        ).scalars().all()

    assert template_names == ["Test Name", "test name copy 2"]
    assert quick_action_names == ["Test Action", "test action copy 2"]


@pytest.mark.migration
def test_alembic_upgrade_dedupes_existing_asset_names_without_copy_name_collisions():
    reset_public_schema()
    command.upgrade(alembic_config(), "aa7c8d9e0f1a")

    isolated_engine = create_engine(TEST_DATABASE_URL, future=True, poolclass=NullPool)
    with isolated_engine.begin() as connection:
        connection.execute(
            text(
                """
                INSERT INTO teams (id, name, name_key, status, default_retention_days, created_at, updated_at)
                VALUES (
                    '00000000-0000-0000-0000-000000000201',
                    'Clinic Dedupe',
                    'clinic dedupe',
                    'active',
                    30,
                    NOW(),
                    NOW()
                )
                """
            )
        )
        connection.execute(
            text(
                """
                INSERT INTO users (
                    id, full_name, email, password_hash, team_id, team_role, is_system_admin, status,
                    must_change_password, onboarding_state, mfa_required, mfa_enabled, created_at, updated_at, last_login_at
                )
                VALUES (
                    '00000000-0000-0000-0000-000000000202',
                    'Collision User',
                    'collision@example.com',
                    'hash',
                    '00000000-0000-0000-0000-000000000201',
                    'user',
                    false,
                    'active',
                    false,
                    'complete',
                    true,
                    true,
                    NOW(),
                    NOW(),
                    NULL
                )
                """
            )
        )
        connection.execute(
            text(
                """
                INSERT INTO templates (id, scope, owner_user_id, team_id, name, description, is_active, created_by_user_id, created_at, updated_at)
                VALUES
                ('00000000-0000-0000-0000-000000000211', 'user', '00000000-0000-0000-0000-000000000202', NULL, 'Clinic Letter', NULL, true, '00000000-0000-0000-0000-000000000202', NOW() - INTERVAL '2 minutes', NOW() - INTERVAL '2 minutes'),
                ('00000000-0000-0000-0000-000000000212', 'user', '00000000-0000-0000-0000-000000000202', NULL, 'clinic letter', NULL, true, '00000000-0000-0000-0000-000000000202', NOW() - INTERVAL '1 minute', NOW() - INTERVAL '1 minute'),
                ('00000000-0000-0000-0000-000000000213', 'user', '00000000-0000-0000-0000-000000000202', NULL, 'Clinic Letter copy 2', NULL, true, '00000000-0000-0000-0000-000000000202', NOW(), NOW())
                """
            )
        )
    command.upgrade(alembic_config(), "head")

    isolated_engine = create_engine(TEST_DATABASE_URL, future=True, poolclass=NullPool)
    with isolated_engine.begin() as connection:
        template_names = connection.execute(
            text(
                """
                SELECT name
                FROM templates
                WHERE owner_user_id = '00000000-0000-0000-0000-000000000202'
                ORDER BY name
                """
            )
        ).scalars().all()

    assert template_names == ["Clinic Letter", "Clinic Letter copy 2", "clinic letter copy 3"]


@pytest.mark.migration
def test_llm_config_label_migration_dedupes_before_unique_index():
    reset_public_schema()
    command.upgrade(alembic_config(), "b1c2d3e4f5a6")

    isolated_engine = create_engine(TEST_DATABASE_URL, future=True, poolclass=NullPool)
    with isolated_engine.begin() as connection:
        connection.execute(
            text(
                """
                INSERT INTO teams (id, name, name_key, status, default_retention_days, created_at, updated_at)
                VALUES ('00000000-0000-0000-0000-000000000501', 'Clinic LLM Labels', 'clinic llm labels', 'active', 30, NOW(), NOW())
                """
            )
        )
        connection.execute(
            text(
                """
                INSERT INTO users (
                    id, full_name, email, password_hash, team_id, team_role, is_system_admin, status,
                    must_change_password, onboarding_state, mfa_required, mfa_enabled, created_at, updated_at, last_login_at
                )
                VALUES (
                    '00000000-0000-0000-0000-000000000502', 'LLM Admin', 'llm-label-admin@example.com', 'hash', NULL, NULL,
                    true, 'active', false, 'complete', true, true, NOW(), NOW(), NULL
                )
                """
            )
        )
        connection.execute(
            text(
                """
                INSERT INTO team_llm_configs (
                    id, team_id, label, provider_preset, adapter_kind, base_url, auth_mode, model_name,
                    available_models_json, inspection_metadata_json, setup_status, vault_secret_ref, is_active,
                    created_by_user_id, updated_by_user_id, created_at, updated_at
                )
                VALUES
                ('00000000-0000-0000-0000-000000000511', '00000000-0000-0000-0000-000000000501', 'OpenRouter', 'openrouter', 'openai_chat', 'https://openrouter.ai/api/v1', 'bearer', 'model-a', '[]'::json, '{}'::json, 'ready', 'secret:a', true, '00000000-0000-0000-0000-000000000502', '00000000-0000-0000-0000-000000000502', NOW() - INTERVAL '2 minutes', NOW() - INTERVAL '2 minutes'),
                ('00000000-0000-0000-0000-000000000512', '00000000-0000-0000-0000-000000000501', ' openrouter ', 'openrouter', 'openai_chat', 'https://openrouter.ai/api/v1', 'bearer', 'model-b', '[]'::json, '{}'::json, 'ready', 'secret:b', true, '00000000-0000-0000-0000-000000000502', '00000000-0000-0000-0000-000000000502', NOW() - INTERVAL '1 minute', NOW() - INTERVAL '1 minute'),
                ('00000000-0000-0000-0000-000000000513', '00000000-0000-0000-0000-000000000501', 'OpenRouter copy 2', 'openrouter', 'openai_chat', 'https://openrouter.ai/api/v1', 'bearer', 'model-c', '[]'::json, '{}'::json, 'ready', 'secret:c', true, '00000000-0000-0000-0000-000000000502', '00000000-0000-0000-0000-000000000502', NOW(), NOW())
                """
            )
        )

    command.upgrade(alembic_config(), "head")

    with isolated_engine.begin() as connection:
        names = connection.execute(
            text(
                """
                SELECT label
                FROM team_llm_configs
                WHERE team_id = '00000000-0000-0000-0000-000000000501'
                ORDER BY label
                """
            )
        ).scalars().all()
        indexes = inspect(connection).get_indexes("team_llm_configs")

    assert names == ["OpenRouter", "OpenRouter copy 2", "openrouter copy 3"]
    assert any(item["name"] == "uq_team_llm_configs_team_label_lower" for item in indexes)


@pytest.mark.migration
def test_alembic_upgrade_backfills_structured_section_snapshots_for_existing_documents():
    reset_public_schema()
    command.upgrade(alembic_config(), "bb8d9e0f1a2b")

    isolated_engine = create_engine(TEST_DATABASE_URL, future=True, poolclass=NullPool)
    with isolated_engine.begin() as connection:
        connection.execute(
            text(
                """
                INSERT INTO teams (id, name, name_key, status, default_retention_days, created_at, updated_at)
                VALUES (
                    '00000000-0000-0000-0000-000000000301',
                    'Clinic Snapshot',
                    'clinic snapshot',
                    'active',
                    30,
                    NOW(),
                    NOW()
                )
                """
            )
        )
        connection.execute(
            text(
                """
                INSERT INTO users (
                    id, full_name, email, password_hash, team_id, team_role, is_system_admin, status,
                    must_change_password, onboarding_state, mfa_required, mfa_enabled, created_at, updated_at, last_login_at
                )
                VALUES (
                    '00000000-0000-0000-0000-000000000302',
                    'Snapshot User',
                    'snapshot-migration@example.com',
                    'hash',
                    '00000000-0000-0000-0000-000000000301',
                    'user',
                    false,
                    'active',
                    false,
                    'complete',
                    true,
                    true,
                    NOW(),
                    NOW(),
                    NULL
                )
                """
            )
        )
        connection.execute(
            text(
                """
                INSERT INTO transcripts (
                    id, owner_user_id, team_id, title, current_draft_text_encrypted, ingestion_mode, status,
                    retention_days_applied, retention_expires_at, created_at, next_live_chunk_sequence_no_applied
                )
                VALUES (
                    '00000000-0000-0000-0000-000000000303',
                    '00000000-0000-0000-0000-000000000302',
                    '00000000-0000-0000-0000-000000000301',
                    'Visit',
                    'draft',
                    'whole_file',
                    'ready',
                    30,
                    NOW() + INTERVAL '30 days',
                    NOW(),
                    1
                )
                """
            )
        )
        connection.execute(
            text(
                """
                INSERT INTO transcript_versions (id, transcript_id, version_no, text_encrypted, created_at)
                VALUES (
                    '00000000-0000-0000-0000-000000000304',
                    '00000000-0000-0000-0000-000000000303',
                    1,
                    'draft',
                    NOW()
                )
                """
            )
        )
        connection.execute(
            text(
                """
                INSERT INTO generated_documents (
                    id, owner_user_id, team_id, transcript_id, transcript_version_id, generator_type,
                    source_template_name, prompt_snapshot_text, status, title, document_mode,
                    original_output_text_encrypted, edited_output_text_encrypted, is_edited,
                    retention_expires_at, created_at, updated_at
                )
                VALUES (
                    '00000000-0000-0000-0000-000000000305',
                    '00000000-0000-0000-0000-000000000302',
                    '00000000-0000-0000-0000-000000000301',
                    '00000000-0000-0000-0000-000000000303',
                    '00000000-0000-0000-0000-000000000304',
                    'template',
                    'EMIS note',
                    'prompt',
                    'ready',
                    'Structured note',
                    'structured',
                    'Problem\nPain',
                    'Problem\nPain',
                    false,
                    NOW() + INTERVAL '30 days',
                    NOW(),
                    NOW()
                )
                """
            )
        )
        connection.execute(
            text(
                """
                INSERT INTO generated_document_sections (
                    id, generated_document_id, section_key, section_label, section_order,
                    original_text_encrypted, edited_text_encrypted, is_edited, created_at, updated_at
                )
                VALUES
                (
                    '00000000-0000-0000-0000-000000000306',
                    '00000000-0000-0000-0000-000000000305',
                    'problem',
                    'Problem',
                    1,
                    'Pain',
                    'Pain',
                    false,
                    NOW(),
                    NOW()
                ),
                (
                    '00000000-0000-0000-0000-000000000307',
                    '00000000-0000-0000-0000-000000000305',
                    'history',
                    'History',
                    2,
                    'Started yesterday',
                    'Started yesterday',
                    false,
                    NOW(),
                    NOW()
                )
                """
            )
        )

    command.upgrade(alembic_config(), "head")

    isolated_engine = create_engine(TEST_DATABASE_URL, future=True, poolclass=NullPool)
    with isolated_engine.begin() as connection:
        snapshot = connection.execute(
            text(
                """
                SELECT structured_section_definitions_json
                FROM generated_documents
                WHERE id = '00000000-0000-0000-0000-000000000305'
                """
            )
        ).scalar_one()

    assert snapshot == {
        "profile": "emis",
        "sections": [
            {"section_key": "problem", "section_label": "Problem", "section_order": 1},
            {"section_key": "history", "section_label": "History", "section_order": 2},
        ],
    }


@pytest.mark.migration
def test_alembic_head_supports_new_stt_adapter_values():
    reset_public_schema()
    command.upgrade(alembic_config(), "head")

    isolated_engine = create_engine(TEST_DATABASE_URL, future=True, poolclass=NullPool)
    with isolated_engine.begin() as connection:
        connection.execute(
            text(
                """
                INSERT INTO users (
                    id, full_name, email, password_hash, team_id, team_role, is_system_admin, status,
                    must_change_password, onboarding_state, mfa_required, mfa_enabled, created_at, updated_at, last_login_at,
                    example_consultation_pending
                )
                VALUES (
                    '00000000-0000-0000-0000-000000000020',
                    'Admin User',
                    'admin@example.com',
                    'hash',
                    NULL,
                    NULL,
                    true,
                    'active',
                    false,
                    'complete',
                    true,
                    false,
                    NOW(),
                    NOW(),
                    NULL,
                    false
                )
                """
            )
        )
        connection.execute(
            text(
                """
                INSERT INTO teams (id, name, name_key, status, default_retention_days, created_at, updated_at)
                VALUES (
                    '00000000-0000-0000-0000-000000000021',
                    'Clinic North',
                    'clinic north',
                    'active',
                    30,
                    NOW(),
                    NOW()
                )
                """
            )
        )
        connection.execute(
            text(
                """
                INSERT INTO team_stt_configs (
                    id, team_id, label, adapter_kind, base_url, transcribe_path, auth_mode, model_name,
                    available_models_json, file_field_name, language, response_text_path, extra_form_fields_json, vault_secret_ref,
                    is_active, created_by_user_id, updated_by_user_id, created_at, updated_at
                )
                VALUES (
                    '00000000-0000-0000-0000-000000000022',
                    '00000000-0000-0000-0000-000000000021',
                    'OpenAI Cloud',
                    'openai_cloud',
                    'https://api.openai.com/v1',
                    '/v1/audio/transcriptions',
                    'bearer',
                    'gpt-4o-mini-transcribe',
                    '[]'::json,
                    'file',
                    NULL,
                    'text',
                    '{}'::jsonb,
                    'secret:openscribe/stt/team/1/config/1',
                    true,
                    '00000000-0000-0000-0000-000000000020',
                    '00000000-0000-0000-0000-000000000020',
                    NOW(),
                    NOW()
                )
                """
            )
        )
        adapter_kind = connection.execute(text("SELECT adapter_kind::text FROM team_stt_configs")).scalar_one()

    assert adapter_kind == "openai_cloud"


@pytest.mark.migration
def test_elevenlabs_stt_adapter_migration_downgrades_enum_without_type_collision():
    reset_public_schema()
    config = alembic_config()
    command.upgrade(config, "e4f5a6b7c9d1")

    command.downgrade(config, "d3e4f5a6b7c9")

    isolated_engine = create_engine(TEST_DATABASE_URL, future=True, poolclass=NullPool)
    with isolated_engine.begin() as connection:
        adapter_values = connection.execute(
            text(
                """
                SELECT enumlabel
                FROM pg_enum
                JOIN pg_type ON pg_enum.enumtypid = pg_type.oid
                WHERE pg_type.typname = 'sttadapterkind'
                ORDER BY enumsortorder
                """
            )
        ).scalars().all()
        temporary_type_count = connection.execute(text("SELECT COUNT(*) FROM pg_type WHERE typname = 'sttadapterkind_new'")).scalar_one()

    assert adapter_values == ["generic_rest", "openai_cloud", "openai_compatible_rest"]
    assert temporary_type_count == 0


@pytest.mark.migration
def test_alembic_head_supports_llm_adapter_values():
    reset_public_schema()
    command.upgrade(alembic_config(), "head")

    isolated_engine = create_engine(TEST_DATABASE_URL, future=True, poolclass=NullPool)
    with isolated_engine.begin() as connection:
        connection.execute(
            text(
                """
                INSERT INTO users (
                    id, full_name, email, password_hash, team_id, team_role, is_system_admin, status,
                    must_change_password, onboarding_state, mfa_required, mfa_enabled, created_at, updated_at, last_login_at,
                    example_consultation_pending
                )
                VALUES (
                    '00000000-0000-0000-0000-000000000120',
                    'Admin User',
                    'llm-admin@example.com',
                    'hash',
                    NULL,
                    NULL,
                    true,
                    'active',
                    false,
                    'complete',
                    true,
                    false,
                    NOW(),
                    NOW(),
                    NULL,
                    false
                )
                """
            )
        )
        connection.execute(
            text(
                """
                INSERT INTO teams (id, name, name_key, status, default_retention_days, created_at, updated_at)
                VALUES (
                    '00000000-0000-0000-0000-000000000121',
                    'Clinic South',
                    'clinic south',
                    'active',
                    30,
                    NOW(),
                    NOW()
                )
                """
            )
        )
        connection.execute(
            text(
                """
                INSERT INTO team_llm_configs (
                    id, team_id, label, provider_preset, adapter_kind, base_url, auth_mode, model_name,
                    available_models_json, inspection_metadata_json, provider_config_json, setup_status, vault_secret_ref,
                    is_active, created_by_user_id, updated_by_user_id, created_at, updated_at
                )
                VALUES (
                    '00000000-0000-0000-0000-000000000122',
                    '00000000-0000-0000-0000-000000000121',
                    'Local Ollama',
                    'ollama',
                    'ollama_chat',
                    'http://localhost:11434',
                    'none',
                    'llama3.2',
                    '[]'::json,
                    '{}'::json,
                    '{}'::json,
                    'ready',
                    '',
                    true,
                    '00000000-0000-0000-0000-000000000120',
                    '00000000-0000-0000-0000-000000000120',
                    NOW(),
                    NOW()
                )
                """
            )
        )

        adapter_kind, auth_mode = connection.execute(text("SELECT adapter_kind::text, auth_mode::text FROM team_llm_configs")).one()

    assert adapter_kind == "ollama_chat"
    assert auth_mode == "none"


@pytest.mark.migration
def test_alembic_head_supports_bedrock_llm_adapter_value():
    reset_public_schema()
    command.upgrade(alembic_config(), "head")

    isolated_engine = create_engine(TEST_DATABASE_URL, future=True, poolclass=NullPool)
    with isolated_engine.begin() as connection:
        connection.execute(
            text(
                """
                INSERT INTO users (
                    id, full_name, email, password_hash, team_id, team_role, is_system_admin, status,
                    must_change_password, onboarding_state, mfa_required, mfa_enabled, created_at, updated_at, last_login_at,
                    example_consultation_pending
                )
                VALUES (
                    '00000000-0000-0000-0000-000000000130',
                    'Admin User',
                    'bedrock-admin@example.com',
                    'hash',
                    NULL,
                    NULL,
                    true,
                    'active',
                    false,
                    'complete',
                    true,
                    false,
                    NOW(),
                    NOW(),
                    NULL,
                    false
                )
                """
            )
        )
        connection.execute(
            text(
                """
                INSERT INTO teams (id, name, name_key, status, default_retention_days, created_at, updated_at)
                VALUES (
                    '00000000-0000-0000-0000-000000000131',
                    'Clinic Bedrock',
                    'clinic bedrock',
                    'active',
                    30,
                    NOW(),
                    NOW()
                )
                """
            )
        )
        connection.execute(
            text(
                """
                INSERT INTO team_llm_configs (
                    id, team_id, label, provider_preset, adapter_kind, base_url, auth_mode, model_name,
                    available_models_json, inspection_metadata_json, provider_config_json, setup_status, vault_secret_ref,
                    is_active, created_by_user_id, updated_by_user_id, created_at, updated_at
                )
                VALUES (
                    '00000000-0000-0000-0000-000000000132',
                    '00000000-0000-0000-0000-000000000131',
                    'Amazon Bedrock',
                    'bedrock_http_gateway',
                    'bedrock_chat',
                    'https://bedrock-mantle.us-east-1.api.aws/v1',
                    'bearer',
                    'anthropic.claude-3-7-sonnet-20250219-v1:0',
                    '[]'::json,
                    '{}'::json,
                    '{}'::json,
                    'ready',
                    'secret:openscribe/llm/team/1/config/2',
                    true,
                    '00000000-0000-0000-0000-000000000130',
                    '00000000-0000-0000-0000-000000000130',
                    NOW(),
                    NOW()
                )
                """
            )
        )

        adapter_kind, auth_mode = connection.execute(text("SELECT adapter_kind::text, auth_mode::text FROM team_llm_configs")).one()

    assert adapter_kind == "bedrock_chat"
    assert auth_mode == "bearer"


@pytest.mark.migration
def test_alembic_backfills_llm_provider_presets():
    reset_public_schema()
    command.upgrade(alembic_config(), "z6b7c8d9e0f1")

    isolated_engine = create_engine(TEST_DATABASE_URL, future=True, poolclass=NullPool)
    with isolated_engine.begin() as connection:
        connection.execute(
            text(
                """
                INSERT INTO users (
                    id, full_name, email, password_hash, team_id, team_role, is_system_admin, status,
                    must_change_password, onboarding_state, mfa_required, mfa_enabled, created_at, updated_at, last_login_at
                )
                VALUES (
                    '00000000-0000-0000-0000-000000000140',
                    'Admin User',
                    'llm-preset-admin@example.com',
                    'hash',
                    NULL,
                    NULL,
                    true,
                    'active',
                    false,
                    'complete',
                    true,
                    false,
                    NOW(),
                    NOW(),
                    NULL
                )
                """
            )
        )
        connection.execute(
            text(
                """
                INSERT INTO teams (id, name, name_key, status, default_retention_days, created_at, updated_at)
                VALUES (
                    '00000000-0000-0000-0000-000000000141',
                    'Clinic Presets',
                    'clinic presets',
                    'active',
                    30,
                    NOW(),
                    NOW()
                )
                """
            )
        )
        for config_id, label, adapter, base_url, model in [
            ("00000000-0000-0000-0000-000000000142", "OpenAI", "openai_chat", "https://api.openai.com/v1", "gpt-4o-mini"),
            ("00000000-0000-0000-0000-000000000143", "OpenRouter", "openai_chat", "https://openrouter.ai/api/v1", "openai/gpt-4o"),
            ("00000000-0000-0000-0000-000000000144", "Bedrock", "bedrock_chat", "https://bedrock-mantle.eu-west-2.api.aws/v1", "anthropic.claude"),
            ("00000000-0000-0000-0000-000000000145", "Ollama", "ollama_chat", "http://localhost:11434", "llama3.2"),
            ("00000000-0000-0000-0000-000000000146", "Custom", "openai_chat", "https://llm.example.com/v1", "custom-model"),
        ]:
            connection.execute(
                text(
                    """
                    INSERT INTO team_llm_configs (
                        id, team_id, label, adapter_kind, base_url, auth_mode, model_name, available_models_json,
                        vault_secret_ref, is_active, created_by_user_id, updated_by_user_id, created_at, updated_at
                    )
                    VALUES (
                        :id,
                        '00000000-0000-0000-0000-000000000141',
                        :label,
                        :adapter_kind,
                        :base_url,
                        'bearer',
                        :model_name,
                        '[]'::json,
                        'secret:openscribe/llm/team/1/config/2',
                        true,
                        '00000000-0000-0000-0000-000000000140',
                        '00000000-0000-0000-0000-000000000140',
                        NOW(),
                        NOW()
                    )
                    """
                ),
                {"id": config_id, "label": label, "adapter_kind": adapter, "base_url": base_url, "model_name": model},
            )

    command.upgrade(alembic_config(), "head")

    with isolated_engine.connect() as connection:
        rows = dict(connection.execute(text("SELECT label, provider_preset FROM team_llm_configs")).all())
        metadata = connection.execute(text("SELECT inspection_metadata_json::text FROM team_llm_configs LIMIT 1")).scalar_one()

    assert rows == {
        "OpenAI": "openai",
        "OpenRouter": "openrouter",
        "Bedrock": "bedrock_http_gateway",
        "Ollama": "ollama",
        "Custom": "custom_openai_compatible",
    }
    assert metadata == "{}"


@pytest.mark.migration
def test_alembic_backfills_llm_setup_status():
    reset_public_schema()
    command.upgrade(alembic_config(), "a0b1c2d3e4f6")

    isolated_engine = create_engine(TEST_DATABASE_URL, future=True, poolclass=NullPool)
    with isolated_engine.begin() as connection:
        connection.execute(
            text(
                """
                INSERT INTO users (
                    id, full_name, email, password_hash, team_id, team_role, is_system_admin, status,
                    must_change_password, onboarding_state, mfa_required, mfa_enabled, created_at, updated_at, last_login_at
                )
                VALUES (
                    '00000000-0000-0000-0000-000000000150',
                    'Admin User',
                    'llm-setup-admin@example.com',
                    'hash',
                    NULL,
                    NULL,
                    true,
                    'active',
                    false,
                    'complete',
                    true,
                    false,
                    NOW(),
                    NOW(),
                    NULL
                )
                """
            )
        )
        connection.execute(
            text(
                """
                INSERT INTO teams (id, name, name_key, status, default_retention_days, created_at, updated_at)
                VALUES (
                    '00000000-0000-0000-0000-000000000151',
                    'Clinic Setup',
                    'clinic setup',
                    'active',
                    30,
                    NOW(),
                    NOW()
                )
                """
            )
        )
        for config_id, label, model_name in [
            ("00000000-0000-0000-0000-000000000152", "Ready LLM", "gpt-4o-mini"),
            ("00000000-0000-0000-0000-000000000153", "Draft LLM", None),
        ]:
            connection.execute(
                text(
                    """
                    INSERT INTO team_llm_configs (
                        id, team_id, label, provider_preset, adapter_kind, base_url, auth_mode, model_name,
                        available_models_json, inspection_metadata_json, vault_secret_ref, is_active,
                        created_by_user_id, updated_by_user_id, created_at, updated_at
                    )
                    VALUES (
                        :id,
                        '00000000-0000-0000-0000-000000000151',
                        :label,
                        'openai',
                        'openai_chat',
                        'https://api.openai.com/v1',
                        'bearer',
                        :model_name,
                        '[]'::json,
                        '{}'::json,
                        'secret:openscribe/llm/team/1/config/2',
                        true,
                        '00000000-0000-0000-0000-000000000150',
                        '00000000-0000-0000-0000-000000000150',
                        NOW(),
                        NOW()
                    )
                    """
                ),
                {"id": config_id, "label": label, "model_name": model_name},
            )

    command.upgrade(alembic_config(), "head")

    with isolated_engine.connect() as connection:
        rows = dict(connection.execute(text("SELECT label, setup_status FROM team_llm_configs")).all())

    assert rows == {"Ready LLM": "ready", "Draft LLM": "pending_model_selection"}


@pytest.mark.migration
def test_working_note_migration_backfills_encrypted_structured_context():
    reset_public_schema()
    command.upgrade(alembic_config(), "g6b7c9d1e2f3")

    isolated_engine = create_engine(TEST_DATABASE_URL, future=True, poolclass=NullPool)
    with isolated_engine.begin() as connection:
        connection.execute(
            text(
                """
                INSERT INTO teams (id, name, name_key, status, default_retention_days, created_at, updated_at)
                VALUES (
                    '00000000-0000-0000-0000-000000000170',
                    'Clinic Working Note',
                    'clinic working note',
                    'active',
                    30,
                    NOW(),
                    NOW()
                )
                """
            )
        )
        connection.execute(
            text(
                """
                INSERT INTO users (
                    id, full_name, email, password_hash, team_id, team_role, is_system_admin, status,
                    must_change_password, onboarding_state, mfa_required, mfa_enabled, created_at, updated_at, last_login_at
                )
                VALUES (
                    '00000000-0000-0000-0000-000000000171',
                    'Working Note Owner',
                    'working-note-migration@example.com',
                    'hash',
                    '00000000-0000-0000-0000-000000000170',
                    'user',
                    false,
                    'active',
                    false,
                    'complete',
                    true,
                    false,
                    NOW(),
                    NOW(),
                    NULL
                )
                """
            )
        )
        connection.execute(
            text(
                """
                INSERT INTO transcripts (
                    id, owner_user_id, team_id, title, current_draft_text_encrypted, structured_context_json,
                    ingestion_mode, status, next_live_chunk_sequence_no_applied, retention_days_applied,
                    retention_expires_at, created_at
                )
                VALUES (
                    '00000000-0000-0000-0000-000000000172',
                    '00000000-0000-0000-0000-000000000171',
                    '00000000-0000-0000-0000-000000000170',
                    'Encrypted structured context',
                    NULL,
                    to_json(CAST(:envelope AS text)),
                    'whole_file',
                    'ready',
                    1,
                    30,
                    NOW() + INTERVAL '30 days',
                    NOW()
                )
                """
            ),
            {"envelope": '{"alg":"AES-256-GCM","ct":"abc","dkv":1,"n":"abc","v":1}'},
        )

    command.upgrade(alembic_config(), "r7s8t9u0v1w2")

    with isolated_engine.connect() as connection:
        row = connection.execute(
            text(
                """
                SELECT working_note_mode, working_note_updated_at
                FROM transcripts
                WHERE id = '00000000-0000-0000-0000-000000000172'
                """
            )
        ).one()

    assert row.working_note_mode == "structured"
    assert row.working_note_updated_at is not None


@pytest.mark.migration
def test_alembic_head_supports_simplified_transcript_ingestion_mode():
    reset_public_schema()
    command.upgrade(alembic_config(), "head")

    isolated_engine = create_engine(TEST_DATABASE_URL, future=True, poolclass=NullPool)
    with isolated_engine.begin() as connection:
        connection.execute(
            text(
                """
                INSERT INTO teams (id, name, name_key, status, default_retention_days, created_at, updated_at)
                VALUES (
                    '00000000-0000-0000-0000-000000000030',
                    'Clinic North',
                    'clinic north',
                    'active',
                    30,
                    NOW(),
                    NOW()
                )
                """
            )
        )
        connection.execute(
            text(
                """
                INSERT INTO users (
                    id, full_name, email, password_hash, team_id, team_role, is_system_admin, status,
                    must_change_password, onboarding_state, mfa_required, mfa_enabled, created_at, updated_at, last_login_at,
                    example_consultation_pending
                )
                VALUES (
                    '00000000-0000-0000-0000-000000000031',
                    'Owner User',
                    'owner@example.com',
                    'hash',
                    '00000000-0000-0000-0000-000000000030',
                    'user',
                    false,
                    'active',
                    false,
                    'complete',
                    true,
                    false,
                    NOW(),
                    NOW(),
                    NULL,
                    false
                )
                """
            )
        )
        connection.execute(
            text(
                """
                INSERT INTO transcripts (
                    id, owner_user_id, team_id, title, current_draft_text_encrypted, ingestion_mode, status,
                    next_live_chunk_sequence_no_applied, retention_days_applied, retention_expires_at, created_at, multiple_problems,
                    is_example
                )
                VALUES (
                    '00000000-0000-0000-0000-000000000032',
                    '00000000-0000-0000-0000-000000000031',
                    '00000000-0000-0000-0000-000000000030',
                    'Whole-file transcript',
                    NULL,
                    'whole_file',
                    'recording',
                    1,
                    30,
                    NOW(),
                    NOW(),
                    false,
                    false
                )
                """
            )
        )
        ingestion_mode = connection.execute(text("SELECT ingestion_mode::text FROM transcripts")).scalar_one()

    assert ingestion_mode == "whole_file"


@pytest.mark.migration
def test_alembic_head_supports_suspended_user_status():
    reset_public_schema()
    command.upgrade(alembic_config(), "head")

    isolated_engine = create_engine(TEST_DATABASE_URL, future=True, poolclass=NullPool)
    with isolated_engine.begin() as connection:
        connection.execute(
            text(
                """
                INSERT INTO users (
                    id, full_name, email, password_hash, team_id, team_role, is_system_admin, status,
                    must_change_password, onboarding_state, mfa_required, mfa_enabled, created_at, updated_at, last_login_at,
                    example_consultation_pending
                )
                VALUES (
                    '00000000-0000-0000-0000-000000000010',
                    'Suspended User',
                    'suspended@example.com',
                    'hash',
                    NULL,
                    NULL,
                    true,
                    'suspended',
                    false,
                    'complete',
                    true,
                    false,
                    NOW(),
                    NOW(),
                    NULL,
                    false
                )
                """
            )
        )

        status = connection.execute(text("SELECT status::text FROM users WHERE email = 'suspended@example.com'")).scalar_one()

    assert status == "suspended"


@pytest.mark.migration
def test_alembic_head_supports_quick_action_generated_document_type():
    reset_public_schema()
    command.upgrade(alembic_config(), "head")

    isolated_engine = create_engine(TEST_DATABASE_URL, future=True, poolclass=NullPool)
    with isolated_engine.begin() as connection:
        values = connection.execute(
            text(
                """
                SELECT enumlabel
                FROM pg_enum
                JOIN pg_type ON pg_enum.enumtypid = pg_type.oid
                WHERE pg_type.typname = 'generateddocumentgeneratortype'
                ORDER BY enumsortorder
                """
            )
        ).scalars().all()

    assert "quick_action" in values


@pytest.mark.migration
def test_quota_accounting_foundation_schema_has_metadata_only_constraints_and_fks():
    reset_public_schema()
    command.upgrade(alembic_config(), "head")

    inspector = inspect(engine)
    user_columns = {column["name"]: column for column in inspector.get_columns("users")}
    assert {
        "daily_token_limit",
        "monthly_token_limit",
        "daily_audio_seconds_limit",
        "monthly_audio_seconds_limit",
    } <= set(user_columns)
    assert all(user_columns[name]["nullable"] for name in (
        "daily_token_limit",
        "monthly_token_limit",
        "daily_audio_seconds_limit",
        "monthly_audio_seconds_limit",
    ))

    ledger_checks = {item["name"] for item in inspector.get_check_constraints("user_quota_policy_events")}
    ledger_indexes = {item["name"] for item in inspector.get_indexes("user_quota_policy_events")}
    ledger_uniques = {item["name"] for item in inspector.get_unique_constraints("user_quota_policy_events")}
    ledger_fks = inspector.get_foreign_keys("user_quota_policy_events")
    assert {
        "ck_user_quota_policy_events_event_shape",
        "ck_user_quota_policy_events_expiry_after_effective",
        "ck_user_quota_policy_events_revocation_shape",
    } <= ledger_checks
    assert {
        "ix_user_quota_policy_events_target_created",
        "ix_user_quota_policy_events_lookup",
        "ix_user_quota_policy_events_active_grant",
    } <= ledger_indexes
    assert {
        "uq_uqpe_operation_target_resource_period_type",
        "uq_user_quota_policy_events_revocation_operation",
    } <= ledger_uniques
    assert any(fk["constrained_columns"] == ["target_user_id"] and fk["options"].get("ondelete") == "CASCADE" for fk in ledger_fks)
    assert sum(
        fk["constrained_columns"] in (["actor_user_id"], ["revoker_user_id"])
        and fk["options"].get("ondelete") == "SET NULL"
        for fk in ledger_fks
    ) == 2

    attempt_columns = {column["name"] for column in inspector.get_columns("provider_attempts")}
    attempt_checks = {item["name"] for item in inspector.get_check_constraints("provider_attempts")}
    attempt_indexes = {item["name"] for item in inspector.get_indexes("provider_attempts")}
    attempt_uniques = {item["name"] for item in inspector.get_unique_constraints("provider_attempts")}
    attempt_fks = inspector.get_foreign_keys("provider_attempts")
    assert {
        "authorized_at",
        "reservation_valid_until",
        "submitted_at",
        "settled_at",
        "cancelled_at",
        "deadline_at",
        "reserved_units",
        "settled_units",
        "reported_input_tokens",
        "reported_output_tokens",
        "reported_total_tokens",
        "measured_audio_seconds",
    } <= attempt_columns
    assert not {"prompt", "response", "content", "text", "secret", "vault_secret_ref"} & attempt_columns
    assert {
        "ck_provider_attempts_state_shape",
        "ck_provider_attempts_settlement_basis_shape",
        "ck_provider_attempts_resource_payload_shape",
        "ck_provider_attempts_split_execution_source_shape",
    } <= attempt_checks
    assert {
        "ix_provider_attempts_owner_resource_authorized",
        "ix_provider_attempts_active_reservations",
        "ix_provider_attempts_submitted_deadline",
        "ix_provider_attempts_team_resource_settled",
        "ix_provider_attempts_split_execution_status",
    } <= attempt_indexes
    assert "uq_provider_attempts_correlation_attempt" in attempt_uniques
    split_primary_index = next(
        item for item in inspector.get_indexes("provider_attempts")
        if item["name"] == "uq_provider_attempts_split_execution"
    )
    assert split_primary_index["unique"] is True
    assert "backup_of_attempt_id IS NULL" in str(split_primary_index["dialect_options"]["postgresql_where"])
    assert any(fk["constrained_columns"] == ["team_id"] and fk["options"].get("ondelete") == "CASCADE" for fk in attempt_fks)
    assert sum(
        fk["constrained_columns"] in (["owner_user_id"], ["transcript_id"], ["transcript_ingestion_job_id"], ["generated_document_id"], ["consultation_split_execution_id"])
        and fk["options"].get("ondelete") == "SET NULL"
        for fk in attempt_fks
    ) == 5

    outbox_checks = {item["name"] for item in inspector.get_check_constraints("task_dispatch_outbox")}
    outbox_indexes = {item["name"] for item in inspector.get_indexes("task_dispatch_outbox")}
    outbox_columns = {item["name"] for item in inspector.get_columns("task_dispatch_outbox")}
    outbox_uniques = {item["name"] for item in inspector.get_unique_constraints("task_dispatch_outbox")}
    assert {"ck_task_dispatch_outbox_attempt_count_nonnegative", "ck_task_dispatch_outbox_state_timestamps"} <= outbox_checks
    assert {"ix_task_dispatch_outbox_pending_retry", "ix_task_dispatch_outbox_source"} <= outbox_indexes
    assert "dispatch_sequence" in outbox_columns
    assert "uq_task_dispatch_outbox_dispatch_source" in outbox_uniques

    expected_enums = {
        "quotaresource": ["tokens", "audio_seconds"],
        "quotaperiod": ["daily", "monthly"],
        "userquotapolicyeventtype": ["grant", "reset", "limit_change"],
        "userquotareasoncode": ["policy_change", "temporary_allowance", "failed_job_correction", "administrative_correction", "other"],
        "attemptkind": ["llm_generation", "llm_hallucination_check", "stt_conversation", "stt_post_consultation_dictation", "stt_prompt_context", "stt_provider_test", "llm_template_suggestion", "consultation_split_analysis", "consultation_split_generation", "consultation_split_verification", "stt_deepgram_live_stream"],
        "attemptstatus": ["reserved", "submitted", "settled", "cancelled"],
        "attemptoutcome": ["succeeded", "failed", "unknown", "cancelled"],
        "providersettlementbasis": ["reported", "measured", "conservative_unknown", "timeout_waived", "stream_authorized", "stream_measured"],
        "taskdispatchkind": ["generation", "ingestion", "template_suggestion", "consultation_split_analysis", "consultation_split_generation", "consultation_split_verification", "consultation_split_intent"],
        "taskdispatchstate": ["pending", "published", "cancelled", "failed"],
        "taskdispatchsourcekind": ["generated_document", "transcript_ingestion_job", "template_suggestion_job", "consultation_split_execution", "consultation_split_intent"],
        "providerfeaturetype": ["llm_generation", "consultation_split_analysis", "consultation_split_generation", "consultation_split_verification"],
        "hallucinationcheckstatus": [
            "not_applicable", "skipped_not_configured", "skipped_config_invalid", "failed_provider",
            "failed_invalid_response", "checked_unchanged", "checked_corrected", "skipped_quota",
        ],
    }
    with engine.connect() as connection:
        for enum_name, labels in expected_enums.items():
            actual = connection.execute(
                text(
                    "SELECT enumlabel FROM pg_enum JOIN pg_type ON pg_enum.enumtypid = pg_type.oid "
                    "WHERE pg_type.typname = :enum_name ORDER BY enumsortorder"
                ),
                {"enum_name": enum_name},
            ).scalars().all()
            assert actual == labels


@pytest.mark.migration
def test_quota_accounting_constraints_reject_incomplete_grants_and_attempt_states():
    """Exercise SQL constraints directly; ORM metadata must name same guards."""
    reset_public_schema()
    command.upgrade(alembic_config(), "head")
    inspector = inspect(engine)
    assert {
        "ck_user_quota_policy_events_event_shape",
        "ck_user_quota_policy_events_revocation_shape",
    } <= {item["name"] for item in inspector.get_check_constraints("user_quota_policy_events")}
    assert {
        "ck_provider_attempts_state_shape",
        "ck_provider_attempts_resource_payload_shape",
    } <= {item["name"] for item in inspector.get_check_constraints("provider_attempts")}

    isolated_engine = create_engine(TEST_DATABASE_URL, future=True, poolclass=NullPool)
    team_id = "00000000-0000-0000-0000-000000000811"
    user_id = "00000000-0000-0000-0000-000000000812"
    with isolated_engine.begin() as connection:
        connection.execute(text("""
            INSERT INTO teams (id, name, name_key, status, default_retention_days, created_at, updated_at)
            VALUES (:team_id, 'Constraint Team', 'constraint team', 'active', 30, NOW(), NOW())
        """), {"team_id": team_id})
        connection.execute(text("""
            INSERT INTO users (id, full_name, email, password_hash, team_id, team_role, is_system_admin, status,
                               must_change_password, onboarding_state, mfa_required, mfa_enabled, created_at, updated_at, example_consultation_pending)
            VALUES (:user_id, 'Constraint User', 'constraint@example.com', 'hash', :team_id, 'user', false,
                    'active', false, 'complete', false, false, NOW(), NOW(), false)
        """), {"team_id": team_id, "user_id": user_id})

        valid_grant = """
            INSERT INTO user_quota_policy_events (
                id, operation_id, target_user_id, actor_user_id_snapshot, event_type, resource, period,
                reason_code, reason, amount, effective_at
            ) VALUES (:id, :operation_id, :user_id, :user_id, 'grant', 'tokens', 'daily',
                      'temporary_allowance', 'valid grant', :amount, NOW())
        """
        connection.execute(text(valid_grant), {"id": "00000000-0000-0000-0000-000000000813", "operation_id": "00000000-0000-0000-0000-000000000814", "user_id": user_id, "amount": 1})
        with pytest.raises(IntegrityError):
            with connection.begin_nested():
                connection.execute(text(valid_grant), {"id": "00000000-0000-0000-0000-000000000815", "operation_id": "00000000-0000-0000-0000-000000000816", "user_id": user_id, "amount": None})
        with pytest.raises(IntegrityError):
            with connection.begin_nested():
                connection.execute(text("""
                    INSERT INTO user_quota_policy_events (
                        id, operation_id, target_user_id, actor_user_id_snapshot, revoker_user_id_snapshot,
                        revocation_operation_id, event_type, resource, period, reason_code, reason, amount,
                        effective_at, revoked_at, revocation_reason_code, revocation_reason
                    ) VALUES ('00000000-0000-0000-0000-000000000817', '00000000-0000-0000-0000-000000000818',
                              :user_id, :user_id, :user_id, '00000000-0000-0000-0000-000000000819', 'grant',
                              'tokens', 'monthly', 'temporary_allowance', 'revoked', 1, NOW(), NOW(), 'other', NULL)
                """), {"user_id": user_id})

        valid_attempt = """
            INSERT INTO provider_attempts (
                id, team_id, owner_user_id, correlation_id, attempt_number, attempt_kind, resource, status,
                reserved_units, authorized_at, reservation_valid_until, submitted_at, deadline_at
            ) VALUES (:id, :team_id, :user_id, :correlation_id, 1, 'llm_generation', 'tokens', 'submitted',
                      1, NOW(), NOW() + INTERVAL '2 minutes', NOW(), NOW() + INTERVAL '1 minute')
        """
        connection.execute(text(valid_attempt), {"id": "00000000-0000-0000-0000-000000000820", "team_id": team_id, "user_id": user_id, "correlation_id": "00000000-0000-0000-0000-000000000821"})
        for row_id, correlation_id, omitted_field in (
            ("00000000-0000-0000-0000-000000000822", "00000000-0000-0000-0000-000000000823", "submitted_at"),
            ("00000000-0000-0000-0000-000000000824", "00000000-0000-0000-0000-000000000825", "settled_at"),
        ):
            with pytest.raises(IntegrityError):
                with connection.begin_nested():
                    if omitted_field == "submitted_at":
                        connection.execute(text("""
                            INSERT INTO provider_attempts (id, team_id, owner_user_id, correlation_id, attempt_number, attempt_kind, resource, status, reserved_units, authorized_at, reservation_valid_until, deadline_at)
                            VALUES (:id, :team_id, :user_id, :correlation_id, 1, 'llm_generation', 'tokens', 'submitted', 1, NOW(), NOW() + INTERVAL '2 minutes', NOW() + INTERVAL '1 minute')
                        """), {"id": row_id, "team_id": team_id, "user_id": user_id, "correlation_id": correlation_id})
                    else:
                        connection.execute(text("""
                            INSERT INTO provider_attempts (id, team_id, owner_user_id, correlation_id, attempt_number, attempt_kind, resource, status, outcome, settlement_basis, reserved_units, settled_units, authorized_at, reservation_valid_until, submitted_at, deadline_at)
                            VALUES (:id, :team_id, :user_id, :correlation_id, 1, 'llm_generation', 'tokens', 'settled', 'succeeded', 'reported', 1, 1, NOW(), NOW() + INTERVAL '2 minutes', NOW(), NOW() + INTERVAL '1 minute')
                        """), {"id": row_id, "team_id": team_id, "user_id": user_id, "correlation_id": correlation_id})
        with pytest.raises(IntegrityError):
            with connection.begin_nested():
                connection.execute(text("""
                    INSERT INTO provider_attempts (id, team_id, owner_user_id, correlation_id, attempt_number, attempt_kind, resource, status, reserved_units, authorized_at, reservation_valid_until)
                    VALUES ('00000000-0000-0000-0000-000000000826', :team_id, :user_id, '00000000-0000-0000-0000-000000000827', 1, 'stt_conversation', 'audio_seconds', 'reserved', 1, NOW(), NOW() + INTERVAL '1 minute')
                """), {"team_id": team_id, "user_id": user_id})
        connection.execute(text("""
            INSERT INTO provider_attempts (id, team_id, owner_user_id, correlation_id, attempt_number, attempt_kind, resource, status, reserved_units, measured_audio_seconds, authorized_at, reservation_valid_until)
            VALUES ('00000000-0000-0000-0000-000000000828', :team_id, :user_id, '00000000-0000-0000-0000-000000000829', 1, 'stt_conversation', 'audio_seconds', 'reserved', 2, 1.5, NOW(), NOW() + INTERVAL '1 minute')
        """), {"team_id": team_id, "user_id": user_id})


@pytest.mark.migration
def test_quota_accounting_foundation_downgrade_fails_closed_then_removes_empty_schema():
    reset_public_schema()
    command.upgrade(alembic_config(), "head")
    isolated_engine = create_engine(TEST_DATABASE_URL, future=True, poolclass=NullPool)
    with isolated_engine.begin() as connection:
        connection.execute(text("""
            INSERT INTO teams (id, name, name_key, status, default_retention_days, created_at, updated_at)
            VALUES ('00000000-0000-0000-0000-000000000801', 'Quota Rollback', 'quota rollback', 'active', 30, NOW(), NOW())
        """))
        connection.execute(text("""
            INSERT INTO users (
                id, full_name, email, password_hash, team_id, team_role, is_system_admin, status,
                must_change_password, onboarding_state, mfa_required, mfa_enabled, created_at, updated_at,
                example_consultation_pending
            ) VALUES (
                '00000000-0000-0000-0000-000000000802', 'Quota User', 'quota-rollback@example.com', 'hash',
                '00000000-0000-0000-0000-000000000801', 'user', false, 'active', false, 'complete', true, false, NOW(), NOW(),
                false
            )
        """))
        connection.execute(text("UPDATE users SET daily_token_limit = 0 WHERE id = '00000000-0000-0000-0000-000000000802'"))

    with pytest.raises(RuntimeError, match="user quota limits are populated"):
        command.downgrade(alembic_config(), "b9c0d1e2f3a5")

    with isolated_engine.begin() as connection:
        connection.execute(text("UPDATE users SET daily_token_limit = NULL"))
        connection.execute(text("""
            INSERT INTO user_quota_policy_events (
                id, operation_id, target_user_id, actor_user_id_snapshot, event_type, resource, period,
                reason_code, reason, amount, effective_at
            ) VALUES (
                '00000000-0000-0000-0000-000000000803', '00000000-0000-0000-0000-000000000804',
                '00000000-0000-0000-0000-000000000802', '00000000-0000-0000-0000-000000000802',
                'grant', 'tokens', 'daily', 'temporary_allowance', 'rollback blocker', 1, NOW()
            )
        """))
    with pytest.raises(RuntimeError, match="user_quota_policy_events contains rows"):
        command.downgrade(alembic_config(), "b9c0d1e2f3a5")

    with isolated_engine.begin() as connection:
        connection.execute(text("DELETE FROM user_quota_policy_events"))
        connection.execute(text("""
            INSERT INTO provider_attempts (
                id, team_id, owner_user_id, correlation_id, attempt_number, attempt_kind, resource,
                status, reserved_units, authorized_at, reservation_valid_until
            ) VALUES (
                '00000000-0000-0000-0000-000000000805', '00000000-0000-0000-0000-000000000801',
                '00000000-0000-0000-0000-000000000802', '00000000-0000-0000-0000-000000000806', 1,
                'llm_generation', 'tokens', 'reserved', 1, NOW(), NOW() + INTERVAL '1 minute'
            )
        """))
    with pytest.raises(RuntimeError, match="provider_attempts contains rows"):
        command.downgrade(alembic_config(), "b9c0d1e2f3a5")

    with isolated_engine.begin() as connection:
        connection.execute(text("DELETE FROM provider_attempts"))
        connection.execute(text("""
            INSERT INTO task_dispatch_outbox (task_id, dispatch_kind, state, source_kind, source_id)
            VALUES (
                '00000000-0000-0000-0000-000000000807', 'generation', 'pending', 'generated_document',
                '00000000-0000-0000-0000-000000000808'
            )
        """))
    with pytest.raises(RuntimeError, match="task_dispatch_outbox contains rows"):
        command.downgrade(alembic_config(), "b9c0d1e2f3a5")

    with isolated_engine.begin() as connection:
        connection.execute(text("DELETE FROM task_dispatch_outbox"))
    command.downgrade(alembic_config(), "b9c0d1e2f3a5")

    inspector = inspect(isolated_engine)
    assert not {"user_quota_policy_events", "provider_attempts", "task_dispatch_outbox"} & set(inspector.get_table_names())
    assert not {
        "daily_token_limit",
        "monthly_token_limit",
        "daily_audio_seconds_limit",
        "monthly_audio_seconds_limit",
    } & {column["name"] for column in inspector.get_columns("users")}
    with isolated_engine.connect() as connection:
        remaining_enums = connection.execute(
            text(
                "SELECT typname FROM pg_type WHERE typname IN "
                "('quotaresource', 'quotaperiod', 'userquotapolicyeventtype', 'userquotareasoncode', "
                "'attemptkind', 'attemptstatus', 'attemptoutcome', 'providersettlementbasis', "
                "'taskdispatchkind', 'taskdispatchstate', "
                "'taskdispatchsourcekind')"
            )
        ).scalars().all()
    assert remaining_enums == []


@pytest.mark.migration
def test_consultation_split_passive_schema_has_encrypted_content_and_reversible_membership_links():
    reset_public_schema()
    command.upgrade(alembic_config(), "head")

    inspector = inspect(engine)
    split_tables = {
        "consultation_problem_plans",
        "consultation_split_analyses",
        "consultation_split_intents",
        "consultation_split_drafts",
        "consultation_split_draft_topics",
        "consultation_split_batches",
        "consultation_split_batch_topics",
        "consultation_split_topic_outcomes",
        "consultation_split_executions",
    }
    assert split_tables <= set(inspector.get_table_names())

    expected_columns = {
        "consultation_problem_plans": {
            "owner_user_id", "team_id", "transcript_id", "retention_expires_at", "revision",
            "manual_override", "plan_encrypted", "last_operation_id", "last_operation_base_revision",
            "last_operation_receipt_encrypted", "suggestion_intent_id", "suggestion_analysis_id",
            "suggestion_status", "suggestion_error_code", "suggestion_base_revision",
        },
        "consultation_split_analyses": {
            "owner_user_id", "team_id", "transcript_id", "transcript_version_id", "redaction_run_id",
            "source_fingerprint", "source_snapshot_encrypted", "candidate_template_snapshot_encrypted",
            "provider_snapshot_encrypted", "proposal_encrypted", "status", "retention_expires_at",
        },
        "consultation_split_intents": {
            "owner_user_id", "team_id", "transcript_id", "analysis_id", "generated_document_id", "client_idempotency_key",
            "manual_review_requested", "generation_snapshot_encrypted", "status", "retention_expires_at", "updated_at",
        },
        "consultation_split_drafts": {
            "analysis_id", "owner_user_id", "team_id", "transcript_id", "source_fingerprint", "status",
            "retention_expires_at", "updated_at",
        },
        "consultation_split_draft_topics": {
            "draft_id", "owner_user_id", "team_id", "transcript_id", "topic_uuid", "title_encrypted",
            "topic_order", "is_primary", "disposition", "template_id", "template_version_id", "retention_expires_at",
        },
            "consultation_split_batches": {
                "intent_id", "analysis_id", "owner_user_id", "team_id", "transcript_id", "confirmed_plan_encrypted",
            "clinical_snapshot_encrypted", "source_snapshot_encrypted", "template_snapshot_encrypted",
            "pii_snapshot_encrypted", "provider_snapshot_encrypted", "note_options_snapshot_encrypted",
            "status", "retention_expires_at",
        },
        "consultation_split_batch_topics": {
            "batch_id", "owner_user_id", "team_id", "transcript_id", "topic_uuid", "title_encrypted",
            "template_snapshot_encrypted", "retention_expires_at",
        },
        "consultation_split_topic_outcomes": {
            "batch_topic_id", "owner_user_id", "team_id", "transcript_id", "output_encrypted", "status",
            "retention_expires_at",
        },
        "consultation_split_executions": {
            "analysis_id", "batch_id", "owner_user_id", "team_id", "transcript_id", "llm_config_id", "kind", "status",
            "attempt_no",
            "provider_snapshot_encrypted", "request_payload_encrypted", "recoverable_response_encrypted",
            "retention_expires_at",
        },
    }
    for table_name, columns in expected_columns.items():
        actual_columns = {column["name"]: column for column in inspector.get_columns(table_name)}
        assert columns <= set(actual_columns)
        assert all(column["type"].__class__.__name__ != "JSON" for column in actual_columns.values())
        for encrypted_column in (name for name in columns if name.endswith("_encrypted")):
            assert actual_columns[encrypted_column]["type"].__class__.__name__ == "TEXT"
    intent_columns = {column["name"]: column for column in inspector.get_columns("consultation_split_intents")}
    transcript_columns = {column["name"]: column for column in inspector.get_columns("transcripts")}
    assert transcript_columns["multiple_problems"]["nullable"] is False
    assert intent_columns["manual_review_requested"]["nullable"] is False
    assert intent_columns["client_idempotency_key"]["type"].__class__.__name__ == "UUID"
    with engine.connect() as connection:
        intent_status_labels = connection.execute(
            text(
                "SELECT enumlabel FROM pg_enum JOIN pg_type ON pg_enum.enumtypid = pg_type.oid "
                "WHERE pg_type.typname = 'consultationsplitintentstatus' ORDER BY enumsortorder"
            )
        ).scalars().all()
    assert intent_status_labels == ["analysis_pending", "bypassed", "confirmed", "failed"]

    analysis_indexes = {item["name"]: item for item in inspector.get_indexes("consultation_split_analyses")}
    assert analysis_indexes["ix_consultation_split_analyses_transcript_status"]["column_names"] == ["transcript_id", "status"]
    assert "ix_consultation_split_analyses_retention" in analysis_indexes
    analysis_uniques = {item["name"]: item for item in inspector.get_unique_constraints("consultation_split_analyses")}
    assert analysis_uniques["uq_consultation_split_analyses_owner_source"]["column_names"] == [
        "owner_user_id", "transcript_id", "source_fingerprint"
    ]
    intent_indexes = {item["name"]: item for item in inspector.get_indexes("consultation_split_intents")}
    assert intent_indexes["ix_consultation_split_intents_transcript_status"]["column_names"] == [
        "transcript_id", "status"
    ]
    assert intent_indexes["ix_consultation_split_intents_retention"]["column_names"] == [
        "retention_expires_at"
    ]
    intent_uniques = {item["name"]: item for item in inspector.get_unique_constraints("consultation_split_intents")}
    assert intent_uniques["uq_consultation_split_intents_owner_idempotency_key"]["column_names"] == [
        "owner_user_id", "client_idempotency_key"
    ]
    intent_fks = {item["name"]: item for item in inspector.get_foreign_keys("consultation_split_intents")}
    assert intent_fks["fk_consultation_split_intents_analysis"]["constrained_columns"] == ["analysis_id"]
    assert intent_fks["fk_consultation_split_intents_analysis"]["referred_table"] == "consultation_split_analyses"
    assert intent_fks["fk_consultation_split_intents_analysis"].get("options", {}).get("ondelete") == "SET NULL"
    generated_document_fk = intent_fks["fk_consultation_split_intents_generated_document"]
    assert generated_document_fk["constrained_columns"] == ["generated_document_id"]
    assert generated_document_fk["referred_table"] == "generated_documents"
    assert generated_document_fk.get("options", {}).get("ondelete") == "SET NULL"
    assert intent_columns["generated_document_id"]["nullable"] is True
    assert intent_columns["generated_document_id"]["type"].__class__.__name__ == "UUID"
    assert intent_uniques["uq_consultation_split_intents_generated_document"]["column_names"] == [
        "generated_document_id"
    ]
    assert not {
        fk["referred_table"] for fk in intent_fks.values()
    } & {"templates", "template_versions"}
    draft_uniques = {item["name"]: item for item in inspector.get_unique_constraints("consultation_split_drafts")}
    assert draft_uniques["uq_consultation_split_drafts_analysis"]["column_names"] == ["analysis_id"]

    draft_topic_uniques = {
        item["name"]: item for item in inspector.get_unique_constraints("consultation_split_draft_topics")
    }
    assert draft_topic_uniques["uq_consultation_split_draft_topics_order"]["column_names"] == ["draft_id", "topic_order"]
    batch_topic_uniques = {
        item["name"]: item for item in inspector.get_unique_constraints("consultation_split_batch_topics")
    }
    assert batch_topic_uniques["uq_consultation_split_batch_topics_order"]["column_names"] == ["batch_id", "topic_order"]
    draft_topic_fks = inspector.get_foreign_keys("consultation_split_draft_topics")
    for column, table_name in (("template_id", "templates"), ("template_version_id", "template_versions")):
        assert any(
            fk["constrained_columns"] == [column]
            and fk["referred_table"] == table_name
            and fk.get("options", {}).get("ondelete") == "SET NULL"
            for fk in draft_topic_fks
        )

    execution_checks = {item["name"]: item["sqltext"] for item in inspector.get_check_constraints("consultation_split_executions")}
    assert "kind = 'analysis'" in execution_checks["ck_consultation_split_executions_kind_parent"]
    assert "batch_id IS NOT NULL" in execution_checks["ck_consultation_split_executions_kind_parent"]
    assert "attempt_no >= 1" in execution_checks["ck_consultation_split_executions_attempt_no_positive"]
    for name in (
        "ck_consultation_split_executions_input_token_count_nonnegative",
        "ck_consultation_split_executions_output_token_count_nonnegative",
        "ck_consultation_split_executions_total_token_count_nonnegative",
    ):
        assert ">= 0" in execution_checks[name]
    execution_indexes = {item["name"]: item for item in inspector.get_indexes("consultation_split_executions")}
    assert execution_indexes["ix_consultation_split_executions_llm_config_status"]["column_names"] == [
        "llm_config_id", "status"
    ]
    execution_fks = inspector.get_foreign_keys("consultation_split_executions")
    assert any(
        fk["name"] == "fk_consultation_split_executions_llm_config"
        and fk["constrained_columns"] == ["llm_config_id"]
        and fk["referred_table"] == "team_llm_configs"
        and fk.get("options", {}).get("ondelete") == "SET NULL"
        for fk in execution_fks
    )
    for name, columns, predicate in (
        ("uq_consultation_split_executions_analysis_kind_attempt", ["analysis_id", "kind", "attempt_no"], "analysis_id IS NOT NULL"),
        ("uq_consultation_split_executions_batch_kind_attempt", ["batch_id", "kind", "attempt_no"], "batch_id IS NOT NULL"),
    ):
        index = execution_indexes[name]
        assert index["unique"] is True
        assert index["column_names"] == columns
        assert predicate in index["dialect_options"]["postgresql_where"]
    topic_checks = {item["name"]: item["sqltext"] for item in inspector.get_check_constraints("consultation_split_batch_topics")}
    assert "topic_order >= 0" in topic_checks["ck_consultation_split_batch_topics_order_range"]
    assert "topic_order <= 5" in topic_checks["ck_consultation_split_batch_topics_order_range"]
    assert "disposition = 'separate_note'" in topic_checks["ck_consultation_split_batch_topics_primary_disposition"]

    for table_name in split_tables:
        foreign_keys = inspector.get_foreign_keys(table_name)
        assert any(
            fk["referred_table"] == "transcripts"
            and fk["constrained_columns"] == ["transcript_id"]
            and fk.get("options", {}).get("ondelete") == "CASCADE"
            for fk in foreign_keys
        )

    for table_name in ("consultation_split_analyses", "consultation_split_drafts", "consultation_split_batches"):
        checks = {item["name"]: item["sqltext"] for item in inspector.get_check_constraints(table_name)}
        canonical_check = checks[f"ck_{table_name}_source_fingerprint_canonical"]
        assert "source_fingerprint" in canonical_check
        assert "^[0-9a-f]{64}$" in canonical_check
    batch_fks = inspector.get_foreign_keys("consultation_split_batches")
    assert any(
        fk["constrained_columns"] == ["analysis_id"]
        and fk["referred_table"] == "consultation_split_analyses"
        and fk.get("options", {}).get("ondelete") in {"RESTRICT", "NO ACTION"}
        for fk in batch_fks
    )

    with engine.begin() as connection:
        connection.execute(
            text(
                """
                INSERT INTO teams (id, name, name_key, status, default_retention_days, created_at, updated_at)
                VALUES ('00000000-0000-0000-0000-000000009001', 'Split migration team', 'split migration team', 'active', 30, NOW(), NOW())
                """
            )
        )
        connection.execute(
            text(
                """
                INSERT INTO users (
                    id, full_name, email, password_hash, team_id, team_role, is_system_admin, status,
                    must_change_password, onboarding_state, mfa_required, mfa_enabled, created_at, updated_at,
                    example_consultation_pending
                ) VALUES (
                    '00000000-0000-0000-0000-000000009002', 'Split migration owner', 'split-migration@example.com', 'hash',
                    '00000000-0000-0000-0000-000000009001', 'user', false, 'active', false, 'complete', true, false, NOW(), NOW(),
                    false
                )
                """
            )
        )
        connection.execute(
            text(
                """
                INSERT INTO transcripts (
                    id, owner_user_id, team_id, title, ingestion_mode, status, next_live_chunk_sequence_no_applied,
                    retention_days_applied, retention_expires_at, created_at, multiple_problems, is_example
                ) VALUES (
                    '00000000-0000-0000-0000-000000009003', '00000000-0000-0000-0000-000000009002',
                    '00000000-0000-0000-0000-000000009001', 'Split migration transcript', 'whole_file', 'ready', 1,
                    30, NOW() + INTERVAL '30 days', NOW(), false, false
                )
                """
            )
        )
        connection.execute(
            text(
                """
                INSERT INTO templates (id, scope, owner_user_id, team_id, name, is_active, created_by_user_id, created_at, updated_at)
                VALUES (
                    '00000000-0000-0000-0000-000000009004', 'user', '00000000-0000-0000-0000-000000009002', NULL,
                    'Split migration template', true, '00000000-0000-0000-0000-000000009002', NOW(), NOW()
                )
                """
            )
        )
        connection.execute(
            text(
                """
                INSERT INTO template_versions (id, template_id, version_no, mode, prompt_text, created_by_user_id, created_at)
                VALUES (
                    '00000000-0000-0000-0000-000000009005', '00000000-0000-0000-0000-000000009004', 1,
                    'freeform', 'Template prompt', '00000000-0000-0000-0000-000000009002', NOW()
                )
                """
            )
        )
        connection.execute(
            text(
                """
                INSERT INTO consultation_split_analyses (
                    id, owner_user_id, team_id, transcript_id, source_fingerprint, status,
                    retention_expires_at, created_at, updated_at
                ) VALUES (
                    '00000000-0000-0000-0000-000000009006', '00000000-0000-0000-0000-000000009002',
                    '00000000-0000-0000-0000-000000009001', '00000000-0000-0000-0000-000000009003',
                    repeat('a', 64), 'ready', NOW() + INTERVAL '30 days', NOW(), NOW()
                )
                """
            )
        )
        connection.execute(
            text(
                """
                INSERT INTO consultation_split_drafts (
                    id, analysis_id, owner_user_id, team_id, transcript_id, source_fingerprint, status,
                    retention_expires_at, created_at, updated_at
                ) VALUES (
                    '00000000-0000-0000-0000-000000009007', '00000000-0000-0000-0000-000000009006',
                    '00000000-0000-0000-0000-000000009002', '00000000-0000-0000-0000-000000009001',
                    '00000000-0000-0000-0000-000000009003', repeat('a', 64), 'active',
                    NOW() + INTERVAL '30 days', NOW(), NOW()
                )
                """
            )
        )
        connection.execute(
            text(
                """
                INSERT INTO consultation_split_draft_topics (
                    id, draft_id, owner_user_id, team_id, transcript_id, topic_uuid, title_encrypted, topic_order,
                    is_primary, disposition, template_id, template_version_id, retention_expires_at, created_at, updated_at
                ) VALUES (
                    '00000000-0000-0000-0000-000000009008', '00000000-0000-0000-0000-000000009007',
                    '00000000-0000-0000-0000-000000009002', '00000000-0000-0000-0000-000000009001',
                    '00000000-0000-0000-0000-000000009003', '00000000-0000-0000-0000-000000009009', 'ciphertext', 0,
                    true, 'separate_note', '00000000-0000-0000-0000-000000009004', '00000000-0000-0000-0000-000000009005',
                    NOW() + INTERVAL '30 days', NOW(), NOW()
                )
                """
            )
        )
        connection.execute(text("DELETE FROM template_versions WHERE id = '00000000-0000-0000-0000-000000009005'"))
        connection.execute(text("DELETE FROM templates WHERE id = '00000000-0000-0000-0000-000000009004'"))
        draft_template_references = connection.execute(
            text(
                """
                SELECT template_id, template_version_id
                FROM consultation_split_draft_topics
                WHERE id = '00000000-0000-0000-0000-000000009008'
                """
            )
        ).one()
    assert draft_template_references == (None, None)

    generated_columns = {column["name"] for column in inspector.get_columns("generated_documents")}
    assert {"consultation_split_batch_topic_id", "consultation_split_topic_uuid"} <= generated_columns
    generated_fks = inspector.get_foreign_keys("generated_documents")
    assert any(
        fk["name"] == "fk_generated_documents_consultation_split_batch_topic"
        and fk["constrained_columns"] == ["consultation_split_batch_topic_id", "consultation_split_topic_uuid"]
        and fk["referred_columns"] == ["id", "topic_uuid"]
        and fk.get("options", {}).get("ondelete") == "SET NULL"
        for fk in generated_fks
    )
    generated_uniques = {item["name"] for item in inspector.get_unique_constraints("generated_documents")}
    # A topic may have multiple immutable revisions; the old uniqueness
    # constraint was replaced by a non-unique lookup index in the lineage
    # migration.
    assert "uq_generated_documents_consultation_split_batch_topic" not in generated_uniques
    generated_indexes = {item["name"] for item in inspector.get_indexes("generated_documents")}
    assert "ix_generated_documents_consultation_split_batch_topic" in generated_indexes
    generated_checks = {item["name"]: item["sqltext"] for item in inspector.get_check_constraints("generated_documents")}
    assert "consultation_split_batch_topic_id IS NULL" in generated_checks["ck_generated_documents_consultation_split_membership"]

    attempt_columns = {column["name"] for column in inspector.get_columns("provider_attempts")}
    attempt_checks = {item["name"]: item["sqltext"] for item in inspector.get_check_constraints("provider_attempts")}
    attempt_indexes = {item["name"]: item for item in inspector.get_indexes("provider_attempts")}
    assert "consultation_split_execution_id" in attempt_columns
    assert "ck_provider_attempts_split_execution_source_shape" in attempt_checks
    assert "generated_document_id IS NULL" in attempt_checks["ck_provider_attempts_split_execution_source_shape"]
    assert attempt_indexes["ix_provider_attempts_split_execution_status"]["column_names"] == [
        "consultation_split_execution_id", "status"
    ]
    assert any(
        fk["constrained_columns"] == ["consultation_split_execution_id"]
        and fk["referred_table"] == "consultation_split_executions"
        and fk.get("options", {}).get("ondelete") == "SET NULL"
        for fk in inspector.get_foreign_keys("provider_attempts")
    )
    usage_columns = {column["name"] for column in inspector.get_columns("provider_usage_events")}
    usage_indexes = {item["name"]: item for item in inspector.get_indexes("provider_usage_events")}
    assert "consultation_split_execution_id" in usage_columns
    assert usage_indexes["ix_provider_usage_events_split_execution"]["column_names"] == [
        "consultation_split_execution_id"
    ]
    completed_usage_index = usage_indexes["uq_provider_usage_events_split_execution_completed"]
    assert completed_usage_index["unique"] is True
    assert "event_type = 'completed'" in completed_usage_index["dialect_options"]["postgresql_where"]

    command.downgrade(alembic_config(), "h7i8j9k0l1m2")
    downgraded = inspect(engine)
    assert not split_tables & set(downgraded.get_table_names())
    assert not {"consultation_split_batch_topic_id", "consultation_split_topic_uuid"} & {
        column["name"] for column in downgraded.get_columns("generated_documents")
    }
    assert "consultation_split_execution_id" not in {
        column["name"] for column in downgraded.get_columns("provider_attempts")
    }
    assert "consultation_split_execution_id" not in {
        column["name"] for column in downgraded.get_columns("provider_usage_events")
    }
    with engine.connect() as connection:
        remaining_enums = connection.execute(
            text(
                "SELECT typname FROM pg_type WHERE typname IN "
                "('consultationsplitanalysisstatus', 'consultationsplitdraftstatus', "
                "'consultationsplitintentstatus', "
                "'consultationsplittopicdisposition', 'consultationsplitbatchstatus', "
                "'consultationsplittopicoutcomestatus', 'consultationsplitexecutionkind', "
                "'consultationsplitexecutionstatus')"
            )
        ).scalars().all()
        shared_enum_labels = {
            enum_name: connection.execute(
                text(
                    "SELECT enumlabel FROM pg_enum JOIN pg_type ON pg_enum.enumtypid = pg_type.oid "
                    "WHERE pg_type.typname = :enum_name ORDER BY enumsortorder"
                ),
                {"enum_name": enum_name},
            ).scalars().all()
            for enum_name in (
                "attemptkind",
                "taskdispatchkind",
                "taskdispatchsourcekind",
                "providerfeaturetype",
            )
        }
    assert remaining_enums == []
    # j9k0l1m2n3o4 appends these shared PostgreSQL enum labels in an
    # autocommit block.  Its downgrade removes the Slice 3 columns and the
    # Slice 2 tables, but PostgreSQL cannot safely remove enum values.
    assert shared_enum_labels == {
        "attemptkind": [
            "llm_generation", "llm_hallucination_check", "stt_conversation",
            "stt_post_consultation_dictation", "stt_prompt_context", "stt_provider_test",
            "llm_template_suggestion", "consultation_split_analysis",
            "consultation_split_generation", "consultation_split_verification",
            "stt_deepgram_live_stream",
        ],
        "taskdispatchkind": [
            "generation", "ingestion", "template_suggestion", "consultation_split_analysis",
            "consultation_split_generation", "consultation_split_verification", "consultation_split_intent",
        ],
        "taskdispatchsourcekind": [
            "generated_document", "transcript_ingestion_job", "template_suggestion_job",
            "consultation_split_execution", "consultation_split_intent",
        ],
        "providerfeaturetype": [
            "llm_generation", "consultation_split_analysis", "consultation_split_generation",
            "consultation_split_verification",
        ],
    }


@pytest.mark.migration
def test_split_intent_bypass_document_link_round_trips_from_prior_intent_revision():
    """Keep pre-link intents intact while the narrow link migration reverses."""
    reset_public_schema()
    command.upgrade(alembic_config(), "m2n3o4p5q6r7")

    with engine.begin() as connection:
        connection.execute(text("""
            INSERT INTO teams (id, name, name_key, status, default_retention_days, created_at, updated_at)
            VALUES ('00000000-0000-0000-0000-000000009101', 'Intent roundtrip team',
                    'intent roundtrip team', 'active', 30, NOW(), NOW())
        """))
        connection.execute(text("""
            INSERT INTO users (
                id, full_name, email, password_hash, team_id, team_role, is_system_admin, status,
                must_change_password, onboarding_state, mfa_required, mfa_enabled, created_at, updated_at
            ) VALUES (
                '00000000-0000-0000-0000-000000009102', 'Intent roundtrip owner',
                'intent-roundtrip@example.com', 'hash', '00000000-0000-0000-0000-000000009101',
                'user', false, 'active', false, 'complete', true, false, NOW(), NOW()
            )
        """))
        connection.execute(text("""
            INSERT INTO transcripts (
                id, owner_user_id, team_id, title, ingestion_mode, status, next_live_chunk_sequence_no_applied,
                retention_days_applied, retention_expires_at, created_at
            ) VALUES (
                '00000000-0000-0000-0000-000000009103', '00000000-0000-0000-0000-000000009102',
                '00000000-0000-0000-0000-000000009101', 'Intent roundtrip transcript', 'whole_file',
                'ready', 1, 30, NOW() + INTERVAL '30 days', NOW()
            )
        """))
        connection.execute(text("""
            INSERT INTO consultation_split_intents (
                id, owner_user_id, team_id, transcript_id, analysis_id, client_idempotency_key,
                generation_snapshot_encrypted, status, retention_expires_at, created_at, updated_at
            ) VALUES (
                '00000000-0000-0000-0000-000000009104', '00000000-0000-0000-0000-000000009102',
                '00000000-0000-0000-0000-000000009101', '00000000-0000-0000-0000-000000009103', NULL,
                '00000000-0000-0000-0000-000000009105', 'legacy ciphertext', 'analysis_pending',
                NOW() + INTERVAL '30 days', NOW(), NOW()
            )
        """))

    command.upgrade(alembic_config(), "n3o4p5q6r7s")
    upgraded = inspect(engine)
    upgraded_columns = {column["name"]: column for column in upgraded.get_columns("consultation_split_intents")}
    upgraded_fks = {item["name"]: item for item in upgraded.get_foreign_keys("consultation_split_intents")}
    upgraded_uniques = {item["name"]: item for item in upgraded.get_unique_constraints("consultation_split_intents")}
    assert upgraded_columns["generated_document_id"]["nullable"] is True
    upgraded_fk = upgraded_fks["fk_consultation_split_intents_generated_document"]
    assert upgraded_fk["constrained_columns"] == ["generated_document_id"]
    assert upgraded_fk["referred_table"] == "generated_documents"
    assert upgraded_fk["referred_columns"] == ["id"]
    assert upgraded_fk.get("options", {}).get("ondelete") == "SET NULL"
    assert upgraded_uniques["uq_consultation_split_intents_generated_document"]["column_names"] == [
        "generated_document_id"
    ]
    with engine.connect() as connection:
        legacy_row = connection.execute(text("""
            SELECT id::text, status, generated_document_id
            FROM consultation_split_intents
            WHERE id = '00000000-0000-0000-0000-000000009104'
        """)).one()
    assert legacy_row == ("00000000-0000-0000-0000-000000009104", "analysis_pending", None)

    # The confirmation migration is additive over the completed intent-link
    # revision. Existing batches stay unlinked; new batches may link one intent.
    command.upgrade(alembic_config(), "o4p5q6r7s8t")
    confirmed = inspect(engine)
    batch_columns = {column["name"]: column for column in confirmed.get_columns("consultation_split_batches")}
    batch_fks = {item["name"]: item for item in confirmed.get_foreign_keys("consultation_split_batches")}
    batch_uniques = {item["name"]: item for item in confirmed.get_unique_constraints("consultation_split_batches")}
    assert batch_columns["intent_id"]["nullable"] is True
    assert batch_fks["fk_consultation_split_batches_intent"]["constrained_columns"] == ["intent_id"]
    assert batch_fks["fk_consultation_split_batches_intent"]["referred_table"] == "consultation_split_intents"
    assert batch_fks["fk_consultation_split_batches_intent"].get("options", {}).get("ondelete") == "RESTRICT"
    assert batch_uniques["uq_consultation_split_batches_intent"]["column_names"] == ["intent_id"]
    with engine.connect() as connection:
        intent_status_labels = connection.execute(text("""
            SELECT enumlabel
            FROM pg_enum JOIN pg_type ON pg_enum.enumtypid = pg_type.oid
            WHERE pg_type.typname = 'consultationsplitintentstatus'
            ORDER BY enumsortorder
        """)).scalars().all()
    assert intent_status_labels == ["analysis_pending", "bypassed", "confirmed"]


@pytest.mark.migration
def test_split_validated_outcome_migration_round_trips_link_schema_and_keeps_enum_label():
    """The accepted-execution link reverses cleanly; PostgreSQL enum labels do not."""
    reset_public_schema()
    command.upgrade(alembic_config(), "o4p5q6r7s8t")

    command.upgrade(alembic_config(), "p5q6r7s8t9u")
    upgraded = inspect(engine)
    columns = {column["name"]: column for column in upgraded.get_columns("consultation_split_topic_outcomes")}
    foreign_keys = {item["name"]: item for item in upgraded.get_foreign_keys("consultation_split_topic_outcomes")}
    indexes = {item["name"]: item for item in upgraded.get_indexes("consultation_split_topic_outcomes")}
    assert columns["accepted_execution_id"]["nullable"] is True
    accepted_execution_fk = foreign_keys["fk_consultation_split_topic_outcomes_accepted_execution"]
    assert accepted_execution_fk["constrained_columns"] == ["accepted_execution_id"]
    assert accepted_execution_fk["referred_table"] == "consultation_split_executions"
    assert accepted_execution_fk["referred_columns"] == ["id"]
    assert accepted_execution_fk.get("options", {}).get("ondelete") == "SET NULL"
    assert indexes["ix_consultation_split_topic_outcomes_accepted_execution"]["column_names"] == ["accepted_execution_id"]

    with engine.connect() as connection:
        labels_after_upgrade = connection.execute(text("""
            SELECT enumlabel
            FROM pg_enum JOIN pg_type ON pg_enum.enumtypid = pg_type.oid
            WHERE pg_type.typname = 'consultationsplittopicoutcomestatus'
            ORDER BY enumsortorder
        """)).scalars().all()
    assert labels_after_upgrade == ["pending", "ready", "failed", "validated"]

    command.downgrade(alembic_config(), "o4p5q6r7s8t")
    downgraded = inspect(engine)
    assert "accepted_execution_id" not in {
        column["name"] for column in downgraded.get_columns("consultation_split_topic_outcomes")
    }
    assert "fk_consultation_split_topic_outcomes_accepted_execution" not in {
        item["name"] for item in downgraded.get_foreign_keys("consultation_split_topic_outcomes")
    }
    assert "ix_consultation_split_topic_outcomes_accepted_execution" not in {
        item["name"] for item in downgraded.get_indexes("consultation_split_topic_outcomes")
    }
    with engine.connect() as connection:
        labels_after_downgrade = connection.execute(text("""
            SELECT enumlabel
            FROM pg_enum JOIN pg_type ON pg_enum.enumtypid = pg_type.oid
            WHERE pg_type.typname = 'consultationsplittopicoutcomestatus'
            ORDER BY enumsortorder
        """)).scalars().all()
    assert labels_after_downgrade == labels_after_upgrade


@pytest.mark.migration
def test_split_bundle_verification_migration_round_trips_state_and_ciphertext_slot():
    """Phase 9 is additive and removes every new column on downgrade."""
    reset_public_schema()
    command.upgrade(alembic_config(), "p5q6r7s8t9u")
    command.upgrade(alembic_config(), "q6r7s8t9u0v1")
    upgraded = inspect(engine)
    batches = {column["name"]: column for column in upgraded.get_columns("consultation_split_batches")}
    outcomes = {column["name"]: column for column in upgraded.get_columns("consultation_split_topic_outcomes")}
    assert {"verification_status", "verification_reason", "verification_completed_at", "verification_correction_count"} <= set(batches)
    assert batches["verification_status"]["nullable"] is False
    assert outcomes["verified_output_encrypted"]["nullable"] is True
    with engine.connect() as connection:
        labels = connection.execute(text("""
            SELECT enumlabel FROM pg_enum JOIN pg_type ON pg_enum.enumtypid = pg_type.oid
            WHERE pg_type.typname = 'consultationsplitverificationstatus' ORDER BY enumsortorder
        """)).scalars().all()
    assert labels == ["pending", "verifying", "verified", "unchecked"]

    command.downgrade(alembic_config(), "p5q6r7s8t9u")
    downgraded = inspect(engine)
    assert not {"verification_status", "verification_reason", "verification_completed_at", "verification_correction_count"} & {
        column["name"] for column in downgraded.get_columns("consultation_split_batches")
    }
    assert "verified_output_encrypted" not in {
        column["name"] for column in downgraded.get_columns("consultation_split_topic_outcomes")
    }


@pytest.mark.migration
def test_split_bundle_verification_upgrade_recovers_exact_preexisting_autocommit_enum():
    """An interrupted q6 run leaves its committed enum while Alembic stays at p5."""
    reset_public_schema()
    command.upgrade(alembic_config(), "p5q6r7s8t9u")
    with engine.begin() as connection:
        connection.execute(text("""
            CREATE TYPE consultationsplitverificationstatus AS ENUM (
                'pending', 'verifying', 'verified', 'unchecked'
            )
        """))

    command.upgrade(alembic_config(), "head")

    upgraded = inspect(engine)
    batches = {column["name"] for column in upgraded.get_columns("consultation_split_batches")}
    assert {
        "verification_status",
        "verification_reason",
        "verification_completed_at",
        "verification_correction_count",
        "materialization_transcript_version_id",
    } <= batches
    with engine.connect() as connection:
        labels = connection.execute(text("""
            SELECT enumlabel
            FROM pg_enum JOIN pg_type ON pg_enum.enumtypid = pg_type.oid
            WHERE pg_type.typname = 'consultationsplitverificationstatus'
            ORDER BY enumsortorder
        """)).scalars().all()
    assert labels == ["pending", "verifying", "verified", "unchecked"]


@pytest.mark.migration
def test_split_bundle_verification_upgrade_rejects_incompatible_preexisting_enum():
    """Recovery must not treat a same-named but incompatible type as q6 state."""
    reset_public_schema()
    command.upgrade(alembic_config(), "p5q6r7s8t9u")
    with engine.begin() as connection:
        connection.execute(text("""
            CREATE TYPE consultationsplitverificationstatus AS ENUM (
                'pending', 'verified'
            )
        """))

    with pytest.raises(Exception, match="consultationsplitverificationstatus has incompatible labels"):
        command.upgrade(alembic_config(), "q6r7s8t9u0v1")
    assert "verification_status" not in {
        column["name"] for column in inspect(engine).get_columns("consultation_split_batches")
    }


@pytest.mark.migration
def test_split_batch_materialization_version_migration_round_trips_nullable_lineage_link():
    """New batches can bind a version while historical rows remain nullable."""
    reset_public_schema()
    command.upgrade(alembic_config(), "q6r7s8t9u0v1")
    assert "materialization_transcript_version_id" not in {
        column["name"] for column in inspect(engine).get_columns("consultation_split_batches")
    }

    command.upgrade(alembic_config(), "r1s2t3u4v5w6")
    upgraded = inspect(engine)
    columns = {column["name"]: column for column in upgraded.get_columns("consultation_split_batches")}
    foreign_keys = {item["name"]: item for item in upgraded.get_foreign_keys("consultation_split_batches")}
    assert columns["materialization_transcript_version_id"]["nullable"] is True
    foreign_key = foreign_keys["fk_split_batches_materialization_version"]
    assert foreign_key["constrained_columns"] == ["materialization_transcript_version_id"]
    assert foreign_key["referred_table"] == "transcript_versions"
    assert foreign_key["referred_columns"] == ["id"]
    assert foreign_key.get("options", {}).get("ondelete") == "CASCADE"

    command.upgrade(alembic_config(), "head")
    head_foreign_keys = {
        item["name"]: item for item in inspect(engine).get_foreign_keys("consultation_split_batches")
    }
    assert head_foreign_keys["fk_split_batches_materialization_version"].get("options", {}).get("ondelete") == "SET NULL"

    command.downgrade(alembic_config(), "q6r7s8t9u0v1")
    downgraded = inspect(engine)
    assert "materialization_transcript_version_id" not in {
        column["name"] for column in downgraded.get_columns("consultation_split_batches")
    }


@pytest.mark.migration
def test_problem_plan_revision_repair_migration_round_trips_and_keeps_fk_names():
    reset_public_schema()
    config = alembic_config()
    command.upgrade(config, "m7n8o9p0q1r2")
    command.upgrade(config, "head")

    inspector = inspect(engine)
    plan_fks = {item["name"]: item for item in inspector.get_foreign_keys("consultation_problem_plans")}
    expected_plan_fks = {
        "fk_consultation_problem_plans_owner_user": ["owner_user_id"],
        "fk_consultation_problem_plans_team": ["team_id"],
        "fk_consultation_problem_plans_transcript": ["transcript_id"],
    }
    for name, columns in expected_plan_fks.items():
        assert plan_fks[name]["constrained_columns"] == columns

    from app.models import Base

    metadata_plan_fks = {
        constraint.name: [column.name for column in constraint.columns]
        for constraint in Base.metadata.tables["consultation_problem_plans"].foreign_key_constraints
    }
    assert {name: metadata_plan_fks[name] for name in expected_plan_fks} == expected_plan_fks
    for table_name in ("consultation_split_drafts", "consultation_split_draft_topics"):
        metadata_names = {
            constraint.name
            for constraint in Base.metadata.tables[table_name].foreign_key_constraints
        }
        assert not set(expected_plan_fks) & metadata_names

    command.downgrade(config, "m7n8o9p0q1r2")
    command.upgrade(config, "head")
    assert "ck_consultation_split_intents_plan_revision" in {
        item["name"] for item in inspect(engine).get_check_constraints("consultation_split_intents")
    }


@pytest.mark.migration
def test_problem_plan_revision_constraints_reject_unknown_and_invalid_lineage():
    reset_public_schema()
    command.upgrade(alembic_config(), "head")

    with engine.begin() as connection:
        ids = _seed_problem_plan_owner(connection)
        _insert_problem_plan(connection, ids)

        intent_insert = """
            INSERT INTO consultation_split_intents (
                id, owner_user_id, team_id, transcript_id, problem_plan_id,
                problem_plan_revision, intent_kind, client_idempotency_key, manual_review_requested,
                generation_snapshot_encrypted, status, retention_expires_at, created_at, updated_at
            ) VALUES (
                :id, :owner_id, :team_id, :transcript_id, :plan_id,
                :revision, :kind, :key, true, 'synthetic encrypted snapshot', 'analysis_pending',
                NOW() + INTERVAL '30 days', NOW(), NOW()
            )
        """

        def try_intent(key: int, kind: str, revision: int | None, *, valid: bool) -> None:
            params = {
                "id": f"00000000-0000-0000-0000-{key:012d}",
                "owner_id": ids["owner"], "team_id": ids["team"],
                "transcript_id": ids["transcript"], "plan_id": ids["plan"],
                "revision": revision, "kind": kind,
                "key": f"00000000-0000-0000-0001-{key:012d}",
            }
            if valid:
                connection.execute(text(intent_insert), params)
            else:
                _assert_integrity_error(
                    connection, intent_insert, params,
                    expected_constraint="ck_consultation_split_intents_plan_revision",
                )

        try_intent(9205, "problem_suggestion", None, valid=False)
        try_intent(9206, "problem_suggestion", -1, valid=False)
        try_intent(9207, "problem_plan_create", None, valid=False)
        try_intent(9208, "problem_plan_create", 0, valid=False)
        try_intent(9209, "problem_suggestion", 0, valid=True)
        try_intent(9210, "problem_plan_create", 1, valid=True)
        # ON DELETE SET NULL may clear plan_id while retaining the historical revision.
        try_intent(9211, "problem_suggestion", 0, valid=True)
        connection.execute(text("""
            UPDATE consultation_split_intents SET problem_plan_id = NULL
            WHERE id = '00000000-0000-0000-0000-000000009211'
        """))

        batch_insert = """
            INSERT INTO consultation_split_batches (
                id, owner_user_id, team_id, transcript_id, analysis_id,
                problem_plan_id, problem_plan_revision, source_fingerprint,
                confirmed_plan_encrypted, clinical_snapshot_encrypted, source_snapshot_encrypted,
                template_snapshot_encrypted, pii_snapshot_encrypted, provider_snapshot_encrypted,
                note_options_snapshot_encrypted, status, verification_status,
                retention_expires_at, created_at, updated_at
            ) VALUES (
                :id, :owner_id, :team_id, :transcript_id, NULL,
                :plan_id, :revision, :fingerprint, 'synthetic', 'synthetic', 'synthetic',
                'synthetic', 'synthetic', 'synthetic', 'synthetic', 'generation_queued', 'pending',
                NOW() + INTERVAL '30 days', NOW(), NOW()
            )
        """

        def try_batch(key: int, revision: int | None, *, valid: bool) -> None:
            params = {
                "id": f"00000000-0000-0000-0002-{key:012d}",
                "owner_id": ids["owner"], "team_id": ids["team"],
                "transcript_id": ids["transcript"], "plan_id": ids["plan"],
                "revision": revision, "fingerprint": f"{key:064x}",
            }
            if valid:
                connection.execute(text(batch_insert), params)
            else:
                _assert_integrity_error(
                    connection, batch_insert, params,
                    expected_constraint="ck_consultation_split_batches_plan_revision",
                )

        try_batch(9212, None, valid=False)
        try_batch(9213, 0, valid=False)
        try_batch(9214, -1, valid=False)
        try_batch(9215, 1, valid=True)


@pytest.mark.migration
def test_problem_plan_revision_repair_fails_closed_on_preexisting_unknown_revision():
    reset_public_schema()
    config = alembic_config()
    command.upgrade(config, "m7n8o9p0q1r2")
    with engine.begin() as connection:
        ids = _seed_problem_plan_owner(connection)
        _insert_problem_plan(connection, ids)
        connection.execute(text("""
            INSERT INTO consultation_split_intents (
                id, owner_user_id, team_id, transcript_id, problem_plan_id,
            problem_plan_revision, intent_kind, client_idempotency_key,
                manual_review_requested, generation_snapshot_encrypted, status, retention_expires_at, created_at, updated_at
            ) VALUES (
                '00000000-0000-0000-0000-000000009216', :owner_id, :team_id, :transcript_id,
                :plan_id, NULL, 'problem_suggestion', '00000000-0000-0000-0001-000000009216', true,
                'synthetic encrypted snapshot', 'analysis_pending', NOW() + INTERVAL '30 days', NOW(), NOW()
            )
        """), {
            "owner_id": ids["owner"], "team_id": ids["team"],
            "transcript_id": ids["transcript"], "plan_id": ids["plan"],
        })

    with pytest.raises(Exception, match="ck_consultation_split_intents_plan_revision"):
        command.upgrade(config, "head")

    with engine.connect() as connection:
        current_revision = connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
        old_check = next(
            item["sqltext"]
            for item in inspect(connection).get_check_constraints("consultation_split_intents")
            if item["name"] == "ck_consultation_split_intents_plan_revision"
        )
    assert current_revision == "m7n8o9p0q1r2"
    assert "IS NOT NULL" not in old_check

    with engine.begin() as connection:
        connection.execute(text("""
            DELETE FROM consultation_split_intents
            WHERE id = '00000000-0000-0000-0000-000000009216'
        """))
    command.upgrade(config, "head")
    repaired_check = next(
        item["sqltext"]
        for item in inspect(engine).get_check_constraints("consultation_split_intents")
        if item["name"] == "ck_consultation_split_intents_plan_revision"
    )
    assert "IS NOT NULL" in repaired_check


@pytest.mark.migration
def test_deployed_draft_revision_upgrades_with_only_transfer_schema():
    reset_public_schema()
    config = alembic_config()
    deployed = "82bad342a6e1"
    transfer = "17a8b9c0d1e2"
    transfer_merge = "dc6a41fe32b7"
    scripts = ScriptDirectory.from_config(config)
    assert scripts.get_revision(transfer_merge).down_revision == (transfer, deployed)
    assert scripts.get_revision(transfer).down_revision == "05e6f7a8b9c0"
    assert scripts.get_revision(deployed).down_revision == "7ca9e231d4b0"
    assert scripts.get_revision("7ca9e231d4b0").down_revision == "06f7a8b9c0d1"

    command.upgrade(config, deployed)
    production_tables = current_tables()
    with engine.begin() as connection:
        assert connection.scalar(text("SELECT version_num FROM alembic_version")) == deployed
        ids = _seed_problem_plan_owner(connection)
        data = {
            "id": ids["transcript"],
            "start": "00000000-0000-0000-0000-000000009205",
            "last": "00000000-0000-0000-0000-000000009206",
            "version": "00000000-0000-0000-0000-000000009207",
            "digest": "a" * 64,
        }
        connection.execute(text("""
            UPDATE transcripts SET current_draft_has_content = true, source_revision = 7,
                draft_start_operation_id = :start, draft_last_operation_id = :last,
                draft_last_ack_encrypted = 'synthetic-ack', current_draft_text_encrypted = 'synthetic-draft'
            WHERE id = :id
        """), data)
        connection.execute(text("""
            INSERT INTO transcript_versions
                (id, transcript_id, version_no, text_encrypted, has_content, content_digest, created_at)
            VALUES (:version, :id, 1, 'synthetic-version', true, :digest, NOW())
        """), data)

    draft = text("""
        SELECT current_draft_has_content, source_revision, draft_start_operation_id::text,
            draft_last_operation_id::text, draft_last_ack_encrypted, current_draft_text_encrypted
        FROM transcripts WHERE id = :id
    """)
    version = text("""
        SELECT text_encrypted, has_content, content_digest
        FROM transcript_versions WHERE id = :version
    """)
    command.upgrade(config, transfer_merge)
    assert current_tables() - production_tables == {
        "team_transfer_requests", "consultation_former_teams", "capture_activity_leases",
    }
    with engine.begin() as connection:
        assert connection.scalars(text("SELECT version_num FROM alembic_version")).all() == [transfer_merge]
        assert connection.execute(draft, data).one() == (
            True, 7, data["start"], data["last"], "synthetic-ack", "synthetic-draft",
        )
        assert connection.execute(version, data).one() == ("synthetic-version", True, data["digest"])
        assert connection.execute(
            text("SELECT last_team_transfer_at FROM transcripts WHERE id = :id"), data,
        ).one() == (None,)
    inspector = inspect(engine)
    constraints = {item["name"]: item["column_names"] for item in inspector.get_unique_constraints("transcripts")}
    assert constraints["uq_transcripts_owner_draft_start"] == ["owner_user_id", "draft_start_operation_id"]
    indexes = {item["name"]: item["column_names"] for item in inspector.get_indexes("transcript_versions")}
    assert indexes["ix_transcript_versions_transcript_content_digest"] == [
        "transcript_id", "content_digest", "version_no",
    ]
    suggestion_indexes = {item["name"]: item for item in inspector.get_indexes("template_suggestion_jobs")}
    assert suggestion_indexes["ix_template_suggestion_jobs_transcript"]["unique"] is False
    assert "uq_template_suggestion_jobs_transcript" not in suggestion_indexes


@pytest.mark.migration
def test_clinician_team_transfer_migration_protects_retained_history():
    reset_public_schema()
    config = alembic_config()
    previous = "05e6f7a8b9c0"
    command.upgrade(config, previous)
    with engine.begin() as connection:
        ids = _seed_problem_plan_owner(connection)
    command.upgrade(config, "17a8b9c0d1e2")
    assert {"team_transfer_requests", "consultation_former_teams", "capture_activity_leases"} <= current_tables()
    source = {"id": ids["transcript"]}
    with engine.begin() as connection:
        assert connection.scalar(text("SELECT last_team_transfer_at FROM transcripts WHERE id = :id"), source) is None
        connection.execute(text("UPDATE transcripts SET last_team_transfer_at = NOW() WHERE id = :id"), source)
    with pytest.raises(RuntimeError, match="dependent data exists: transferred_transcripts"):
        command.downgrade(config, previous)
    with engine.begin() as connection:
        connection.execute(text("DELETE FROM transcripts WHERE id = :id"), source)
    command.downgrade(config, previous)
    assert "team_transfer_requests" not in current_tables()
    command.upgrade(config, "head")
    assert "team_transfer_requests" in current_tables()


@pytest.mark.migration
def test_living_problem_plan_downgrade_guard_and_reupgrade():
    reset_public_schema()
    config = alembic_config()
    command.upgrade(config, "head")
    with engine.begin() as connection:
        ids = _seed_problem_plan_owner(connection)
        _insert_problem_plan(connection, ids)
        connection.execute(text("""
            INSERT INTO consultation_split_intents (
                id, owner_user_id, team_id, transcript_id, problem_plan_id,
                problem_plan_revision, intent_kind, client_idempotency_key,
                manual_review_requested, generation_snapshot_encrypted, status,
                retention_expires_at, created_at, updated_at
            ) VALUES (
                '00000000-0000-0000-0000-000000009222', :owner_id, :team_id, :transcript_id,
                :plan_id, 0, 'problem_suggestion', '00000000-0000-0000-0001-000000009222',
                true, 'synthetic encrypted snapshot', 'analysis_pending', NOW() + INTERVAL '30 days', NOW(), NOW()
            )
        """), {
            "owner_id": ids["owner"], "team_id": ids["team"],
            "transcript_id": ids["transcript"], "plan_id": ids["plan"],
        })
        connection.execute(text("""
            INSERT INTO consultation_split_intents (
                id, owner_user_id, team_id, transcript_id, problem_plan_id,
                problem_plan_revision, intent_kind, client_idempotency_key,
                manual_review_requested, generation_snapshot_encrypted, status,
                retention_expires_at, created_at, updated_at
            ) VALUES (
                '00000000-0000-0000-0000-000000009223', :owner_id, :team_id, :transcript_id,
                NULL, NULL, 'legacy_generate', '00000000-0000-0000-0001-000000009223',
                false, 'synthetic encrypted snapshot', 'analysis_pending', NOW() + INTERVAL '30 days', NOW(), NOW()
            )
        """), {
            "owner_id": ids["owner"], "team_id": ids["team"],
            "transcript_id": ids["transcript"],
        })

    # The repair revision can downgrade its constraints with persisted data,
    # but the original feature migration must retain its destructive-data guard.
    command.downgrade(config, "m7n8o9p0q1r2")
    with pytest.raises(Exception, match="cannot downgrade while living plans"):
        command.downgrade(config, "k3l4m5n6o7p8")

    with engine.begin() as connection:
        connection.execute(text("DELETE FROM consultation_problem_plans WHERE id = :id"), {"id": "00000000-0000-0000-0000-000000009204"})
        retained_plan_intent = connection.execute(text("""
            SELECT problem_plan_id, problem_plan_revision, intent_kind
            FROM consultation_split_intents
            WHERE id = '00000000-0000-0000-0000-000000009222'
        """)).one()
    assert retained_plan_intent == (None, 0, "problem_suggestion")
    with pytest.raises(Exception, match="cannot downgrade while living plans, plan-backed batches, or plan intents exist"):
        command.downgrade(config, "k3l4m5n6o7p8")

    with engine.begin() as connection:
        connection.execute(text("DELETE FROM consultation_split_intents WHERE id = :id"), {"id": "00000000-0000-0000-0000-000000009222"})
    command.downgrade(config, "k3l4m5n6o7p8")
    assert "consultation_problem_plans" not in current_tables()
    command.upgrade(config, "head")
    assert "consultation_problem_plans" in current_tables()
    with engine.connect() as connection:
        assert connection.execute(text("""
            SELECT intent_kind FROM consultation_split_intents
            WHERE id = '00000000-0000-0000-0000-000000009223'
        """)).scalar_one() == "legacy_generate"


@pytest.mark.migration
def test_deepgram_stream_schema_upgrades_after_current_head_with_durable_claim_constraints():
    reset_public_schema()
    command.upgrade(alembic_config(), "head")

    inspector = inspect(engine)
    assert {
        "transcript_stream_sessions", "transcript_stream_windows", "transcript_stream_deliveries",
    } <= set(inspector.get_table_names())
    session_columns = {column["name"] for column in inspector.get_columns("transcript_stream_sessions")}
    assert {
        "transcript_id", "owner_user_id", "purpose", "selection_snapshot_json", "connection_fence",
        "lease_expires_at", "next_source_sample_offset", "authorized_sample_count", "failure_code",
    } <= session_columns
    delivery_columns = {column["name"] for column in inspector.get_columns("transcript_stream_deliveries")}
    assert {
        "session_id", "source_sample_offset", "sample_count", "pcm_digest", "provider_attempt_id",
    } <= delivery_columns
    unique_delivery_keys = {
        tuple(constraint["column_names"])
        for constraint in inspector.get_unique_constraints("transcript_stream_deliveries")
    }
    assert ("session_id", "source_sample_offset") in unique_delivery_keys
    assert any(
        fk["referred_table"] == "transcripts" and fk.get("options", {}).get("ondelete") == "CASCADE"
        for fk in inspector.get_foreign_keys("transcript_stream_sessions")
    )


@pytest.mark.migration
def test_structured_transcript_migration_adds_capture_snapshot_and_encrypted_turn_columns_then_downgrades():
    reset_public_schema()
    config = alembic_config()
    command.upgrade(config, "head")
    inspector = inspect(engine)
    assert "transcript_capture_settings" in set(inspector.get_table_names())
    capture_columns = {column["name"] for column in inspector.get_columns("transcript_capture_settings")}
    assert {
        "transcript_id", "owner_user_id", "stt_config_id", "stt_contract_fingerprint", "stt_diarisation_enabled",
        "stt_diarization_batch_enabled", "stt_diarization_field_name",
        "stt_diarization_on_value", "stt_diarization_off_value",
    } <= capture_columns
    assert any(
        fk["referred_table"] == "transcripts" and fk.get("options", {}).get("ondelete") == "CASCADE"
        for fk in inspector.get_foreign_keys("transcript_capture_settings")
    )
    job_columns = {column["name"] for column in inspector.get_columns("transcript_ingestion_jobs")}
    assert {"capture_settings_id", "stt_diarisation_enabled", "result_turns_encrypted"} <= job_columns
    version_columns = {column["name"] for column in inspector.get_columns("transcript_versions")}
    assert {"structured_turns_encrypted", "structured_turns_schema_version"} <= version_columns
    suggestion_columns = {column["name"] for column in inspector.get_columns("template_suggestion_jobs")}
    assert "excerpt_turns_snapshot_encrypted" in suggestion_columns

    command.downgrade(config, "d4e5f6a7b8ca")
    downgraded = inspect(engine)
    assert "transcript_capture_settings" not in set(downgraded.get_table_names())
    assert "capture_settings_id" not in {column["name"] for column in downgraded.get_columns("transcript_ingestion_jobs")}
    assert "structured_turns_encrypted" not in {column["name"] for column in downgraded.get_columns("transcript_versions")}


@pytest.mark.migration
def test_first_run_example_migration_only_marks_provably_unused_legacy_users():
    reset_public_schema()
    config = alembic_config()
    command.upgrade(config, "d3e4f5a6b7c8")
    team_id = "00000000-0000-0000-0000-000000000901"
    user_ids = [f"00000000-0000-0000-0000-00000000090{i}" for i in range(1, 6)]
    now = "2026-01-01T00:00:00Z"
    with engine.begin() as connection:
        connection.execute(text(
            "INSERT INTO teams (id, name, name_key, status, default_retention_days, created_at, updated_at) "
            "VALUES (:id, 'Example migration team', 'example migration team', 'active', 30, :now, :now)"
        ), {"id": team_id, "now": now})
        for index, user_id in enumerate(user_ids, start=1):
            connection.execute(text(
                "INSERT INTO users (id, email, password_hash, team_id, team_role, is_system_admin, status, "
                "must_change_password, onboarding_state, mfa_required, mfa_enabled, created_at, updated_at, last_login_at) "
                "VALUES (:id, :email, 'test-hash', :team_id, CASE WHEN :is_admin THEN NULL::teamrole ELSE 'user'::teamrole END, :is_admin, 'active', "
                "FALSE, 'complete', FALSE, TRUE, :now, :now, :last_login)"
            ), {
                "id": user_id,
                "email": f"legacy-{index}@example.test",
                "team_id": None if index == 5 else team_id,
                "is_admin": index == 5,
                "now": now,
                "last_login": now if index == 2 else None,
            })
        connection.execute(text(
            "INSERT INTO security_audit_events (id, action, actor_user_id, team_id, details_json, created_at) "
            "VALUES ('00000000-0000-0000-0000-000000000991', 'transcript_root_deleted', :actor, :team, '{}'::json, :now)"
        ), {"actor": user_ids[2], "team": team_id, "now": now})
        connection.execute(text(
            "INSERT INTO transcripts (id, owner_user_id, team_id, status, ingestion_mode, multiple_problems, "
            "next_live_chunk_sequence_no_applied, retention_days_applied, retention_expires_at, created_at) "
            "VALUES ('00000000-0000-0000-0000-000000000992', :owner, :team, 'ready', 'whole_file', FALSE, 1, 30, :expired, :now)"
        ), {"owner": user_ids[3], "team": team_id, "expired": "2020-01-01T00:00:00Z", "now": now})

    command.upgrade(config, "head")
    with engine.connect() as connection:
        pending = dict(connection.execute(text(
            "SELECT id::text, example_consultation_pending FROM users"
        )).all())
        assert pending[user_ids[0]] is True
        assert pending[user_ids[1]] is False
        assert pending[user_ids[2]] is False
        assert pending[user_ids[3]] is False
        assert pending[user_ids[4]] is False
        columns = {column["name"] for column in inspect(engine).get_columns("transcripts")}
        assert "is_example" in columns
        assert "uq_transcripts_owner_example" in {index["name"] for index in inspect(engine).get_indexes("transcripts")}

    command.downgrade(config, "d3e4f5a6b7c8")
    assert "example_consultation_pending" not in {column["name"] for column in inspect(engine).get_columns("users")}
    assert "is_example" not in {column["name"] for column in inspect(engine).get_columns("transcripts")}


@pytest.mark.migration
def test_capture_window_migration_preserves_unknown_legacy_meetings_and_guards_downgrade():
    reset_public_schema()
    config = alembic_config()
    command.upgrade(config, "mdt20261212s")
    with engine.begin() as connection:
        ids = _seed_problem_plan_owner(connection)
        connection.execute(text("""
            INSERT INTO mdt_meetings (
                id, transcript_id, name_encrypted, date_encrypted, status, closed_at, created_at, updated_at
            ) VALUES (
                '00000000-0000-0000-0000-000000009206', :transcript_id,
                'synthetic encrypted name', 'synthetic encrypted date', 'open', NULL, NOW(), NOW()
            )
        """), {"transcript_id": ids["transcript"]})

    command.upgrade(config, "mdt20261212t")
    with engine.begin() as connection:
        coverage_version = connection.execute(text("""
            SELECT capture_coverage_version FROM mdt_meetings
            WHERE id = '00000000-0000-0000-0000-000000009206'
        """)).scalar_one()
        assert coverage_version is None
    with engine.begin() as connection:
        connection.execute(text("""
            UPDATE mdt_meetings SET capture_coverage_version = 1
            WHERE id = '00000000-0000-0000-0000-000000009206'
        """))

    with pytest.raises(RuntimeError, match="Refusing to drop populated MDT capture-window evidence"):
        command.downgrade(config, "mdt20261212s")


@pytest.mark.migration
def test_recording_coverage_migration_preserves_legacy_rows_and_guards_each_evidence_kind():
    reset_public_schema()
    config = alembic_config()
    command.upgrade(config, "mdt20261212t")
    with engine.begin() as connection:
        ids = _seed_problem_plan_owner(connection)
        ids.update({
            "meeting": "00000000-0000-0000-0000-000000009206",
            "patient": "00000000-0000-0000-0000-000000009207",
            "source": "00000000-0000-0000-0000-000000009208",
            "snapshot": "00000000-0000-0000-0000-000000009209",
            "receipt": "00000000-0000-0000-0000-000000009210",
            "warning": "00000000-0000-0000-0000-000000009211",
            "evidence": "00000000-0000-0000-0000-000000009212",
            "fingerprint": "a" * 64,
        })
        connection.execute(text("UPDATE transcripts SET is_mdt = true WHERE id = :transcript"), ids)
        connection.execute(text("""
            INSERT INTO mdt_meetings (
                id, transcript_id, name_encrypted, date_encrypted, status, created_at, updated_at
            ) VALUES (
                :meeting, :transcript, 'synthetic encrypted name', 'synthetic encrypted date',
                'open', NOW(), NOW()
            )
        """), ids)
        connection.execute(text("""
            INSERT INTO mdt_patient_agenda_entries (
                id, meeting_id, position, patient_name_encrypted, created_at, updated_at
            ) VALUES (:patient, :meeting, 0, 'synthetic encrypted patient', NOW(), NOW())
        """), ids)
        connection.execute(text("""
            INSERT INTO mdt_sources (
                id, meeting_id, source_kind, label_encrypted, created_at, updated_at
            ) VALUES (:source, :meeting, 'host', 'synthetic encrypted source', NOW(), NOW())
        """), ids)
        connection.execute(text("""
            INSERT INTO mdt_patient_source_snapshots (
                id, transcript_id, meeting_id, patient_id, source_revision,
                source_fingerprint, created_at
            ) VALUES (:snapshot, :transcript, :meeting, :patient, 3, :fingerprint, NOW())
        """), ids)
        connection.execute(text("""
            INSERT INTO mdt_audio_receipts (
                id, meeting_id, source_id, capture_epoch, sequence_no,
                first_sample_offset, sample_count, timeline_sample_rate,
                timing_spans_json, timing_evidence_json, request_fingerprint,
                source_audio_size_bytes, source_audio_duration_seconds, created_at
            ) VALUES (
                :receipt, :meeting, :source, 1, 0, 0, 8000, 16000, '[]'::json,
                '{"status":"unknown"}'::json, :fingerprint, 16000, 0.5, NOW()
            )
        """), ids)
        legacy_snapshot = connection.execute(text("""
            SELECT source_revision, source_fingerprint, created_at
            FROM mdt_patient_source_snapshots WHERE id = :snapshot
        """), ids).one()

    command.upgrade(config, "mdt20261212u")
    inspector = inspect(engine)
    marker = next(column for column in inspector.get_columns("mdt_patient_source_snapshots")
                  if column["name"] == "recording_coverage_version")
    assert marker["nullable"] is True and marker["default"] is None
    warning_uniques = {tuple(item["column_names"])
                       for item in inspector.get_unique_constraints("mdt_patient_coverage_warnings")}
    assert ("snapshot_id", "evidence_id") in warning_uniques
    warning_fks = {item["name"]: item
                   for item in inspector.get_foreign_keys("mdt_patient_coverage_warnings")}
    assert warning_fks["fk_mdt_patient_coverage_warning_snapshot"]["constrained_columns"] == [
        "snapshot_id", "transcript_id", "meeting_id",
    ]
    assert warning_fks["fk_mdt_patient_coverage_warning_source"]["constrained_columns"] == [
        "source_id", "meeting_id",
    ]
    assert all(fk["options"]["ondelete"] == "CASCADE" for fk in warning_fks.values())
    hint_columns = ("coverage_first_earliest_at", "coverage_last_latest_at", "coverage_predecessor_latest_at")
    receipt_columns = {column["name"]: column for column in inspector.get_columns("mdt_audio_receipts")}
    assert all(receipt_columns[column]["nullable"] and receipt_columns[column]["default"] is None
               for column in hint_columns)
    indexes = {index["name"]: index for index in inspector.get_indexes("mdt_audio_receipts")}
    assert indexes["ix_mdt_audio_receipts_window_first_utc"]["column_names"] == [
        "capture_window_id", "coverage_first_earliest_at", "sequence_no",
    ]
    assert "json_array_length" in indexes["ix_mdt_audio_receipts_window_first_utc"]["dialect_options"]["postgresql_where"]
    assert "json_typeof" in indexes["ix_mdt_audio_receipts_window_gap_predecessor_utc"]["dialect_options"]["postgresql_where"]
    assert indexes["ix_mdt_audio_receipts_meeting_untracked_coverage"]["column_names"] == [
        "meeting_id", "created_at",
    ]
    assert "capture_window_id IS NULL" in indexes["ix_mdt_audio_receipts_meeting_untracked_coverage"]["dialect_options"]["postgresql_where"]
    with engine.begin() as connection:
        upgraded = connection.execute(text("""
            SELECT source_revision, source_fingerprint, created_at, recording_coverage_version
            FROM mdt_patient_source_snapshots WHERE id = :snapshot
        """), ids).one()
        assert upgraded[:3] == tuple(legacy_snapshot)
        assert upgraded.recording_coverage_version is None
        assert connection.execute(text("""
            SELECT coverage_first_earliest_at, coverage_last_latest_at, coverage_predecessor_latest_at
            FROM mdt_audio_receipts WHERE id = :receipt
        """), ids).one() == (None, None, None)
        _assert_integrity_error(
            connection,
            "UPDATE mdt_patient_source_snapshots SET recording_coverage_version = 2 WHERE id = :snapshot",
            ids, expected_constraint="ck_mdt_patient_snapshot_coverage_version",
        )

    # Existing unknown rows survive both directions while no new evidence exists.
    command.downgrade(config, "mdt20261212t")
    assert "mdt_patient_coverage_warnings" not in current_tables()
    with engine.connect() as connection:
        assert connection.execute(text("""
            SELECT source_revision, source_fingerprint, created_at
            FROM mdt_patient_source_snapshots WHERE id = :snapshot
        """), ids).one() == legacy_snapshot
    command.upgrade(config, "mdt20261212u")

    with engine.begin() as connection:
        connection.execute(text("""
            UPDATE mdt_patient_source_snapshots SET recording_coverage_version = 1 WHERE id = :snapshot
        """), ids)
    with pytest.raises(RuntimeError, match="Refusing to drop populated MDT recording coverage evidence"):
        command.downgrade(config, "mdt20261212t")
    with engine.begin() as connection:
        assert connection.scalar(text("SELECT version_num FROM alembic_version")) == "mdt20261212u"
        connection.execute(text("""
            UPDATE mdt_patient_source_snapshots SET recording_coverage_version = NULL WHERE id = :snapshot
        """), ids)

    # Each hint is independently durable evidence; a rejection must preserve
    # every new column/index, including when the first populated hint is last.
    for column in hint_columns:
        with engine.begin() as connection:
            connection.execute(text(f"UPDATE mdt_audio_receipts SET {column} = NOW() WHERE id = :receipt"), ids)
        with pytest.raises(RuntimeError, match="Refusing to drop populated MDT"):
            command.downgrade(config, "mdt20261212t")
        assert set(hint_columns) <= {item["name"] for item in inspect(engine).get_columns("mdt_audio_receipts")}
        assert "ix_mdt_audio_receipts_window_first_utc" in {
            item["name"] for item in inspect(engine).get_indexes("mdt_audio_receipts")
        }
        with engine.begin() as connection:
            connection.execute(text(f"UPDATE mdt_audio_receipts SET {column} = NULL WHERE id = :receipt"), ids)

    with engine.begin() as connection:
        connection.execute(text("""
            INSERT INTO mdt_patient_coverage_warnings (
                id, snapshot_id, transcript_id, meeting_id, source_id, evidence_id,
                kind, interval_start, interval_end, confidence, created_at
            ) VALUES (
                :warning, :snapshot, :transcript, :meeting, :source, :evidence,
                'recording_gap', NOW(), NOW() + INTERVAL '1 second', 'certain', NOW()
            )
        """), ids)
    with pytest.raises(RuntimeError, match="Refusing to drop populated MDT recording coverage evidence"):
        command.downgrade(config, "mdt20261212t")
    with engine.begin() as connection:
        assert connection.scalar(text("SELECT count(*) FROM mdt_patient_coverage_warnings")) == 1
        connection.execute(text("DELETE FROM transcripts WHERE id = :transcript"), ids)
        assert connection.scalar(text("SELECT count(*) FROM mdt_patient_coverage_warnings")) == 0
    command.downgrade(config, "mdt20261212t")
    command.upgrade(config, "head")
