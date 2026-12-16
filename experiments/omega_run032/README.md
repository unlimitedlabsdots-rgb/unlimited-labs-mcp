# OMEGA RUN-032 — RUN-030 to RUN-031 SQLite migration

This folder contains an explicit migration utility and its CI regression coverage.

## Safety contract

- The utility creates a consistent SQLite online backup before attempting the migration. This is a restoreable database backup, not a byte-for-byte copy of the database file.
- It refuses to overwrite an existing backup path.
- It acquires `BEGIN IMMEDIATE` and compares the live database fingerprint with the backup snapshot before making schema changes.
- It migrates only the known RUN-030 schema. Unknown columns, generated columns, custom CHECK/FK/COLLATE/DEFAULT clauses, STRICT/WITHOUT ROWID tables, custom indexes, triggers, views, orphan rows, missing log rows, or hash/receipt conflicts cause an abort and transaction rollback.
- It preserves `highwater`, effect receipts, payload hashes, fences, and the historical `sqlite_sequence` high-water mark, including IDs above the maximum surviving log row. If opening the source database fails after backup reservation, the empty reservation is removed.
- Schema changes, replacement tables, and the schema-version marker are committed in one SQLite transaction.
- Re-entry on a version-2 database is a no-op. A version-2 database created before the marker existed can be adopted only after structural checks.
- No production database is opened or changed by CI; tests use temporary databases only.

## Use

Call the function explicitly from a controlled maintenance process:

```python
from migrate_v030_to_v031 import migrate_v030_to_v031

result = migrate_v030_to_v031(
    "/path/to/receiver.sqlite",
    backup_path="/path/to/receiver.pre-run032.sqlite",
)
print(result)
```

The default backup path is `<db_path>.pre-run032.bak`. If that path already exists, choose another path rather than overwriting it.

## Verification

The CI suite imports this module from `experiments/omega_run032` and runs `tests/test_omega_run032_migration.py`. It covers M0-M25, adoption of an existing RUN-031 schema, custom-index rejection, DDL drift and declared-type rejection, AUTOINCREMENT high-water preservation, concurrent-write detection including sqlite_sequence, and failed-source-open backup cleanup. It does not execute against any live or production database.

A green repository CI run is evidence only for the test suite at that commit. It does not authorize or perform a production migration, deployment, merge, or release.

## Manual reconciliation

If migration raises `MigrationError`, preserve both the source database and generated backup. Do not repair rows automatically. Investigate the inconsistency and create a separately reviewed reconciliation plan.
