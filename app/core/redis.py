from redis.asyncio import Redis

from app.core.config import settings

redis_client = Redis.from_url(settings.REDIS_URL, decode_responses=True)


async def get_redis() -> Redis:
    """Injecteur de dépendance FastAPI fournissant le client Redis partagé."""
    return redis_client
