"""Test navigateur réel (Playwright + Chromium headless) du dashboard /ui.

Différent de test_web_routes.py : celui-ci pilote un *vrai* navigateur qui exécute le
JS inline (addStepRow()) et fait de vraies requêtes HTTP - pas le client ASGI in-process
(httpx.AsyncClient) utilisé partout ailleurs, qui ne charge ni n'exécute jamais le JS.
Ça nécessite donc un vrai serveur uvicorn qui écoute un port, pas juste l'app FastAPI
en mémoire.
"""

import asyncio
import re
import threading

import pytest
import uvicorn
from fakeredis import aioredis as fakeredis_aioredis
from playwright.sync_api import Page, expect
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.core.database import Base, get_db
from app.core.redis import get_redis
from app.main import app


@pytest.fixture
def live_server(mocker):
    """Démarre un vrai serveur uvicorn sur un port libre, dans un thread séparé.

    Tout l'asyncio (moteur DB, schéma, serveur) est créé et exécuté *dans* ce thread,
    via son propre asyncio.run() : la fixture session-scope `playwright` de
    pytest-playwright garde une event loop active sur le thread principal, donc
    n'importe quel asyncio.run()/run_until_complete() lancé là échouerait
    ("event loop already running") - le seul thread sûr pour faire de l'asyncio ici
    est celui qu'on contrôle nous-mêmes.

    StaticPool + check_same_thread=False : un seul SQLite ":memory:" partagé par
    toutes les requêtes (chaque connexion verrait sinon une base vide différente).
    execute_workflow_step_task est mocké comme dans les autres tests, pour ne jamais
    tenter un vrai dispatch Celery (le broker Redis configuré dans celery_app.py n'est
    pas remplaçable via les dependency_overrides FastAPI, qui ne couvrent que get_db/get_redis).
    """
    mocker.patch("app.domains.workflows.services.execute_workflow_step_task")

    ready = threading.Event()
    state: dict = {}

    async def _run_server() -> None:
        engine = create_async_engine(
            "sqlite+aiosqlite:///:memory:", poolclass=StaticPool, connect_args={"check_same_thread": False}
        )
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        session_maker = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
        redis_client = fakeredis_aioredis.FakeRedis(decode_responses=True)

        async def override_get_db():
            async with session_maker() as session:
                yield session
                await session.commit()

        async def override_get_redis():
            return redis_client

        app.dependency_overrides[get_db] = override_get_db
        app.dependency_overrides[get_redis] = override_get_redis

        config = uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning")
        server = uvicorn.Server(config)
        state["server"] = server
        serve_task = asyncio.create_task(server.serve())
        while not server.started:
            await asyncio.sleep(0.02)
        state["port"] = server.servers[0].sockets[0].getsockname()[1]
        ready.set()
        await serve_task
        await engine.dispose()

    thread = threading.Thread(target=lambda: asyncio.run(_run_server()), daemon=True)
    thread.start()
    if not ready.wait(timeout=5):
        raise RuntimeError("le serveur uvicorn de test n'a pas démarré à temps")

    yield f"http://127.0.0.1:{state['port']}"

    state["server"].should_exit = True
    thread.join(timeout=5)
    app.dependency_overrides.clear()


@pytest.mark.browser
def test_dashboard_create_workflow_via_real_browser(live_server: str, page: Page):
    """Crée un workflow à 2 étapes en pilotant un vrai navigateur : remplit le
    formulaire, clique "+ Ajouter une étape" (exécute le JS inline addStepRow()),
    soumet, et vérifie le rendu de la page de détail."""
    page.goto(f"{live_server}/ui/workflows")
    expect(page.locator("h1")).to_have_text("Workflows")
    expect(page.get_by_text("Aucun workflow pour le moment.")).to_be_visible()

    page.fill('input[name="name"]', "Onboarding navigateur")

    first_row = page.locator(".step-row").first
    first_row.locator('input[name="step_name"]').fill("Créer client Stripe")
    first_row.locator('input[name="step_target_url"]').fill("https://stripe.example/customers")
    first_row.locator('select[name="step_integration_type"]').select_option("stripe")
    first_row.locator('input[name="step_config"]').fill('{"operation": "create_customer"}')

    page.click('button:has-text("Ajouter une étape")')
    expect(page.locator(".step-row")).to_have_count(2)

    second_row = page.locator(".step-row").nth(1)
    second_row.locator('input[name="step_name"]').fill("Notifier Slack")
    second_row.locator('input[name="step_target_url"]').fill("https://slack.example/webhook")
    # La nouvelle ligne clonée doit repartir sur "webhook" (pas garder "stripe" de la 1ère ligne)
    expect(second_row.locator('select[name="step_integration_type"]')).to_have_value("webhook")

    page.click('input[type="submit"]')

    expect(page).to_have_url(re.compile(r"/ui/workflows/[0-9a-f-]+$"))
    expect(page.locator("h1")).to_contain_text("Onboarding navigateur")
    rows = page.locator("table").first.locator("tbody tr")
    expect(rows).to_have_count(2)
    expect(page.get_by_text("Créer client Stripe")).to_be_visible()
    expect(page.get_by_text("Notifier Slack")).to_be_visible()
    expect(page.get_by_text("stripe", exact=True)).to_be_visible()


@pytest.mark.browser
def test_dashboard_trigger_workflow_shows_execution_history(live_server: str, page: Page):
    page.goto(f"{live_server}/ui/workflows")
    page.fill('input[name="name"]', "Déclenché depuis le navigateur")
    first_row = page.locator(".step-row").first
    first_row.locator('input[name="step_name"]').fill("Étape unique")
    first_row.locator('input[name="step_target_url"]').fill("https://example.com/hook")
    page.click('input[type="submit"]')

    expect(page.locator("h2:has-text(\"Déclencher\")")).to_be_visible()
    page.click('input[value="Déclencher"]')

    expect(page.locator("h2:has-text(\"Historique d'exécution\")")).to_be_visible()
    expect(page.locator(".badge-pending").first).to_be_visible()
