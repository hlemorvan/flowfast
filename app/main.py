from fastapi import FastAPI

from app.core.config import settings
from app.domains.workflows.routes import router as workflows_router

# Le schéma de la base est désormais géré par Alembic ("alembic upgrade head"),
# exécuté avant le démarrage de l'application (cf. docker-compose.yml / Makefile).

app = FastAPI(
    title=settings.PROJECT_NAME,
    version=settings.VERSION,
    docs_url="/docs",
    redoc_url="/redoc",
)

app.include_router(workflows_router, prefix=settings.API_V1_STR)


@app.get("/health", tags=["Infrastructure"])
async def health_check():
    return {
        "status": "healthy",
        "project": settings.PROJECT_NAME,
        "version": settings.VERSION
    }