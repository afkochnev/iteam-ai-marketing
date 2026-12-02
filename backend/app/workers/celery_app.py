from app.core.runtime_admission import require_active_runtime

# Ordinary import failure is intentional: Celery signal receiver exceptions
# can be swallowed, and a consumer-ready hook is already too late to prevent
# broker claims. This also covers beat, producers and explicit CLI queue flags.
require_active_runtime()

from celery import Celery  # noqa: E402
from kombu import Queue  # noqa: E402

from app.core.config import settings  # noqa: E402
from app.core.runtime_telemetry import (  # noqa: E402
    AI_EXECUTION_QUEUE,
    AI_ORCHESTRATION_QUEUE,
    LEGACY_AI_QUEUES,
    LEGACY_METRICS_QUEUE,
    MARKETING_EXPERIMENTS_QUEUE,
    PROVIDER_METRICS_QUEUE,
    QUEUES,
)
from app.workers.runtime_heartbeat import register_runtime_heartbeat  # noqa: E402
from app.workers.scheduler_config import build_beat_schedule  # noqa: E402

settings.validate_worker_capabilities()
settings.validate_scheduler_capabilities()
settings.validate_redis_isolation()
celery_app = Celery(
    "iteam_ai_marketing",
    broker=settings.celery_broker_url,
    backend=settings.celery_result_backend_url,
    include=[
        "app.workers.agent_worker",
        "app.workers.creative_generation_tasks",
        "app.workers.knowledge_worker",
        "app.workers.dispatcher_worker",
        "app.workers.recovery_worker",
        "app.workers.telegram_worker",
        "app.workers.vk_worker",
        "app.workers.metrics_worker",
        "app.workers.feedback_worker",
        "app.workers.publication_plan_worker",
    ],
)
celery_app.conf.update(
    task_default_queue="unrouted",
    task_default_exchange="unrouted",
    task_default_routing_key="unrouted",
    task_create_missing_queues=False,
    # Historical lists stay observable; even an explicit -Q cannot consume them.
    task_queues=tuple(
        Queue(name, routing_key=name)
        for name in QUEUES
        if name != LEGACY_METRICS_QUEUE and name not in LEGACY_AI_QUEUES
    ),
    task_routes={
        "execute_agent_run": {"queue": AI_EXECUTION_QUEUE},
        "index_knowledge_item": {"queue": AI_EXECUTION_QUEUE},
        "discover_performance_analyses": {"queue": AI_ORCHESTRATION_QUEUE},
        "dispatch_ready_tasks": {"queue": AI_ORCHESTRATION_QUEUE},
        "recover_stuck_ai_tasks": {"queue": AI_ORCHESTRATION_QUEUE},
        "generate_feedback_analysis": {"queue": AI_EXECUTION_QUEUE},
        "generate_publication_plan": {"queue": AI_EXECUTION_QUEUE},
        "generate_campaign_illustration": {"queue": AI_EXECUTION_QUEUE},
        "recover_stale_creative_generation": {"queue": AI_ORCHESTRATION_QUEUE},
        "publish_telegram_publication": {"queue": "publication"},
        "publish_vk_publication": {"queue": "publication"},
        "dispatch_due_publications": {"queue": "publication_control"},
        "recover_stuck_publications": {"queue": "publication_control"},
        "sync_publication_metrics": {"queue": PROVIDER_METRICS_QUEUE},
        "advance_marketing_experiments": {"queue": MARKETING_EXPERIMENTS_QUEUE},
        "sync_recent_publication_metrics": {"queue": PROVIDER_METRICS_QUEUE},
    },
    task_track_started=True,
    timezone="UTC",
    enable_utc=True,
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    broker_connection_retry_on_startup=True,
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    result_expires=86400,
)
celery_app.conf.beat_schedule = build_beat_schedule(settings.scheduler_role, settings)
register_runtime_heartbeat(celery_app, settings)
