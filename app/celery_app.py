import os

from celery import Celery


def _env_flag(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


CELERY_BROKER_URL = os.getenv("CELERY_BROKER_URL", "redis://localhost:6379/2")
CELERY_RESULT_BACKEND = os.getenv("CELERY_RESULT_BACKEND", CELERY_BROKER_URL)

celery_app = Celery(
    "openscribe",
    broker=CELERY_BROKER_URL,
    backend=CELERY_RESULT_BACKEND,
)

celery_app.conf.update(
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
    task_track_started=True,
    worker_prefetch_multiplier=1,
    task_always_eager=_env_flag("CELERY_TASK_ALWAYS_EAGER", default=False),
    task_eager_propagates=True,
    timezone="UTC",
    task_routes={
        "openscribe.process_task_dispatch_outbox": {"queue": "control"},
        "openscribe.process_quota_lifecycle": {"queue": "control"},
        "openscribe.delete_expired_transcripts": {"queue": "control"},
        "openscribe.process_transcript_audio_cleanup_jobs": {"queue": "control"},
        "openscribe.expire_ingestion_source_audio": {"queue": "control"},
        "openscribe.reconcile_telehealth_captures": {"queue": "control"},
        "openscribe.expire_security_audit_events": {"queue": "control"},
        "openscribe.expire_legal_document_versions": {"queue": "control"},
        "openscribe.process_provider_secret_cleanup_jobs": {"queue": "control"},
        "openscribe.process_team_transfers": {"queue": "control"},
        "openscribe.process_generated_document": {"queue": "generation"},
        "openscribe.process_template_suggestion": {"queue": "generation"},
        "openscribe.process_consultation_split_execution": {"queue": "generation"},
        "openscribe.process_consultation_split_intent": {"queue": "generation"},
        "openscribe.process_transcript_ingestion_job": {"queue": "ingestion"},
        "openscribe.reconcile_mdt_generation_intents": {"queue": "generation"},
    },
    beat_schedule={
        "delete-expired-transcripts-every-10-seconds": {
            "task": "openscribe.delete_expired_transcripts",
            "schedule": 10.0,
            "options": {"expires": 10.0},
        },
        "retry-transcript-audio-cleanup-every-10-seconds": {
            "task": "openscribe.process_transcript_audio_cleanup_jobs",
            "schedule": 10.0,
            "options": {"expires": 10.0},
        },
        "expire-ingestion-source-audio-every-10-seconds": {
            "task": "openscribe.expire_ingestion_source_audio",
            "schedule": 10.0,
            "options": {"expires": 10.0},
        },
        "reconcile-telehealth-captures-every-10-seconds": {
            "task": "openscribe.reconcile_telehealth_captures",
            "schedule": 10.0,
            "options": {"expires": 10.0},
        },
        "expire-security-audit-events-every-10-seconds": {
            "task": "openscribe.expire_security_audit_events",
            "schedule": 10.0,
            "options": {"expires": 10.0},
        },
        "expire-legal-document-versions-every-10-seconds": {
            "task": "openscribe.expire_legal_document_versions",
            "schedule": 10.0,
            "options": {"expires": 10.0},
        },
        "retry-provider-secret-cleanup-every-10-seconds": {
            "task": "openscribe.process_provider_secret_cleanup_jobs",
            "schedule": 10.0,
            "options": {"expires": 10.0},
        },
        "process-team-transfers-every-5-seconds": {
            "task": "openscribe.process_team_transfers",
            "schedule": 5.0,
            "options": {"expires": 5.0},
        },
        "publish-task-dispatch-outbox-every-10-seconds": {
            "task": "openscribe.process_task_dispatch_outbox",
            "schedule": 10.0,
            "options": {"expires": 10.0},
        },
        "reconcile-mdt-generation-intents-every-5-seconds": {
            "task": "openscribe.reconcile_mdt_generation_intents",
            "schedule": 5.0,
            "options": {"expires": 5.0},
        },
        "process-quota-lifecycle-every-10-seconds": {
            "task": "openscribe.process_quota_lifecycle",
            "schedule": 10.0,
            "options": {"expires": 10.0},
        },
    },
)

celery_app.autodiscover_tasks(["app"])
