from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from redis import Redis
from sqlalchemy import text

from app.api import eval_router, ops_router
from app.core.config import get_settings
from app.core.database import SessionLocal
from app.core.logging import configure_logging, get_logger
from app.core.pii import sanitize_exception_message

settings = get_settings()
configure_logging(settings.log_level)
logger = get_logger(__name__)

app = FastAPI(
    title=settings.app_name,
    version="0.1.0",
    docs_url="/docs",
    redoc_url=None,
)

app.include_router(ops_router)
app.include_router(eval_router)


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
    """Verify PostgreSQL, Redis, and active TMS/LLM configuration."""
    db_ok = False
    redis_ok = False

    with SessionLocal() as db:
        db.execute(text("SELECT 1"))
        db_ok = True

    redis_client = Redis.from_url(settings.redis_url, socket_connect_timeout=2)
    try:
        redis_ok = bool(redis_client.ping())
    finally:
        redis_client.close()

    return {
        "status": "ok" if (db_ok and redis_ok) else "degraded",
        "database": "connected" if db_ok else "unreachable",
        "redis": "connected" if redis_ok else "unreachable",
        "tms_mode": settings.tms_mode,
        "llm_mode": settings.llm_mode,
        "eval_api_enabled": settings.enable_eval_api,
    }
