.DEFAULT_GOAL := help

VENV := .venv
PYTHON := $(VENV)/bin/python
PIP := $(VENV)/bin/pip
COVERAGE_MIN := 90

.PHONY: help venv install build up down logs run worker test test-browser bdd coverage lint typecheck migrate migrate-create clean

help: ## Affiche cette aide
	@grep -E '^[a-zA-Z_-]+:.*## ' $(MAKEFILE_LIST) | sed 's/:.*## /\t/' | sort

venv: ## Crée l'environnement virtuel Python local (.venv)
	python3 -m venv $(VENV)

install: venv ## Installe les dépendances Python dans .venv
	$(PIP) install --upgrade pip
	$(PIP) install -r requirements.txt

build: ## Construit les images Docker (api + worker)
	docker compose build

up: ## Démarre l'infrastructure complète (postgres, redis, api, worker, flower)
	docker compose up --build

down: ## Arrête et supprime les conteneurs
	docker compose down

logs: ## Affiche les logs du worker Celery
	docker compose logs -f worker

run: install ## Lance l'API FastAPI en local (hors Docker) avec rechargement automatique
	$(VENV)/bin/uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload

worker: install ## Lance un worker Celery en local (hors Docker)
	$(VENV)/bin/celery -A app.workers.celery_app worker --loglevel=info

test: install ## Exécute la suite de tests unitaires (sans rapport de couverture)
	$(PYTHON) -m pytest -v

bdd: install ## Exécute uniquement les scénarios BDD (Gherkin / pytest-bdd)
	$(PYTHON) -m pytest tests/step_defs -v

test-browser: install ## Tests Playwright (vrai navigateur) - run séparé, cf. pyproject.toml
	$(VENV)/bin/playwright install --with-deps chromium
	$(PYTHON) -m pytest -v -m browser tests/test_ui_browser.py

coverage: install ## Exécute les tests et vérifie la couverture (échoue sous 90%)
	$(PYTHON) -m pytest -v \
		--cov=app \
		--cov-report=term-missing \
		--cov-report=html \
		--cov-fail-under=$(COVERAGE_MIN)
	@echo "Rapport HTML détaillé : htmlcov/index.html"

lint: install ## Vérifie le style et les erreurs statiques avec ruff
	$(VENV)/bin/ruff check app tests migrations

typecheck: install ## Vérifie le typage statique avec mypy
	$(VENV)/bin/mypy app

migrate: install ## Applique les migrations Alembic en attente (alembic upgrade head)
	$(VENV)/bin/alembic upgrade head

migrate-create: install ## Crée une nouvelle migration Alembic (usage: make migrate-create m="message")
	$(VENV)/bin/alembic revision --autogenerate -m "$(m)"

clean: ## Supprime les artefacts générés (venv, cache, couverture)
	rm -rf $(VENV) .pytest_cache .mypy_cache .ruff_cache htmlcov .coverage
	find . -type d -name "__pycache__" -not -path "./.venv/*" -exec rm -rf {} + 2>/dev/null || true
