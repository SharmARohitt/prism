"""Application configuration via Pydantic Settings."""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Central configuration loaded from environment / .env file."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # ── Database ──
    database_url: str = "sqlite:///./prism.db"

    # ── Git mirror & ephemeral workspace storage ──
    git_mirror_dir: str = "./data/git-mirrors"
    workspace_dir: str = "./data/workspaces"
    workspace_ttl_seconds: int = Field(default=3600, ge=60)
    workspace_max_disk_mb: int = Field(default=2048, ge=128)
    snapshot_retention_count: int = Field(default=10, ge=1)
    max_mirror_size_mb: int = Field(default=1024, ge=64)

    # ── LLM Multi-Provider ──
    llm_enabled: bool = True
    llm_provider_priority: str = "ollama,openai,stub"  # Comma-separated, tried in order
    llm_explanation_budget_enabled: bool = False
    llm_explanation_monthly_budget_usd: float = Field(default=100.0, ge=0.0)
    llm_explanation_concurrency_limit: int = Field(default=2, ge=1)
    llm_request_deduplication_enabled: bool = True  # Reuse explanations for identical diffs
    
    # Ollama (Local LLM - Preferred)
    ollama_base_url: str = "http://localhost:11434"
    ollama_model: str = "qwen2.5-coder:7b"
    ollama_context_tokens: int = Field(default=4096, ge=1024, le=131072)
    ollama_max_output_tokens: int = Field(default=4096, ge=256, le=32768)
    ollama_request_timeout_seconds: float = Field(default=300.0, ge=30.0, le=1800.0)
    ollama_structured_outputs: bool = True
    ollama_cooldown_minutes: int = Field(default=5, ge=1)
    
    # OpenAI-Compatible API (Secondary Provider)
    openai_enabled: bool = False
    openai_base_url: str = ""  # e.g., https://api.openai.com/v1 or local endpoint
    openai_api_key: str = ""  # Read from env only, never log
    openai_model: str = "gpt-4-turbo"
    openai_context_tokens: int = Field(default=8192, ge=1024, le=131072)
    openai_max_output_tokens: int = Field(default=2048, ge=256, le=32768)
    openai_request_timeout_seconds: float = Field(default=30.0, ge=10.0, le=300.0)
    openai_temperature: float = Field(default=0.1, ge=0.0, le=1.0)
    openai_cooldown_minutes: int = Field(default=1, ge=1)
    openai_max_requests_per_minute: int = Field(default=500, ge=1)
    openai_max_tokens_per_minute: int = Field(default=2000000, ge=1)
    openai_max_input_tokens_per_request: int = Field(default=6000, ge=100)
    openai_max_output_tokens_per_request: int = Field(default=2000, ge=100)

    # ── Server ──
    backend_host: str = "127.0.0.1"
    backend_port: int = 8000
    frontend_url: str = "http://localhost:3000"

    # ── Security ──
    webhook_secret: str = "change-me-to-a-random-secret"
    allow_insecure_webhooks: bool = False

    # ── Integrations ──
    github_app_id: str = ""
    github_private_key_path: str = ""
    github_webhook_secret: str = ""
    # Personal Access Token for outbound GitHub API calls (approve, merge, fetch PR data)
    github_token: str = ""

    coverity_api_url: str = ""
    coverity_api_token: str = ""

    blackduck_url: str = ""
    blackduck_api_token: str = ""

    scip_enabled: bool = True
    codeql_enabled: bool = False

    # ── Worker ──
    worker_concurrency: int = Field(default=4, ge=1)
    interactive_worker_concurrency: int = Field(default=3, ge=1)
    max_concurrent_jobs_per_repo: int = Field(default=1, ge=1)
    job_timeout_seconds: int = 600
    git_clone_timeout_seconds: int = Field(default=300, ge=30)
    git_fetch_timeout_seconds: int = Field(default=120, ge=15)
    stage_timeout_seconds: int = Field(default=600, ge=30)
    max_index_file_bytes: int = Field(default=2 * 1024 * 1024, ge=65536)
    mirror_size_measurement_interval_seconds: int = Field(default=21600, ge=0)
    initial_ingestion_branch_limit: int = Field(default=8, ge=1)

    # ── Auto-sync / polling ──
    # How often (seconds) PRISM polls each connected repository for new commits.
    # Set to 0 to disable polling entirely and rely only on webhooks.
    # Default: 300 seconds (5 minutes) — lightweight, just a git fetch + SHA compare.
    sync_interval_seconds: int = 300
    # Maximum repositories to check per sync pass (avoids thundering-herd on many repos)
    sync_batch_size: int = 10
    # Maximum changed branches queued for one repository per sync pass.
    sync_branch_batch_size: int = Field(default=20, ge=1)

    # ── Rate limiting ──
    rate_limit_per_minute: int = 60

    # ── Logging ──
    log_level: str = "INFO"

    @field_validator("database_url")
    @classmethod
    def _ensure_async_driver(cls, v: str) -> str:
        """Allow plain sqlite:/// — we'll convert to aiosqlite where needed."""
        return v

    @field_validator("webhook_secret")
    @classmethod
    def _validate_webhook_secret(cls, v: str) -> str:
        """
        Validate webhook secret strength.
        
        Security requirement: Webhook secret must be:
        - At least 32 characters (256 bits of entropy)
        - Not the weak default value
        
        In production, enforce strong secret at startup.
        In development, allow weak secret but warn.
        """
        if v == "change-me-to-a-random-secret":
            # Weak default detected
            import os
            if os.getenv("ENVIRONMENT") == "production":
                raise ValueError(
                    "WEBHOOK_SECRET must be set to a strong value in production. "
                    "It is currently the weak default 'change-me-to-a-random-secret'. "
                    "Generate a strong secret with: "
                    "python -c \"import secrets; print(secrets.token_urlsafe(32))\""
                )
        
        if len(v) < 32 and v != "change-me-to-a-random-secret":
            # Allow the default for local dev, but reject any other short secret
            raise ValueError(
                f"WEBHOOK_SECRET must be at least 32 characters for security. "
                f"Got {len(v)} characters. "
                f"Generate with: python -c \"import secrets; print(secrets.token_urlsafe(32))\""
            )
        
        return v

    @property
    def git_mirror_path(self) -> Path:
        p = Path(self.git_mirror_dir)
        p.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def is_sqlite(self) -> bool:
        return "sqlite" in self.database_url

    @property
    def async_database_url(self) -> str:
        """Return an async-compatible database URL."""
        if self.database_url.startswith("sqlite:///"):
            path = self.database_url[len("sqlite:///"):]
            return f"sqlite+aiosqlite:///{path}"
        if self.database_url.startswith("postgresql://"):
            return self.database_url.replace(
                "postgresql://", "postgresql+asyncpg://", 1
            )
        return self.database_url


@lru_cache
def get_settings() -> Settings:
    return Settings()


def reload_settings() -> Settings:
    """Clear cache and reload settings (useful for tests)."""
    get_settings.cache_clear()
    return get_settings()
