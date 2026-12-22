import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from redis import Redis
from sqlalchemy import text

from app.api import automation_router, eval_router, ops_auth_router, ops_router
from app.core.config import get_settings
from app.core.database import SessionLocal, ensure_cloud_schema_migrated
from app.core.logging import configure_logging, get_logger
from app.core.pii import sanitize_exception_message

settings = get_settings()
configure_logging(settings.log_level)
logger = get_logger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    if os.environ.get("VERCEL") == "1" and settings.app_env != "test":
        try:
            migrated = ensure_cloud_schema_migrated()
            if migrated:
                logger.info("Applied pending Alembic migrations on cloud startup")
        except Exception as exc:
            logger.error("Cloud startup migration failed: %s", sanitize_exception_message(exc))
            raise
    yield


app = FastAPI(
    title=settings.app_name,
    version="0.1.0",
    docs_url="/docs",
    redoc_url=None,
    lifespan=lifespan,
)

app.include_router(ops_auth_router)
app.include_router(ops_router)
app.include_router(eval_router)
app.include_router(automation_router)

if settings.cors_origins.strip():
    origins = [o.strip() for o in settings.cors_origins.split(",") if o.strip()]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )


@app.exception_handler(Exception)
def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Log sanitized error details without leaking secrets, PII, or stack traces."""
    logger.error(
        "Unhandled error on %s %s: %s",
        request.method,
        request.url.path,
        sanitize_exception_message(exc),
    )
    return JSONResponse(status_code=500, content={"detail": "Internal server error"})


@app.get("/health")
def health_check() -> dict[str, str | bool]:
    """Verify PostgreSQL, optional Redis, and active TMS/LLM configuration."""
    db_ok = False
    redis_status = "unreachable"

    with SessionLocal() as db:
        db.execute(text("SELECT 1"))
        db_ok = True

    redis_optional = (
        not settings.redis_url.strip()
        or (os.environ.get("VERCEL") == "1" and "localhost" in settings.redis_url)
    )
    if redis_optional:
        redis_status = "not_configured"
        healthy = db_ok
    else:
        redis_client = Redis.from_url(settings.redis_url, socket_connect_timeout=2)
        try:
            if redis_client.ping():
                redis_status = "connected"
        finally:
            redis_client.close()
        healthy = db_ok and (redis_status == "connected")

    return {
        "status": "ok" if healthy else "degraded",
        "database": "connected" if db_ok else "unreachable",
        "redis": redis_status,
        "tms_mode": settings.tms_mode,
        "llm_mode": settings.llm_mode,
        "eval_api_enabled": settings.enable_eval_api,
    }
