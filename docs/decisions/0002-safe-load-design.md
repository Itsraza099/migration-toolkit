# 0002. How the load stays safe: rehearsable, re-runnable, reversible, provable

- Status: Proposed
- Date: 2026-12-01

## Context
Moving customers from a legacy CRM into a new one that already has customers. The export
has duplicates, typos, bad bank details and spreadsheet damage. The business needs to see
exactly what will happen before it happens, be able to undo it, and trust the totals.

## Decision
- **The dry run is the real load, rolled back.** One code path runs inside a transaction;
  without `--apply` it rolls back at the end. The dry-run report can't drift from what
  `--apply` does, because it's the same code.
- **Legacy IDs live in a link table** (`crm.legacy_links`), not on the customer, so two
  legacy records for one company can both point at it. Links are `created` (this record
  made the customer and keeps it current) or `matched` (the customer already existed).
- **Matching, in order:** already linked → exact email → fuzzy company name. The name score
  compares the core name character by character after normalising legal suffixes ("Ltd" =
  "Limited"), and is capped inside the review band when suffixes differ ("Acme Foods" vs
  "Acme Foods Group" may be sister companies). 92+ links automatically, 84–92 goes to a
  person, below 84 is a new customer.
- **Review-band rows are held back until every other row is in**, then matched against the
  complete set, so the outcome doesn't depend on row order.
- **The new CRM's data wins.** Linking only fills in blanks. A `created` link can update its
  customer, but a blank in the source never erases a value.
- **Every change stores a before-image**, so `rollback` restores the exact previous state.
  Batches roll back newest first, like a stack.
- **Bank details are modulus-checked** (ukbankcheck); failures are rejected with a reason
  rather than loaded and discovered later as failed Direct Debits.
- **Reconcile re-derives everything from the database**, not from the loader's own report:
  rows read = sum of outcomes, change log counts, rejects, review queue, links still present,
  and annual value in the CRM equals the value the source supplied.

## Alternatives considered
- **A separate dry-run code path** that simulates the load: easy to let drift from the real
  thing, which is exactly what a rehearsal must not do.
- **`legacy_id` column on the customer:** can't represent two legacy records for one company.
- **Token-sort name matching:** shared legal suffixes inflated scores; on the sample it sent 72
  rows to review, most clearly different companies ("Redwood Health" vs "Redwood Dental").
  Core-name scoring sends 26, all genuinely ambiguous.
- **Database snapshot as the only rollback:** works, but restores *everything*, including
  changes other people made to the CRM since the load. Before-images undo only this batch.

## Consequences
- The whole load is one transaction: fine for thousands of rows; for millions it would
  need chunking (commit per chunk, with the change log making each chunk reversible).
- Fuzzy matching compares every row with every customer: O(rows × customers). Fine here;
  at 100× it would need blocking (only compare names sharing a first letter or token).

## Found while building
- The first dry run showed annual value out by £11,800: a duplicate filling a blank value
  wasn't being counted as source value. Reconciliation caught it before anything was applied.
- Re-running the same file first produced 5 updates and 1 link. Two causes: a created record
  "correcting" values its duplicate had filled back to blank, and review results depending on
  row order. Both fixed; a re-run now changes nothing, and CI checks it on every push.
