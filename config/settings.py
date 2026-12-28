"""Application settings loaded from environment variables / .env file.

All runtime configuration lives here so that Phase 2 (real HR API integration)
only needs new environment values, not code changes in the UI.
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv
from pydantic import BaseModel, Field, SecretStr, ValidationError, field_validator

BASE_DIR = Path(__file__).resolve().parent.parent

load_dotenv(BASE_DIR / ".env", override=False)


class Settings(BaseModel):
    """Validated application settings."""

    app_name: str = "HR AI Assistant"
    company_name: str = "Demo Company (Pvt) Ltd"

    # --- Local AI (Ollama) -------------------------------------------------
    ollama_base_url: str = "http://localhost:11434"
    ollama_model: str = "llama3.1:8b"
    ollama_timeout: float = Field(default=180.0, gt=0)
    ollama_temperature: float = Field(default=0.2, ge=0, le=2)
    ollama_num_ctx: int = Field(default=8192, ge=2048)

    # --- HR data source ------------------------------------------------------
    # "json" = local demonstration data (Phase 1).
    # "api"  = ASP.NET Core HR API (HR_API_* settings below).
    data_source: Literal["json", "api"] = "json"
    data_dir: Path = BASE_DIR / "data"
    export_dir: Path = BASE_DIR / "exports"
    # Regenerate the fictional demo data each day so it always runs up to today (json source only)
    demo_data_auto_refresh: bool = True
    # AI assistant conversations (saved locally, one JSON file per chat)
    chat_history_dir: Path = BASE_DIR / "chat_history"

    # --- HR API (DATA_SOURCE=api) -----------------------------------------------
    # The ASP.NET Core HRManagement.API. Users sign in with their own HR system account (login page);
    # no account or password is stored here. Read-only: only GET endpoints (plus sign-in / sign-out).
    hr_api_base_url: str | None = None
    # Keep TRUE for real servers. FALSE only for a local development certificate (https://localhost).
    hr_api_verify_tls: bool = True
    hr_api_timeout: float = Field(default=30.0, gt=0)
    # How long data fetched from the API is reused before it is downloaded again.
    hr_api_cache_seconds: int = Field(default=300, ge=0)

    # --- Workflow automation (n8n, optional) -------------------------------------
    # The app works normally when this is off or n8n is not running.
    n8n_enabled: bool = False
    n8n_base_url: str = "http://localhost:5678"
    n8n_api_key: SecretStr | None = None  # n8n public API key (workflow list and execution history)
    n8n_webhook_secret: SecretStr | None = None  # sent in X-HR-Webhook-Secret when the app triggers a workflow
    n8n_request_timeout: float = Field(default=10.0, gt=0, le=120)
    n8n_environment: Literal["development", "production"] = "development"
    # Automation API: the small Python service n8n calls (python -m services.automation_api)
    automation_api_host: str = "127.0.0.1"
    automation_api_port: int = Field(default=8765, ge=1, le=65535)
    automation_api_token: SecretStr | None = None  # n8n sends "Authorization: Bearer <token>"
    # Live mode (DATA_SOURCE=api): an HR-staff service account the automation API signs in with
    automation_hr_username: str | None = None
    automation_hr_password: SecretStr | None = None
    # Who receives automation e-mails ("a@x.lk,b@x.lk"); optional per department "Finance=f@x.lk;IT=it@x.lk"
    automation_notify_to: str = ""
    automation_notify_by_department: str = ""
    automation_state_dir: Path = BASE_DIR / "automation_state"

    log_level: str = "INFO"

    @field_validator("n8n_base_url")
    @classmethod
    def _validate_n8n_url(cls, value: str) -> str:
        value = value.strip().rstrip("/")
        if not value.startswith(("http://", "https://")):
            raise ValueError("N8N_BASE_URL must start with http:// or https://")
        return value

    @field_validator("n8n_api_key", "n8n_webhook_secret", "automation_api_token", "automation_hr_password",
                     mode="before")
    @classmethod
    def _empty_secret(cls, value):
        return None if value is None or not str(value).strip() else str(value).strip()

    @property
    def data_mode(self) -> str:
        """'demo' (fictional JSON data) or 'live' (HR API) - automation never mixes the two."""
        return "live" if self.data_source == "api" else "demo"

    @field_validator("ollama_base_url")
    @classmethod
    def _validate_url(cls, value: str) -> str:
        value = value.strip().rstrip("/")
        if not value.startswith(("http://", "https://")):
            raise ValueError("OLLAMA_BASE_URL must start with http:// or https://")
        return value

    @field_validator("data_dir", "export_dir", "chat_history_dir", "automation_state_dir")
    @classmethod
    def _resolve_path(cls, value: Path) -> Path:
        path = Path(value)
        return path if path.is_absolute() else (BASE_DIR / path).resolve()

    @classmethod
    def from_env(cls) -> "Settings":
        """Build settings from environment variables (unset values use defaults)."""
        mapping = {
            "app_name": "APP_NAME",
            "company_name": "COMPANY_NAME",
            "ollama_base_url": "OLLAMA_BASE_URL",
            "ollama_model": "OLLAMA_MODEL",
            "ollama_timeout": "OLLAMA_TIMEOUT",
            "ollama_temperature": "OLLAMA_TEMPERATURE",
            "ollama_num_ctx": "OLLAMA_NUM_CTX",
            "data_source": "DATA_SOURCE",
            "data_dir": "DATA_DIR",
            "export_dir": "EXPORT_DIR",
            "demo_data_auto_refresh": "DEMO_DATA_AUTO_REFRESH",
            "chat_history_dir": "CHAT_HISTORY_DIR",
            "hr_api_base_url": "HR_API_BASE_URL",
            "hr_api_verify_tls": "HR_API_VERIFY_TLS",
            "hr_api_timeout": "HR_API_TIMEOUT",
            "hr_api_cache_seconds": "HR_API_CACHE_SECONDS",
            "n8n_enabled": "N8N_ENABLED",
            "n8n_base_url": "N8N_BASE_URL",
            "n8n_api_key": "N8N_API_KEY",
            "n8n_webhook_secret": "N8N_WEBHOOK_SECRET",
            "n8n_request_timeout": "N8N_REQUEST_TIMEOUT",
            "n8n_environment": "N8N_ENVIRONMENT",
            "automation_api_host": "AUTOMATION_API_HOST",
            "automation_api_port": "AUTOMATION_API_PORT",
            "automation_api_token": "AUTOMATION_API_TOKEN",
            "automation_hr_username": "AUTOMATION_HR_USERNAME",
            "automation_hr_password": "AUTOMATION_HR_PASSWORD",
            "automation_notify_to": "AUTOMATION_NOTIFY_TO",
            "automation_notify_by_department": "AUTOMATION_NOTIFY_BY_DEPARTMENT",
            "automation_state_dir": "AUTOMATION_STATE_DIR",
            "log_level": "LOG_LEVEL",
        }
        values = {
            field: os.environ[env]
            for field, env in mapping.items()
            if os.environ.get(env, "").strip()
        }
        try:
            return cls(**values)
        except ValidationError as exc:
            raise RuntimeError(f"Invalid configuration in .env: {exc}") from exc


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings.from_env()
