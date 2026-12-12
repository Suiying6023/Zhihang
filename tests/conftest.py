"""Run each scenario against an isolated PostgreSQL database."""
from collections.abc import AsyncIterator
from uuid import uuid4

import asyncpg
import pytest_asyncio
from sqlalchemy.engine import make_url

from app.config import Settings


@pytest_asyncio.fixture
async def test_database_url() -> AsyncIterator[str]:
    url = make_url(Settings().database_url)
    name = f"zhihang_test_{uuid4().hex}"
    admin = await asyncpg.connect(url.set(drivername="postgresql").render_as_string(
        hide_password=False))
    try:
        await admin.execute(f'CREATE DATABASE "{name}"')
        try:
            yield url.set(database=name).render_as_string(hide_password=False)
        finally:
            await admin.execute(f'DROP DATABASE "{name}" WITH (FORCE)')
    finally:
        await admin.close()
