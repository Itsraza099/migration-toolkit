"""Load a legacy export into the new CRM: dry run by default, re-runnable, reversible.

For each source row, in order:

1. Map it with the YAML spec and check its bank details. Failures are rejected with a
   reason (migration.rejects) and nothing else happens to them.
2. Decide where it goes:
   - legacy ID already linked to a customer it **created** -> update that customer if
     anything changed, otherwise "unchanged" (so re-running a file changes nothing)
   - legacy ID linked to a customer it **matched** -> unchanged (the new CRM's data wins)
   - same email as an existing customer -> link to it (deterministic match first)
   - fuzzy company-name match: confident -> link; uncertain -> review queue; none -> insert
   Matching includes customers inserted earlier in the same batch, which is how the old
   CRM's duplicates get caught.
3. Every insert, update and link is written to migration.changes with the row's state
   *before* the change, so the batch can be rolled back exactly.

The dry run is not a separate code path: it runs the whole load in one transaction and
rolls it back at the end. What the dry run reports is what --apply would do.
"""

from __future__ import annotations

import csv
import hashlib
import io
import uuid
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

import psycopg
from psycopg.types.json import Jsonb
from ukbankcheck import ModulusTables

from migration_toolkit.banking import BankDetailsError, check_bank
from migration_toolkit.mapping import MappingError, MappingSpec, apply
from migration_toolkit.matching import Band, best_match

FIELDS = ("company_name", "email", "sort_code", "account_number", "bank_check", "annual_value")

# Annual value in the CRM that this batch supplied: customers it inserted or updated, plus
# customers whose blank value it filled in when linking a duplicate.
LOADED_VALUE_SQL = """
    select coalesce(sum(c.annual_value), 0) from crm.customers c
    where c.customer_id in (
        select customer_id from migration.changes
        where batch_id = %s
          and (action in ('insert', 'update')
               or (action = 'link' and before ->> 'annual_value' is null))
    )
"""


@dataclass
class LoadReport:
    batch_id: uuid.UUID
    mode: str
    rows_read: int = 0
    inserted: int = 0
    updated: int = 0
    linked: int = 0
    unchanged: int = 0
    review: int = 0
    rejected: int = 0
    source_value: Decimal = Decimal(0)
    loaded_value: Decimal = Decimal(0)
    rejects: list[tuple[int, str, str]] = field(default_factory=list)
    reviews: list[tuple[str, str, str, float]] = field(default_factory=list)

    @property
    def accounted_for(self) -> int:
        return (
            self.inserted
            + self.updated
            + self.linked
            + self.unchanged
            + self.review
            + self.rejected
        )


class _Rollback(Exception):
    """Raised at the end of a dry run to roll the transaction back."""


