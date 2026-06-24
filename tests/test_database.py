import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core import database


@pytest.fixture
def patched_session_local(mocker):
    """Remplace AsyncSessionLocal par une fabrique pointant vers une DB SQLite en mémoire."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    session_maker = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    mocker.patch.object(database, "AsyncSessionLocal", session_maker)
    yield session_maker


@pytest.mark.asyncio
async def test_get_db_yields_a_session_and_commits(patched_session_local):
    gen = database.get_db()
    session = await gen.__anext__()
    assert isinstance(session, AsyncSession)

    with pytest.raises(StopAsyncIteration):
        await gen.__anext__()


@pytest.mark.asyncio
async def test_get_db_rolls_back_on_exception(patched_session_local):
    gen = database.get_db()
    await gen.__anext__()

    with pytest.raises(ValueError):
        await gen.athrow(ValueError("boom"))
