"""
Async database layer for Trial Call Center Bot.

Provides an async SQLAlchemy engine, session factory, and helper utilities
for session management, table creation, and graceful shutdown.

Supports asyncpg (PostgreSQL, production) and aiosqlite (SQLite, development)
drivers based on the DATABASE_URL scheme.

Requirements: 1.1, 1.2, 1.3, 18.1
"""

import logging
from contextlib import asynccontextmanager
from typing import AsyncIterator, Optional

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

logger = logging.getLogger(__name__)


class Base(DeclarativeBase):
    """Declarative base for all ORM models."""
    pass


# Module-level references populated by init_db()
_engine: Optional[AsyncEngine] = None
_session_factory: Optional[async_sessionmaker[AsyncSession]] = None


async def init_db(
    database_url: str,
    pool_size: int = 20,
    max_overflow: int = 10,
) -> None:
    """Initialise the async engine, session factory, and create all tables.

    Parameters
    ----------
    database_url:
        SQLAlchemy-style connection URL.  Must use an async driver
        (``sqlite+aiosqlite`` or ``postgresql+asyncpg``).
    pool_size:
        Number of persistent connections kept in the pool (ignored for
        SQLite which uses ``StaticPool``-like behaviour internally).
    max_overflow:
        Maximum number of connections that can be created beyond
        *pool_size* when the pool is exhausted.
    """
    global _engine, _session_factory

    # Build engine kwargs; SQLite doesn't support pool_size / max_overflow
    engine_kwargs: dict = {
        "echo": False,
    }

    if database_url.startswith("sqlite"):
        # aiosqlite needs check_same_thread disabled
        engine_kwargs["connect_args"] = {"check_same_thread": False}
    else:
        # PostgreSQL (asyncpg) — apply connection-pool settings
        engine_kwargs["pool_size"] = pool_size
        engine_kwargs["max_overflow"] = max_overflow

    _engine = create_async_engine(database_url, **engine_kwargs)

    _session_factory = async_sessionmaker(
        bind=_engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autoflush=False,
        autocommit=False,
    )

    # Create tables that don't yet exist
    async with _engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    logger.info("Async database initialised (url=%s).", database_url.split("@")[-1])


@asynccontextmanager
async def get_session() -> AsyncIterator[AsyncSession]:
    """Yield an async session with automatic rollback on exception.

    Usage::

        async with get_session() as session:
            session.add(obj)
            await session.commit()

    If any exception propagates out of the block the transaction is
    rolled back before the session is closed.
    """
    if _session_factory is None:
        raise RuntimeError(
            "Database not initialised. Call init_db() before requesting sessions."
        )

    session: AsyncSession = _session_factory()
    try:
        yield session
    except Exception:
        await session.rollback()
        raise
    finally:
        await session.close()


async def dispose() -> None:
    """Dispose of the engine connection pool.

    Should be called during application shutdown to release all
    database connections cleanly.
    """
    global _engine, _session_factory

    if _engine is not None:
        await _engine.dispose()
        logger.info("Async database engine disposed.")

    _engine = None
    _session_factory = None
