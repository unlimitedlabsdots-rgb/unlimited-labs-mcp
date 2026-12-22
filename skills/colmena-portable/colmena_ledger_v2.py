"""COLMENA v0.2 SQLite reference: tenant scope, leases, receipts, outbox, retry and audit chain.
Synthetic reference only. The host must authenticate principals and authorize callers.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import sqlite3
import time
from pathlib import Path
from typing import Any


class LedgerError(ValueError):
    pass


class SimulatedCrash(RuntimeError):
    """Deterministic rollback point used by tests; not an OS/process crash."""


class Ledger:
    def __init__(self, path: str | Path, signing_key: bytes | None = None):
        self.path = str(path)
        if signing_key is not None and (not isinstance(signing_key, bytes) or len(signing_key) < 32):
            raise LedgerError("signing_key must be at least 32 bytes")
        self.signing_key = signing_key
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=FULL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS missions (
                    tenant_id TEXT NOT NULL,
                    mission_id TEXT NOT NULL,
                    owner TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    revoked INTEGER NOT NULL DEFAULT 0,
                    epoch INTEGER NOT NULL DEFAULT 0,
                    lease_until REAL,
                    PRIMARY KEY (tenant_id, mission_id)
                );
                CREATE TABLE IF NOT EXISTS receipts (
                    tenant_id TEXT NOT NULL,
                    mission_id TEXT NOT NULL,
                    task_id TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL,
                    nonce TEXT NOT NULL,
                    payload_hash TEXT NOT NULL,
                    epoch INTEGER NOT NULL,
                    receipt_json TEXT NOT NULL,
                    receipt_hash TEXT NOT NULL,
                    receipt_mac TEXT,
                    result TEXT NOT NULL,
                    seq INTEGER NOT NULL,
                    created_ns INTEGER NOT NULL,
                    PRIMARY KEY (tenant_id, mission_id, task_id),
                    UNIQUE (tenant_id, idempotency_key),
                    UNIQUE (tenant_id, mission_id, nonce)
                );
                CREATE TABLE IF NOT EXISTS outbox (
                    event_id TEXT PRIMARY KEY,
                    tenant_id TEXT NOT NULL,
                    mission_id TEXT NOT NULL,
                    task_id TEXT NOT NULL,
                    payload_hash TEXT NOT NULL,
                    receipt_hash TEXT NOT NULL,
                    created_ns INTEGER NOT NULL,
                    delivered INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS events (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    tenant_id TEXT NOT NULL,
                    mission_id TEXT NOT NULL,
                    event TEXT NOT NULL,
                    principal TEXT NOT NULL,
                    at REAL NOT NULL,
                    detail_json TEXT NOT NULL,
                    prev_hash TEXT NOT NULL,
                    event_hash TEXT NOT NULL
                );
                CREATE TRIGGER IF NOT EXISTS receipts_no_update BEFORE UPDATE ON receipts
                    BEGIN SELECT RAISE(ABORT, 'immutable receipt'); END;
                CREATE TRIGGER IF NOT EXISTS receipts_no_delete BEFORE DELETE ON receipts
                    BEGIN SELECT RAISE(ABORT, 'immutable receipt'); END;
                CREATE TRIGGER IF NOT EXISTS outbox_no_delete BEFORE DELETE ON outbox
                    BEGIN SELECT RAISE(ABORT, 'immutable outbox event'); END;
                CREATE TRIGGER IF NOT EXISTS outbox_delivery_monotonic BEFORE UPDATE ON outbox
                    WHEN NOT (OLD.delivered=0 AND NEW.delivered=1
                        AND NEW.event_id=OLD.event_id AND NEW.tenant_id=OLD.tenant_id
                        AND NEW.mission_id=OLD.mission_id AND NEW.task_id=OLD.task_id
                        AND NEW.payload_hash=OLD.payload_hash AND NEW.receipt_hash=OLD.receipt_hash
                        AND NEW.created_ns=OLD.created_ns)
                    BEGIN SELECT RAISE(ABORT, 'outbox may only transition delivered 0->1'); END;
                CREATE TRIGGER IF NOT EXISTS events_no_update BEFORE UPDATE ON events
                    BEGIN SELECT RAISE(ABORT, 'append-only event log'); END;
                CREATE TRIGGER IF NOT EXISTS events_no_delete BEFORE DELETE ON events
                    BEGIN SELECT RAISE(ABORT, 'append-only event log'); END;
            """)

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=20, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=20000")
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA synchronous=FULL")
        return db

    @staticmethod
    def _required(value: str, label: str, max_len: int = 200) -> str:
        if not isinstance(value, str) or not value.strip() or len(value) > max_len:
            raise LedgerError(f"{label} required")
        return value.strip()

    @staticmethod
    def _canonical(data: dict[str, Any]) -> str:
        return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False)

    @staticmethod
    def _event(db: sqlite3.Connection, tenant_id: str, mission_id: str,
               event: str, principal: str, detail: dict[str, Any], now: float) -> None:
        previous = db.execute("SELECT event_hash FROM events ORDER BY seq DESC LIMIT 1").fetchone()
        prev_hash = previous["event_hash"] if previous else "0" * 64
        event_time = float(now)
        detail_json = Ledger._canonical(detail)
        payload = Ledger._canonical({"tenant_id": tenant_id, "mission_id": mission_id,
                                     "event": event, "principal": principal,
                                     "at": event_time, "detail_json": detail_json})
        event_hash = hashlib.sha256((prev_hash + payload).encode()).hexdigest()
        db.execute("INSERT INTO events(tenant_id,mission_id,event,principal,at,detail_json,prev_hash,event_hash) VALUES(?,?,?,?,?,?,?,?)",
                   (tenant_id, mission_id, event, principal, event_time, detail_json, prev_hash, event_hash))

    def provision(self, tenant_id: str, mission_id: str, owner: str,
                  version: int = 1, now: float | None = None) -> dict[str, Any]:
        tenant_id = self._required(tenant_id, "tenant_id")
        mission_id = self._required(mission_id, "mission_id")
        owner = self._required(owner, "owner")
        if version < 1:
            raise LedgerError("version must be positive")
        now = time.time() if now is None else now
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                db.execute("INSERT INTO missions(tenant_id,mission_id,owner,version) VALUES(?,?,?,?)",
                           (tenant_id, mission_id, owner, version))
                self._event(db, tenant_id, mission_id, "PROVISIONED", owner,
                            {"version": version}, now)
                db.commit()
            except Exception:
                db.rollback()
                raise
        return {"tenant_id": tenant_id, "mission_id": mission_id, "owner": owner,
                "version": version, "state": "AVAILABLE"}

    def claim(self, tenant_id: str, mission_id: str, principal: str,
              lease_seconds: int = 300, now: float | None = None) -> dict[str, Any]:
        tenant_id = self._required(tenant_id, "tenant_id")
        mission_id = self._required(mission_id, "mission_id")
        principal = self._required(principal, "authenticated principal")
        if not 1 <= lease_seconds <= 86400:
            raise LedgerError("lease_seconds must be 1..86400")
        now = time.time() if now is None else now
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                row = db.execute("SELECT * FROM missions WHERE tenant_id=? AND mission_id=?",
                                 (tenant_id, mission_id)).fetchone()
                if row is None:
                    raise LedgerError("mission not found")
                if row["owner"] != principal:
                    raise LedgerError("principal not authorized for mission")
                if row["revoked"]:
                    raise LedgerError("mission revoked")
                if row["lease_until"] is not None and row["lease_until"] > now:
                    raise LedgerError("active lease held")
                epoch = row["epoch"] + 1
                lease_until = float(now) + lease_seconds
                db.execute("UPDATE missions SET epoch=?,lease_until=? WHERE tenant_id=? AND mission_id=?",
                           (epoch, lease_until, tenant_id, mission_id))
                self._event(db, tenant_id, mission_id, "CLAIMED", principal,
                            {"epoch": epoch, "lease_until": lease_until}, now)
                db.commit()
            except Exception:
                db.rollback()
                raise
        return {"tenant_id": tenant_id, "mission_id": mission_id, "owner": principal,
                "epoch": epoch, "lease_until": lease_until}

    def renew(self, tenant_id: str, mission_id: str, principal: str, epoch: int,
              lease_seconds: int = 300, now: float | None = None) -> dict[str, Any]:
        tenant_id = self._required(tenant_id, "tenant_id")
        mission_id = self._required(mission_id, "mission_id")
        principal = self._required(principal, "authenticated principal")
        if not 1 <= lease_seconds <= 86400:
            raise LedgerError("lease_seconds must be 1..86400")
        now = time.time() if now is None else now
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                row = db.execute("SELECT * FROM missions WHERE tenant_id=? AND mission_id=?",
                                 (tenant_id, mission_id)).fetchone()
                if row is None:
                    raise LedgerError("mission not found")
                if row["owner"] != principal or row["revoked"] or row["epoch"] != epoch:
                    raise LedgerError("authorization, revocation or fencing check failed")
                if row["lease_until"] is None or row["lease_until"] <= now:
                    raise LedgerError("lease expired")
                lease_until = float(now) + lease_seconds
                db.execute("UPDATE missions SET lease_until=? WHERE tenant_id=? AND mission_id=?",
                           (lease_until, tenant_id, mission_id))
                self._event(db, tenant_id, mission_id, "LEASE_RENEWED", principal,
                            {"epoch": epoch, "lease_until": lease_until}, now)
                db.commit()
            except Exception:
                db.rollback()
                raise
        return {"tenant_id": tenant_id, "mission_id": mission_id, "epoch": epoch,
                "lease_until": lease_until}

    def revoke(self, tenant_id: str, mission_id: str, principal: str, reason: str,
               now: float | None = None) -> dict[str, Any]:
        tenant_id = self._required(tenant_id, "tenant_id")
        mission_id = self._required(mission_id, "mission_id")
        principal = self._required(principal, "authenticated principal")
        reason = self._required(reason, "reason", 1000)
        now = time.time() if now is None else now
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                row = db.execute("SELECT * FROM missions WHERE tenant_id=? AND mission_id=?",
                                 (tenant_id, mission_id)).fetchone()
                if row is None:
                    raise LedgerError("mission not found")
                if row["owner"] != principal:
                    raise LedgerError("principal not authorized to revoke mission")
                if row["revoked"]:
                    db.commit()
                    return {"tenant_id": tenant_id, "mission_id": mission_id,
                            "state": "REVOKED", "epoch": row["epoch"], "idempotent": True}
                epoch = row["epoch"] + 1
                db.execute("UPDATE missions SET revoked=1,epoch=?,lease_until=NULL WHERE tenant_id=? AND mission_id=?",
                           (epoch, tenant_id, mission_id))
                self._event(db, tenant_id, mission_id, "REVOKED", principal,
                            {"reason": reason, "epoch": epoch}, now)
                db.commit()
            except Exception:
                db.rollback()
                raise
        return {"tenant_id": tenant_id, "mission_id": mission_id,
                "state": "REVOKED", "epoch": epoch, "idempotent": False}

    def _make_receipt(self, tenant_id: str, mission_id: str, task_id: str,
                      actor: str, idempotency_key: str, nonce: str, payload_hash: str,
                      epoch: int, result: str, seq: int, created_ns: int) -> tuple[str, str | None, str]:
        receipt = {"receipt_version": 1, "hash_algorithm": "sha256",
                   "serialization": "canonical-json-v1", "tenant_id": tenant_id,
                   "mission_id": mission_id, "task_id": task_id, "actor": actor,
                   "idempotency_key": idempotency_key, "nonce": nonce,
                   "payload_hash": payload_hash, "epoch": epoch, "result": result,
                   "seq": seq, "created_ns": created_ns}
        receipt_json = self._canonical(receipt)
        receipt_hash = hashlib.sha256(b"COLMENA-RECEIPT-V1\\0" + receipt_json.encode()).hexdigest()
        mac = hmac.new(self.signing_key, b"COLMENA-RECEIPT-MAC-V1\\0" + receipt_hash.encode(), hashlib.sha256).hexdigest() if self.signing_key else None
        return receipt_json, mac, receipt_hash

    def verify_receipt(self, receipt_json: str, receipt_hash: str, receipt_mac: str | None) -> bool:
        try:
            receipt = json.loads(receipt_json)
            required = {"receipt_version", "hash_algorithm", "serialization", "tenant_id",
                        "mission_id", "task_id", "actor", "idempotency_key", "nonce",
                        "payload_hash", "epoch", "result", "seq", "created_ns"}
            if not isinstance(receipt, dict) or set(receipt) != required:
                return False
            if receipt["receipt_version"] != 1 or receipt["hash_algorithm"] != "sha256":
                return False
            if receipt["serialization"] != "canonical-json-v1":
                return False
            payload_hash = receipt["payload_hash"]
            if not isinstance(payload_hash, str) or len(payload_hash) != 64 or any(c not in "0123456789abcdef" for c in payload_hash):
                return False
            for field in ("epoch", "seq", "created_ns"):
                if isinstance(receipt[field], bool) or not isinstance(receipt[field], int) or receipt[field] < 1:
                    return False
            if self._canonical(receipt) != receipt_json:
                return False
        except (TypeError, ValueError, json.JSONDecodeError):
            return False
        actual = hashlib.sha256(b"COLMENA-RECEIPT-V1\\0" + receipt_json.encode()).hexdigest()
        if not hmac.compare_digest(actual, receipt_hash):
            return False
        if self.signing_key is not None:
            if receipt_mac is None:
                return False
            expected = hmac.new(self.signing_key, b"COLMENA-RECEIPT-MAC-V1\\0" + receipt_hash.encode(), hashlib.sha256).hexdigest()
            return hmac.compare_digest(expected, receipt_mac)
        return receipt_mac is None

    def execute(self, tenant_id: str, mission_id: str, principal: str, task_id: str,
                idempotency_key: str, nonce: str, payload: str, epoch: int,
                now: float | None = None, crash_before_commit: bool = False) -> dict[str, Any]:
        tenant_id = self._required(tenant_id, "tenant_id")
        mission_id = self._required(mission_id, "mission_id")
        principal = self._required(principal, "authenticated principal")
        task_id = self._required(task_id, "task_id")
        idempotency_key = self._required(idempotency_key, "idempotency_key")
        nonce = self._required(nonce, "nonce")
        if not isinstance(payload, str) or not payload or len(payload.encode()) > 1_000_000:
            raise LedgerError("payload required and limited to 1 MB")
        if isinstance(epoch, bool) or not isinstance(epoch, int) or epoch < 1:
            raise LedgerError("epoch must be a positive integer")
        payload_hash = hashlib.sha256(payload.encode()).hexdigest()
        now = time.time() if now is None else now
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                mission = db.execute("SELECT * FROM missions WHERE tenant_id=? AND mission_id=?",
                                     (tenant_id, mission_id)).fetchone()
                if mission is None:
                    raise LedgerError("mission not found")
                if mission["owner"] != principal:
                    raise LedgerError("principal not authorized for mission")
                if mission["revoked"]:
                    raise LedgerError("mission revoked")
                if mission["epoch"] != epoch:
                    raise LedgerError("stale fencing epoch")

                prior = db.execute("SELECT * FROM receipts WHERE tenant_id=? AND mission_id=? AND task_id=?",
                                   (tenant_id, mission_id, task_id)).fetchone()
                if prior is not None:
                    exact = (prior["actor"] == principal and prior["idempotency_key"] == idempotency_key
                             and prior["nonce"] == nonce and prior["payload_hash"] == payload_hash
                             and prior["epoch"] == epoch)
                    if not exact:
                        raise LedgerError("idempotency context conflict")
                    if not self.verify_receipt(prior["receipt_json"], prior["receipt_hash"], prior["receipt_mac"]):
                        raise LedgerError("stored receipt integrity/authentication failed")
                    db.commit()
                    return {"status": "RECONCILED", "result": prior["result"],
                            "seq": prior["seq"], "receipt_hash": prior["receipt_hash"],
                            "receipt_mac": prior["receipt_mac"], "outbox_created": False}

                if mission["lease_until"] is None or mission["lease_until"] <= now:
                    raise LedgerError("lease expired")

                key_row = db.execute("SELECT mission_id,task_id,payload_hash FROM receipts WHERE tenant_id=? AND idempotency_key=?",
                                     (tenant_id, idempotency_key)).fetchone()
                if key_row is not None:
                    raise LedgerError("idempotency key already bound")
                nonce_row = db.execute("SELECT mission_id,task_id,payload_hash FROM receipts WHERE tenant_id=? AND nonce=?",
                                       (tenant_id, nonce)).fetchone()
                if nonce_row is not None:
                    raise LedgerError("nonce replay")

                seq = db.execute("SELECT COALESCE(MAX(seq),0)+1 FROM receipts WHERE tenant_id=? AND mission_id=?",
                                 (tenant_id, mission_id)).fetchone()[0]
                created_ns = time.time_ns()
                result = "effect:" + payload_hash[:16]
                receipt_json, receipt_mac, receipt_hash = self._make_receipt(
                    tenant_id, mission_id, task_id, principal, idempotency_key, nonce,
                    payload_hash, epoch, result, seq, created_ns)
                db.execute("INSERT INTO receipts(tenant_id,mission_id,task_id,actor,idempotency_key,nonce,payload_hash,epoch,receipt_json,receipt_hash,receipt_mac,result,seq,created_ns) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                           (tenant_id, mission_id, task_id, principal, idempotency_key, nonce,
                            payload_hash, epoch, receipt_json, receipt_hash, receipt_mac,
                            result, seq, created_ns))
                event_id = hashlib.sha256(f"{tenant_id}|{mission_id}|{task_id}|{payload_hash}".encode()).hexdigest()
                db.execute("INSERT INTO outbox(event_id,tenant_id,mission_id,task_id,payload_hash,receipt_hash,created_ns) VALUES(?,?,?,?,?,?,?)",
                           (event_id, tenant_id, mission_id, task_id, payload_hash, receipt_hash, created_ns))
                self._event(db, tenant_id, mission_id, "EFFECT_COMMITTED", principal,
                            {"task_id": task_id, "payload_hash": payload_hash,
                             "receipt_hash": receipt_hash, "outbox_event_id": event_id}, now)
                if crash_before_commit:
                    db.rollback()
                    raise SimulatedCrash("simulated rollback before transaction commit")
                db.commit()
            except Exception:
                if db.in_transaction:
                    db.rollback()
                raise
        return {"status": "APPLIED", "result": result, "seq": seq,
                "receipt_hash": receipt_hash, "receipt_mac": receipt_mac,
                "outbox_created": True}

    def ack(self, tenant_id: str, mission_id: str, principal: str, task_id: str,
            epoch: int, receipt_hash: str, now: float | None = None) -> dict[str, Any]:
        """Persist an ACK only while the same owner, lease epoch and receipt remain valid."""
        tenant_id = self._required(tenant_id, "tenant_id")
        mission_id = self._required(mission_id, "mission_id")
        principal = self._required(principal, "authenticated principal")
        task_id = self._required(task_id, "task_id")
        receipt_hash = self._required(receipt_hash, "receipt_hash")
        if isinstance(epoch, bool) or not isinstance(epoch, int) or epoch < 1:
            raise LedgerError("epoch must be a positive integer")
        now = time.time() if now is None else now
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                mission = db.execute("SELECT * FROM missions WHERE tenant_id=? AND mission_id=?",
                                     (tenant_id, mission_id)).fetchone()
                if mission is None:
                    raise LedgerError("mission not found")
                if mission["owner"] != principal:
                    raise LedgerError("principal not authorized for mission")
                if mission["revoked"]:
                    raise LedgerError("mission revoked")
                if mission["epoch"] != epoch:
                    raise LedgerError("stale fencing epoch")
                receipt = db.execute("SELECT * FROM receipts WHERE tenant_id=? AND mission_id=? AND task_id=?",
                                     (tenant_id, mission_id, task_id)).fetchone()
                if receipt is None:
                    raise LedgerError("ACK without committed receipt")
                if receipt["epoch"] != epoch or receipt["receipt_hash"] != receipt_hash:
                    raise LedgerError("ACK receipt binding mismatch")
                if not self.verify_receipt(receipt["receipt_json"], receipt["receipt_hash"], receipt["receipt_mac"]):
                    raise LedgerError("stored receipt integrity/authentication failed")
                outbox = db.execute("SELECT * FROM outbox WHERE tenant_id=? AND mission_id=? AND task_id=?",
                                    (tenant_id, mission_id, task_id)).fetchone()
                if outbox is None or outbox["receipt_hash"] != receipt_hash:
                    raise LedgerError("outbox receipt binding mismatch")
                if outbox["delivered"]:
                    db.commit()
                    return {"status": "ACK_RECONCILED", "receipt_hash": receipt_hash}
                db.execute("UPDATE outbox SET delivered=1 WHERE event_id=?", (outbox["event_id"],))
                self._event(db, tenant_id, mission_id, "ACKED", principal,
                            {"task_id": task_id, "receipt_hash": receipt_hash}, now)
                db.commit()
            except Exception:
                if db.in_transaction:
                    db.rollback()
                raise
        return {"status": "ACKED", "receipt_hash": receipt_hash}

    def receipt(self, tenant_id: str, mission_id: str, task_id: str) -> dict[str, Any]:
        with self._connect() as db:
            row = db.execute("SELECT * FROM receipts WHERE tenant_id=? AND mission_id=? AND task_id=?",
                             (tenant_id, mission_id, task_id)).fetchone()
            if row is None:
                raise LedgerError("receipt not found")
            data = dict(row)
            data["valid"] = self.verify_receipt(data["receipt_json"], data["receipt_hash"], data["receipt_mac"])
            return data

    def counts(self, tenant_id: str, mission_id: str) -> dict[str, int]:
        with self._connect() as db:
            receipts = db.execute("SELECT COUNT(*) FROM receipts WHERE tenant_id=? AND mission_id=?",
                                  (tenant_id, mission_id)).fetchone()[0]
            outbox = db.execute("SELECT COUNT(*) FROM outbox WHERE tenant_id=? AND mission_id=?",
                                (tenant_id, mission_id)).fetchone()[0]
            return {"receipts": receipts, "outbox": outbox}

    def verify_events(self) -> dict[str, Any]:
        with self._connect() as db:
            rows = db.execute("SELECT * FROM events ORDER BY seq").fetchall()
        previous = "0" * 64
        for row in rows:
            payload = self._canonical({"tenant_id": row["tenant_id"], "mission_id": row["mission_id"],
                                       "event": row["event"], "principal": row["principal"],
                                       "at": row["at"], "detail_json": row["detail_json"]})
            expected = hashlib.sha256((previous + payload).encode()).hexdigest()
            if row["prev_hash"] != previous or row["event_hash"] != expected:
                return {"valid": False, "bad_sequence": row["seq"], "events_checked": len(rows)}
            previous = row["event_hash"]
        return {"valid": True, "events_checked": len(rows), "head_hash": previous}
