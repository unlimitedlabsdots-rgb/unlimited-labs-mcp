"""Fail-closed, explicit SQLite migration from OMEGA RUN-030 to RUN-031."""
from __future__ import annotations
import hashlib
import os
import re
import sqlite3
from pathlib import Path

SCHEMA_VERSION = 2


class MigrationError(RuntimeError):
    """Unknown or inconsistent database; manual reconciliation is required."""


class ConcurrentModificationError(MigrationError):
    """The database changed after its safety backup was taken."""


def _connect(path):
    conn = sqlite3.connect(path, timeout=30, isolation_level=None)
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


def _tables(conn):
    return {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
    )}


def _cols(conn, table):
    return list(conn.execute(f'PRAGMA table_xinfo("{table}")'))


def _assert_known_table_ddl(conn, table, *, allow_fence_check=False):
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone()
    if not row or not row[0]:
        raise MigrationError(f"missing CREATE TABLE definition for {table}")
    sql = row[0]
    sql = re.sub(r"'(?:''|[^'])*'", "''", sql)
    sql = re.sub(r'"(?:""|[^"])*"|\[(?:[^\]]|\]\])*\]', "", sql)
    sql = re.sub(r"/\*.*?\*/|--[^\n]*", " ", sql, flags=re.S)
    if allow_fence_check:
        sql, removed = re.subn(
            r"\bCHECK\s*\(\s*fence\s*>\s*0\s*\)",
            "",
            sql,
            count=1,
            flags=re.I,
        )
        # RUN-031 tables created fresh include this CHECK; migrated v030
        # highwater is retained in place and may legitimately lack it.
    forbidden = re.search(
        r"\b(CHECK|REFERENCES|COLLATE|DEFAULT|GENERATED|STRICT|WITHOUT|"
        r"CONSTRAINT|DEFERRABLE|ON\s+CONFLICT)\b",
        sql,
        flags=re.I,
    )
    if forbidden:
        raise MigrationError(f"unsupported custom DDL clause in {table}")
    has_autoincrement = bool(re.search(r"\bAUTOINCREMENT\b", sql, flags=re.I))
    if has_autoincrement != (table == "effect_log"):
        raise MigrationError(f"unexpected AUTOINCREMENT definition in {table}")
    if conn.execute(f'PRAGMA foreign_key_list("{table}")').fetchall():
        raise MigrationError(f"unexpected foreign key in {table}")
    for column in _cols(conn, table):
        if column[4] is not None or (len(column) > 6 and column[6] != 0):
            raise MigrationError(f"unexpected default or generated column in {table}")


def _assert_column_types(conn, table, expected):
    actual = [(row[1], (row[2] or "").upper()) for row in _cols(conn, table)]
    if actual != expected:
        raise MigrationError(f"unexpected column types in {table}")


def _unique_sets(conn, table):
    result = set()
    for row in conn.execute(f'PRAGMA index_list("{table}")'):
        if row[2]:
            result.add(tuple(item[2] for item in conn.execute(
                f'PRAGMA index_info("{row[1]}")'
            )))
    return result


def _assert_no_auxiliary_objects(conn):
    objects = conn.execute("""
        SELECT type,name FROM sqlite_master
        WHERE type IN ('index','trigger','view') AND name NOT LIKE 'sqlite_%'
    """).fetchall()
    if objects:
        raise MigrationError("unknown custom index, trigger, or view; refusing to discard it")


def _fingerprint(conn):
    return hashlib.sha256("\n".join(conn.iterdump()).encode()).hexdigest()


