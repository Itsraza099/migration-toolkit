"""Shared fixtures.

Database tests run against a separate database (crm_test by default), created on first use
and wiped before each test, so they never touch the data you're working with. Locally they
skip if Postgres isn't running; in CI REQUIRE_DB=1 turns that into a failure.

Bank checks use a one-rule table built here (the spec's double-alternate worked example,
sort code 49-92-73), so no Vocalink download is needed.
"""

import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import psycopg
import pytest
from ukbankcheck import Method, ModulusTables, WeightRule

from migration_toolkit import db

TEST_DB = os.environ.get("TEST_PGDATABASE", "crm_test")
TABLES = ModulusTables(rules=(WeightRule(499273, 499273, Method.DBLAL, (2, 1) * 7),))
VALID = ("49-92-73", "12345678")  # passes the check
INVALID = ("49-92-73", "12345679")  # one digit off: fails


@pytest.fixture
def pg(monkeypatch: pytest.MonkeyPatch) -> Iterator[psycopg.Connection[Any]]:
    try:
        admin = db.connect()
    except psycopg.OperationalError:
        if os.environ.get("REQUIRE_DB") == "1":
            raise
        pytest.skip("Postgres not running (start it with `make db`)")
    if not admin.execute("select 1 from pg_database where datname = %s", (TEST_DB,)).fetchone():
        admin.execute(f'create database "{TEST_DB}"')
    admin.close()
    monkeypatch.setenv("PGDATABASE", TEST_DB)
    conn = db.connect()
    db.reset(conn)
    db.init_schema(conn)
    yield conn
    conn.close()


def write_csv(path: Path, header: list[str], rows: list[list[str]]) -> Path:
    lines = [",".join(header)] + [",".join(f'"{v}"' if "," in v else v for v in r) for r in rows]
    path.write_text("\n".join(lines) + "\n")
    return path
