import pytest
from redis.asyncio import Redis

from app.core.redis import get_redis


@pytest.mark.asyncio
async def test_get_redis_returns_shared_client():
    client = await get_redis()
    assert isinstance(client, Redis)
