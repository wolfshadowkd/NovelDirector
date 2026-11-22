from __future__ import annotations

import logging
import time

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api.routes_architecture import router as architecture_router
from app.api.routes_contract import router as contract_router
from app.api.routes_director import router as director_router
from app.api.routes_documents import router as documents_router, decision_router
from app.api.routes_export import router as export_router
from app.api.routes_foreshadow import router as foreshadow_router
from app.api.routes_kernel import router as kernel_router
from app.api.routes_onboarding import router as onboarding_router
from app.api.routes_projects import router as projects_router
from app.api.routes_render import router as render_router
from app.api.routes_state import router as state_router
from app.api.routes_system import router as system_router
from app.core.config import settings
from app.core.errors import AppError, error_body
from app.core.logging import configure_logging
from app.core.model_config import model_config_manager
from app.db.session import fetch_one

configure_logging(settings.log_level, log_dir=settings.log_dir)
logger = logging.getLogger("noveldirector")
# 启动时把「日志到底写哪」打进日志本身。这个项目曾经因为 cwd 不同出现过
# 两套 logs/ 目录（backend/logs 与仓库根 logs），排查时永远只看到一半；
# 一行绝对路径能省掉这种来回猜。
logger.info("logging to %s", settings.log_dir)

app = FastAPI(
    title=settings.app_name,
    version="0.1.0",
    description="State-first AI novel co-creation platform with local model gateway and full interaction logging.",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def log_requests(request: Request, call_next):
    start = time.perf_counter()
    try:
        response = await call_next(request)
    except Exception as exc:
        # 未捕获异常会直接穿过中间件，早先这里连日志都不留，前端只看到
        # "请求失败 500" 而后端一片安静（2026-10-30 排查成本极高）。先把请求行
        # 记下来，再交给 exception_handler 输出结构化错误体。
        duration_ms = int((time.perf_counter() - start) * 1000)
        if not request.url.path.startswith("/api/logs/"):
            logger.error(
                f"{request.method} {request.url.path} -> 500 ({duration_ms}ms) "
                f"unhandled {type(exc).__name__}",
                exc_info=exc,
            )
        raise
    duration_ms = int((time.perf_counter() - start) * 1000)
    # Don't clutter with log polling endpoints
    if not request.url.path.startswith("/api/logs/"):
        logger.info(
            f"{request.method} {request.url.path} -> {response.status_code} ({duration_ms}ms)"
        )
    return response


@app.exception_handler(Exception)
async def unhandled_error_handler(request: Request, exc: Exception) -> JSONResponse:
    """兜底：任何未预期异常都返回统一 error envelope，而不是纯文本 500。

    具体堆栈由上面的中间件记录（含 method/path），这里只给前端一个可展示的
    错误码，避免 UI 只能显示 "Internal Server Error"。
    """
    logger.error(
        f"unhandled exception on {request.method} {request.url.path}: "
        f"{type(exc).__name__}: {exc}",
        exc_info=exc,
    )
    return JSONResponse(
        status_code=500,
        content={
            "error": {
                "code": "INTERNAL_ERROR",
                "message": f"服务内部错误（{type(exc).__name__}），请查看后端日志",
                "details": {"path": request.url.path},
            }
        },
    )


@app.exception_handler(AppError)
async def app_error_handler(request: Request, exc: AppError) -> JSONResponse:
    # M1 §11 envelope: every error is {"error": {code, message, details}}.
    return JSONResponse(
        status_code=exc.http_status, content={"error": jsonable_encoder(error_body(exc))}
    )


@app.exception_handler(StarletteHTTPException)
async def http_error_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
    detail = exc.detail
    if isinstance(detail, dict) and {"code", "message"} <= set(detail):
        body = detail
    else:
        body = {
            "code": f"HTTP_{exc.status_code}",
            "message": str(detail) if detail else "request failed",
            "details": None,
        }
    return JSONResponse(status_code=exc.status_code, content={"error": jsonable_encoder(body)})


@app.exception_handler(RequestValidationError)
async def validation_error_handler(
    request: Request, exc: RequestValidationError
) -> JSONResponse:
    return JSONResponse(
        status_code=422,
        content={
            "error": {
                "code": "VALIDATION_ERROR",
                "message": "request payload failed schema validation",
                "details": jsonable_encoder(exc.errors()),
            }
        },
    )


app.include_router(projects_router)
app.include_router(state_router)
app.include_router(director_router)
app.include_router(render_router)
app.include_router(system_router)
app.include_router(onboarding_router)
app.include_router(export_router)
app.include_router(foreshadow_router)
app.include_router(kernel_router)
app.include_router(contract_router)
app.include_router(architecture_router)
app.include_router(documents_router)
app.include_router(decision_router)



@app.get("/health")
async def health() -> dict:
    from app.db.session import SessionLocal

    try:
        async with SessionLocal() as session:
            await session.execute(text("SELECT 1"))
            vector = await fetch_one(
                session, "SELECT extversion FROM pg_extension WHERE extname = 'vector'"
            )
            branches = await fetch_one(
                session, "SELECT count(*) AS n FROM narrative_branches"
            )
            config = model_config_manager.get_config()
        return {
            "status": "ok",
            "database": "ok",
            "pgvector": (vector or {}).get("extversion"),
            "branches": int((branches or {}).get("n") or 0),
            "render_mode": config.provider,
            "model": config.model,
            "worker": "inline",
        }
    except Exception as exc:  # pragma: no cover - environment failure path
        logger.exception("health check failed")
        return JSONResponse(
            status_code=503,
            content={
                "status": "degraded",
                "database": "error",
                "message": str(exc),
                "render_mode": model_config_manager.get_config().provider,
            },
        )


@app.get("/")
async def root() -> dict:
    return {
        "name": settings.app_name,
        "version": "0.1.0",
        "docs": "/docs",
        "health": "/health",
    }
