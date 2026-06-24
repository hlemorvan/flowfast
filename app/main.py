from fastapi import FastAPI
from fastapi.responses import RedirectResponse

from app.core.config import settings
from app.domains.workflows.routes import router as workflows_router
from app.web.routes import router as web_router

# Le schéma de la base est désormais géré par Alembic ("alembic upgrade head"),
# exécuté avant le démarrage de l'application (cf. docker-compose.yml / Makefile).

app = FastAPI(
    title=settings.PROJECT_NAME,
    version=settings.VERSION,
    docs_url="/docs",
    redoc_url="/redoc",
)

app.include_router(workflows_router, prefix=settings.API_V1_STR)
app.include_router(web_router)


@app.get("/", include_in_schema=False)
async def root():
    return RedirectResponse("/ui/workflows")


@app.get("/health", tags=["Infrastructure"])
async def health_check():
    return {
        "status": "healthy",
        "project": settings.PROJECT_NAME,
        "version": settings.VERSION
    }