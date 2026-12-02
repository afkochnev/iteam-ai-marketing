from functools import lru_cache
from pathlib import Path
from typing import Annotated
from uuid import UUID

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Settings(BaseSettings):
    app_name: str = "iTeam AI Marketing Department"
    app_env: str = "development"
    runtime_admission_mode: str = "active"
    worker_role: str | None = None
    scheduler_role: str | None = None
    runtime_diagnostics_enabled: bool = True
    app_secret: str = "development-only-change-me"
    database_url: str = "postgresql+asyncpg://iteam:iteam@postgres:5432/iteam"
    redis_url: str = "redis://redis:6379/0"
    frontend_url: str = "http://localhost:3000"
    jwt_secret: str = "development-only-jwt-secret-change-me"
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 60
    auth_cookie_name: str = "iteam_access_token"
    cookie_secure: bool = False
    admin_email: str = "admin@example.com"
    admin_password: str = "change-me-before-use"
    admin_full_name: str = "iTeam Administrator"
    openai_api_key: str | None = None
    openai_default_model: str | None = None
    openai_agents_disable_tracing: bool = True
    creative_media_root: Path | None = None
    studio_website_sandbox_enabled: bool = False
    studio_wordpress_production_enabled: bool = False
    studio_wordpress_url: str | None = None
    studio_wordpress_author_id: int | None = Field(default=None, gt=0, le=2**63 - 1)
    creative_image_model: str | None = None
    creative_image_timeout_seconds: int = Field(default=120, ge=1, le=180)
    agent_max_turns: int = 8
    smm_agent_max_turns: int = 3
    agent_run_timeout_seconds: int = 180
    agent_provider_request_timeout_seconds: int = 60
    smm_final_provider_timeout_seconds: int = 120
    agent_provider_max_retries: int = 0
    agent_max_retries: int = 3
    agent_output_repair_attempts: int = 2
    smm_agent_output_repair_attempts: int = 1
    agent_retry_backoff_seconds: int = 5
    task_stuck_after_seconds: int = 600
    director_chat_recent_messages: int = Field(default=12, ge=1, le=100)
    director_chat_context_max_chars: int = Field(default=24000, ge=12000, le=100000)
    director_chat_digest_max_chars: int = Field(default=8000, ge=1, le=16000)
    self_registration_enabled: bool = False
    rate_limit_registration_per_minute: int = 5
    rate_limit_password_change_per_minute: int = 5
    rate_limit_login_per_minute: int = 10
    rate_limit_ai_actions_per_minute: int = 30
    rate_limit_uploads_per_minute: int = 10
    openai_vector_store_id: str | None = None
    knowledge_max_upload_mb: int = 25
    max_upload_size_mb: int = 25
    knowledge_index_timeout_seconds: int = 300
    knowledge_index_poll_interval_seconds: float = 2.0
    optimization_analysis_cooldown_hours: int = Field(default=24, gt=0)
    optimization_analysis_scan_interval_seconds: int = Field(default=300, gt=0)
    ai_automation_enabled: bool = False
    # Empty means all campaigns only after the explicit enable switch is set.
    ai_automation_campaign_ids: Annotated[tuple[UUID, ...], NoDecode] = ()
    task_dispatch_interval_seconds: int = 10
    allowed_hosts: str = "localhost,127.0.0.1"
    cors_allowed_origins: str | None = None
    log_level: str = "INFO"
    app_version: str = "0.1.0"
    build_sha: str | None = None
    telegram_publishing_enabled: bool = False
    telegram_bot_token: str | None = None
    telegram_target_chat_id: str | None = None
    telegram_request_timeout_seconds: int = 30
    publication_auto_dispatch_max_lateness_seconds: int = Field(default=3600, ge=1)
    publication_max_retries: int = 3
    publication_publishing_stale_seconds: int = 600
    vk_publishing_enabled: bool = False
    # VK_ACCESS_TOKEN remains a test/development fallback. Production uses the
    # rotating credential file mounted only into publication_worker.
    vk_access_token: str | None = None
    vk_credentials_file: str | None = None
    vk_client_id: int | None = None
    vk_expected_user_id: int | None = None
    vk_owner_id: int | None = None
    vk_canary_publication_id: UUID | None = None
    vk_token_refresh_leeway_seconds: int = Field(default=300, ge=30)
    vk_api_version: str = "5.199"
    vk_request_timeout_seconds: int = 30
    telegram_metrics_enabled: bool = False
    telegram_metrics_api_id: int | None = None
    telegram_metrics_api_hash: str | None = None
    telegram_metrics_session: str | None = None
    telegram_metrics_peer: str | None = None
    telegram_metrics_chat_id: int | None = None
    vk_metrics_enabled: bool = False
    vk_metrics_access_token: str | None = None
    vk_metrics_owner_id: int | None = None
    metrics_request_timeout_seconds: int = Field(default=30, gt=0)
    metrics_sync_enabled: bool = False
    metrics_sync_interval_seconds: int = 3600
    metrics_lookback_days: int = 30

    @property
    def allowed_host_list(self) -> list[str]:
        return [item.strip() for item in self.allowed_hosts.split(",") if item.strip()]

    @property
    def cors_origin_list(self) -> list[str]:
        value = self.cors_allowed_origins or self.frontend_url
        return [item.strip() for item in value.split(",") if item.strip()]

    @property
    def is_test_context(self) -> bool:
        from app.core.test_redis import is_test_context

        return is_test_context(self.app_env, self.database_url)

    @property
    def celery_broker_url(self) -> str:
        return "memory://" if self.is_test_context else self.redis_url

    @property
    def celery_result_backend_url(self) -> str:
        return "cache+memory://" if self.is_test_context else self.redis_url

    @field_validator(
        "vk_owner_id",
        "vk_client_id",
        "vk_expected_user_id",
        "vk_canary_publication_id",
        "telegram_metrics_api_id",
        "telegram_metrics_chat_id",
        "vk_metrics_owner_id",
        mode="before",
    )
    @classmethod
    def normalize_empty_vk_owner_id(cls, value: object) -> object:
        # Compose clears this optional integer along with the publication tokens.
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("worker_role", "scheduler_role", mode="before")
    @classmethod
    def normalize_empty_runtime_role(cls, value: object) -> object:
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("ai_automation_campaign_ids", mode="before")
    @classmethod
    def normalize_ai_automation_campaign_ids(cls, value: object) -> object:
        if isinstance(value, str):
            return tuple(item.strip() for item in value.split(",") if item.strip())
        return value

    def validate_scheduler_capabilities(self) -> None:
        self.validate_metrics_capabilities()
        if self.scheduler_role is None:
            return
        if self.scheduler_role not in {"ai", "publication"}:
            raise RuntimeError("SCHEDULER_ROLE is invalid")
        if self.worker_role is not None:
            raise RuntimeError("WORKER_ROLE and SCHEDULER_ROLE must not be combined")
        if self.scheduler_role == "ai":
            self._validate_ai_publication_capabilities("AI scheduler")
            self._validate_no_openai_capabilities("AI scheduler")

    def validate_worker_capabilities(self) -> None:
        self.validate_metrics_capabilities()
        # API/producers leave WORKER_ROLE unset; workers declare their boundary.
        if self.worker_role is None:
            return
        if self.worker_role not in {
            "ai",
            "ai_control",
            "publication",
            "publication_control",
            "metrics",
            "marketing_experiments",
        }:
            raise RuntimeError("WORKER_ROLE is invalid")
        if self.worker_role in {"ai", "ai_control"}:
            self._validate_ai_publication_capabilities("AI worker")
            if self.worker_role == "ai_control":
                self._validate_no_openai_capabilities("AI control worker")
            return
        if self.worker_role == "metrics":
            return
        if self.worker_role == "marketing_experiments":
            self._validate_ai_publication_capabilities("Marketing experiments worker")
            if self.openai_api_key or self.openai_vector_store_id:
                raise RuntimeError("Marketing experiments worker OpenAI capability is forbidden")
            return
        if self.worker_role == "publication" and self.vk_publishing_enabled:
            required: list[str] = []
            if self.app_env.lower() in {"production", "prod"}:
                if self.vk_access_token:
                    raise RuntimeError("Static VK_ACCESS_TOKEN is forbidden in production")
                if not self.vk_credentials_file:
                    required.append("VK_CREDENTIALS_FILE")
            if self.vk_owner_id is None or self.vk_owner_id >= 0:
                required.append("VK_OWNER_ID")
            if not self.vk_access_token and not self.vk_credentials_file:
                required.append("VK_CREDENTIALS_FILE")
            if self.vk_credentials_file:
                if self.vk_client_id is None or self.vk_client_id <= 0:
                    required.append("VK_CLIENT_ID")
                if self.vk_expected_user_id is None or self.vk_expected_user_id <= 0:
                    required.append("VK_EXPECTED_USER_ID")
            if required:
                raise RuntimeError(
                    "VK publication worker configuration is invalid; set: "
                    + ", ".join(sorted(set(required)))
                )

    def _validate_no_openai_capabilities(self, process: str) -> None:
        if self.openai_api_key or self.openai_vector_store_id:
            raise RuntimeError(f"{process} OpenAI capability is forbidden")

    def _validate_ai_publication_capabilities(self, process: str) -> None:
        publication_capabilities = {
            "TELEGRAM_PUBLISHING_ENABLED": self.telegram_publishing_enabled,
            "VK_PUBLISHING_ENABLED": self.vk_publishing_enabled,
            "TELEGRAM_BOT_TOKEN": bool(self.telegram_bot_token),
            "TELEGRAM_TARGET_CHAT_ID": bool(self.telegram_target_chat_id),
            "VK_ACCESS_TOKEN": bool(self.vk_access_token),
            "VK_CREDENTIALS_FILE": bool(self.vk_credentials_file),
            "VK_OWNER_ID": self.vk_owner_id is not None,
        }
        errors = [name for name, present in publication_capabilities.items() if present]
        if errors:
            raise RuntimeError(
                f"{process} publication capability is forbidden; clear: " + ", ".join(errors)
            )

    def validate_metrics_capabilities(self) -> None:
        fields = {
            "TELEGRAM_METRICS_ENABLED": self.telegram_metrics_enabled,
            "TELEGRAM_METRICS_API_ID": self.telegram_metrics_api_id,
            "TELEGRAM_METRICS_API_HASH": self.telegram_metrics_api_hash,
            "TELEGRAM_METRICS_SESSION": self.telegram_metrics_session,
            "TELEGRAM_METRICS_PEER": self.telegram_metrics_peer,
            "TELEGRAM_METRICS_CHAT_ID": self.telegram_metrics_chat_id,
            "VK_METRICS_ENABLED": self.vk_metrics_enabled,
            "VK_METRICS_ACCESS_TOKEN": self.vk_metrics_access_token,
            "VK_METRICS_OWNER_ID": self.vk_metrics_owner_id,
        }
        if self.worker_role != "metrics" or self.scheduler_role is not None:
            forbidden = [name for name, value in fields.items() if value]
            if forbidden:
                raise RuntimeError(
                    "Metrics capability is forbidden; clear: " + ", ".join(forbidden)
                )
            return
        required: list[str] = []
        if self.telegram_metrics_enabled:
            required.extend(
                name
                for name, value in fields.items()
                if name.startswith("TELEGRAM_METRICS_") and not value
            )
            if self.telegram_metrics_api_id is not None and self.telegram_metrics_api_id <= 0:
                required.append("TELEGRAM_METRICS_API_ID")
            if self.telegram_metrics_chat_id is not None and self.telegram_metrics_chat_id >= 0:
                required.append("TELEGRAM_METRICS_CHAT_ID")
        if self.vk_metrics_enabled:
            if not self.vk_metrics_access_token:
                required.append("VK_METRICS_ACCESS_TOKEN")
            if self.vk_metrics_owner_id is None or self.vk_metrics_owner_id >= 0:
                required.append("VK_METRICS_OWNER_ID")
        if required:
            raise RuntimeError(
                "Metrics configuration is invalid; set: " + ", ".join(sorted(set(required)))
            )
        if self.openai_api_key:
            raise RuntimeError(
                "Metrics worker OpenAI capability is forbidden; clear: OPENAI_API_KEY"
            )
        self._validate_ai_publication_capabilities("Metrics worker")

    def validate_redis_isolation(self) -> None:
        if not self.is_test_context:
            return
        from app.core.test_redis import ensure_safe_test_redis_url

        ensure_safe_test_redis_url(self.redis_url)

    def validate_production(self) -> None:
        if self.runtime_admission_mode not in {"active", "passive"}:
            raise RuntimeError("RUNTIME_ADMISSION_MODE_INVALID")
        self.validate_metrics_capabilities()
        self.validate_redis_isolation()
        numeric_errors: list[str] = []
        positive_values = {
            "ACCESS_TOKEN_EXPIRE_MINUTES": self.access_token_expire_minutes,
            "AGENT_RUN_TIMEOUT_SECONDS": self.agent_run_timeout_seconds,
            "AGENT_PROVIDER_REQUEST_TIMEOUT_SECONDS": self.agent_provider_request_timeout_seconds,
            "SMM_FINAL_PROVIDER_TIMEOUT_SECONDS": self.smm_final_provider_timeout_seconds,
            "AGENT_MAX_TURNS": self.agent_max_turns,
            "SMM_AGENT_MAX_TURNS": self.smm_agent_max_turns,
            "AGENT_OUTPUT_REPAIR_ATTEMPTS": self.agent_output_repair_attempts,
            "SMM_AGENT_OUTPUT_REPAIR_ATTEMPTS": self.smm_agent_output_repair_attempts,
            "AGENT_RETRY_BACKOFF_SECONDS": self.agent_retry_backoff_seconds,
            "TASK_STUCK_AFTER_SECONDS": self.task_stuck_after_seconds,
            "TASK_DISPATCH_INTERVAL_SECONDS": self.task_dispatch_interval_seconds,
            "TELEGRAM_REQUEST_TIMEOUT_SECONDS": self.telegram_request_timeout_seconds,
            "VK_REQUEST_TIMEOUT_SECONDS": self.vk_request_timeout_seconds,
            "VK_TOKEN_REFRESH_LEEWAY_SECONDS": self.vk_token_refresh_leeway_seconds,
            "METRICS_SYNC_INTERVAL_SECONDS": self.metrics_sync_interval_seconds,
            "METRICS_LOOKBACK_DAYS": self.metrics_lookback_days,
            "PUBLICATION_PUBLISHING_STALE_SECONDS": self.publication_publishing_stale_seconds,
        }
        numeric_errors.extend(name for name, value in positive_values.items() if value <= 0)
        if self.publication_max_retries < 0 or self.publication_max_retries > 10:
            numeric_errors.append("PUBLICATION_MAX_RETRIES")
        if self.agent_max_retries < 0 or self.agent_max_retries > 10:
            numeric_errors.append("AGENT_MAX_RETRIES")
        if self.smm_agent_output_repair_attempts != 1:
            numeric_errors.append("SMM_AGENT_OUTPUT_REPAIR_ATTEMPTS")
        if numeric_errors:
            raise RuntimeError(
                "Configuration contains invalid numeric values: "
                + ", ".join(sorted(set(numeric_errors)))
            )
        if self.app_env.lower() not in {"production", "prod"}:
            return
        placeholders = {
            "APP_SECRET": self.app_secret,
            "JWT_SECRET": self.jwt_secret,
            "ADMIN_PASSWORD": self.admin_password,
        }
        errors = [
            name
            for name, value in placeholders.items()
            if len(value) < 32 or "change-me" in value.lower() or "replace-with" in value.lower()
        ]
        required = {
            "DATABASE_URL": self.database_url,
            "REDIS_URL": self.redis_url,
            "OPENAI_API_KEY": self.openai_api_key,
            "OPENAI_DEFAULT_MODEL": self.openai_default_model,
            "FRONTEND_URL": self.frontend_url,
        }
        errors.extend(name for name, value in required.items() if not value)
        if self.telegram_publishing_enabled:
            if not self.telegram_bot_token:
                errors.append("TELEGRAM_BOT_TOKEN")
            if not self.telegram_target_chat_id:
                errors.append("TELEGRAM_TARGET_CHAT_ID")
        if self.vk_publishing_enabled:
            if self.vk_owner_id is None or self.vk_owner_id >= 0:
                errors.append("VK_OWNER_ID")
            if self.vk_client_id is None or self.vk_client_id <= 0:
                errors.append("VK_CLIENT_ID")
            if self.vk_expected_user_id is None or self.vk_expected_user_id <= 0:
                errors.append("VK_EXPECTED_USER_ID")
        if not self.cookie_secure:
            errors.append("COOKIE_SECURE")
        if not self.allowed_hosts or self.allowed_hosts == "localhost,127.0.0.1":
            errors.append("ALLOWED_HOSTS")
        if errors:
            raise RuntimeError(
                "Production configuration is invalid; set required secure values: "
                + ", ".join(sorted(set(errors)))
            )

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
