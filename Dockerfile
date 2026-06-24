# --- Stage 1 : Build ---
FROM python:3.11-slim as builder

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    build-essential \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir --user -r requirements.txt

# --- Stage 2 : Runtime ---
FROM python:3.11-slim as runtime

WORKDIR /app

# Récupération des dépendances pré-compilées du stage précédent
COPY --from=builder /root/.local /root/.local
COPY . .

# Mise à jour du PATH pour inclure les binaires installés de l'utilisateur (ex: uvicorn, celery)
ENV PATH=/root/.local/bin:$PATH
ENV PYTHONPATH=/app

EXPOSE 8000