def _validate_v2_rows(conn):
    if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
        raise MigrationError("SQLite integrity_check failed")
    invalid = conn.execute("""
        SELECT
          (SELECT COUNT(*) FROM highwater
           WHERE typeof(resource_id)!='text' OR trim(resource_id)=''
              OR typeof(fence)!='integer' OR fence<=0)
        + (SELECT COUNT(*) FROM effects
           WHERE typeof(resource_id)!='text' OR trim(resource_id)=''
              OR typeof(idempotency_key)!='text' OR trim(idempotency_key)=''
              OR typeof(payload_hash)!='text' OR length(payload_hash)!=64
              OR payload_hash GLOB '*[^0-9a-f]*'
              OR typeof(fence)!='integer' OR fence<=0
              OR typeof(receipt)!='text' OR trim(receipt)='')
        + (SELECT COUNT(*) FROM effect_log
           WHERE typeof(resource_id)!='text' OR trim(resource_id)=''
              OR typeof(idempotency_key)!='text' OR trim(idempotency_key)=''
              OR typeof(payload_hash)!='text' OR length(payload_hash)!=64
              OR payload_hash GLOB '*[^0-9a-f]*'
              OR typeof(receipt)!='text' OR trim(receipt)='')
    """).fetchone()[0]
    counts = (
        conn.execute("SELECT COUNT(*) FROM effects").fetchone()[0],
        conn.execute("SELECT COUNT(*) FROM effect_log").fetchone()[0],
    )
    mismatch = conn.execute("""
        SELECT COUNT(*) FROM effects e
        LEFT JOIN effect_log l
          ON l.resource_id=e.resource_id AND l.idempotency_key=e.idempotency_key
        WHERE l.seq IS NULL OR l.payload_hash!=e.payload_hash OR l.receipt!=e.receipt
    """).fetchone()[0]
    orphan = conn.execute("""
        SELECT COUNT(*) FROM effect_log l
        LEFT JOIN effects e
          ON e.resource_id=l.resource_id AND e.idempotency_key=l.idempotency_key
        WHERE e.resource_id IS NULL
    """).fetchone()[0]
    missing_highwater = conn.execute("""
        SELECT COUNT(*) FROM effects e
        LEFT JOIN highwater h ON h.resource_id=e.resource_id
        WHERE h.resource_id IS NULL OR e.fence>h.fence
    """).fetchone()[0]
    if invalid or counts[0] != counts[1] or mismatch or orphan or missing_highwater:
        raise MigrationError("RUN-031 data integrity/fencing invariant failed")


