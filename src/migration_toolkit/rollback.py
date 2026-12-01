"""Undo an applied batch exactly, using the before-images in migration.changes.

Only the most recent applied batch can be rolled back. Undoing an older one could clobber
changes a later batch made to the same customers, so batches are undone newest first,
like a stack.
"""

from __future__ import annotations

import uuid
from typing import Any

import psycopg

from migration_toolkit.loader import FIELDS


class RollbackError(RuntimeError):
    pass


def rollback_batch(conn: psycopg.Connection[Any], batch_id: uuid.UUID) -> dict[str, int]:
    undone = {"insert": 0, "update": 0, "link": 0}
    with conn.transaction():
        batch = conn.execute(
            "select mode, status from migration.batches where batch_id = %s for update",
            (batch_id,),
        ).fetchone()
        if batch is None:
            raise RollbackError(f"no batch {batch_id}")
        if batch[0] != "apply" or batch[1] != "applied":
            raise RollbackError(f"batch {batch_id} is {batch[1]}, not an applied batch")
        latest = conn.execute(
            "select batch_id from migration.batches where status = 'applied' "
            "order by started_at desc limit 1"
        ).fetchone()
        if latest is None or latest[0] != batch_id:
            newer = latest[0] if latest else "?"
            raise RollbackError(
                f"batch {batch_id} isn't the latest applied batch; roll back {newer} first"
            )

        changes = conn.execute(
            "select legacy_id, customer_id, action, before from migration.changes "
            "where batch_id = %s order by seq desc",
            (batch_id,),
        ).fetchall()
        for legacy_id, customer_id, action, before in changes:
            if action in ("insert", "link"):
                conn.execute("delete from crm.legacy_links where legacy_id = %s", (legacy_id,))
            if action == "insert":
                conn.execute("delete from crm.customers where customer_id = %s", (customer_id,))
            else:  # update or link: put the customer back exactly as it was
                conn.execute(
                    f"update crm.customers set {', '.join(f'{k} = %s' for k in FIELDS)}, "
                    "updated_at = now() where customer_id = %s",
                    (*[before[k] for k in FIELDS], customer_id),
                )
            undone[action] += 1
        conn.execute("delete from migration.review_queue where batch_id = %s", (batch_id,))
        conn.execute(
            "update migration.batches set status = 'rolled_back', rolled_back_at = now() "
            "where batch_id = %s",
            (batch_id,),
        )
    return undone
