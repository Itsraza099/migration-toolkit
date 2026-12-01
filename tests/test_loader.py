"""The load, end to end against Postgres: matching, dry runs, re-runs, rollback, reconcile."""

from pathlib import Path
from typing import Any

import psycopg
import pytest

from migration_toolkit.db import seed_target
from migration_toolkit.loader import run_load
from migration_toolkit.mapping import load_spec
from migration_toolkit.reconcile import reconcile_batch
from migration_toolkit.rollback import RollbackError, rollback_batch
from tests.conftest import INVALID, TABLES, VALID, write_csv

SPEC = load_spec(Path(__file__).parents[1] / "mappings" / "customers.yaml")
HEADER = ["CustID", "Company Name", "Contact Email", "Sort Code", "Account No", "Annual Value"]


@pytest.fixture
def target(pg: psycopg.Connection[Any], tmp_path: Path) -> psycopg.Connection[Any]:
    seed = write_csv(
        tmp_path / "target.csv",
        ["company_name", "email", "sort_code", "account_number", "annual_value"],
        [
            ["Northwind Traders Ltd", "accounts@northwind.example", *VALID, "5000"],
            ["Acme Foods", "", "", "", "1000"],
        ],
    )
    seed_target(pg, seed)
    return pg


@pytest.fixture
def legacy(tmp_path: Path) -> Path:
    return write_csv(
        tmp_path / "legacy.csv",
        HEADER,
        [
            [
                "1",
                "Something Else Entirely",
                "ACCOUNTS@NORTHWIND.EXAMPLE",
                "",
                "",
                "100",
            ],  # email -> link
            ["2", "Acme Foods Group", "", "", "", "200"],  # suffix differs -> review
            ["3", "Brightwater Studio", "", *VALID, "£1,500"],  # new
            ["4", "Brightwatre Studio", "", "", "", ""],  # typo duplicate of 3 -> link
            ["5", "Bad Bank Ltd", "", *INVALID, "50"],  # fails modulus check -> reject
            ["6", "", "", "", "", "10"],  # no name -> reject
        ],
    )


def _snapshot(conn: psycopg.Connection[Any]) -> list[tuple[Any, ...]]:
    return conn.execute(
        "select customer_id, company_name, email, sort_code, account_number, bank_check, "
        "annual_value from crm.customers order by customer_id"
    ).fetchall()


def test_every_row_lands_in_the_right_place(target: psycopg.Connection[Any], legacy: Path) -> None:
    r = run_load(target, SPEC, legacy, apply_changes=True, tables=TABLES)
    assert (r.inserted, r.linked, r.review, r.rejected) == (1, 2, 1, 2)
    assert r.accounted_for == r.rows_read == 6
    reasons = " | ".join(reason for _, _, reason in r.rejects)
    assert "'Company Name' is blank" in reasons and "modulus check" in reasons
    # The typo'd duplicate linked to the customer created two rows earlier in the same file.
    links = dict(target.execute("select legacy_id, kind from crm.legacy_links").fetchall())
    assert links == {"1": "matched", "3": "created", "4": "matched"}


def test_dry_run_changes_nothing_but_reports_the_same(
    target: psycopg.Connection[Any], legacy: Path
) -> None:
    before = _snapshot(target)
    dry = run_load(target, SPEC, legacy, apply_changes=False, tables=TABLES)
    assert _snapshot(target) == before
    assert target.execute("select count(*) from crm.legacy_links").fetchone() == (0,)
    real = run_load(target, SPEC, legacy, apply_changes=True, tables=TABLES)
    assert (dry.inserted, dry.linked, dry.review, dry.rejected) == (
        real.inserted,
        real.linked,
        real.review,
        real.rejected,
    )


def test_rerunning_the_same_file_changes_nothing(
    target: psycopg.Connection[Any], legacy: Path
) -> None:
    run_load(target, SPEC, legacy, apply_changes=True, tables=TABLES)
    before = _snapshot(target)
    again = run_load(target, SPEC, legacy, apply_changes=True, tables=TABLES)
    assert (again.inserted, again.updated, again.linked) == (0, 0, 0)
    assert _snapshot(target) == before