def _assert_v2(conn):
    _assert_no_auxiliary_objects(conn)
    if _tables(conn) != {"highwater", "effects", "effect_log", "schema_version"}:
        raise MigrationError("unexpected RUN-031 table set")
    if [r[1] for r in _cols(conn, "highwater")] != ["resource_id", "fence"]:
        raise MigrationError("unexpected RUN-031 highwater columns")
    if [r[1] for r in _cols(conn, "schema_version")] != ["version"]:
        raise MigrationError("unexpected schema_version columns")
    if [r[1] for r in _cols(conn, "effects")] != [
        "resource_id", "idempotency_key", "payload_hash", "fence", "receipt"
    ]:
        raise MigrationError("unexpected RUN-031 effects columns")
    if [r[1] for r in _cols(conn, "effect_log")] != [
        "seq", "resource_id", "idempotency_key", "payload_hash", "receipt"
    ]:
        raise MigrationError("unexpected RUN-031 effect_log columns")
    if [r[1] for r in sorted(_cols(conn, "effects"), key=lambda x: x[5]) if r[5]] != [
        "resource_id", "idempotency_key"
    ]:
        raise MigrationError("RUN-031 effects primary key is not resource-scoped")
    if [r[1] for r in _cols(conn, "effect_log") if r[5]] != ["seq"]:
        raise MigrationError("unexpected RUN-031 effect_log primary key")
    for table in ("highwater", "effects", "effect_log", "schema_version"):
        _assert_known_table_ddl(
            conn, table, allow_fence_check=table in {"highwater", "effects"}
        )
    expected_types_v2 = {
        "highwater": [("resource_id", "TEXT"), ("fence", "INTEGER")],
        "effects": [
            ("resource_id", "TEXT"), ("idempotency_key", "TEXT"),
            ("payload_hash", "TEXT"), ("fence", "INTEGER"), ("receipt", "TEXT"),
        ],
        "effect_log": [
            ("seq", "INTEGER"), ("resource_id", "TEXT"),
            ("idempotency_key", "TEXT"), ("payload_hash", "TEXT"), ("receipt", "TEXT"),
        ],
        "schema_version": [("version", "INTEGER")],
    }
    for table, expected in expected_types_v2.items():
        _assert_column_types(conn, table, expected)
    required_v2 = {
        "highwater": {"fence"},
        "effects": {"resource_id", "idempotency_key", "payload_hash", "fence", "receipt"},
        "effect_log": {"resource_id", "idempotency_key", "payload_hash", "receipt"},
        "schema_version": {"version"},
    }
    for table, required in required_v2.items():
        if any(not row[3] for row in _cols(conn, table) if row[1] in required):
            raise MigrationError(f"RUN-031 {table} has a nullable required column")
    if _unique_sets(conn, "highwater") != {("resource_id",)}:
        raise MigrationError("unexpected RUN-031 highwater uniqueness")
    if _unique_sets(conn, "effects") != {("resource_id", "idempotency_key"), ("receipt",)}:
        raise MigrationError("unexpected RUN-031 effects uniqueness")
    if _unique_sets(conn, "effect_log") != {("resource_id", "idempotency_key"), ("receipt",)}:
        raise MigrationError("unexpected RUN-031 effect_log uniqueness")
    if conn.execute("SELECT version FROM schema_version").fetchall() != [(SCHEMA_VERSION,)]:
        raise MigrationError("unsupported or duplicated schema version")
    _validate_v2_rows(conn)


def _assert_v030(conn):
    _assert_no_auxiliary_objects(conn)
    expected = {
        "highwater": ["resource_id", "fence"],
        "effects": ["idempotency_key", "resource_id", "payload_hash", "fence", "receipt"],
        "effect_log": ["seq", "idempotency_key", "payload_hash", "receipt"],
    }
    if _tables(conn) != set(expected):
        raise MigrationError("database is not a known RUN-030 table set")
    for table, columns in expected.items():
        if [r[1] for r in _cols(conn, table)] != columns:
            raise MigrationError(f"unknown RUN-030 {table} structure")
    if [r[1] for r in _cols(conn, "effects") if r[5]] != ["idempotency_key"]:
        raise MigrationError("unknown RUN-030 effects primary key")
    if [r[1] for r in _cols(conn, "effect_log") if r[5]] != ["seq"]:
        raise MigrationError("unknown RUN-030 effect_log primary key")
    for table in ("highwater", "effects", "effect_log"):
        _assert_known_table_ddl(conn, table)
    expected_types_v030 = {
        "highwater": [("resource_id", "TEXT"), ("fence", "INTEGER")],
        "effects": [
            ("idempotency_key", "TEXT"), ("resource_id", "TEXT"),
            ("payload_hash", "TEXT"), ("fence", "INTEGER"), ("receipt", "TEXT"),
        ],
        "effect_log": [
            ("seq", "INTEGER"), ("idempotency_key", "TEXT"),
            ("payload_hash", "TEXT"), ("receipt", "TEXT"),
        ],
    }
    for table, expected in expected_types_v030.items():
        _assert_column_types(conn, table, expected)
    required_v030 = {
        "highwater": {"fence"},
        "effects": {"resource_id", "payload_hash", "fence", "receipt"},
        "effect_log": {"idempotency_key", "payload_hash", "receipt"},
    }
    for table, required in required_v030.items():
        if any(not row[3] for row in _cols(conn, table) if row[1] in required):
            raise MigrationError(f"RUN-030 {table} has an unexpected nullable column")
    if _unique_sets(conn, "highwater") != {("resource_id",)}:
        raise MigrationError("unknown RUN-030 highwater uniqueness")
    if _unique_sets(conn, "effects") != {("idempotency_key",)}:
        raise MigrationError("unknown RUN-030 effects uniqueness")
    if _unique_sets(conn, "effect_log") != {("idempotency_key",)}:
        raise MigrationError("unknown RUN-030 effect_log uniqueness")


