"""Unit tests for bot.database async module."""

import pytest
import pytest_asyncio
from sqlalchemy import Column, Integer, String, select

from bot.database import Base, init_db, get_session, dispose, _engine, _session_factory


# ---------------------------------------------------------------------------
# Test model (lives only in this test module)
# ---------------------------------------------------------------------------
class _TestItem(Base):
    __tablename__ = "test_items"
    id = Column(Integer, primary_key=True)
    name = Column(String, nullable=False)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------
@pytest_asyncio.fixture(autouse=True)
async def _setup_and_teardown():
    """Initialise an in-memory SQLite database before each test and tear down after."""
    await init_db("sqlite+aiosqlite:///:memory:")
    yield
    await dispose()


# ---------------------------------------------------------------------------
# init_db / dispose
# ---------------------------------------------------------------------------
class TestInitDb:
    @pytest.mark.asyncio
    async def test_engine_created(self):
        from bot.database import _engine
        assert _engine is not None

    @pytest.mark.asyncio
    async def test_session_factory_created(self):
        from bot.database import _session_factory
        assert _session_factory is not None

    @pytest.mark.asyncio
    async def test_tables_created(self):
        """init_db should create the test_items table automatically."""
        async with get_session() as session:
            # If the table doesn't exist this will raise
            result = await session.execute(select(_TestItem))
            assert result.all() == []

    @pytest.mark.asyncio
    async def test_dispose_clears_references(self):
        await dispose()
        from bot.database import _engine, _session_factory
        assert _engine is None
        assert _session_factory is None


# ---------------------------------------------------------------------------
# get_session — happy path
# ---------------------------------------------------------------------------
class TestGetSession:
    @pytest.mark.asyncio
    async def test_insert_and_query(self):
        async with get_session() as session:
            session.add(_TestItem(name="alpha"))
            await session.commit()

        async with get_session() as session:
            result = await session.execute(select(_TestItem))
            items = result.scalars().all()
            assert len(items) == 1
            assert items[0].name == "alpha"

    @pytest.mark.asyncio
    async def test_session_expire_on_commit_false(self):
        """After commit the ORM object should still be accessible (expire_on_commit=False)."""
        async with get_session() as session:
            item = _TestItem(name="beta")
            session.add(item)
            await session.commit()
            # Accessing attribute after commit should NOT raise
            assert item.name == "beta"


# ---------------------------------------------------------------------------
# get_session — rollback on exception
# ---------------------------------------------------------------------------
class TestGetSessionRollback:
    @pytest.mark.asyncio
    async def test_rollback_on_exception(self):
        """If an exception escapes the context manager the insert must be rolled back."""
        with pytest.raises(ValueError):
            async with get_session() as session:
                session.add(_TestItem(name="should_not_persist"))
                await session.flush()
                raise ValueError("boom")

        # Verify the row was NOT persisted
        async with get_session() as session:
            result = await session.execute(select(_TestItem))
            assert result.scalars().all() == []


# ---------------------------------------------------------------------------
# get_session — error when not initialised
# ---------------------------------------------------------------------------
class TestGetSessionNotInitialised:
    @pytest.mark.asyncio
    async def test_raises_runtime_error_before_init(self):
        await dispose()  # tear down the auto-fixture init
        with pytest.raises(RuntimeError, match="Database not initialised"):
            async with get_session() as _:
                pass
