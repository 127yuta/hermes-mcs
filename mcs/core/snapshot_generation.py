"""Track changes that require republication of the shared ledger snapshot."""


def mark_snapshot_dirty(db) -> None:
    """Advance the durable generation inside the caller's transaction.

    Notifications and roster invalidations share this counter. A change
    made during publication must survive clearing the earlier generation.
    Keep it separate from snapshot_meta's three-column contract.
    """
    db.execute(
        "INSERT INTO notification_meta(singleton,notify_dirty) "
        "VALUES(1,1) ON CONFLICT(singleton) DO UPDATE SET notify_dirty=notify_dirty+1")
