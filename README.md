# Migration Toolkit

**Move customer data out of a legacy CRM without losing, duplicating or corrupting a record,
and prove it.** Profile, map, dry-run, upsert, de-duplicate and reconcile, with a rollback plan.

[![CI](https://github.com/Itsraza099/migration-toolkit/actions/workflows/ci.yml/badge.svg)](https://github.com/Itsraza099/migration-toolkit/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.12-blue)
![Licence](https://img.shields.io/badge/licence-MIT-lightgrey)

| | |
|---|---|
| **Problem** | Migrations fail quietly: rows go missing, the same company appears three times, and there's no way back. |
| **Solution** | A config-driven pipeline where every run can be a dry run, every load can be re-run safely, and totals are reconciled before cutover. |
| **Shows** | Data profiling, source-to-target mapping, dry runs, upserts, fuzzy matching with confidence scores, control totals, cutover and rollback |
| **Stack** | Python · Typer · Pydantic · rapidfuzz · Postgres |

## What a dry run looks like

```text
$ migrate load mappings/customers.yaml samples/legacy_customers.csv
DRY RUN (nothing was changed) · batch 5cd56b43-…
  rows read       285
  inserted        151
  updated           0
  linked           63
  unchanged         0
  for review       26
  rejected         45
  accounted for   285  OK
  annual value  source £4,295,750.00 · in CRM £4,295,750.00  OK

Needs a person (26): possible duplicates
  10061    'SAFFRON CONSULTING LIMITED' ~ 'Saffron Consulting Group' (85)
  10099    'Dovetail Print Ltd' ~ 'Dovetail Print Group' (85)
  …
Rejected (45):
  line 5    10014    bank details: fail the modulus check (probably a typo)
  line 11   10045    Contact Email: 'hello at juniperengineering.example' is not an email address
  …
```

Run it again with `--apply`, then again: the second run changes nothing.

## Pipeline

```mermaid
flowchart LR
    SRC[Legacy CSV export] --> P[Profile]
    P --> M[Map with YAML spec]
    M --> B[Bank details<br/>modulus check]
    B --> DR{Dry run =<br/>real load, rolled back}
    DR -->|--apply| L[Link, insert or update<br/>with before-images]
    L --> FM[Match: email, then<br/>fuzzy name: auto / review / new]
    L --> REC[Reconcile from<br/>the database]
    REC --> CUT[Cutover or rollback]
```

## Engineering highlights

- **The dry run is the real load, rolled back.** Same code, one transaction, cancelled at the
  end, so the rehearsal can't drift from what `--apply` will do.
  ([loader.py](src/migration_toolkit/loader.py))
- **Re-runnable.** Running the same file twice changes nothing; CI checks this on every push.
- **Reversible.** Every change stores the row's state before it, so `migrate rollback`
  restores the exact previous CRM. Batches undo newest first, like a stack.
- **Duplicates are scored, not guessed.** Email match first, then a company-name score that
  treats "Ltd" and "Limited" as equal, forgives typos, and sends a different suffix ("Acme
  Foods" vs "Acme Foods Group") to a person. On the sample: 63 linked, 26 for review.
  ([matching.py](src/migration_toolkit/matching.py))
- **Bank details are modulus-checked** with my own [ukbankcheck](https://github.com/Itsraza099/ukbankcheck)
  library, so typos are rejected now instead of failing as Direct Debits later.
- **Reconciliation re-derives everything from the database**, not from the loader's own
  report: rows in = outcomes out, change log, rejects, review queue, links, and money.
- **A cutover runbook** with go/no-go checks and a rollback plan: [docs/runbook.md](docs/runbook.md).
- Reasoning and rejected alternatives: [decision 0001](docs/decisions/0001-config-driven-migration.md),
  [decision 0002](docs/decisions/0002-safe-load-design.md).

## Proving it's correct

| Break it on purpose | What catches it | Status |
|---|---|---|
| Run the same file twice | Second run inserts, updates and links nothing | ✅ tested, and checked in CI |
| Roll back a batch | CRM identical to before (every column of every customer) | ✅ tested |
| Roll back an older batch while a newer one is applied | Refused: newest first | ✅ tested |
| Edit a migrated customer's value by hand after the load | Reconcile flags the annual value | ✅ tested |
| Delete a legacy link | Reconcile flags the missing link | ✅ tested |
| Reverse the order of the export | Same outcomes | ✅ tested |
| A duplicate fills in a blank value | First dry run was £11,800 out; reconciliation caught it before anything was applied | ✅ found and fixed |

## Build progress

- [x] Profiling and YAML mapping specs, with money and email cleaning
- [x] Dry run, apply, re-run, rollback and reconcile against Postgres
- [x] Fuzzy matching with confidence bands and a review queue
- [x] Bank-detail checks with [ukbankcheck](https://github.com/Itsraza099/ukbankcheck)
- [x] Cutover runbook and rollback plan
- [x] CI rehearses the whole migration end to end on every push

## How I worked

Each choice has a [decision record](docs/decisions/); the [glossary](docs/glossary.md) is my
own explanation of each concept. See all projects on [my profile](https://github.com/Itsraza099).

<details>
<summary><b>Run locally</b></summary>

Needs [uv](https://docs.astral.sh/uv/) and Docker.

```bash
cp .env.example .env
make install
make db                                  # Postgres on port 5433
uv run python -m ukbankcheck download    # Vocalink tables for real bank checks
make demo                                # seed the new CRM, dry run, then apply
uv run migrate batches                   # find the batch id
uv run migrate reconcile <batch-id>
uv run migrate rollback <batch-id>
make check                               # lint, types, 38 tests
```
</details>
