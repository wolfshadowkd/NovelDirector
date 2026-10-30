from __future__ import annotations

import os
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[2]
REPO_ROOT = ROOT.parent

# Canonical file is <repo>/.env; backend/.env remains supported as a local
# override for developers who only work inside backend/. Later files win.
ENV_FILES = (str(REPO_ROOT / ".env"), str(ROOT / ".env"))


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ENV_FILES, extra="ignore")

    app_name: str = "NovelDirector"
    app_env: str = "dev"
    auth_mode: str = "dev"  # dev | prod
    dev_user_id: str = "00000000-0000-0000-0000-000000000001"
    database_url: str = "postgresql+asyncpg://sean@127.0.0.1:5433/noveldirector"
    database_url_sync: str = "postgresql+psycopg2://sean@127.0.0.1:5433/noveldirector"
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"
    log_level: str = "INFO"
    log_dir: str = str(ROOT.parent / "logs")
    max_delta_items: int = 50
    # Cost guardrails (PRD cost breaker / SYSTEM_ARCHITECTURE §10).
    max_render_rounds: int = 2  # extra render rounds allowed per Beat
    max_chapter_rerenders: int = 4  # chapter-level re-render rounds before tripping
    # Failed/cancelled render job rows are diagnostic breadcrumbs, not history:
    # keep them for two weeks, then drop them when the next render reserves a
    # job. Succeeded rows are kept -- they *are* the idempotent replay pointer.
    render_job_retention_days: int = 14
    # FR-DIR-06：每章 5 次、每场 2 次（PRD 原文数字，之前实现写成 4）。
    max_rerolls_per_chapter: int = 5  # chapter-level option re-roll budget
    max_rerolls_per_scene: int = 2  # scene-level option re-roll budget
    snapshot_every_versions: int = 20
    # FR-DIR-07：试演超时先降级显示摘要，不阻塞确认流程。
    preview_timeout_seconds: float = 20.0
    # 试演结果缓存时长。试演不落库（FR-DIR-07），这里只是进程内缓存，
    # 目的是不让同一个选项被反复预演三次（评审 §2.1：84 秒）。
    preview_cache_seconds: float = 600.0

    # --- FR-DIR-14 偏航软提示的判据阈值（可调，不需要改代码） ---
    # 偏离点占比达到 drift_ratio 才提示。默认 0.5：3 项里 1 项偏离（0.33）属于正常
    # 创作，一半以上都在规划外才值得提醒。阈值调低会让提示变多（假阳性上升），
    # 调高会让真偏离被漏掉——标定方法见 docs/architecture/DECISIONS.md ADR-018。
    drift_ratio: float = 0.5
    # 字面重合判定阈值（字符二元组覆盖率）。0.6 是「换个说法但说的是同一件事」的
    # 经验分界；新建实体没有名字可对，用 0.9 的严格阈值避免误判为计划内。
    drift_match_threshold: float = 0.6
    drift_new_entity_threshold: float = 0.9

    # --- LLM / Model Gateway Configuration ---
    # Provider: "fake" | "local" | "openai_compatible"
    llm_provider: str = "omlx"
    # Local model endpoint (Ollama / vLLM / LM Studio / LocalAI default OpenAI-compatible port)
    llm_base_url: str = "http://127.0.0.1:8888/v1"
    llm_api_key: str = "sean"
    llm_model: str = "Qwen3.6-35B-A3B-MXFP4-CRACK-MTP"
    # Optional node-specific overrides
    llm_director_model: str = ""
    llm_actor_model: str = ""
    llm_narrator_model: str = ""
    llm_reviewer_model: str = ""
    llm_timeout: float = 60.0
    llm_temperature: float = 0.7
    llm_max_tokens: int = 2048
    # When local model is unavailable or encounters error, gracefully fallback to fake
    llm_fallback_to_fake: bool = True

    @property
    def sync_database_url(self) -> str:
        return os.getenv("DATABASE_URL_SYNC", self.database_url_sync)

    @property
    def async_database_url(self) -> str:
        return os.getenv("DATABASE_URL", self.database_url)

    @property
    def cors_origin_list(self) -> list[str]:
        return [x.strip() for x in self.cors_origins.split(",") if x.strip()]


settings = Settings()
