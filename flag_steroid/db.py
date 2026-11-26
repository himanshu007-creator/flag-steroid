"""SQLAlchemy Core async over psycopg3. One engine for steroid's DB, one optional read engine for Flagsmith's."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from .config import settings

SCHEMA = Path(__file__).with_name("schema.sql")
_engines: dict[str, AsyncEngine] = {}


def engine() -> AsyncEngine:
    return _get("steroid", settings().steroid_database_url)


def flagsmith_engine() -> AsyncEngine | None:
    url = settings().flagsmith_database_url
    return _get("flagsmith", url) if url else None


def _get(name: str, url: str) -> AsyncEngine:
    if name not in _engines:
        _engines[name] = create_async_engine(settings().sa_url(url), pool_size=5, max_overflow=5, pool_pre_ping=True)
    return _engines[name]


async def apply_schema() -> None:
    async with engine().begin() as conn:
        for stmt in SCHEMA.read_text().split(";\n"):
            if stmt.strip():
                await conn.execute(text(stmt))


async def fetch_all(sql: str, eng: AsyncEngine | None = None, **params: Any) -> list[dict]:
    async with (eng or engine()).connect() as conn:
        res = await conn.execute(text(sql), params)
        return [dict(r._mapping) for r in res]


async def fetch_one(sql: str, eng: AsyncEngine | None = None, **params: Any) -> dict | None:
    rows = await fetch_all(sql, eng, **params)
    return rows[0] if rows else None


async def execute(sql: str, eng: AsyncEngine | None = None, rows: list[dict] | None = None, **params: Any) -> None:
    async with (eng or engine()).begin() as conn:
        await conn.execute(text(sql), rows if rows is not None else params)
