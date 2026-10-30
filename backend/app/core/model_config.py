from __future__ import annotations

import time
from typing import Any

import httpx
from pydantic import BaseModel, Field

from app.core.config import settings


class ModelConfigSchema(BaseModel):
    provider: str = Field(default="local", description="Provider: fake | local | openai_compatible")
    base_url: str = Field(default="http://127.0.0.1:11434/v1", description="OpenAI-compatible Base URL")
    api_key: str = Field(default="ollama", description="API key (optional for local models)")
    model: str = Field(default="qwen2.5:7b", description="Default model name")
    director_model: str = Field(default="", description="Optional override for Director")
    actor_model: str = Field(default="", description="Optional override for Actor")
    narrator_model: str = Field(default="", description="Optional override for Narrator")
    reviewer_model: str = Field(default="", description="Optional override for Reviewer")
    timeout: float = Field(default=60.0, description="Request timeout in seconds")
    temperature: float = Field(default=0.7, description="Sampling temperature")
    max_tokens: int = Field(default=2048, description="Max generated tokens")
    fallback_to_fake: bool = Field(default=True, description="Fallback to deterministic generator if model errors")


class ModelConfigManager:
    """Manages active LLM configuration and runtime overrides."""

    def __init__(self) -> None:
        self._config = ModelConfigSchema(
            provider=settings.llm_provider,
            base_url=settings.llm_base_url,
            api_key=settings.llm_api_key,
            model=settings.llm_model,
            director_model=settings.llm_director_model,
            actor_model=settings.llm_actor_model,
            narrator_model=settings.llm_narrator_model,
            reviewer_model=settings.llm_reviewer_model,
            timeout=settings.llm_timeout,
            temperature=settings.llm_temperature,
            max_tokens=settings.llm_max_tokens,
            fallback_to_fake=settings.llm_fallback_to_fake,
        )

    def get_config(self) -> ModelConfigSchema:
        return self._config.model_copy()

    def update_config(self, updates: dict[str, Any]) -> ModelConfigSchema:
        current = self._config.model_dump()
        for k, v in updates.items():
            if k in current and v is not None:
                current[k] = v
        self._config = ModelConfigSchema(**current)
        return self._config.model_copy()

    def get_model_for_node(self, node: str) -> str:
        if node == "director" and self._config.director_model:
            return self._config.director_model
        if node == "actor" and self._config.actor_model:
            return self._config.actor_model
        if node == "narrator" and self._config.narrator_model:
            return self._config.narrator_model
        if node == "reviewer" and self._config.reviewer_model:
            return self._config.reviewer_model
        return self._config.model

    async def test_connection(
        self, base_url: str | None = None, api_key: str | None = None
    ) -> dict[str, Any]:
        target_url = (base_url or self._config.base_url).rstrip("/")
        key = api_key if api_key is not None else self._config.api_key
        headers = {"Authorization": f"Bearer {key}"} if key else {}

        start_time = time.perf_counter()
        discovered_models: list[str] = []

        # 1. Try OpenAI-compatible /models endpoint
        models_url = f"{target_url}/models"
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                res = await client.get(models_url, headers=headers)
                latency_ms = int((time.perf_counter() - start_time) * 1000)

                if res.status_code == 200:
                    data = res.json()
                    raw_models = data.get("data") or data.get("models") or []
                    if isinstance(raw_models, list):
                        for m in raw_models:
                            if isinstance(m, dict) and "id" in m:
                                discovered_models.append(str(m["id"]))
                            elif isinstance(m, dict) and "name" in m:
                                discovered_models.append(str(m["name"]))
                            elif isinstance(m, str):
                                discovered_models.append(m)

                    return {
                        "ok": True,
                        "status_code": res.status_code,
                        "latency_ms": latency_ms,
                        "target_url": models_url,
                        "models": discovered_models,
                        "message": f"Successfully connected to local model endpoint ({len(discovered_models)} models discovered)",
                    }
        except Exception:  # noqa: BLE001, S110 - try the next probe
            pass

        # 2. If /v1/models fails, try Ollama native /api/tags if url has localhost/11434
        if "11434" in target_url:
            base_root = target_url.replace("/v1", "")
            tags_url = f"{base_root}/api/tags"
            try:
                async with httpx.AsyncClient(timeout=5.0) as client:
                    res = await client.get(tags_url)
                    latency_ms = int((time.perf_counter() - start_time) * 1000)
                    if res.status_code == 200:
                        data = res.json()
                        models = [m.get("name") for m in data.get("models", []) if m.get("name")]
                        return {
                            "ok": True,
                            "status_code": 200,
                            "latency_ms": latency_ms,
                            "target_url": tags_url,
                            "models": models,
                            "message": f"Successfully connected to Ollama server ({len(models)} models found)",
                        }
            except Exception:  # noqa: BLE001, S110 - fall through to failure
                pass

        latency_ms = int((time.perf_counter() - start_time) * 1000)
        return {
            "ok": False,
            "latency_ms": latency_ms,
            "target_url": target_url,
            "models": [],
            "message": f"Cannot connect to {target_url}. Please ensure Ollama or local model server is running (e.g. `ollama serve`).",
        }


model_config_manager = ModelConfigManager()
