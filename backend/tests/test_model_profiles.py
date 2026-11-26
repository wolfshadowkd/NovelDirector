"""本地模型与远程端点各存一套参数，切换时不互相覆盖。

真实故障（2026-11-01）：作者先配好本地模型，再切到「OpenAI 兼容端点」填远程
地址与 Key，结果本地那套被覆盖、远程的 Key 又被本地地址带着走。根因是旧实现
只有一个 `_config`，`provider` 只是同一份参数的标签。这里把两个档位拆成独立
结构，并从接口层验证「一次保存两个档位」的行为。
"""

from __future__ import annotations

import tempfile
from pathlib import Path

import httpx
import pytest

from app.core import model_config
from app.core.model_config import ModelConfigManager, _provider_bucket


@pytest.fixture
def manager() -> ModelConfigManager:
    """独立实例，避免测试之间互相污染进程内单例。"""
    return ModelConfigManager()


def test_omlx_env_provider_buckets_to_local() -> None:
    # `.env` 里写的是具体实现名（omlx / ollama / vllm），界面上只有两个档位。
    assert _provider_bucket("omlx", "http://127.0.0.1:8888/v1") == "local"
    assert _provider_bucket("vllm", "http://localhost:8000/v1") == "local"
    assert _provider_bucket("openai_compatible", "https://api.deepseek.com/v1") == (
        "openai_compatible"
    )
    # 没有 provider 时按地址判断
    assert _provider_bucket("", "http://192.168.1.20:8000/v1") == "openai_compatible"
    # fake 仍然是服务端可用的 provider，只是不在界面上出现
    assert _provider_bucket("fake", "") == "fake"


def test_switching_provider_keeps_both_profiles(manager: ModelConfigManager) -> None:
    manager.update_config(
        {
            "provider": "local",
            "base_url": "http://127.0.0.1:8888/v1",
            "api_key": "sean",
            "model": "local-model",
        }
    )
    manager.update_config(
        {
            "provider": "openai_compatible",
            "base_url": "https://api.example.com/v1",
            "api_key": "sk-remote",
            "model": "remote-model",
        }
    )

    remote = manager.get_config()
    assert remote.provider == "openai_compatible"
    assert remote.base_url == "https://api.example.com/v1"
    # 切到远程后本地那套还在
    assert remote.profiles["local"].base_url == "http://127.0.0.1:8888/v1"
    assert remote.profiles["local"].api_key == "sean"
    assert remote.profiles["local"].model == "local-model"

    manager.update_config({"provider": "local"})
    local = manager.get_config()
    assert local.provider == "local"
    assert local.base_url == "http://127.0.0.1:8888/v1"
    assert local.api_key == "sean"
    # 切回本地后远程那套也还在
    assert local.profiles["openai_compatible"].base_url == "https://api.example.com/v1"
    assert local.profiles["openai_compatible"].model == "remote-model"


def test_editing_one_profile_does_not_touch_the_other(manager: ModelConfigManager) -> None:
    manager.update_config(
        {
            "provider": "local",
            "base_url": "http://127.0.0.1:8888/v1",
            "api_key": "local-key",
            "model": "local-model",
        }
    )
    manager.update_config(
        {
            "provider": "openai_compatible",
            "base_url": "https://api.example.com/v1",
            "api_key": "sk-remote",
            "model": "remote-model",
        }
    )
    # 在远程档位改模型名
    manager.update_config({"provider": "openai_compatible", "model": "remote-v2"})

    config = manager.get_config()
    assert config.model == "remote-v2"
    assert config.profiles["openai_compatible"].model == "remote-v2"
    assert config.profiles["local"].model == "local-model"


def test_remote_key_is_normalized_when_switching(manager: ModelConfigManager) -> None:
    manager.update_config(
        {
            "provider": "openai_compatible",
            "base_url": "  https://api.example.com/v1 \n",
            "api_key": "Bearer sk-remote\n",
            "model": "remote-model",
        }
    )
    config = manager.get_config()
    assert config.base_url == "https://api.example.com/v1"
    assert config.api_key == "sk-remote"
    assert config.profiles["openai_compatible"].api_key == "sk-remote"


def test_fallback_flag_survives_but_is_not_a_profile_field(manager: ModelConfigManager) -> None:
    manager.update_config({"fallback_to_fake": False})
    manager.update_config({"provider": "local", "model": "x"})
    # 不给就保持原值，不会被重置成默认的 True
    assert manager.get_config().fallback_to_fake is False
    assert "fallback_to_fake" not in model_config.ProviderProfile.model_fields


