"""The target database: the new CRM's tables, plus the migration's own bookkeeping.

crm.customers        the new CRM's customers (some existed before the migration)
crm.legacy_links     legacy CustID -> customer. Several legacy records can point at one
                     customer (the old CRM often had the same company twice). `created`
                     links made the customer and keep it up to date; `matched` links point
                     at a customer that already existed, whose data is never overwritten
migration.batches    one row per load: file fingerprint, mode, counts, control totals
migration.changes    every change a batch made, with the row's state *before* it, so a
                     batch can be rolled back exactly
migration.review_queue  rows a person must decide on (possible duplicates)
migration.rejects    rows that couldn't be loaded, with the reason
"""

from __future__ import annotations

import csv
import os
from pathlib import Path
from typing import Any

import psycopg

SCHEMA_SQL = """
create schema if not exists crm;
create schema if not exists migration;

create table if not exists crm.customers (
    customer_id     bigint generated always as identity primary key,
    company_name    text not null,
    email           text,
    sort_code       text,
    account_number  text,
    bank_check      text,
    annual_value    numeric(12, 2),
    created_at      timestamptz not null default now(),
    updated_at      timestamptz not null default now()
);
create index if not exists customers_email on crm.customers (lower(email));

create table if not exists crm.legacy_links (
    legacy_id    text primary key,
    customer_id  bigint not null references crm.customers (customer_id),
    kind         text not null check (kind in ('created', 'matched')),
    batch_id     uuid not null,
    linked_at    timestamptz not null default now()
);

create table if not exists migration.batches (
    batch_id        uuid primary key,
    entity          text not null,
    source_file     text not null,
    source_sha256   text not null,
    mode            text not null check (mode in ('dry_run', 'apply')),
    status          text not null,
    started_at      timestamptz not null default now(),
    finished_at     timestamptz,
    rolled_back_at  timestamptz,
    rows_read       int,
    inserted        int,
    updated         int,
    linked          int,
    unchanged       int,
    review          int,
    rejected        int,
    source_value    numeric(14, 2),
    loaded_value    numeric(14, 2)
);

create table if not exists migration.changes (
    batch_id     uuid not null references migration.batches (batch_id),
    seq          int not null,
    legacy_id    text not null,
    customer_id  bigint not null,
    action       text not null check (action in ('insert', 'update', 'link')),
    before       jsonb,
    primary key (batch_id, seq)
);

create table if not exists migration.review_queue (
    batch_id      uuid not null references migration.batches (batch_id),
    legacy_id     text not null,
    candidate_id  bigint not null,
    score         numeric(5, 1) not null,
    source_row    jsonb not null,
    primary key (batch_id, legacy_id)
);

create table if not exists migration.rejects (
    batch_id   uuid not null references migration.batches (batch_id),
    line       int not null,
    legacy_id  text,
    reason     text not null,
    source_row jsonb not null,
    primary key (batch_id, line)
);
"""


def connect() -> psycopg.Connection[Any]:
    """autocommit=True makes every `with conn.transaction():` a real, separate transaction."""
    return psycopg.connect(
        host=os.environ.get("PGHOST", "localhost"),
        port=int(os.environ.get("PGPORT", "5433")),
        user=os.environ.get("PGUSER", "crm"),
        password=os.environ.get("PGPASSWORD", "crm"),
        dbname=os.environ.get("PGDATABASE", "crm"),
        autocommit=True,
    )


def init_schema(conn: psycopg.Connection[Any]) -> None:
    with conn.transaction():
        conn.execute(SCHEMA_SQL)


def seed_target(conn: psycopg.Connection[Any], path: Path) -> int:
    """Load the new CRM's existing customers (demo only; a real target already has them)."""
    with path.open(newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    with conn.transaction():
        for r in rows:
            conn.execute(
                "insert into crm.customers (company_name, email, sort_code, account_number, "
                "bank_check, annual_value) values (%s, %s, %s, %s, 'valid', %s)",
                (
                    r["company_name"],
                    r["email"],
                    r["sort_code"],
                    r["account_number"],
                    r["annual_value"],
                ),
            )
    return len(rows)


def reset(conn: psycopg.Connection[Any]) -> None:
    """Drop everything (demo and tests only)."""
    with conn.transaction():
        conn.execute("drop schema if exists crm, migration cascade")
