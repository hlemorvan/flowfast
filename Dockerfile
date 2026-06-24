# --- Stage 1 : Build ---
FROM python:3.11-slim as builder

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    build-essential \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# --- Stage 2 : Runtime ---
FROM python:3.11-slim as runtime

WORKDIR /app

# Installation sous /usr/local (lisible par tout utilisateur), pas /root/.local :
# le worker Celery tourne avec --uid=nobody, qui n'a pas accès à /root (mode 700).
COPY --from=builder /usr/local /usr/local
COPY . .

ENV PYTHONPATH=/app

EXPOSE 8000
