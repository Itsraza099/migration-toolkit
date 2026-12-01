"""Command line for the migration. Every write needs --apply; everything else is read-only.

migrate profile samples/legacy_customers.csv
migrate init-db && migrate seed-target samples/target_customers.csv
migrate load mappings/customers.yaml samples/legacy_customers.csv            # dry run
migrate load mappings/customers.yaml samples/legacy_customers.csv --apply
migrate reconcile <batch-id>
migrate rollback <batch-id>
"""

from __future__ import annotations

import csv
import uuid
from pathlib import Path
from typing import Annotated

import typer
from ukbankcheck import ModulusTables, TablesNotFoundError, load_tables

from migration_toolkit.db import connect, init_schema, seed_target
from migration_toolkit.loader import LoadReport, run_load
from migration_toolkit.mapping import load_spec
from migration_toolkit.profiling import profile
from migration_toolkit.reconcile import reconcile_batch
from migration_toolkit.rollback import RollbackError, rollback_batch

app = typer.Typer(help="Legacy CRM migration toolkit.", no_args_is_help=True)


def _read(path: Path) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8-sig") as fh:
        return list(csv.DictReader(fh))


@app.command("profile")
def profile_cmd(source: Path) -> None:
    """Show blanks, distinct counts and examples for every column."""
    for col in profile(_read(source)):
        typer.echo(
            f"{col.column:<20} blanks {col.blank_pct:>5}%  distinct {col.distinct:>4}  "
            f"e.g. {', '.join(col.examples)}"
        )


@app.command("init-db")
def init_db() -> None:
    """Create the CRM and migration tables (safe to run again)."""
    with connect() as conn:
        init_schema(conn)
    typer.echo("Schema ready.")


@app.command("seed-target")
def seed(source: Path) -> None:
    """Load the new CRM's existing customers (demo setup only)."""
    with connect() as conn:
        init_schema(conn)
        n = seed_target(conn, source)
    typer.echo(f"Seeded {n} existing customers.")


def _tables(skip: bool) -> ModulusTables | None:
    if skip:
        return None
    try:
        return load_tables()
    except TablesNotFoundError:
        typer.echo(
            "warning: Vocalink tables not found, so bank details get a format check only. "
            "Run `python -m ukbankcheck download` for full modulus checks.",
            err=True,
        )
        return None


def _print_report(r: LoadReport, show: int) -> None:
    title = "APPLIED" if r.mode == "apply" else "DRY RUN (nothing was changed)"
    typer.echo(f"{title} · batch {r.batch_id}")
    typer.echo(f"  rows read     {r.rows_read:>5}")
    for label, n in (
        ("inserted", r.inserted),
        ("updated", r.updated),
        ("linked", r.linked),
        ("unchanged", r.unchanged),
        ("for review", r.review),
        ("rejected", r.rejected),
    ):
        typer.echo(f"  {label:<13} {n:>5}")
    status = "OK" if r.accounted_for == r.rows_read else "MISMATCH"
    typer.echo(f"  accounted for {r.accounted_for:>5}  {status}")
    value_status = "OK" if r.source_value == r.loaded_value else "MISMATCH"
    typer.echo(
        f"  annual value  source £{r.source_value:,.2f} · "
        f"in CRM £{r.loaded_value:,.2f}  {value_status}"
    )
    if r.reviews:
        typer.echo(f"\nNeeds a person ({len(r.reviews)}): possible duplicates")
        for legacy_id, name, candidate, score in r.reviews[:show]:
            typer.echo(f"  {legacy_id:<8} {name!r} ~ {candidate!r} ({score:.0f})")
    if r.rejects:
        typer.echo(f"\nRejected ({len(r.rejects)}):")
        for line, legacy_id, reason in r.rejects[:show]:
            typer.echo(f"  line {line:<4} {legacy_id or '-':<8} {reason}")
    if show < max(len(r.reviews), len(r.rejects)):
        typer.echo(f"  … (showing {show}; see migration.review_queue and migration.rejects)")


@app.command("load")
def load(
    spec_path: Path,
    source: Path,
    apply_changes: Annotated[bool, typer.Option("--apply", help="Write the changes")] = False,
    auto: Annotated[float, typer.Option(help="Match score that links automatically")] = 92,
    review: Annotated[float, typer.Option(help="Match score that needs a person")] = 84,
    no_bank_check: Annotated[bool, typer.Option(help="Format-check bank details only")] = False,
    show: Annotated[int, typer.Option(help="How many rejects/reviews to list")] = 10,
) -> None:
    """Load a legacy export. Without --apply this is a dry run: same logic, rolled back."""
    spec = load_spec(spec_path)
    with connect() as conn:
        init_schema(conn)
        report = run_load(
            conn,
            spec,
            source,
            apply_changes=apply_changes,
            tables=_tables(no_bank_check),
            auto_threshold=auto,
            review_threshold=review,
        )
    _print_report(report, show)


@app.command("reconcile")
def reconcile(batch_id: uuid.UUID) -> None:
    """Re-derive a batch's totals from the database and check they agree."""
    with connect() as conn:
        problems = reconcile_batch(conn, batch_id)
    if problems:
        typer.echo("DOES NOT RECONCILE:")
        for p in problems:
            typer.echo(f"  - {p}")
        raise typer.Exit(1)
    typer.echo(f"Batch {batch_id} reconciles.")


@app.command("rollback")
def rollback(batch_id: uuid.UUID) -> None:
    """Undo the latest applied batch exactly."""
    try:
        with connect() as conn:
            undone = rollback_batch(conn, batch_id)
    except RollbackError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(2) from exc
    typer.echo(
        f"Rolled back {batch_id}: removed {undone['insert']} inserted customers, "
        f"{undone['link']} links; restored {undone['update']} updated customers."
    )


@app.command("batches")
def batches() -> None:
    """List recent batches."""
    with connect() as conn:
        rows = conn.execute(
            "select batch_id, mode, status, started_at, rows_read, inserted, updated, linked, "
            "review, rejected from migration.batches order by started_at desc limit 20"
        ).fetchall()
    for bid, mode, status, started, read, ins, upd, lnk, rev, rej in rows:
        typer.echo(
            f"{bid}  {started:%Y-%m-%d %H:%M}  {mode:<7} {status:<11} read {read} · "
            f"+{ins} ~{upd} ={lnk} ?{rev} x{rej}"
        )
