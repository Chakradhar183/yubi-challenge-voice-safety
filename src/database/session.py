"""Database engine / session setup.

``Database`` bundles an async engine and a session factory. ``schema`` lets
tests use a throw-away PostgreSQL schema without touching real data.

Tables are created with ``create_all`` (idempotent). For a project of this size
that's simpler than a migration tool; the trade-off is that column changes on
an existing database need a manual migration (documented in the README).
"""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

from src.database.tables import Base


class Database:
    def __init__(self, url: str, *, schema: str | None = None, pool_size: int = 10,
                 echo: bool = False) -> None:
        options = {"schema_translate_map": {None: schema}} if schema else {}
        self.schema = schema
        self.engine: AsyncEngine = create_async_engine(
            url, pool_size=pool_size, max_overflow=pool_size, pool_pre_ping=True, echo=echo,
            execution_options=options,
        )
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False, class_=AsyncSession)

    async def create_tables(self) -> None:
        async with self.engine.begin() as conn:
            if self.schema:
                await conn.execute(text(f'CREATE SCHEMA IF NOT EXISTS "{self.schema}"'))
            await conn.run_sync(Base.metadata.create_all)

    async def drop_schema(self) -> None:
        if not self.schema:
            raise RuntimeError("refusing to drop tables of the default schema")
        async with self.engine.begin() as conn:
            await conn.execute(text(f'DROP SCHEMA IF EXISTS "{self.schema}" CASCADE'))

    async def ping(self) -> bool:
        try:
            async with self.engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
            return True
        except Exception:
            return False

    async def dispose(self) -> None:
        await self.engine.dispose()
