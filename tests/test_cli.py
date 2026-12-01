from pathlib import Path
from typing import Any

import psycopg
from typer.testing import CliRunner

from migration_toolkit.cli import app

ROOT = Path(__file__).parents[1]
runner = CliRunner()


def test_profile_runs() -> None:
    result = runner.invoke(app, ["profile", str(ROOT / "samples" / "legacy_customers.csv")])
    assert result.exit_code == 0
    assert "Company Name" in result.output


def test_full_migration_through_the_cli(pg: psycopg.Connection[Any]) -> None:
    spec, legacy = (
        str(ROOT / "mappings" / "customers.yaml"),
        str(ROOT / "samples" / "legacy_customers.csv"),
    )
    assert (
        runner.invoke(
            app, ["seed-target", str(ROOT / "samples" / "target_customers.csv")]
        ).exit_code
        == 0
    )

    dry = runner.invoke(app, ["load", spec, legacy, "--no-bank-check"])
    assert (
        dry.exit_code == 0 and "DRY RUN" in dry.output and "accounted for   285  OK" in dry.output
    )

    applied = runner.invoke(app, ["load", spec, legacy, "--no-bank-check", "--apply"])
    assert (
        "APPLIED" in applied.output
        and "annual value" in applied.output
        and "MISMATCH" not in applied.output
    )
    batch = applied.output.split("batch ")[1].split()[0]

    assert "reconciles" in runner.invoke(app, ["reconcile", batch]).output
    assert "Rolled back" in runner.invoke(app, ["rollback", batch]).output
    assert runner.invoke(app, ["rollback", batch]).exit_code == 2
    assert batch in runner.invoke(app, ["batches"]).output