def _validate_rows(conn):
    integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
    if integrity != "ok":
        raise MigrationError("SQLite integrity_check failed")
    invalid = conn.execute("""
        SELECT
          (SELECT COUNT(*) FROM highwater
           WHERE typeof(resource_id)!='text' OR trim(resource_id)=''
              OR typeof(fence)!='integer' OR fence<=0)
        + (SELECT COUNT(*) FROM effects
           WHERE typeof(resource_id)!='text' OR trim(resource_id)=''
              OR typeof(idempotency_key)!='text' OR trim(idempotency_key)=''
              OR typeof(payload_hash)!='text' OR length(payload_hash)!=64
              OR payload_hash GLOB '*[^0-9a-f]*'
              OR typeof(fence)!='integer' OR fence<=0
              OR typeof(receipt)!='text' OR trim(receipt)='')
        + (SELECT COUNT(*) FROM effect_log
           WHERE typeof(idempotency_key)!='text' OR trim(idempotency_key)=''
              OR typeof(payload_hash)!='text' OR length(payload_hash)!=64
              OR payload_hash GLOB '*[^0-9a-f]*'
              OR typeof(receipt)!='text' OR trim(receipt)='')
    """).fetchone()[0]
    if invalid:
        raise MigrationError("invalid legacy field values; NEEDS_RECONCILIATION")
    counts = (
        conn.execute("SELECT COUNT(*) FROM effects").fetchone()[0],
        conn.execute("SELECT COUNT(*) FROM effect_log").fetchone()[0],
    )
    if counts[0] != counts[1]:
        raise MigrationError("effects/effect_log count mismatch; NEEDS_RECONCILIATION")
    mismatch = conn.execute("""
        SELECT COUNT(*) FROM effects e
        LEFT JOIN effect_log l ON l.idempotency_key=e.idempotency_key
        WHERE l.idempotency_key IS NULL
           OR l.payload_hash != e.payload_hash OR l.receipt != e.receipt
    """).fetchone()[0]
    orphan = conn.execute("""
        SELECT COUNT(*) FROM effect_log l
        LEFT JOIN effects e ON e.idempotency_key=l.idempotency_key
        WHERE e.idempotency_key IS NULL
    """).fetchone()[0]
    nulls = conn.execute("""
        SELECT (SELECT COUNT(*) FROM effects
                WHERE resource_id IS NULL OR idempotency_key IS NULL
                   OR payload_hash IS NULL OR fence IS NULL OR receipt IS NULL)
             + (SELECT COUNT(*) FROM effect_log
                WHERE idempotency_key IS NULL OR payload_hash IS NULL OR receipt IS NULL)
    """).fetchone()[0]
    missing_highwater = conn.execute("""
        SELECT COUNT(*) FROM effects e
        LEFT JOIN highwater h ON h.resource_id=e.resource_id
        WHERE h.resource_id IS NULL OR e.fence>h.fence
    """).fetchone()[0]
    if mismatch or orphan or nulls or missing_highwater:
        raise MigrationError("orphan, null, conflicting rows, or invalid highwater; NEEDS_RECONCILIATION")
    return counts[0]


