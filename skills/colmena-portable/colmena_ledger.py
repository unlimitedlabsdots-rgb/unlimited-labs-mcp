from __future__ import annotations
import hashlib, json, re, sqlite3, time
from pathlib import Path
from typing import Any

_HASH = re.compile(r"^[0-9a-f]{64}$")

class ColmenaError(ValueError):
    pass

class Ledger:
    """Transactional local prototype; authentication is supplied by the host."""
    def __init__(self, path: str | Path):
        self.path = str(path)
        with self._connect() as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS missions (
                    mission_id TEXT PRIMARY KEY, specification TEXT NOT NULL,
                    spec_sha256 TEXT NOT NULL, state TEXT NOT NULL,
                    worker TEXT, lease_until REAL, fence INTEGER NOT NULL DEFAULT 0,
                    receipt_json TEXT, reviewer TEXT, decision TEXT
                );
                CREATE TABLE IF NOT EXISTS effects (
                    idempotency_key TEXT PRIMARY KEY, mission_id TEXT NOT NULL,
                    receipt_sha256 TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS events (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT, mission_id TEXT NOT NULL,
                    event TEXT NOT NULL, principal TEXT NOT NULL, at REAL NOT NULL,
                    detail_json TEXT NOT NULL, prev_hash TEXT NOT NULL DEFAULT '',
                    event_hash TEXT NOT NULL DEFAULT ''
                );
                CREATE TRIGGER IF NOT EXISTS events_no_update BEFORE UPDATE ON events
                    BEGIN SELECT RAISE(ABORT, 'append-only event log'); END;
                CREATE TRIGGER IF NOT EXISTS events_no_delete BEFORE DELETE ON events
                    BEGIN SELECT RAISE(ABORT, 'append-only event log'); END;
            """)

    def _connect(self):
        db = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        return db

    @staticmethod
    def _principal(principal: str) -> str:
        if not isinstance(principal, str) or not principal.strip() or len(principal) > 200:
            raise ColmenaError("authenticated principal required")
        return principal.strip()

    @staticmethod
    def _event(db, mission_id, event, principal, detail, now):
        previous = db.execute("SELECT event_hash FROM events ORDER BY seq DESC LIMIT 1").fetchone()
        prev_hash = previous["event_hash"] if previous else "0" * 64
        detail_json = json.dumps(detail, sort_keys=True, separators=(",", ":"))
        event_time = float(now)
        payload = json.dumps({"mission_id": mission_id, "event": event, "principal": principal,
                              "at": event_time, "detail_json": detail_json}, sort_keys=True, separators=(",", ":"))
        event_hash = hashlib.sha256((prev_hash + payload).encode()).hexdigest()
        db.execute("INSERT INTO events(mission_id,event,principal,at,detail_json,prev_hash,event_hash) VALUES(?,?,?,?,?,?,?)",
                   (mission_id, event, principal, event_time, detail_json, prev_hash, event_hash))

    def create(self, mission_id: str, specification: dict[str, Any], principal: str, now=None):
        principal = self._principal(principal)
        if not mission_id or len(mission_id) > 120:
            raise ColmenaError("mission_id required, max 120 chars")
        if not isinstance(specification, dict) or not specification:
            raise ColmenaError("non-empty mission specification required")
        spec = json.dumps(specification, sort_keys=True, separators=(",", ":"))
        digest = hashlib.sha256(spec.encode()).hexdigest()
        now = time.time() if now is None else now
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                db.execute("INSERT INTO missions(mission_id,specification,spec_sha256,state) VALUES(?,?,?,'AVAILABLE')",
                           (mission_id, spec, digest))
                self._event(db, mission_id, "CREATED", principal, {"spec_sha256": digest}, now)
                db.commit()
            except Exception:
                db.rollback()
                raise
        return {"mission_id": mission_id, "state": "AVAILABLE", "spec_sha256": digest}

    def claim(self, mission_id: str, principal: str, lease_seconds: int = 300, now=None):
        principal = self._principal(principal)
        if not 1 <= lease_seconds <= 86400:
            raise ColmenaError("lease_seconds must be 1..86400")
        now = time.time() if now is None else now
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                row = db.execute("SELECT * FROM missions WHERE mission_id=?", (mission_id,)).fetchone()
                if row is None:
                    raise ColmenaError("mission not found")
                if row["state"] not in ("AVAILABLE", "CLAIMED"):
                    raise ColmenaError(f"mission not claimable from {row['state']}")
                if row["state"] == "CLAIMED" and row["lease_until"] > now:
                    raise ColmenaError("active lease held")
                fence, until = row["fence"] + 1, now + lease_seconds
                db.execute("UPDATE missions SET state='CLAIMED',worker=?,lease_until=?,fence=? WHERE mission_id=?",
                           (principal, until, fence, mission_id))
                self._event(db, mission_id, "CLAIMED", principal, {"lease_until": until, "fence": fence}, now)
                db.commit()
            except Exception:
                db.rollback()
                raise
        return {"mission_id": mission_id, "worker": principal, "lease_until": until, "fence": fence}

    def submit(self, mission_id: str, principal: str, fence: int, idempotency_key: str,
               artifact_sha256: str, evidence: dict[str, Any], now=None):
        principal = self._principal(principal)
        if not idempotency_key or len(idempotency_key) > 200:
            raise ColmenaError("idempotency_key required, max 200 chars")
        if not _HASH.fullmatch(artifact_sha256 or ""):
            raise ColmenaError("artifact_sha256 must be lowercase SHA-256 hex")
        if not isinstance(evidence, dict) or not evidence:
            raise ColmenaError("structured evidence required")
        now = time.time() if now is None else now
        receipt = {"mission_id": mission_id, "worker": principal, "fence": fence,
                   "idempotency_key": idempotency_key, "artifact_sha256": artifact_sha256,
                   "evidence": evidence}
        receipt_json = json.dumps(receipt, sort_keys=True, separators=(",", ":"))
        receipt_hash = hashlib.sha256(receipt_json.encode()).hexdigest()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                row = db.execute("SELECT * FROM missions WHERE mission_id=?", (mission_id,)).fetchone()
                if row is None:
                    raise ColmenaError("mission not found")
                if row["state"] != "CLAIMED" or row["worker"] != principal:
                    raise ColmenaError("claim owner/state mismatch")
                if row["fence"] != fence:
                    raise ColmenaError("stale fencing token")
                if row["lease_until"] <= now:
                    raise ColmenaError("lease expired")
                if db.execute("SELECT 1 FROM effects WHERE idempotency_key=?", (idempotency_key,)).fetchone():
                    raise ColmenaError("duplicate idempotency key")
                db.execute("INSERT INTO effects(idempotency_key,mission_id,receipt_sha256) VALUES(?,?,?)",
                           (idempotency_key, mission_id, receipt_hash))
                db.execute("UPDATE missions SET state='SUBMITTED',receipt_json=? WHERE mission_id=?",
                           (receipt_json, mission_id))
                self._event(db, mission_id, "SUBMITTED", principal,
                            {"receipt_sha256": receipt_hash, "artifact_sha256": artifact_sha256}, now)
                db.commit()
            except Exception:
                db.rollback()
                raise
        return {"mission_id": mission_id, "state": "SUBMITTED", "receipt_sha256": receipt_hash}

    def review(self, mission_id: str, principal: str, decision: str, reason: str, now=None):
        principal = self._principal(principal)
        if decision not in ("ACCEPT", "REJECT") or not reason.strip():
            raise ColmenaError("decision must be ACCEPT/REJECT with a reason")
        now = time.time() if now is None else now
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                row = db.execute("SELECT * FROM missions WHERE mission_id=?", (mission_id,)).fetchone()
                if row is None:
                    raise ColmenaError("mission not found")
                if row["state"] != "SUBMITTED":
                    raise ColmenaError("only submitted work can be reviewed")
                if row["worker"] == principal:
                    raise ColmenaError("producer cannot independently review own work")
                state = "ACCEPTED" if decision == "ACCEPT" else "REJECTED"
                db.execute("UPDATE missions SET state=?,reviewer=?,decision=? WHERE mission_id=?",
                           (state, principal, decision, mission_id))
                self._event(db, mission_id, state, principal, {"reason": reason}, now)
                db.commit()
            except Exception:
                db.rollback()
                raise
        return {"mission_id": mission_id, "state": state, "reviewer": principal}

    def revoke(self, mission_id: str, principal: str, reason: str, now=None):
        principal = self._principal(principal)
        if not reason.strip():
            raise ColmenaError("revocation reason required")
        now = time.time() if now is None else now
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                row = db.execute("SELECT * FROM missions WHERE mission_id=?", (mission_id,)).fetchone()
                if row is None:
                    raise ColmenaError("mission not found")
                if row["state"] in ("ACCEPTED", "REJECTED", "REVOKED"):
                    raise ColmenaError(f"cannot revoke terminal state {row['state']}")
                fence = row["fence"] + 1
                db.execute("UPDATE missions SET state='REVOKED',fence=?,lease_until=NULL WHERE mission_id=?",
                           (fence, mission_id))
                self._event(db, mission_id, "REVOKED", principal, {"reason": reason, "fence": fence}, now)
                db.commit()
            except Exception:
                db.rollback()
                raise
        return {"mission_id": mission_id, "state": "REVOKED", "fence": fence}

    def get(self, mission_id: str):
        with self._connect() as db:
            row = db.execute("SELECT * FROM missions WHERE mission_id=?", (mission_id,)).fetchone()
            if row is None:
                raise ColmenaError("mission not found")
            return dict(row)

    def events(self, mission_id: str):
        with self._connect() as db:
            rows = db.execute("SELECT * FROM events WHERE mission_id=? ORDER BY seq", (mission_id,)).fetchall()
            return [dict(row) for row in rows]

    def verify_events(self) -> dict[str, Any]:
        """Verify the global append-only hash chain; detect edits/reordering after the fact."""
        with self._connect() as db:
            rows = db.execute("SELECT * FROM events ORDER BY seq").fetchall()
        previous = "0" * 64
        for row in rows:
            payload = json.dumps({"mission_id": row["mission_id"], "event": row["event"],
                                  "principal": row["principal"], "at": row["at"],
                                  "detail_json": row["detail_json"]},
                                 sort_keys=True, separators=(",", ":"))
            expected = hashlib.sha256((previous + payload).encode()).hexdigest()
            if row["prev_hash"] != previous or row["event_hash"] != expected:
                return {"valid": False, "bad_sequence": row["seq"], "events_checked": len(rows)}
            previous = row["event_hash"]
        return {"valid": True, "events_checked": len(rows), "head_hash": previous}