def run_load(
    conn: psycopg.Connection[Any],
    spec: MappingSpec,
    source: Path,
    *,
    apply_changes: bool = False,
    tables: ModulusTables | None = None,
    auto_threshold: float = 92,
    review_threshold: float = 84,
) -> LoadReport:
    raw = source.read_bytes()
    rows = list(csv.DictReader(io.StringIO(raw.decode("utf-8-sig"))))
    report = LoadReport(batch_id=uuid.uuid4(), mode="apply" if apply_changes else "dry_run")
    bid = report.batch_id

    try:
        with conn.transaction():
            conn.execute(
                "insert into migration.batches (batch_id, entity, source_file, source_sha256, "
                "mode, status) values (%s, %s, %s, %s, %s, 'running')",
                (bid, spec.entity, source.name, hashlib.sha256(raw).hexdigest(), report.mode),
            )
            _load_rows(conn, spec, rows, report, tables, auto_threshold, review_threshold)
            conn.execute(
                """update migration.batches set status = %s, finished_at = now(),
                   rows_read = %s, inserted = %s, updated = %s, linked = %s, unchanged = %s,
                   review = %s, rejected = %s, source_value = %s, loaded_value = %s
                   where batch_id = %s""",
                (
                    "applied" if apply_changes else "dry_run",
                    report.rows_read,
                    report.inserted,
                    report.updated,
                    report.linked,
                    report.unchanged,
                    report.review,
                    report.rejected,
                    report.source_value,
                    report.loaded_value,
                    bid,
                ),
            )
            if not apply_changes:
                raise _Rollback
    except _Rollback:
        # Keep a record that the rehearsal happened, without any of its changes.
        with conn.transaction():
            conn.execute(
                """insert into migration.batches (batch_id, entity, source_file, source_sha256,
                   mode, status, finished_at, rows_read, inserted, updated, linked, unchanged,
                   review, rejected, source_value, loaded_value)
                   values (%s, %s, %s, %s, 'dry_run', 'dry_run', now(),
                           %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                (
                    bid,
                    spec.entity,
                    source.name,
                    hashlib.sha256(raw).hexdigest(),
                    report.rows_read,
                    report.inserted,
                    report.updated,
                    report.linked,
                    report.unchanged,
                    report.review,
                    report.rejected,
                    report.source_value,
                    report.loaded_value,
                ),
            )
    return report


def _load_rows(
    conn: psycopg.Connection[Any],
    spec: MappingSpec,
    rows: list[dict[str, str]],
    report: LoadReport,
    tables: ModulusTables | None,
    auto_threshold: float,
    review_threshold: float,
) -> None:
    bid = report.batch_id
    names: dict[int, str] = {}
    emails: dict[str, int] = {}
    for cid, name, email in conn.execute(
        "select customer_id, company_name, lower(email) from crm.customers"
    ):
        names[cid] = name
        if email:
            emails.setdefault(email, cid)
    links = {
        lid: (cid, kind)
        for lid, cid, kind in conn.execute(
            "select legacy_id, customer_id, kind from crm.legacy_links"
        )
    }
    seq = 0
    deferred: list[tuple[dict[str, str], str, dict[str, str | None], Decimal]] = []

    def record(legacy_id: str, cid: int, action: str, before: dict[str, Any] | None) -> None:
        nonlocal seq
        seq += 1
        conn.execute(
            "insert into migration.changes (batch_id, seq, legacy_id, customer_id, action, before) "
            "values (%s, %s, %s, %s, %s, %s)",
            (bid, seq, legacy_id, cid, action, Jsonb(before) if before is not None else None),
        )

    def current(cid: int) -> dict[str, Any]:
        row = conn.execute(
            f"select {', '.join(FIELDS)} from crm.customers where customer_id = %s",
            (cid,),
        ).fetchone()
        assert row is not None
        return {k: (str(v) if v is not None else None) for k, v in zip(FIELDS, row, strict=True)}

    def update_existing(legacy_id: str, values: dict[str, str | None]) -> None:
        cid, kind = links[legacy_id]
        before = current(cid)
        # The source can change a value but never blank one out: a duplicate may have
        # filled it in, and erasing it would make every re-run flip it back and forth.
        merged = {k: values[k] if values[k] is not None else before[k] for k in FIELDS}
        if kind == "matched" or before == merged:
            report.unchanged += 1
            return
        conn.execute(
            f"update crm.customers set {', '.join(f'{k} = %s' for k in FIELDS)}, "
            "updated_at = now() where customer_id = %s",
            (*[merged[k] for k in FIELDS], cid),
        )
        record(legacy_id, cid, "update", before)
        report.updated += 1
        report.source_value += Decimal(merged["annual_value"] or 0)

    def place(
        row: dict[str, str],
        legacy_id: str,
        values: dict[str, str | None],
        amount: Decimal,
        final: bool,
    ) -> bool:
        """Match the row to a customer or insert it. Returns False if it was held back."""
        email = values["email"]
        match_id: int | None
        if email and email in emails:  # deterministic match first
            match_id, band, score = emails[email], Band.AUTO, 100.0
        else:
            m = best_match(values["company_name"] or "", names, auto_threshold, review_threshold)
            match_id = m.candidate_id
            band, score = m.band, m.score

        if band is Band.REVIEW and match_id is not None:
            if not final:
                return False
            report.review += 1
            report.reviews.append((legacy_id, values["company_name"] or "", names[match_id], score))
            conn.execute(
                "insert into migration.review_queue (batch_id, legacy_id, candidate_id, score, "
                "source_row) values (%s, %s, %s, %s, %s)",
                (bid, legacy_id, match_id, round(score, 1), Jsonb(row)),
            )
            return True

        if band is Band.AUTO and match_id is not None:
            # Link to the existing customer. Only fill in what it's missing; never overwrite.
            before = current(match_id)
            fills = {k: values[k] for k in FIELDS if before[k] is None and values[k] is not None}
            if fills:
                conn.execute(
                    f"update crm.customers set {', '.join(f'{k} = %s' for k in fills)}, "
                    "updated_at = now() where customer_id = %s",
                    (*fills.values(), match_id),
                )
            conn.execute(
                "insert into crm.legacy_links (legacy_id, customer_id, kind, batch_id) "
                "values (%s, %s, 'matched', %s)",
                (legacy_id, match_id, bid),
            )
            links[legacy_id] = (match_id, "matched")
            record(legacy_id, match_id, "link", before)
            report.linked += 1
            if "annual_value" in fills:  # money that came from this source row
                report.source_value += amount
            return True

        new_row = conn.execute(
            f"insert into crm.customers ({', '.join(FIELDS)}) "
            f"values ({', '.join(['%s'] * len(FIELDS))}) returning customer_id",
            [values[k] for k in FIELDS],
        ).fetchone()
        assert new_row is not None
        cid = int(new_row[0])
        conn.execute(
            "insert into crm.legacy_links (legacy_id, customer_id, kind, batch_id) "
            "values (%s, %s, 'created', %s)",
            (legacy_id, cid, bid),
        )
        links[legacy_id] = (cid, "created")
        names[cid] = values["company_name"] or ""
        if email:
            emails.setdefault(email, cid)
        record(legacy_id, cid, "insert", None)
        report.inserted += 1
        report.source_value += amount
        return True

    for line, row in enumerate(rows, start=2):  # line 1 is the header
        report.rows_read += 1
        legacy_id = (row.get(spec.source_key) or "").strip()
        try:
            mapped = apply(spec, row)
            bank = check_bank(mapped.get("sort_code"), mapped.get("account_number"), tables)
        except (MappingError, BankDetailsError) as exc:
            report.rejected += 1
            report.rejects.append((line, legacy_id, str(exc)))
            conn.execute(
                "insert into migration.rejects (batch_id, line, legacy_id, reason, source_row) "
                "values (%s, %s, %s, %s, %s)",
                (bid, line, legacy_id or None, str(exc), Jsonb(row)),
            )
            continue

        values: dict[str, str | None] = {
            "company_name": mapped["company_name"],
            "email": mapped.get("email"),
            "sort_code": bank.sort_code,
            "account_number": bank.account_number,
            "bank_check": bank.status,
            "annual_value": mapped.get("annual_value"),
        }
        amount = Decimal(values["annual_value"] or 0)

        if legacy_id in links:
            update_existing(legacy_id, values)
        elif not place(row, legacy_id, values, amount, final=False):
            # Review-band rows wait until every other row is in, then match against the
            # complete set, so the outcome doesn't depend on row order (and a re-run of the
            # same file reaches the same decision).
            deferred.append((row, legacy_id, values, amount))

    for row, legacy_id, values, amount in deferred:
        place(row, legacy_id, values, amount, final=True)

    # Loaded value, read back from the database rather than trusted from memory.
    loaded = conn.execute(LOADED_VALUE_SQL, (bid,)).fetchone()
    report.loaded_value = Decimal(loaded[0]) if loaded else Decimal(0)
