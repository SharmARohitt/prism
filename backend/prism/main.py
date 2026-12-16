"""PRISM FastAPI application entry point.

Wires up all routers, middleware, database, worker, and lifecycle events.
"""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from prism import __version__
from prism.auth import SESSION_COOKIE_NAME, verify_session_token
from prism.api.routes import branches, commits, graph, health, mcp, repositories, settings as settings_routes, webhooks
from prism.config import get_settings
from prism.database import close_db, init_db
from prism.logging_config import get_logger, setup_logging
from prism.worker.sync import get_sync_scheduler
from prism.worker.tasks import get_job_queue, requeue_pending_jobs


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifecycle: startup and shutdown."""
    # Startup
    setup_logging()
    logger = get_logger("prism.main")
    logger.info("prism_starting", version=__version__)

    # Initialize database
    await init_db()
    logger.info("database_initialized")

    # Start background worker, then restore anything that was waiting when the
    # server stopped — a queued ingestion must not vanish across a restart.
    queue = get_job_queue()
    await queue.start()
    requeued = await requeue_pending_jobs()
    logger.info("worker_started", requeued=requeued)

    # Start auto-sync scheduler (polls repos for new commits)
    sync = get_sync_scheduler()
    await sync.start()
    logger.info("auto_sync_scheduler_started")

    yield

    # Shutdown
    logger.info("prism_shutting_down")
    await sync.stop()
    await queue.stop()
    await close_db()
    logger.info("prism_stopped")


def create_app() -> FastAPI:
    """Create and configure the FastAPI application."""
    settings = get_settings()

    app = FastAPI(
        title="PRISM",
        description="Persistent Repository Intelligence & Security Mapping",
        version=__version__,
        lifespan=lifespan,
    )

    # CORS — allow the frontend
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(dict.fromkeys([
            settings.frontend_url,
            "http://localhost:3000",
            "http://localhost:3001",
            "http://127.0.0.1:3000",
            "http://127.0.0.1:3001",
        ])),
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.middleware("http")
    async def require_authenticated_session(request: Request, call_next):
        path = request.url.path
        if (
            request.method == "OPTIONS"
            or path in {"/health", "/ready"}
            or path == "/api/webhooks"
            or path.startswith("/api/webhooks/")
            or not path.startswith("/api/")
        ):
            return await call_next(request)

        if len(settings.auth_session_secret) < 32:
            return JSONResponse(
                {"detail": "Authentication is not configured on the backend."},
                status_code=503,
            )

        username = verify_session_token(
            request.cookies.get(SESSION_COOKIE_NAME),
            settings.auth_session_secret,
        )
        if username is None:
            return JSONResponse(
                {"detail": "Authentication required."},
                status_code=401,
            )
        request.state.username = username
        return await call_next(request)

    # Register routers
    app.include_router(health.router)
    app.include_router(repositories.router)
    app.include_router(branches.router)
    app.include_router(commits.router)
    app.include_router(graph.router)
    app.include_router(webhooks.router)
    app.include_router(mcp.router)
    app.include_router(settings_routes.router)

    return app


# Module-level app instance for uvicorn
app = create_app()
