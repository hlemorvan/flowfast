import redis

from app.core.config import settings

# Pendant que l'API (FastAPI) utilise redis.asyncio, le worker Celery est synchrone -
# même serveur Redis, juste un client sans event loop pour le coordonner depuis une task.
sync_redis_client = redis.Redis.from_url(settings.REDIS_URL, decode_responses=True)
