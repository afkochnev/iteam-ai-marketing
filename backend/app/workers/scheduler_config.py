from typing import Any

from app.core.config import Settings
from app.core.runtime_telemetry import MARKETING_EXPERIMENTS_QUEUE, PROVIDER_METRICS_QUEUE


def build_beat_schedule(role: str | None, config: Settings) -> dict[str, Any]:
    """Select one scheduler's jobs before Beat starts; producers/workers have none."""
    if role is None:
        return {}
    if role == "ai":
        return {
            "discover-performance-analyses": {
                "task": "discover_performance_analyses",
                "schedule": config.optimization_analysis_scan_interval_seconds,
                "options": {"queue": "ai_control"},
            },
            "dispatch-ready-ai-tasks": {
                "task": "dispatch_ready_tasks",
                "schedule": config.task_dispatch_interval_seconds,
                "options": {"queue": "ai_control"},
            },
            "recover-stale-creative-generation": {
                "task": "recover_stale_creative_generation",
                "schedule": config.task_dispatch_interval_seconds,
                "options": {"queue": "ai_control"},
            },
            "recover-stuck-ai-tasks": {
                "task": "recover_stuck_ai_tasks",
                "schedule": config.task_dispatch_interval_seconds,
                "options": {"queue": "ai_control"},
            },
        }
    if role == "publication":
        schedule: dict[str, Any] = {
            "dispatch-due-publications": {
                "task": "dispatch_due_publications",
                "schedule": config.task_dispatch_interval_seconds,
                "options": {"queue": "publication_control"},
            },
            "recover-stuck-publications": {
                "task": "recover_stuck_publications",
                "schedule": config.task_dispatch_interval_seconds,
                "options": {"queue": "publication_control"},
            },
            "advance-marketing-experiments": {
                "task": "advance_marketing_experiments",
                "schedule": config.metrics_sync_interval_seconds,
                "options": {"queue": MARKETING_EXPERIMENTS_QUEUE},
            },
        }
        if config.metrics_sync_enabled:
            schedule["sync-recent-publication-metrics"] = {
                "task": "sync_recent_publication_metrics",
                "schedule": config.metrics_sync_interval_seconds,
                "options": {"queue": PROVIDER_METRICS_QUEUE},
            }
        return schedule
    raise RuntimeError("SCHEDULER_ROLE is invalid")
