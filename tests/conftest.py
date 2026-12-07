"""Pytest configuration ensuring Windows SelectorEventLoop compatibility with psycopg async."""

import asyncio
import selectors
import sys
from collections.abc import Callable, Iterator
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from sqlalchemy.engine import make_url

from app.config import Settings


def pytest_asyncio_loop_factories(
    config: pytest.Config, item: pytest.Item
) -> dict[str, Callable[[], asyncio.AbstractEventLoop]] | None:
    del config, item
    if sys.platform == "win32":
        return {"selector": lambda: asyncio.SelectorEventLoop(selectors.SelectSelector())}
    return None


@pytest.fixture(scope="session")
def test_database_url() -> Iterator[str]:
    """Give this run its own PostgreSQL database, including the checkpointer tables."""
    settings = Settings()
    name = f"zhihang_test_{uuid4().hex}"
    with psycopg.connect(settings.psycopg_database_url, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        try:
            url = make_url(settings.database_url).set(database=name)
            yield url.render_as_string(hide_password=False)
        finally:
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))
