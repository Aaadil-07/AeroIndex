"""asyncpg pool + schema bootstrap."""
import json
from pathlib import Path

import asyncpg

SCHEMA_FILE = Path(__file__).resolve().parent.parent / "schema.sql"


async def _init_connection(conn: asyncpg.Connection):
    # return/accept JSON(B) as Python objects instead of strings
    for typ in ("json", "jsonb"):
        await conn.set_type_codec(typ, encoder=json.dumps, decoder=json.loads, schema="pg_catalog")


async def create_pool(dsn: str) -> asyncpg.Pool:
    pool = await asyncpg.create_pool(dsn, min_size=1, max_size=10, init=_init_connection, command_timeout=30)
    async with pool.acquire() as conn:
        await conn.execute(SCHEMA_FILE.read_text(encoding="utf-8"))
    return pool
