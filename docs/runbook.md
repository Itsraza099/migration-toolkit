# Cutover runbook: legacy CRM → new CRM

The plan for the day we switch off the old CRM. Every step has an owner, a check, and a
way back. Commands assume `mappings/customers.yaml` and the final export `legacy.csv`.

## Before cutover (rehearse at least twice)

| # | Step | Command / check | Pass criteria |
|---|---|---|---|
| 1 | Profile the export | `migrate profile legacy.csv` | No surprise columns; blank rates match last rehearsal |
| 2 | Business signs off the mapping | review `mappings/customers.yaml` | Signed off in writing |
| 3 | Dry run | `migrate load … legacy.csv` | "accounted for … OK"; annual value OK |
| 4 | Work the reject list | `select * from migration.rejects where batch_id = …` | Every reject fixed at source or accepted as "won't migrate" |
| 5 | Work the review queue | `select * from migration.review_queue where batch_id = …` | Every possible duplicate decided by a person |
| 6 | Rehearse the rollback | apply to a copy, then `migrate rollback <batch>` | CRM identical to before (row counts and a value total) |

## Cutover day

| # | Step | Check | Go / no-go |
|---|---|---|---|
| 1 | Freeze the old CRM (read-only) | No edits after the freeze time | Freeze confirmed by the CRM owner |
| 2 | Take the final export and record its fingerprint | `shasum -a 256 legacy.csv` | Matches the batch's `source_sha256` after loading |
| 3 | Back up the new CRM | database snapshot | Snapshot restorable |
| 4 | Final dry run | `migrate load …` | Counts within 1% of the last rehearsal, else stop and investigate |
| 5 | Apply | `migrate load … --apply` | "accounted for … OK" and annual value OK |
| 6 | Reconcile | `migrate reconcile <batch>` | "reconciles" |
| 7 | Smoke checks | 10 random migrated customers checked by hand in the new CRM's UI | 10/10 correct |
| 8 | Go live | switch users to the new CRM | Sign-off from the business owner |

## Rollback plan

Roll back if **any** of these happen before go-live sign-off: reconcile fails, a smoke check
fails, or the business owner calls it.

1. `migrate rollback <batch>`: removes every customer and link the batch created and restores
   every customer it changed, exactly, from the before-images in `migration.changes`.
2. `migrate reconcile <batch>`: must report "reconciles" (nothing from the batch remains).
3. Unfreeze the old CRM, and record what went wrong before the next attempt.

Batches roll back newest first: the toolkit refuses to undo an older batch while a newer one
is still applied. If the database itself is damaged, restore the snapshot from step 3.

## After go-live

- Keep `migration.*` tables for at least 90 days: they're the audit trail of what moved, what
  was rejected, and why.
- Decide the review queue leftovers within two weeks; each becomes a small follow-up load.