def test_linking_fills_blanks_but_never_overwrites(
    target: psycopg.Connection[Any], legacy: Path
) -> None:
    run_load(target, SPEC, legacy, apply_changes=True, tables=TABLES)
    northwind = target.execute(
        "select company_name, annual_value from crm.customers "
        "where email = 'accounts@northwind.example'"
    ).fetchone()
    assert northwind == ("Northwind Traders Ltd", 5000)  # the new CRM's data wins


def test_a_source_change_updates_the_customer_it_created(
    target: psycopg.Connection[Any], legacy: Path, tmp_path: Path
) -> None:
    run_load(target, SPEC, legacy, apply_changes=True, tables=TABLES)
    changed = write_csv(
        tmp_path / "v2.csv", HEADER, [["3", "Brightwater Studio", "", *VALID, "2000"]]
    )
    r = run_load(target, SPEC, changed, apply_changes=True, tables=TABLES)
    assert r.updated == 1
    value = target.execute(
        "select annual_value from crm.customers where company_name = 'Brightwater Studio'"
    ).fetchone()
    assert value == (2000,)


def test_rollback_restores_the_exact_previous_state(
    target: psycopg.Connection[Any], legacy: Path
) -> None:
    before = _snapshot(target)
    r = run_load(target, SPEC, legacy, apply_changes=True, tables=TABLES)
    rollback_batch(target, r.batch_id)
    assert _snapshot(target) == before
    assert target.execute("select count(*) from crm.legacy_links").fetchone() == (0,)
    assert reconcile_batch(target, r.batch_id) == []


def test_only_the_latest_batch_can_be_rolled_back(
    target: psycopg.Connection[Any], legacy: Path
) -> None:
    first = run_load(target, SPEC, legacy, apply_changes=True, tables=TABLES)
    second = run_load(target, SPEC, legacy, apply_changes=True, tables=TABLES)
    with pytest.raises(RollbackError, match="roll back"):
        rollback_batch(target, first.batch_id)
    rollback_batch(target, second.batch_id)
    rollback_batch(target, first.batch_id)
    with pytest.raises(RollbackError, match="rolled_back"):
        rollback_batch(target, first.batch_id)


def test_reconcile_catches_a_changed_value(target: psycopg.Connection[Any], legacy: Path) -> None:
    r = run_load(target, SPEC, legacy, apply_changes=True, tables=TABLES)
    assert reconcile_batch(target, r.batch_id) == []
    # Someone edits a migrated customer's value by hand after the load.
    target.execute(
        "update crm.customers set annual_value = annual_value + 1 "
        "where company_name = 'Brightwater Studio'"
    )
    assert any("annual value" in p for p in reconcile_batch(target, r.batch_id))


def test_reconcile_catches_a_deleted_link(target: psycopg.Connection[Any], legacy: Path) -> None:
    r = run_load(target, SPEC, legacy, apply_changes=True, tables=TABLES)
    target.execute("delete from crm.legacy_links where legacy_id = '1'")
    assert any("links" in p for p in reconcile_batch(target, r.batch_id))


def test_row_order_does_not_change_the_outcome(
    target: psycopg.Connection[Any], legacy: Path, tmp_path: Path
) -> None:
    lines = legacy.read_text().splitlines()
    reversed_file = tmp_path / "reversed.csv"
    reversed_file.write_text("\n".join([lines[0], *reversed(lines[1:])]) + "\n")
    forward = run_load(target, SPEC, legacy, apply_changes=False, tables=TABLES)
    backward = run_load(target, SPEC, reversed_file, apply_changes=False, tables=TABLES)
    assert (forward.inserted + forward.linked, forward.review, forward.rejected) == (
        backward.inserted + backward.linked,
        backward.review,
        backward.rejected,
    )
