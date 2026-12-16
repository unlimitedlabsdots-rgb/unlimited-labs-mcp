"""Regression matrix M0-M14 for the RUN-030 -> RUN-031 migration."""
import multiprocessing
import hashlib
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "experiments" / "omega_run031"))
sys.path.insert(0, str(ROOT / "experiments" / "omega_run032"))

from migrate_v030_to_v031 import ConcurrentModificationError, MigrationError, migrate_v030_to_v031
from receiver import PersistentReceiver, ReceiverError

LEGACY_HASH = hashlib.sha256(json.dumps({"amount": 10}, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def create_v030(path, *, effect=True, log=True, log_hash=None, log_receipt=None):
    conn = sqlite3.connect(path)
    conn.executescript("""
        CREATE TABLE highwater(resource_id TEXT PRIMARY KEY, fence INTEGER NOT NULL);
        CREATE TABLE effects(
            idempotency_key TEXT PRIMARY KEY, resource_id TEXT NOT NULL,
            payload_hash TEXT NOT NULL, fence INTEGER NOT NULL, receipt TEXT NOT NULL);
        CREATE TABLE effect_log(
            seq INTEGER PRIMARY KEY AUTOINCREMENT, idempotency_key TEXT NOT NULL UNIQUE,
            payload_hash TEXT NOT NULL, receipt TEXT NOT NULL);
    """)
    conn.execute("INSERT INTO highwater VALUES ('account-A', 9)")
    if effect:
        conn.execute("INSERT INTO effects VALUES ('order-1','account-A',?,9,'rcpt-old')", (LEGACY_HASH,))
    if log:
        conn.execute(
            "INSERT INTO effect_log(idempotency_key,payload_hash,receipt) VALUES (?,?,?)",
            ("order-1", log_hash or LEGACY_HASH, log_receipt or "rcpt-old"),
        )
    conn.commit()
    conn.close()


def migrate_worker(db, backup, queue):
    try:
        queue.put(migrate_v030_to_v031(db, backup_path=backup)["status"])
    except Exception as exc:
        queue.put(type(exc).__name__ + ":" + str(exc))


class Run032MigrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db = self.root / "receiver.sqlite"
        self.backup = self.root / "receiver.backup.sqlite"

    def tearDown(self):
        self.tmp.cleanup()

    def migrate(self, **kwargs):
        return migrate_v030_to_v031(self.db, backup_path=self.backup, **kwargs)

    def test_M0_empty_database_initializes_v2(self):
        result = self.migrate()
        self.assertEqual(result["status"], "initialized")
        conn = sqlite3.connect(self.db)
        self.assertEqual(conn.execute("SELECT version FROM schema_version").fetchone()[0], 2)
        conn.close()
        self.assertTrue(self.backup.exists())

    def test_M1_valid_v030_preserves_rows_receipt_hash_fence_and_sequence(self):
        create_v030(self.db)
        self.migrate()
        conn = sqlite3.connect(self.db)
        self.assertEqual(conn.execute(
            "SELECT resource_id,idempotency_key,payload_hash,fence,receipt FROM effects"
        ).fetchone(), ("account-A", "order-1", LEGACY_HASH, 9, "rcpt-old"))
        self.assertEqual(conn.execute(
            "SELECT seq,resource_id,idempotency_key,payload_hash,receipt FROM effect_log"
        ).fetchone(), (1, "account-A", "order-1", LEGACY_HASH, "rcpt-old"))
        self.assertEqual(conn.execute("SELECT * FROM highwater").fetchone(), ("account-A", 9))
        conn.close()

    def test_M2_replay_returns_original_receipt_without_second_effect(self):
        create_v030(self.db)
        self.migrate()
        receiver = PersistentReceiver(str(self.db))
        self.assertEqual(receiver.apply("account-A", "order-1", {"amount": 10}, 9), "rcpt-old")
        self.assertEqual(receiver.effect_count(), 1)

    def test_M3_same_key_in_another_resource_isolated_after_migration(self):
        create_v030(self.db)
        self.migrate()
        receiver = PersistentReceiver(str(self.db))
        new_receipt = receiver.apply("account-B", "order-1", {"amount": 10}, 1)
        self.assertNotEqual(new_receipt, "rcpt-old")
        self.assertEqual(receiver.effect_count(), 2)

    def test_M4_different_payload_same_scope_rejected_without_mutation(self):
        create_v030(self.db)
        self.migrate()
        receiver = PersistentReceiver(str(self.db))
        with self.assertRaises(ReceiverError):
            receiver.apply("account-A", "order-1", {"amount": 11}, 9)
        self.assertEqual(receiver.effect_count(), 1)

    def test_M5_orphan_log_aborts_and_preserves_legacy_schema(self):
        create_v030(self.db, effect=False, log=True)
        with self.assertRaises(MigrationError):
            self.migrate()
        conn = sqlite3.connect(self.db)
        self.assertEqual(conn.execute("PRAGMA table_info(effect_log)").fetchall()[1][1], "idempotency_key")
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM effect_log").fetchone()[0], 1)
        conn.close()

    def test_M6_effect_without_log_aborts_and_preserves_legacy_schema(self):
        create_v030(self.db, effect=True, log=False)
        with self.assertRaises(MigrationError):
            self.migrate()
        conn = sqlite3.connect(self.db)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM effects").fetchone()[0], 1)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM effect_log").fetchone()[0], 0)
        conn.close()

    def test_M7_hash_or_receipt_conflict_aborts(self):
        for bad_hash, bad_receipt in [("wrong-hash", "rcpt-old"), (LEGACY_HASH, "wrong-receipt")]:
            db = self.root / (bad_hash + bad_receipt + ".sqlite")
            backup = str(db) + ".bak"
            create_v030(db, log_hash=bad_hash, log_receipt=bad_receipt)
            with self.assertRaises(MigrationError):
                migrate_v030_to_v031(db, backup_path=backup)
            conn = sqlite3.connect(db)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM effects").fetchone()[0], 1)
            conn.close()

    def test_M8_interruption_after_copy_rolls_back_completely(self):
        create_v030(self.db)
        with self.assertRaises(RuntimeError):
            self.migrate(_test_failpoint="after_copy")
        conn = sqlite3.connect(self.db)
        self.assertEqual(
            [r[1] for r in conn.execute("PRAGMA table_info(effects)")],
            ["idempotency_key", "resource_id", "payload_hash", "fence", "receipt"],
        )
        self.assertEqual(conn.execute("SELECT receipt FROM effects").fetchone()[0], "rcpt-old")
        conn.close()

    def test_M9_reentry_after_commit_is_safe(self):
        create_v030(self.db)
        self.migrate()
        result = migrate_v030_to_v031(self.db, backup_path=self.root / "second.backup")
        self.assertEqual(result["status"], "already_migrated")

    def test_M10_second_migration_is_noop(self):
        create_v030(self.db)
        self.migrate()
        before = self.db.read_bytes()
        result = migrate_v030_to_v031(self.db, backup_path=self.root / "second.backup")
        self.assertEqual(result["status"], "already_migrated")
        self.assertEqual(self.db.read_bytes(), before)

    def test_M11_stale_fencing_token_still_rejected(self):
        create_v030(self.db)
        self.migrate()
        receiver = PersistentReceiver(str(self.db))
        with self.assertRaises(ReceiverError):
            receiver.apply("account-A", "new-order", {"amount": 1}, 8)

    def test_M12_two_processes_racing_produce_one_migration(self):
        create_v030(self.db)
        ctx = multiprocessing.get_context("spawn")
        queue = ctx.Queue()
        jobs = [
            ctx.Process(target=migrate_worker, args=(str(self.db), str(self.root / f"backup-{i}.sqlite"), queue))
            for i in range(2)
        ]
        for job in jobs:
            job.start()
        for job in jobs:
            job.join(30)
            self.assertEqual(job.exitcode, 0)
        statuses = sorted(queue.get(timeout=5) for _ in jobs)
        self.assertEqual(statuses, ["already_migrated", "migrated"])
        conn = sqlite3.connect(self.db)
        self.assertEqual(conn.execute("SELECT version FROM schema_version").fetchone()[0], 2)
        conn.close()

    def test_M13_backup_can_restore_pre_migration_database(self):
        create_v030(self.db)
        self.migrate()
        restored = self.root / "restored.sqlite"
        shutil.copy2(self.backup, restored)
        conn = sqlite3.connect(restored)
        self.assertEqual(conn.execute("SELECT receipt FROM effects").fetchone()[0], "rcpt-old")
        self.assertEqual(
            [r[1] for r in conn.execute("PRAGMA table_info(effects)")][0],
            "idempotency_key",
        )
        conn.close()

    def test_M14_unknown_schema_aborts_without_mutation(self):
        create_v030(self.db)
        conn = sqlite3.connect(self.db)
        conn.execute("ALTER TABLE effects ADD COLUMN unexpected TEXT")
        conn.commit()
        conn.close()
        with self.assertRaises(MigrationError):
            self.migrate()
        conn = sqlite3.connect(self.db)
        self.assertIn("unexpected", [r[1] for r in conn.execute("PRAGMA table_info(effects)")])
        conn.close()

    def test_unknown_custom_index_aborts_without_dropping_it(self):
        create_v030(self.db)
        conn = sqlite3.connect(self.db)
        conn.execute("CREATE INDEX custom_effects_resource ON effects(resource_id)")
        conn.commit()
        conn.close()
        with self.assertRaises(MigrationError):
            self.migrate()
        conn = sqlite3.connect(self.db)
        indexes = [row[1] for row in conn.execute("PRAGMA index_list(effects)")]
        self.assertIn("custom_effects_resource", indexes)
        conn.close()

    def test_M15_effect_without_highwater_aborts(self):
        create_v030(self.db)
        conn = sqlite3.connect(self.db)
        conn.execute("DELETE FROM highwater")
        conn.commit()
        conn.close()
        with self.assertRaises(MigrationError):
            self.migrate()

    def test_M16_highwater_behind_effect_fence_aborts(self):
        create_v030(self.db)
        conn = sqlite3.connect(self.db)
        conn.execute("UPDATE highwater SET fence=8 WHERE resource_id='account-A'")
        conn.commit()
        conn.close()
        with self.assertRaises(MigrationError):
            self.migrate()

    def test_M17_existing_backup_is_never_overwritten(self):
        create_v030(self.db)
        self.backup.write_bytes(b"KEEP-ORIGINAL-BACKUP")
        with self.assertRaises(MigrationError):
            self.migrate()
        self.assertEqual(self.backup.read_bytes(), b"KEEP-ORIGINAL-BACKUP")
        conn = sqlite3.connect(self.db)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM effects").fetchone()[0], 1)
        conn.close()

    def test_M18_nonpositive_effect_fence_aborts(self):
        create_v030(self.db)
        conn = sqlite3.connect(self.db)
        conn.execute("UPDATE effects SET fence=0")
        conn.commit()
        conn.close()
        with self.assertRaises(MigrationError):
            self.migrate()

    def test_M19_malformed_payload_hash_aborts(self):
        create_v030(self.db)
        conn = sqlite3.connect(self.db)
        conn.execute("UPDATE effects SET payload_hash='bad'")
        conn.execute("UPDATE effect_log SET payload_hash='bad'")
        conn.commit()
        conn.close()
        with self.assertRaises(MigrationError):
            self.migrate()

    def test_M20_autoincrement_highwater_survives_deleted_tail_rows(self):
        create_v030(self.db)
        conn = sqlite3.connect(self.db)
        for i in range(2, 901):
            key = f"order-{i:04d}"
            receipt = f"rcpt-{i:04d}"
            conn.execute(
                "INSERT INTO effects VALUES (?,?,?,?,?)",
                (key, "account-A", LEGACY_HASH, 9, receipt),
            )
            conn.execute(
                "INSERT INTO effect_log(idempotency_key,payload_hash,receipt) VALUES (?,?,?)",
                (key, LEGACY_HASH, receipt),
            )
        conn.execute("DELETE FROM effect_log WHERE seq > 700")
        conn.execute(
            "DELETE FROM effects WHERE idempotency_key BETWEEN 'order-0701' AND 'order-0900'"
        )
        self.assertEqual(
            conn.execute("SELECT MAX(seq) FROM effect_log").fetchone()[0], 700
        )
        self.assertEqual(
            conn.execute("SELECT seq FROM sqlite_sequence WHERE name='effect_log'").fetchone()[0],
            900,
        )
        conn.commit()
        conn.close()

        self.migrate()
        conn = sqlite3.connect(self.db)
        self.assertEqual(
            conn.execute("SELECT seq FROM sqlite_sequence WHERE name='effect_log'").fetchone()[0],
            900,
        )
        next_seq = conn.execute(
            """INSERT INTO effect_log(resource_id,idempotency_key,payload_hash,receipt)
               VALUES ('account-A','post-migration',?,'rcpt-next') RETURNING seq""",
            (LEGACY_HASH,),
        ).fetchone()[0]
        self.assertEqual(next_seq, 901)
        conn.close()

    def test_M21_failed_source_open_removes_reserved_empty_backup(self):
        self.db.mkdir()
        with self.assertRaises(sqlite3.OperationalError):
            self.migrate()
        self.assertFalse(self.backup.exists())

    def test_M22_unknown_table_constraints_and_options_are_rejected(self):
        variants = [
            ("check", """CREATE TABLE effect_log(
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                idempotency_key TEXT NOT NULL UNIQUE,
                payload_hash TEXT NOT NULL,
                receipt TEXT NOT NULL CHECK(length(receipt)>0))"""),
            ("default", """CREATE TABLE effect_log(
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                idempotency_key TEXT NOT NULL UNIQUE,
                payload_hash TEXT NOT NULL,
                receipt TEXT NOT NULL DEFAULT 'unexpected')"""),
            ("collate", """CREATE TABLE effect_log(
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                idempotency_key TEXT COLLATE NOCASE NOT NULL UNIQUE,
                payload_hash TEXT NOT NULL,
                receipt TEXT NOT NULL)"""),
            ("foreign_key", """CREATE TABLE effect_log(
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                idempotency_key TEXT NOT NULL UNIQUE,
                payload_hash TEXT NOT NULL,
                receipt TEXT NOT NULL,
                FOREIGN KEY(seq) REFERENCES effect_log(seq))"""),
            ("generated", """CREATE TABLE effect_log(
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                idempotency_key TEXT NOT NULL UNIQUE,
                payload_hash TEXT NOT NULL,
                receipt TEXT NOT NULL,
                derived TEXT GENERATED ALWAYS AS (length(receipt)) VIRTUAL)"""),
            ("strict", """CREATE TABLE effect_log(
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                idempotency_key TEXT NOT NULL UNIQUE,
                payload_hash TEXT NOT NULL,
                receipt TEXT NOT NULL) STRICT"""),
        ]
        for name, ddl in variants:
            with self.subTest(name=name):
                db = self.root / f"{name}.sqlite"
                backup = self.root / f"{name}.backup"
                create_v030(db)
                conn = sqlite3.connect(db)
                conn.execute("DROP TABLE effect_log")
                conn.execute(ddl)
                conn.execute(
                    "INSERT INTO effect_log(seq,idempotency_key,payload_hash,receipt) "
                    "VALUES (1,'order-1',?, 'rcpt-old')",
                    (LEGACY_HASH,),
                )
                conn.commit()
                conn.close()
                with self.assertRaises(MigrationError):
                    migrate_v030_to_v031(db, backup_path=backup)
                conn = sqlite3.connect(db)
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM effect_log").fetchone()[0], 1)
                conn.close()

    def test_M23_wrong_declared_column_type_is_rejected(self):
        create_v030(self.db)
        conn = sqlite3.connect(self.db)
        conn.execute("DROP TABLE effects")
        conn.execute("""CREATE TABLE effects(
            idempotency_key TEXT PRIMARY KEY, resource_id BLOB NOT NULL,
            payload_hash TEXT NOT NULL, fence INTEGER NOT NULL, receipt TEXT NOT NULL)""")
        conn.execute(
            "INSERT INTO effects VALUES ('order-1','account-A',?,9,'rcpt-old')",
            (LEGACY_HASH,),
        )
        conn.commit()
        conn.close()
        with self.assertRaises(MigrationError):
            self.migrate()
        conn = sqlite3.connect(self.db)
        self.assertEqual(
            [row[2] for row in conn.execute("PRAGMA table_info(effects)")],
            ["TEXT", "BLOB", "TEXT", "INTEGER", "TEXT"],
        )
        conn.close()

    def test_M24_concurrent_row_change_after_backup_is_detected(self):
        create_v030(self.db)
        with self.assertRaises(ConcurrentModificationError):
            self.migrate(_test_failpoint="after_backup")
        conn = sqlite3.connect(self.db)
        self.assertEqual(conn.execute("SELECT fence FROM highwater").fetchone()[0], 10)
        self.assertEqual(
            [row[1] for row in conn.execute("PRAGMA table_info(effects)")],
            ["idempotency_key", "resource_id", "payload_hash", "fence", "receipt"],
        )
        conn.close()
        backup = sqlite3.connect(self.backup)
        self.assertEqual(backup.execute("SELECT fence FROM highwater").fetchone()[0], 9)
        backup.close()

    def test_M25_sqlite_sequence_change_after_backup_is_detected(self):
        create_v030(self.db)
        with self.assertRaises(ConcurrentModificationError):
            self.migrate(_test_failpoint="after_backup_sequence")
        conn = sqlite3.connect(self.db)
        self.assertEqual(
            conn.execute("SELECT seq FROM sqlite_sequence WHERE name='effect_log'").fetchone()[0],
            900,
        )
        self.assertNotIn("schema_version", {
            row[0] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        })
        conn.close()
        backup = sqlite3.connect(self.backup)
        self.assertEqual(
            backup.execute("SELECT seq FROM sqlite_sequence WHERE name='effect_log'").fetchone()[0],
            1,
        )
        backup.close()

    def test_existing_v2_without_version_marker_is_adopted(self):
        conn = sqlite3.connect(self.db)
        conn.executescript("""
            CREATE TABLE highwater(resource_id TEXT PRIMARY KEY, fence INTEGER NOT NULL CHECK(fence > 0));
            CREATE TABLE effects(resource_id TEXT NOT NULL,idempotency_key TEXT NOT NULL,
                payload_hash TEXT NOT NULL,fence INTEGER NOT NULL CHECK(fence > 0),
                receipt TEXT NOT NULL UNIQUE,PRIMARY KEY(resource_id,idempotency_key));
            CREATE TABLE effect_log(seq INTEGER PRIMARY KEY AUTOINCREMENT,resource_id TEXT NOT NULL,
                idempotency_key TEXT NOT NULL,payload_hash TEXT NOT NULL,receipt TEXT NOT NULL UNIQUE,
                UNIQUE(resource_id,idempotency_key));
        """)
        conn.commit()
        conn.close()
        self.assertEqual(self.migrate()["status"], "adopted_v2")


if __name__ == "__main__":
    unittest.main()
