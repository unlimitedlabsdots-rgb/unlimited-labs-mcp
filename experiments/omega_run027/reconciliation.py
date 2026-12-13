"""Fail-closed reconciliation for uncertain external effects (stdlib-only reference).

HMAC is a shared-secret signature: each operator key must be provisioned and
protected outside this module. This is a reference prototype, not a production
identity provider or a distributed exactly-once protocol.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import sqlite3
import time
from dataclasses import dataclass
from typing import Mapping

HEX64 = re.compile(r"^[0-9a-f]{64}$")
DECISIONS = {"CONFIRM_APPLIED", "CONFIRM_NOT_APPLIED_RETRY_ALLOWED", "KEEP_UNCERTAIN"}
TERMINAL = {"SUCCEEDED", "QUEUED", "NEEDS_RECONCILIATION"}

class ReconciliationError(ValueError):
    pass


def canonical_json(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sign_resolution(payload: dict, key: bytes) -> str:
    """Test/operator helper. Production signing should happen in an external KMS."""
    return hmac.new(key, canonical_json(payload), hashlib.sha256).hexdigest()


@dataclass(frozen=True)
class Resolution:
    resolution_id: str
    job_id: str
    operator_id: str
    key_id: str
    decision: str
    evidence_id: str
    evidence_sha256: str
    evidence_source: str
    observed_at: int
    issued_at: int
    signature: str

    def signed_payload(self) -> dict:
        return {
            "resolution_id": self.resolution_id,
            "job_id": self.job_id,
            "operator_id": self.operator_id,
            "key_id": self.key_id,
            "decision": self.decision,
            "evidence_id": self.evidence_id,
            "evidence_sha256": self.evidence_sha256,
            "evidence_source": self.evidence_source,
            "observed_at": self.observed_at,
            "issued_at": self.issued_at,
        }


class Reconciler:
    def __init__(self, db: str, trusted_operator_keys: Mapping[str, tuple[str, bytes]], *, max_age_seconds: int = 86400):
        self.db = db
        self.keys = dict(trusted_operator_keys)  # key_id -> (operator_id, secret)
        self.max_age_seconds = max_age_seconds
        with self._connect() as con:
            con.executescript("""
            CREATE TABLE IF NOT EXISTS jobs(job_id TEXT PRIMARY KEY, state TEXT NOT NULL CHECK(state IN ('NEEDS_RECONCILIATION','SUCCEEDED','QUEUED')));
            CREATE TABLE IF NOT EXISTS resolutions(
              resolution_id TEXT PRIMARY KEY, job_id TEXT NOT NULL,
              payload_sha256 TEXT NOT NULL, result_state TEXT NOT NULL,
              operator_id TEXT NOT NULL, evidence_id TEXT NOT NULL, signature TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS resolution_events(
              seq INTEGER PRIMARY KEY AUTOINCREMENT, resolution_id TEXT NOT NULL,
              event_type TEXT NOT NULL, payload_sha256 TEXT NOT NULL,
              previous_hash TEXT NOT NULL, event_hash TEXT NOT NULL UNIQUE
            );
            CREATE TRIGGER IF NOT EXISTS no_update_resolution_events BEFORE UPDATE ON resolution_events BEGIN SELECT RAISE(ABORT,'append-only'); END;
            CREATE TRIGGER IF NOT EXISTS no_delete_resolution_events BEFORE DELETE ON resolution_events BEGIN SELECT RAISE(ABORT,'append-only'); END;
            """)

    def _connect(self):
        con = sqlite3.connect(self.db, timeout=10, isolation_level=None)
        con.row_factory = sqlite3.Row
        return con

    def register_uncertain_job(self, job_id: str) -> None:
        if not job_id or len(job_id) > 200:
            raise ReconciliationError("invalid job_id")
        with self._connect() as con:
            con.execute("INSERT INTO jobs(job_id,state) VALUES(?, 'NEEDS_RECONCILIATION')", (job_id,))

    def resolve(self, r: Resolution, *, now: int | None = None) -> str:
        now = int(time.time()) if now is None else now
        p = r.signed_payload()
        if not all(isinstance(p[k], str) and p[k].strip() for k in ("resolution_id","job_id","operator_id","key_id","evidence_id","evidence_source")):
            raise ReconciliationError("missing identity or evidence reference")
        if r.decision not in DECISIONS:
            raise ReconciliationError("unsupported decision")
        if not HEX64.fullmatch(r.evidence_sha256):
            raise ReconciliationError("evidence must include a SHA-256 digest")
        if type(r.observed_at) is not int or r.observed_at <= 0 or r.observed_at > now + 60:
            raise ReconciliationError("invalid evidence observation time")
        if type(r.issued_at) is not int or r.issued_at > now + 60 or now-r.issued_at > self.max_age_seconds:
            raise ReconciliationError("resolution expired or issued in the future")
        trusted = self.keys.get(r.key_id)
        if trusted is None or trusted[0] != r.operator_id:
            raise ReconciliationError("operator/key not trusted")
        expected = sign_resolution(p, trusted[1])
        if not hmac.compare_digest(expected, r.signature):
            raise ReconciliationError("invalid signature")
        digest = sha256_hex(canonical_json(p))
        result_state = {"CONFIRM_APPLIED":"SUCCEEDED", "CONFIRM_NOT_APPLIED_RETRY_ALLOWED":"QUEUED", "KEEP_UNCERTAIN":"NEEDS_RECONCILIATION"}[r.decision]
        con = self._connect()
        try:
            con.execute("BEGIN IMMEDIATE")
            prior = con.execute("SELECT payload_sha256,result_state FROM resolutions WHERE resolution_id=?", (r.resolution_id,)).fetchone()
            if prior:
                if prior["payload_sha256"] != digest:
                    raise ReconciliationError("resolution_id replay with different payload")
                con.execute("COMMIT")
                return prior["result_state"]
            job = con.execute("SELECT state FROM jobs WHERE job_id=?", (r.job_id,)).fetchone()
            if job is None or job["state"] != "NEEDS_RECONCILIATION":
                raise ReconciliationError("job missing or not awaiting reconciliation")
            # A signed decision is the only path out of NEEDS_RECONCILIATION.
            con.execute("UPDATE jobs SET state=? WHERE job_id=? AND state='NEEDS_RECONCILIATION'", (result_state, r.job_id))
            if con.execute("SELECT changes()").fetchone()[0] != 1:
                raise ReconciliationError("job state changed concurrently")
            con.execute("INSERT INTO resolutions VALUES(?,?,?,?,?,?,?)", (r.resolution_id,r.job_id,digest,result_state,r.operator_id,r.evidence_id,r.signature))
            last = con.execute("SELECT event_hash FROM resolution_events ORDER BY seq DESC LIMIT 1").fetchone()
            previous = last["event_hash"] if last else "0"*64
            event = {"resolution_id":r.resolution_id,"event_type":"RESOLVED","payload_sha256":digest,"previous_hash":previous}
            event_hash = sha256_hex(canonical_json(event))
            con.execute("INSERT INTO resolution_events(resolution_id,event_type,payload_sha256,previous_hash,event_hash) VALUES(?,?,?,?,?)", (r.resolution_id,"RESOLVED",digest,previous,event_hash))
            con.execute("COMMIT")
            return result_state
        except Exception:
            if con.in_transaction:
                con.execute("ROLLBACK")
            raise
        finally:
            con.close()

    def verify_ledger(self) -> bool:
        with self._connect() as con:
            rows = con.execute("SELECT * FROM resolution_events ORDER BY seq").fetchall()
        previous = "0"*64
        for row in rows:
            if row["previous_hash"] != previous:
                return False
            event = {"resolution_id":row["resolution_id"],"event_type":row["event_type"],"payload_sha256":row["payload_sha256"],"previous_hash":row["previous_hash"]}
            calculated = sha256_hex(canonical_json(event))
            if not hmac.compare_digest(calculated,row["event_hash"]):
                return False
            previous = calculated
        return True
