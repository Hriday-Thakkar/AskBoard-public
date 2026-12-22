from contextlib import asynccontextmanager

import structlog
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware

from .common.exceptions import register_exception_handlers
from .common.logging import configure_logging
from .common.rate_limit import limiter
from .config import settings
from .redis_client import close_redis, get_redis
from .routers import admin, auth, health, qa, rag_ingestion, rag_query
from .services.bootstrap import bootstrap_admin
from .services.rag.auto_answer import recover_pending_answers
from .services.rag.ingestion.ingest_service import recover_stuck_ingestions

configure_logging()
logger = structlog.get_logger()


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("startup", env=settings.APP_ENV)
    await get_redis()
    await bootstrap_admin()
    try:
        failed = await recover_stuck_ingestions()
        if failed:
            logger.warning("rag_ingestions_recovered", failed=failed)
    except Exception:
        logger.exception("rag_ingestion_recovery_failed")
    try:
        failed = await recover_pending_answers()
        if failed:
            logger.warning("rag_auto_answers_recovered", failed=failed)
    except Exception:
        logger.exception("rag_auto_answer_recovery_failed")
    yield
    logger.info("shutdown")
    await close_redis()


app = FastAPI(
    title="QnA API",
    version="1.0.0",
    docs_url="/api/docs" if settings.is_development else None,
    redoc_url="/api/redoc" if settings.is_development else None,
    lifespan=lifespan,
)

app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)
app.add_middleware(SlowAPIMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

register_exception_handlers(app)

app.include_router(health.router, prefix="/api")
app.include_router(auth.router, prefix="/api")
app.include_router(admin.router, prefix="/api")
app.include_router(qa.router, prefix="/api")
app.include_router(rag_ingestion.router, prefix="/api")
app.include_router(rag_query.router, prefix="/api")
