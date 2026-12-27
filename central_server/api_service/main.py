import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import APIRouter, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from central_server.api_service.api_v1.endpoints import (
    auth,
    day,
    events,
    ingest,
    projects,
    system,
    timeline,
)
from central_server.api_service.core.database import init_db
from central_server.api_service.core.processing import processing_manager
from central_server.api_service.core.settings import settings

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - [%(name)s] - %(message)s",
)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup
    logger.info("Starting up unified LifeLog server...")
    try:
        await init_db()
        logger.info("Database initialized successfully.")
        logger.info(
            f"Using single-user authentication with username: {settings.LIFELOG_USERNAME}"
        )
    except Exception as e:
        logger.error(f"Failed to initialize database: {e}")
        raise

    processing_manager.start_scheduler()

    yield

    # Shutdown
    logger.info("Shutting down unified LifeLog server...")
    processing_manager.shutdown_scheduler()


app = FastAPI(
    title="LifeLog Unified Server",
    description=(
        "Unified FastAPI server for LifeLog providing event ingestion, "
        "scheduled and on-demand timeline processing, REST API, and web UI."
    ),
    version=settings.VERSION,
    openapi_url=f"{settings.API_V1_STR}/openapi.json",
    docs_url=f"{settings.API_V1_STR}/docs",
    redoc_url=f"{settings.API_V1_STR}/redoc",
    lifespan=lifespan,
)

# Add CORS middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Create API v1 router
api_v1_router = APIRouter(prefix=settings.API_V1_STR)

# Include all endpoint routers
api_v1_router.include_router(auth.router, prefix="/auth", tags=["Authentication"])
api_v1_router.include_router(ingest.router, tags=["Ingestion"])
api_v1_router.include_router(projects.router, prefix="/projects", tags=["Projects"])
api_v1_router.include_router(timeline.router, prefix="/timeline", tags=["Timeline"])
api_v1_router.include_router(events.router, prefix="/events", tags=["Events"])
api_v1_router.include_router(day.router, prefix="/day", tags=["Daily Data"])
api_v1_router.include_router(system.router, prefix="/system", tags=["System"])

# Include the v1 router in the main app
app.include_router(api_v1_router)


# Health check endpoint
@app.get("/health", tags=["Health"])
async def health_check():
    return {
        "status": "healthy",
        "service": "lifelog-app",
        "scheduler_running": processing_manager.is_scheduler_running,
    }


def _configure_frontend_spa(application: FastAPI, dist_dir: Path) -> None:
    """
    Serves the built React frontend bundle with SPA fallback routing when
    `dist_dir/index.html` exists; otherwise serves a JSON root endpoint.
    """
    resolved_dist = dist_dir.resolve()
    index_file = resolved_dist / "index.html"

    if not index_file.is_file():
        logger.info(
            f"Frontend dist not found at {resolved_dist}; serving API-only root endpoint."
        )

        @application.get("/", tags=["Root"])
        async def root():
            return {
                "message": "Welcome to the LifeLog Unified Server",
                "version": settings.VERSION,
                "docs": f"{settings.API_V1_STR}/docs",
            }

        return

    logger.info(f"Serving React SPA bundle from {resolved_dist}")
    assets_dir = resolved_dist / "assets"
    if assets_dir.is_dir():
        application.mount(
            "/assets", StaticFiles(directory=str(assets_dir)), name="frontend-assets"
        )

    @application.get("/", include_in_schema=False)
    async def serve_spa_root():
        return FileResponse(index_file)

    @application.get("/{full_path:path}", include_in_schema=False)
    async def serve_spa_fallback(full_path: str):
        # Never swallow unknown API routes with the SPA index page
        if full_path == "api" or full_path.startswith("api/"):
            raise HTTPException(status_code=404, detail="Not Found")

        candidate = (resolved_dist / full_path).resolve()
        try:
            candidate.relative_to(resolved_dist)
        except ValueError:
            raise HTTPException(status_code=404, detail="Not Found")

        if candidate.is_file():
            return FileResponse(candidate)

        return FileResponse(index_file)


_configure_frontend_spa(app, Path(settings.FRONTEND_DIST_DIR))

if __name__ == "__main__":
    import uvicorn

    logger.info("Starting Uvicorn server for development...")
    uvicorn.run(app, host="0.0.0.0", port=8000, log_level="info")
