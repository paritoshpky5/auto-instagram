"""Global settings and per-account config loading."""
from __future__ import annotations

import re
from pathlib import Path

import yaml
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Viewport(BaseModel):
    width: int = 1440
    height: int = 900


class PacingSettings(BaseModel):
    max_posts_per_day: int = Field(default=3, ge=1)


class AccountConfig(BaseModel):
    handle: str
    viewport: Viewport = Field(default_factory=Viewport)
    locale: str = "en-US"
    timezone: str | None = None
    pacing: PacingSettings = Field(default_factory=PacingSettings)
    headless: bool = False


class Settings(BaseSettings):
    """Process-wide settings, overridable via env or .env."""

    model_config = SettingsConfigDict(
        env_prefix="AUTO_IG_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    account: str = "demo"
    sessions_dir: Path = Path("./sessions")
    content_dir: Path = Path("./content")
    config_dir: Path = Path("./config")
    queue_db: Path = Path("./sessions/queue.db")
    log_level: str = "INFO"

    def session_file(self, account: str) -> Path:
        validate_account_name(account)
        return self.sessions_dir / f"{account}.json"

    def account_config_file(self, account: str) -> Path:
        validate_account_name(account)
        return self.config_dir / f"{account}.yaml"

def validate_account_name(account: str) -> None:
    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", account) is None or account.endswith("."):
        raise ValueError("Use an account alias with letters, digits, periods, underscores or hyphens.")

def load_account_config(path: Path) -> AccountConfig:
    if not path.exists():
        raise FileNotFoundError(
            f"Account config not found: {path}. "
            f"Copy config/account.example.yaml to {path.name} and edit it."
        )
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    return AccountConfig.model_validate(raw)