def migrate_v030_to_v031(db_path, *, backup_path=None, _test_failpoint=None):
    """Back up, lock, validate and atomically migrate a RUN-030 database.

    Unknown/inconsistent data is never guessed, repaired, or deleted. Existing
    backup paths are never overwritten. Calling this again on v2 is a no-op.
    """
    db_path = str(db_path)
    backup_path = str(backup_path or (db_path + ".pre-run032.bak"))
    if os.path.abspath(db_path) == os.path.abspath(backup_path):
        raise MigrationError("backup path must differ from database path")
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    Path(backup_path).parent.mkdir(parents=True, exist_ok=True)

    try:
        backup_fd = os.open(backup_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(backup_fd)
    except FileExistsError as exc:
        raise MigrationError("backup already exists; refusing to overwrite") from exc

    try:
        conn = _connect(db_path)
    except Exception:
        try:
            os.unlink(backup_path)
        except OSError:
            pass
        raise
    try:
        backup = _connect(backup_path)
        try:
            conn.backup(backup)
        finally:
            backup.close()
    except Exception:
        conn.close()
        try:
            os.unlink(backup_path)
        except OSError:
            pass
        raise

    try:
        if _test_failpoint == "after_backup":
            writer = _connect(db_path)
            try:
                writer.execute("UPDATE highwater SET fence=10 WHERE resource_id='account-A'")
            finally:
                writer.close()
        elif _test_failpoint == "after_backup_sequence":
            writer = _connect(db_path)
            try:
                writer.execute("UPDATE sqlite_sequence SET seq=900 WHERE name='effect_log'")
            finally:
                writer.close()

        conn.execute("BEGIN IMMEDIATE")
        names = _tables(conn)

        # A concurrent worker may have completed while this worker made backup.
        if "schema_version" in names:
            _assert_v2(conn)
            conn.execute("COMMIT")
            os.unlink(backup_path)
            return {"status": "already_migrated", "schema_version": SCHEMA_VERSION}

        snap = _connect(backup_path)
        try:
            if _fingerprint(conn) != _fingerprint(snap):
                raise ConcurrentModificationError("database changed after backup")
        finally:
            snap.close()

        if not names:
            conn.execute("CREATE TABLE highwater(resource_id TEXT PRIMARY KEY, fence INTEGER NOT NULL CHECK(fence > 0))")
            conn.execute("""CREATE TABLE effects(
                resource_id TEXT NOT NULL, idempotency_key TEXT NOT NULL,
                payload_hash TEXT NOT NULL, fence INTEGER NOT NULL CHECK(fence > 0),
                receipt TEXT NOT NULL UNIQUE, PRIMARY KEY(resource_id,idempotency_key))""")
            conn.execute("""CREATE TABLE effect_log(
                seq INTEGER PRIMARY KEY AUTOINCREMENT, resource_id TEXT NOT NULL,
                idempotency_key TEXT NOT NULL, payload_hash TEXT NOT NULL,
                receipt TEXT NOT NULL UNIQUE, UNIQUE(resource_id,idempotency_key))""")
            conn.execute("CREATE TABLE schema_version(version INTEGER NOT NULL)")
            conn.execute("INSERT INTO schema_version VALUES (2)")
            _assert_v2(conn)
            conn.execute("COMMIT")
            return {"status": "initialized", "schema_version": SCHEMA_VERSION,
                    "backup_path": backup_path}

        # Adopt an exact RUN-031 DB created before version markers existed.
        if names == {"highwater", "effects", "effect_log"} and \
           [r[1] for r in _cols(conn, "effects")] == [
               "resource_id", "idempotency_key", "payload_hash", "fence", "receipt"
           ] and [r[1] for r in _cols(conn, "effect_log")] == [
               "seq", "resource_id", "idempotency_key", "payload_hash", "receipt"
           ]:
            conn.execute("CREATE TABLE schema_version(version INTEGER NOT NULL)")
            conn.execute("INSERT INTO schema_version VALUES (2)")
            _assert_v2(conn)
            conn.execute("COMMIT")
            return {"status": "adopted_v2", "schema_version": SCHEMA_VERSION,
                    "backup_path": backup_path}

        _assert_v030(conn)
        count = _validate_rows(conn)
        highwater = list(conn.execute(
            "SELECT resource_id,fence FROM highwater ORDER BY resource_id"
        ))
        # AUTOINCREMENT's high-water mark survives deletions. Copying only
        # surviving rows into a replacement table would otherwise lower it.
        legacy_log_sequence_row = conn.execute(
            "SELECT seq FROM sqlite_sequence WHERE name='effect_log'"
        ).fetchone()
        legacy_log_sequence = int(legacy_log_sequence_row[0]) if legacy_log_sequence_row else 0

        conn.execute("""CREATE TABLE _run032_effects(
            resource_id TEXT NOT NULL, idempotency_key TEXT NOT NULL,
            payload_hash TEXT NOT NULL, fence INTEGER NOT NULL CHECK(fence > 0),
            receipt TEXT NOT NULL UNIQUE, PRIMARY KEY(resource_id,idempotency_key))""")
        conn.execute("""CREATE TABLE _run032_effect_log(
            seq INTEGER PRIMARY KEY AUTOINCREMENT, resource_id TEXT NOT NULL,
            idempotency_key TEXT NOT NULL, payload_hash TEXT NOT NULL,
            receipt TEXT NOT NULL UNIQUE, UNIQUE(resource_id,idempotency_key))""")
        conn.execute("""INSERT INTO _run032_effects
            SELECT resource_id,idempotency_key,payload_hash,fence,receipt FROM effects""")
        conn.execute("""INSERT INTO _run032_effect_log
            SELECT l.seq,e.resource_id,l.idempotency_key,l.payload_hash,l.receipt
            FROM effect_log l JOIN effects e USING(idempotency_key) ORDER BY l.seq""")
        if _test_failpoint == "after_copy":
            raise RuntimeError("injected failure after copy")
        if conn.execute("SELECT COUNT(*) FROM _run032_effects").fetchone()[0] != count:
            raise MigrationError("effects count verification failed")
        if conn.execute("SELECT COUNT(*) FROM _run032_effect_log").fetchone()[0] != count:
            raise MigrationError("effect_log count verification failed")
        mismatch = conn.execute("""SELECT COUNT(*) FROM _run032_effects e
            LEFT JOIN _run032_effect_log l
            ON l.resource_id=e.resource_id AND l.idempotency_key=e.idempotency_key
            WHERE l.seq IS NULL OR l.payload_hash!=e.payload_hash OR l.receipt!=e.receipt
        """).fetchone()[0]
        if mismatch or highwater != list(conn.execute(
            "SELECT resource_id,fence FROM highwater ORDER BY resource_id"
        )):
            raise MigrationError("post-copy verification failed")

        copied_log_sequence_row = conn.execute(
            "SELECT seq FROM sqlite_sequence WHERE name='_run032_effect_log'"
        ).fetchone()
        copied_log_sequence = int(copied_log_sequence_row[0]) if copied_log_sequence_row else 0
        if legacy_log_sequence > copied_log_sequence:
            updated = conn.execute(
                "UPDATE sqlite_sequence SET seq=? WHERE name='_run032_effect_log'",
                (legacy_log_sequence,),
            ).rowcount
            if not updated:
                conn.execute(
                    "INSERT INTO sqlite_sequence(name,seq) VALUES ('_run032_effect_log',?)",
                    (legacy_log_sequence,),
                )

        conn.execute("DROP TABLE effect_log")
        conn.execute("DROP TABLE effects")
        conn.execute("ALTER TABLE _run032_effects RENAME TO effects")
        conn.execute("ALTER TABLE _run032_effect_log RENAME TO effect_log")
        conn.execute("CREATE TABLE schema_version(version INTEGER NOT NULL)")
        conn.execute("INSERT INTO schema_version VALUES (2)")
        _assert_v2(conn)
        conn.execute("COMMIT")
        return {"status": "migrated", "schema_version": SCHEMA_VERSION,
                "backup_path": backup_path, "effects": count}
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()
