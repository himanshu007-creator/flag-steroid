"""Settings from env. Credentials the demo bootstrap creates live in DATA_DIR/credentials.json."""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    steroid_database_url: str = "postgresql://postgres:password@localhost:5432/steroid"
    flagsmith_api_url: str = "http://flagsmith:8000"
    flagsmith_master_api_key: str | None = None
    flagsmith_database_url: str | None = None
    steroid_public_url: str = "http://steroid:8088"
    flagsmith_ui_url: str = "http://localhost:8000"  # for deep links in Slack
    steroid_guard_token: str = ""
    steroid_webhook_secret: str = ""
    steroid_data_dir: Path = Path("/data")
    steroid_sync_interval_s: int = 60
    steroid_identity_retention_days: int = 14

    @property
    def credentials_path(self) -> Path:
        return self.steroid_data_dir / "credentials.json"

    def credentials(self) -> dict:
        try:
            return json.loads(self.credentials_path.read_text())
        except (OSError, ValueError):
            return {}

    def save_credentials(self, **kv: object) -> dict:
        data = {**self.credentials(), **kv}
        self.steroid_data_dir.mkdir(parents=True, exist_ok=True)
        self.credentials_path.write_text(json.dumps(data, indent=1))
        return data

    @property
    def webhook_secret(self) -> str:
        return self.steroid_webhook_secret or str(self.credentials().get("webhook_secret", ""))

    def auth_header(self) -> dict[str, str]:
        """Master API key if configured, else the token the demo bootstrap stored."""
        if self.flagsmith_master_api_key:
            return {"Authorization": f"Api-Key {self.flagsmith_master_api_key}"}
        tok = self.credentials().get("token")
        return {"Authorization": f"Token {tok}"} if tok else {}

    def sa_url(self, url: str) -> str:
        return url.replace("postgresql://", "postgresql+psycopg://", 1).replace("postgres://", "postgresql+psycopg://", 1)


@lru_cache
def settings() -> Settings:
    return Settings()
