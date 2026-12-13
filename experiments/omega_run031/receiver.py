"""SQLite reference receiver with resource-scoped idempotency and fencing."""
import hashlib
import json
import sqlite3
import uuid
from contextlib import closing


class ReceiverError(ValueError):
    pass


def canonical_payload(payload):
    if not isinstance(payload, dict):
        raise ReceiverError("payload must be a JSON object")
    try:
        return json.dumps(
            payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ReceiverError("payload is not strict JSON") from exc


class PersistentReceiver:
    """Local reference only; the SQLite DB is the effect authority."""
    def __init__(self, db_path):
        self.db_path = db_path
        with closing(self.connect()) as conn:
            conn.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS highwater(
                resource_id TEXT PRIMARY KEY,
                fence INTEGER NOT NULL CHECK(fence > 0)
            );
            CREATE TABLE IF NOT EXISTS effects(
                resource_id TEXT NOT NULL,
                idempotency_key TEXT NOT NULL,
                payload_hash TEXT NOT NULL,
                fence INTEGER NOT NULL CHECK(fence > 0),
                receipt TEXT NOT NULL UNIQUE,
                PRIMARY KEY(resource_id, idempotency_key)
            );
            CREATE TABLE IF NOT EXISTS effect_log(
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                resource_id TEXT NOT NULL,
                idempotency_key TEXT NOT NULL,
                payload_hash TEXT NOT NULL,
                receipt TEXT NOT NULL UNIQUE,
                UNIQUE(resource_id, idempotency_key)
            );
            """)

    def connect(self):
        return sqlite3.connect(self.db_path, timeout=10, isolation_level=None)

    def apply(self, resource_id, idempotency_key, payload, fence):
        if not isinstance(resource_id, str) or not resource_id.strip():
            raise ReceiverError("invalid resource_id")
        if not isinstance(idempotency_key, str) or not idempotency_key.strip():
            raise ReceiverError("invalid idempotency_key")
        if type(fence) is not int or fence <= 0:
            raise ReceiverError("fence must be a positive strict integer")
        digest = hashlib.sha256(canonical_payload(payload)).hexdigest()
        conn = self.connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            prior = conn.execute(
                """SELECT payload_hash, receipt FROM effects
                   WHERE resource_id=? AND idempotency_key=?""",
                (resource_id, idempotency_key),
            ).fetchone()
            if prior:
                if prior[0] != digest:
                    raise ReceiverError("idempotency key reused with different payload")
                conn.execute("COMMIT")
                return prior[1]

            highwater = conn.execute(
                "SELECT fence FROM highwater WHERE resource_id=?", (resource_id,)
            ).fetchone()
            if highwater and fence < highwater[0]:
                raise ReceiverError("stale fencing token")
            if highwater:
                conn.execute(
                    "UPDATE highwater SET fence=? WHERE resource_id=?",
                    (fence, resource_id),
                )
            else:
                conn.execute(
                    "INSERT INTO highwater(resource_id,fence) VALUES(?,?)",
                    (resource_id, fence),
                )
            receipt = "rcpt_" + uuid.uuid4().hex
            conn.execute(
                """INSERT INTO effects
                   (resource_id,idempotency_key,payload_hash,fence,receipt)
                   VALUES(?,?,?,?,?)""",
                (resource_id, idempotency_key, digest, fence, receipt),
            )
            conn.execute(
                """INSERT INTO effect_log
                   (resource_id,idempotency_key,payload_hash,receipt)
                   VALUES(?,?,?,?)""",
                (resource_id, idempotency_key, digest, receipt),
            )
            conn.execute("COMMIT")
            return receipt
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def effect_count(self):
        with closing(self.connect()) as conn:
            return conn.execute("SELECT count(*) FROM effect_log").fetchone()[0]
