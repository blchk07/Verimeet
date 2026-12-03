from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    """Application configuration loaded from environment variables or .env file."""

    app_name: str = "VeriMeet API"
    app_version: str = "0.3.0"
    api_v1_prefix: str = "/api/v1"

    database_url: str = "postgresql+psycopg://verimeet:verimeet_dev@localhost:5432/verimeet"
    test_database_url: str = "postgresql+psycopg://verimeet:verimeet_dev@localhost:5432/verimeet_test"

    jwt_secret_key: str = "change-me-in-production-verimeet-dev-key"
    jwt_algorithm: str = "HS256"
    jwt_expire_minutes: int = 60

    storage_dir: str = "storage"
    max_audio_bytes: int = 200 * 1024 * 1024
    max_photo_bytes: int = 20 * 1024 * 1024
    cors_origins: str = "*"

    asr_provider: str = "faster_whisper"
    whisper_model_size: str = "small"
    whisper_device: str = "cpu"
    whisper_compute_type: str = "int8"
    asr_api_key: str | None = None
    asr_base_url: str = "https://api.openai.com/v1"
    asr_model: str = "whisper-1"

    embedding_provider: str = "local_tfidf"
    llm_provider: str = "extractive"
    llm_api_key: str | None = None
    llm_base_url: str = "https://api.openai.com/v1"
    llm_model: str = "gemini-flash-lite-latest"
    llm_timeout_sec: float = 45.0

    bootstrap_admin_email: str | None = None
    bootstrap_admin_password: str | None = None

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    @property
    def cors_origins_list(self) -> list[str]:
        origins = [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]
        return origins or ["*"]

    @property
    def storage_path(self) -> Path:
        path = Path(self.storage_dir)
        if not path.is_absolute():
            return (PROJECT_ROOT / path).resolve()
        return path


@lru_cache
def get_settings() -> Settings:
    """Return cached application settings instance."""
    return Settings()


settings = get_settings()
