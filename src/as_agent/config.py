"""Application settings loaded from environment variables / .env file."""

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(PROJECT_ROOT / ".env"), env_file_encoding="utf-8", extra="ignore"
    )

    app_env: str = "dev"

    # LLM (OpenAI-compatible endpoint)
    llm_base_url: str = "https://api.deepseek.com/v1"
    llm_api_key: str = ""
    llm_model: str = "deepseek-chat"
    llm_small_model: str = "deepseek-chat"

    # Optional small/fast model for routing & rewriting (separate OpenAI-compatible endpoint)
    # If small_llm_base_url + small_llm_api_key are empty, falls back to the main endpoint.
    small_llm_base_url: str = ""
    small_llm_api_key: str = ""
    small_llm_model: str = ""

    # Embedding / rerank (SiliconFlow OpenAI-compatible endpoints)
    embedding_base_url: str = "https://api.siliconflow.cn/v1"
    embedding_api_key: str = ""
    embedding_model: str = "BAAI/bge-m3"
    rerank_model: str = "BAAI/bge-reranker-v2-m3"

    # Storage (local dev/eval: SQLite; switch to PostgreSQL via env)
    database_url: str = "sqlite:///data/after_sales.db"

    # Simulated clock (see domain/clock.py)
    sim_now: str = "2026-12-20T12:00:00"

    # Observability (optional)
    langfuse_public_key: str = ""
    langfuse_secret_key: str = ""
    langfuse_host: str = "http://localhost:3000"


@lru_cache
def get_settings() -> Settings:
    return Settings()

