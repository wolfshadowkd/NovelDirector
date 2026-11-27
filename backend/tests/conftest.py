from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
TEST_DB = os.getenv("TEST_DB_NAME", "noveldirector_test")
ASYNC_URL = os.getenv(
    "TEST_DATABASE_URL",
    f"postgresql+asyncpg://sean@127.0.0.1:5433/{TEST_DB}",
)
SYNC_URL = os.getenv(
    "TEST_DATABASE_URL_SYNC",
    ASYNC_URL.replace("+asyncpg", "+psycopg2"),
)

os.environ["DATABASE_URL"] = ASYNC_URL
os.environ["DATABASE_URL_SYNC"] = SYNC_URL
os.environ["AUTH_MODE"] = "dev"
os.environ["MAX_RENDER_ROUNDS"] = "2"
os.environ["LLM_PROVIDER"] = "fake"
# 章节策略层（P2/P3）在真实应用里默认打开：打开一章会先花一次模型调用生成
# 3 组策略。测试跑的是 fake provider，那次调用只会得到无法校验的假 JSON，
# 于是每一次 `GET /execution/context` 都会多走一遍策略失败兜底。这里统一关掉，
# 让既有用例继续跑"默认策略 + 逐回合选项"的老链路；
# 需要覆盖策略层的用例在文件内用 monkeypatch 打开（见 test_chapter_strategy.py）。
os.environ.setdefault("CHAPTER_STRATEGY_ENABLED", "0")
# Tests must not append to the developer's real logs/ directory: the LLM log
# viewer reads that file, and fake-provider fixtures would show up as if they
# were real model calls.
os.environ["LOG_DIR"] = os.getenv(
    "TEST_LOG_DIR", tempfile.mkdtemp(prefix="noveldirector-test-logs-")
)

import httpx
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.pool import NullPool

from app.core.config import settings
from app.core.model_config import model_config_manager

assert settings.async_database_url == ASYNC_URL


@pytest.fixture(scope="session", autouse=True)
def prepare_database():
    model_config_manager.update_config({"provider": "fake"})
    engine = create_engine(SYNC_URL, isolation_level="AUTOCOMMIT", poolclass=NullPool)
    with engine.connect() as conn:
        conn.execute(
            text(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                "WHERE datname = :db AND pid <> pg_backend_pid()"
            ),
            {"db": TEST_DB},
        )
        conn.execute(text("DROP EXTENSION IF EXISTS vector CASCADE"))
        conn.execute(text("DROP EXTENSION IF EXISTS citext CASCADE"))
        conn.execute(text("DROP EXTENSION IF EXISTS pgcrypto CASCADE"))
        conn.execute(text("DROP SCHEMA IF EXISTS public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))
        conn.execute(text("CREATE EXTENSION pgcrypto"))
        conn.execute(text("CREATE EXTENSION citext"))
        conn.execute(text("CREATE EXTENSION vector"))
    engine.dispose()

    env = {**os.environ, "DATABASE_URL_SYNC": SYNC_URL, "DATABASE_URL": ASYNC_URL}
    alembic = Path(sys.executable).parent / "alembic"
    subprocess.run(
        [str(alembic), "upgrade", "head"],
        cwd=str(BACKEND_DIR),
        env=env,
        check=True,
        capture_output=True,
    )
    yield


@pytest.fixture(autouse=True)
def clean_database(prepare_database):
    model_config_manager.update_config({"provider": "fake"})
    engine = create_engine(SYNC_URL, poolclass=NullPool)
    keep = {"alembic_version", "genres", "platform_profiles", "users"}
    with engine.begin() as conn:
        tables = [
            row[0]
            for row in conn.execute(
                text(
                    "SELECT tablename FROM pg_tables "
                    "WHERE schemaname = 'public'"
                )
            )
        ]
        to_truncate = [t for t in tables if t not in keep]
        if to_truncate:
            conn.execute(text("TRUNCATE " + ", ".join(to_truncate) + " CASCADE"))
        conn.execute(
            text(
                """
                INSERT INTO users (id, email, nickname, plan)
                VALUES ('00000000-0000-0000-0000-000000000001',
                        'dev@noveldirector.local', '开发测试用户', 'free')
                ON CONFLICT (id) DO NOTHING
                """
            )
        )
    engine.dispose()
    yield


@pytest.fixture
async def client():
    from app.main import app
    from app.db.session import engine as async_engine

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c
    await async_engine.dispose()


@pytest.fixture
async def project(client: httpx.AsyncClient):
    response = await client.post(
        "/api/projects",
        json={
            "title": "雾港试作",
            "seed_idea": "一个停在十一点五十九分的钟楼。",
            "genre_primary": "suspense",
            "platform_id": "fanqie",
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


@pytest.fixture
async def session_factory():
    from app.db.session import SessionLocal, engine as async_engine

    yield SessionLocal
    await async_engine.dispose()