def test_provider_is_not_stored_inside_a_profile(manager: ModelConfigManager) -> None:
    manager.update_config(
        {
            "provider": "openai_compatible",
            "profiles": {
                "openai_compatible": {
                    "base_url": "https://api.example.com/v1",
                    "api_key": "sk-remote",
                    "model": "remote-model",
                    # 旧客户端可能把 provider 一起塞进来，必须被丢掉
                    "provider": "fake",
                }
            },
        }
    )
    config = manager.get_config()
    assert config.provider == "openai_compatible"
    assert "provider" not in config.profiles["openai_compatible"].model_dump()


@pytest.mark.asyncio
async def test_put_model_config_persists_both_profiles(client: httpx.AsyncClient) -> None:
    """一次保存两个档位：前端切过两个 tab 后只点一次保存也能都留下。"""
    manager = model_config.model_config_manager
    before = manager.get_config()
    try:
        res = await client.put(
            "/api/model-config",
            json={
                "provider": "openai_compatible",
                "base_url": "https://api.example.com/v1",
                "api_key": "sk-remote",
                "model": "remote-model",
                "profiles": {
                    "local": {
                        "base_url": "http://127.0.0.1:8888/v1",
                        "api_key": "sean",
                        "model": "local-model",
                    },
                    "openai_compatible": {
                        "base_url": "https://api.example.com/v1",
                        "api_key": "Bearer sk-remote",
                        "model": "remote-model",
                    },
                },
            },
        )
        assert res.status_code == 200, res.text
        body = res.json()
        assert body["provider"] == "openai_compatible"
        assert body["api_key"] == "sk-remote"
        assert body["profiles"]["local"]["base_url"] == "http://127.0.0.1:8888/v1"
        assert body["profiles"]["openai_compatible"]["base_url"] == (
            "https://api.example.com/v1"
        )
        # 界面上没有 fallback 选项，但字段仍要回传，前端类型不炸
        assert "fallback_to_fake" in body

        # GET 也要能看到两个档位
        got = await client.get("/api/model-config")
        assert got.status_code == 200
        assert got.json()["profiles"]["local"]["model"] == "local-model"

        # 只按 provider 切回本地，远程那套原样保留
        switched = await client.put("/api/model-config", json={"provider": "local"})
        assert switched.status_code == 200
        switched_body = switched.json()
        assert switched_body["provider"] == "local"
        assert switched_body["base_url"] == "http://127.0.0.1:8888/v1"
        assert switched_body["profiles"]["openai_compatible"]["model"] == "remote-model"
    finally:
        manager.update_config(before.model_dump())


def test_model_config_persists_across_manager_instances() -> None:
    """验证用户保存的模型配置能够落盘，并在新实例（重启服务/重载代码）启动时完整恢复。

    用 `TemporaryDirectory` 而不是 pytest 的 `tmp_path`：后者的 `mkdir` 在沙箱里
    会以 EEXIST 失败（pytest 建 `pytest-of-<user>` 时 `exist_ok=True` 被拦截），
    于是一条与产品无关的沙箱行为会把整轮测试标红。`mkdtemp` 走的是另一条路径。
    """
    with tempfile.TemporaryDirectory() as tmp:
        cfg_file = Path(tmp) / "model_config.json"
        mgr1 = ModelConfigManager(persistence_path=cfg_file)

        # 用户在界面上修改了模型并保存
        mgr1.update_config({
            "provider": "openai_compatible",
            "base_url": "https://api.deepseek.com/v1",
            "api_key": "sk-user-secret",
            "model": "deepseek-chat",
            "director_model": "deepseek-reasoner",
            "temperature": 0.5,
        })

        assert cfg_file.exists()

        # 模拟服务重启：创建全新 ModelConfigManager 实例
        mgr2 = ModelConfigManager(persistence_path=cfg_file)
        restored = mgr2.get_config()

        assert restored.provider == "openai_compatible"
        assert restored.model == "deepseek-chat"
        assert restored.director_model == "deepseek-reasoner"
        assert restored.base_url == "https://api.deepseek.com/v1"
        assert restored.api_key == "sk-user-secret"
        assert restored.temperature == 0.5
        assert restored.profiles["openai_compatible"].model == "deepseek-chat"
