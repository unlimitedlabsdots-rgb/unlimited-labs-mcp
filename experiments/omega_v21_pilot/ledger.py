"""Isolated V2.1 continuity pilot ledger. No production or network adapters."""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator


class PilotError(RuntimeError):
    pass


class ReservationHeld(PilotError):
    pass


class InvalidTransition(PilotError):
    pass


class MissingProof(PilotError):
    pass


class DependencyBlocked(PilotError):
    pass


class DeliveryConflict(PilotError):
    pass


class UnauthorizedActor(PilotError):
    pass


class MissingDependency(PilotError):
    pass


class PilotLimitExceeded(PilotError):
    pass


MAX_INITIAL_TASKS = 3
TURN_STATES = {
    "CONTINUAR",
    "RELEVO EN ESPERA",
    "INTERVENCIÓN DEL TITULAR",
    "INTERRUPCIÓN EXTERNA",
    "OBJETIVO CUMPLIDO",
}
RESOLVED_TASK_STATES = {"VERIFIED", "CLOSED"}


def _utc(value: str | datetime) -> str:
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if value.tzinfo is None:
        raise ValueError("timestamps must include a timezone")
    return value.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


class InMemoryDestination:
    """Fake destination used only by the isolated acceptance tests."""

    def __init__(self) -> None:
        self._items: dict[str, dict[str, str]] = {}
        self.delivery_count = 0

    def lookup(self, task_id: str) -> dict[str, str] | None:
        item = self._items.get(task_id)
        return dict(item) if item else None

    def deliver(self, task_id: str, fingerprint: str, payload: str) -> str:
        existing = self._items.get(task_id)
        if existing:
            if existing["fingerprint"] != fingerprint:
                raise DeliveryConflict(f"task ID {task_id} already exists with another fingerprint")
            return existing["receipt_id"]
        receipt_id = f"receipt:{task_id}:{fingerprint[:12]}"
        self._items[task_id] = {
            "fingerprint": fingerprint,
            "payload": payload,
            "receipt_id": receipt_id,
        }
        self.delivery_count += 1
        return receipt_id


class PilotLedger:
    """Durable local ledger for a bounded, three-scenario pilot."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = str(db_path)
        if self.db_path == ":memory:":
            raise ValueError("pilot ledger requires a temporary file so checkpoints survive reopening")
        Path(self.db_path).expanduser().parent.mkdir(parents=True, exist_ok=True)
        with self._connection() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS tasks(
                    task_id TEXT PRIMARY KEY,
                    input_evidence TEXT NOT NULL,
                    acceptance_condition TEXT NOT NULL,
                    executor TEXT NOT NULL,
                    verifier TEXT NOT NULL,
                    custodian TEXT NOT NULL,
                    dependencies_json TEXT NOT NULL,
                    status TEXT NOT NULL,
                    reserved_by TEXT,
                    reservation_version INTEGER NOT NULL DEFAULT 0,
                    reservation_expires_at TEXT,
                    result_fingerprint TEXT,
                    result_evidence TEXT,
                    receipt_id TEXT,
                    acceptance_proof TEXT,
                    blocker TEXT,
                    next_condition TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS events(
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_id TEXT REFERENCES tasks(task_id),
                    event_type TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                """
            )

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, timeout=5)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        try:
            yield conn
        finally:
            conn.close()

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        with self._connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise

    @staticmethod
    def _task(conn: sqlite3.Connection, task_id: str) -> sqlite3.Row:
        row = conn.execute("SELECT * FROM tasks WHERE task_id=?", (task_id,)).fetchone()
        if row is None:
            raise KeyError(task_id)
        return row

    @staticmethod
    def _event(
        conn: sqlite3.Connection,
        task_id: str | None,
        event_type: str,
        actor: str,
        payload: dict,
        now: str,
    ) -> None:
        conn.execute(
            "INSERT INTO events(task_id,event_type,actor,payload_json,created_at) VALUES (?,?,?,?,?)",
            (task_id, event_type, actor, json.dumps(payload, sort_keys=True), now),
        )

    @staticmethod
    def _eligible_tasks_in(conn: sqlite3.Connection) -> list[str]:
        rows = conn.execute(
            "SELECT task_id,dependencies_json FROM tasks WHERE status='ELIGIBLE' ORDER BY task_id"
        ).fetchall()
        eligible = []
        for row in rows:
            deps = json.loads(row["dependencies_json"])
            if all(
                PilotLedger._task(conn, dependency)["status"] in RESOLVED_TASK_STATES
                for dependency in deps
            ):
                eligible.append(row["task_id"])
        return eligible

    @staticmethod
    def _next_eligible_in(conn: sqlite3.Connection) -> str | None:
        eligible = PilotLedger._eligible_tasks_in(conn)
        return eligible[0] if eligible else None

    def create_task(
        self,
        task_id: str,
        *,
        input_evidence: str,
        acceptance_condition: str,
        executor: str,
        verifier: str,
        custodian: str,
        dependencies: tuple[str, ...] | list[str] = (),
        now: str | datetime,
    ) -> None:
        now_text = _utc(now)
        task_id = task_id.strip()
        roles = (executor.strip(), verifier.strip(), custodian.strip())
        if not task_id or not input_evidence.strip() or not acceptance_condition.strip():
            raise ValueError("task ID, input evidence and acceptance condition are required")
        if any(not role for role in roles) or len(set(roles)) != 3:
            raise ValueError("pilot requires one distinct executor, verifier and custodian")
        executor, verifier, custodian = roles
        deps = list(dependencies)
        if task_id in deps or len(set(deps)) != len(deps):
            raise ValueError("dependencies must be unique and cannot include the task itself")
        with self._transaction() as conn:
            task_count = conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]
            if task_count >= MAX_INITIAL_TASKS:
                raise PilotLimitExceeded(
                    f"initial V2.1 pilot is limited to {MAX_INITIAL_TASKS} task IDs"
                )
            existing_roles = conn.execute(
                "SELECT DISTINCT executor,verifier,custodian FROM tasks"
            ).fetchall()
            if existing_roles and tuple(existing_roles[0]) != roles:
                raise ValueError("one executor, verifier and custodian must serve the whole pilot")
            for dependency in deps:
                if conn.execute("SELECT 1 FROM tasks WHERE task_id=?", (dependency,)).fetchone() is None:
                    raise MissingDependency(dependency)
            conn.execute(
                """INSERT INTO tasks(
                    task_id,input_evidence,acceptance_condition,executor,verifier,custodian,
                    dependencies_json,status,created_at,updated_at
                ) VALUES (?,?,?,?,?,?,?,'ELIGIBLE',?,?)""",
                (
                    task_id, input_evidence, acceptance_condition, executor, verifier,
                    custodian, json.dumps(deps), now_text, now_text,
                ),
            )
            self._event(
                conn, task_id, "TASK_CREATED", executor,
                {
                    "input_evidence": input_evidence,
                    "acceptance_condition": acceptance_condition,
                    "executor": executor,
                    "verifier": verifier,
                    "custodian": custodian,
                    "dependencies": deps,
                    "next_eligible_task": self._next_eligible_in(conn),
                },
                now_text,
            )

    def reserve(
        self,
        task_id: str,
        *,
        actor: str,
        now: str | datetime,
        expires_at: str | datetime,
    ) -> int:
        now_text = _utc(now)
        expiry_text = _utc(expires_at)
        if expiry_text <= now_text:
            raise ValueError("reservation expiry must be after now")
        with self._transaction() as conn:
            task = self._task(conn, task_id)
            deps = json.loads(task["dependencies_json"])
            for dependency in deps:
                dep = self._task(conn, dependency)
                if dep["status"] not in RESOLVED_TASK_STATES:
                    raise DependencyBlocked(dependency)
            if task["status"] == "ELIGIBLE":
                if actor != task["executor"]:
                    raise UnauthorizedActor("only the assigned executor can create the first reservation")
                version = 1
                event_type = "TASK_RESERVED"
            elif task["status"] == "RESERVED":
                current_expiry = task["reservation_expires_at"]
                if current_expiry and current_expiry > now_text:
                    raise ReservationHeld(task_id)
                if actor != task["custodian"]:
                    raise UnauthorizedActor("only the assigned custodian can take over an expired reservation")
                version = int(task["reservation_version"]) + 1
                event_type = "RESERVATION_TAKEOVER"
            else:
                raise InvalidTransition(f"cannot reserve task in state {task['status']}")
            conn.execute(
                """UPDATE tasks SET status='RESERVED',reserved_by=?,reservation_version=?,
                   reservation_expires_at=?,updated_at=? WHERE task_id=?""",
                (actor, version, expiry_text, now_text, task_id),
            )
            self._event(
                conn, task_id, event_type, actor,
                {"reservation_version": version, "expires_at": expiry_text,
                 "input_evidence": task["input_evidence"],
                 "acceptance_condition": task["acceptance_condition"],
                 "next_eligible_task": self._next_eligible_in(conn)},
                now_text,
            )
            return version

    def record_result(
        self,
        task_id: str,
        *,
        actor: str,
        fingerprint: str,
        evidence: str,
        now: str | datetime,
    ) -> None:
        now_text = _utc(now)
        if not fingerprint.strip() or not evidence.strip():
            raise ValueError("result fingerprint and evidence are required")
        with self._transaction() as conn:
            task = self._task(conn, task_id)
            if task["status"] != "RESERVED":
                raise InvalidTransition(f"cannot record result in state {task['status']}")
            if task["reservation_expires_at"] <= now_text:
                raise ReservationHeld("reservation expired; assigned custodian must take over")
            if actor != task["reserved_by"]:
                raise UnauthorizedActor("only the current reservation holder can record the result")
            conn.execute(
                """UPDATE tasks SET status='RESULT_PENDING_ACK',result_fingerprint=?,
                   result_evidence=?,updated_at=? WHERE task_id=?""",
                (fingerprint, evidence, now_text, task_id),
            )
            self._event(
                conn, task_id, "RESULT_RECORDED", actor,
                {"fingerprint": fingerprint, "evidence": evidence,
                 "reservation_version": task["reservation_version"],
                 "next_eligible_task": self._next_eligible_in(conn)},
                now_text,
            )

    def ensure_delivery(
        self,
        task_id: str,
        *,
        actor: str,
        destination: InMemoryDestination,
        now: str | datetime,
    ) -> str:
        now_text = _utc(now)
        conflict_message = None
        block_event = None
        block_payload = {}
        receipt_id = None
        with self._transaction() as conn:
            task = self._task(conn, task_id)
            if task["status"] != "RESULT_PENDING_ACK":
                raise InvalidTransition(f"cannot reconcile delivery in state {task['status']}")
            if actor not in {task["reserved_by"], task["custodian"]}:
                raise UnauthorizedActor("only the reservation holder or custodian can reconcile")
            existing = destination.lookup(task_id)
            if existing is not None and not isinstance(existing, dict):
                conflict_message = f"destination lookup returned invalid item for {task_id}"
                block_event = "DELIVERY_RECEIPT_INVALID"
                block_payload = {"source": "lookup", "reason": "item_not_object"}
            elif existing is not None and existing.get("fingerprint") != task["result_fingerprint"]:
                conflict_message = f"destination fingerprint conflict for {task_id}"
                block_event = "DELIVERY_CONFLICT"
                block_payload = {
                    "expected_fingerprint": task["result_fingerprint"],
                    "destination_fingerprint": existing.get("fingerprint"),
                }
            else:
                if existing is not None:
                    receipt_id = existing.get("receipt_id")
                    event_type = "DESTINATION_RECONCILED"
                    receipt_source = "lookup"
                else:
                    receipt_id = destination.deliver(
                        task_id, task["result_fingerprint"], task["result_evidence"]
                    )
                    event_type = "DESTINATION_DELIVERED"
                    receipt_source = "deliver"
                if not isinstance(receipt_id, str) or not receipt_id.strip():
                    conflict_message = f"destination returned invalid receipt for {task_id}"
                    block_event = "DELIVERY_RECEIPT_INVALID"
                    block_payload = {
                        "source": receipt_source,
                        "receipt_type": type(receipt_id).__name__,
                        "receipt_empty": isinstance(receipt_id, str) and not receipt_id.strip(),
                    }
                else:
                    conn.execute(
                        "UPDATE tasks SET status='ACKNOWLEDGED',receipt_id=?,updated_at=? WHERE task_id=?",
                        (receipt_id, now_text, task_id),
                    )
                    self._event(
                        conn, task_id, event_type, actor,
                        {"receipt_id": receipt_id, "fingerprint": task["result_fingerprint"],
                         "next_eligible_task": self._next_eligible_in(conn)},
                        now_text,
                    )
                    self._event(conn, task_id, "ACK_RECORDED", actor, {"receipt_id": receipt_id}, now_text)
            if conflict_message:
                next_condition = "manual reconciliation by task ID and fingerprint/receipt; do not resend"
                conn.execute(
                    """UPDATE tasks SET status='BLOCKED',reserved_by=NULL,
                       reservation_expires_at=NULL,blocker=?,next_condition=?,updated_at=?
                       WHERE task_id=?""",
                    (conflict_message, next_condition, now_text, task_id),
                )
                self._event(
                    conn, task_id, block_event, actor,
                    {**block_payload, "next_condition": next_condition,
                     "next_eligible_task": self._next_eligible_in(conn)},
                    now_text,
                )
        if conflict_message:
            raise DeliveryConflict(conflict_message)
        assert isinstance(receipt_id, str) and receipt_id.strip()
        return receipt_id

    def verify(
        self,
        task_id: str,
        *,
        actor: str,
        proof: str,
        now: str | datetime,
    ) -> None:
        now_text = _utc(now)
        if not proof.strip():
            raise MissingProof("acceptance proof is required")
        with self._transaction() as conn:
            task = self._task(conn, task_id)
            if task["status"] != "ACKNOWLEDGED":
                raise InvalidTransition(f"cannot verify task in state {task['status']}")
            if actor != task["verifier"]:
                raise UnauthorizedActor("only the assigned verifier can verify acceptance")
            conn.execute(
                "UPDATE tasks SET status='VERIFIED',acceptance_proof=?,updated_at=? WHERE task_id=?",
                (proof, now_text, task_id),
            )
            self._event(
                conn, task_id, "ACCEPTANCE_VERIFIED", actor,
                {"proof": proof, "next_eligible_task": self._next_eligible_in(conn)},
                now_text,
            )

    def close(
        self,
        task_id: str,
        *,
        actor: str,
        proof: str,
        now: str | datetime,
    ) -> None:
        now_text = _utc(now)
        if not proof.strip():
            raise MissingProof("closure requires acceptance proof")
        with self._transaction() as conn:
            task = self._task(conn, task_id)
            if task["status"] != "VERIFIED" or not task["acceptance_proof"]:
                raise MissingProof("task cannot close before verified acceptance")
            if proof != task["acceptance_proof"]:
                raise MissingProof("closure proof does not match verified proof")
            if actor not in {task["executor"], task["custodian"]}:
                raise UnauthorizedActor("only executor or custodian can close the verified task")
            conn.execute(
                "UPDATE tasks SET status='CLOSED',updated_at=? WHERE task_id=?",
                (now_text, task_id),
            )
            self._event(
                conn, task_id, "TASK_CLOSED", actor,
                {"proof": proof, "next_eligible_task": self._next_eligible_in(conn)},
                now_text,
            )

    def block(
        self,
        task_id: str,
        *,
        actor: str,
        reason: str,
        next_condition: str,
        now: str | datetime,
    ) -> None:
        now_text = _utc(now)
        if not reason.strip() or not next_condition.strip():
            raise ValueError("block reason and next condition are required")
        with self._transaction() as conn:
            task = self._task(conn, task_id)
            if task["status"] not in {"ELIGIBLE", "RESERVED"}:
                raise InvalidTransition(f"cannot block task in state {task['status']}")
            if actor not in {task["executor"], task["custodian"]}:
                raise UnauthorizedActor("only executor or custodian can record a blocker")
            conn.execute(
                """UPDATE tasks SET status='BLOCKED',reserved_by=NULL,
                   reservation_expires_at=NULL,blocker=?,next_condition=?,updated_at=?
                   WHERE task_id=?""",
                (reason, next_condition, now_text, task_id),
            )
            self._event(
                conn, task_id, "TASK_BLOCKED", actor,
                {"reason": reason, "next_condition": next_condition,
                 "next_eligible_task": self._next_eligible_in(conn)},
                now_text,
            )

    def set_turn_state(
        self,
        state: str,
        *,
        actor: str,
        now: str | datetime,
        impediment: str | None = None,
        evidence: str | None = None,
        next_condition: str | None = None,
    ) -> None:
        if state not in TURN_STATES:
            raise ValueError(f"unknown turn state: {state}")
        if state in {"RELEVO EN ESPERA", "INTERVENCIÓN DEL TITULAR", "INTERRUPCIÓN EXTERNA"}:
            if not all(value and value.strip() for value in (impediment, evidence, next_condition)):
                raise MissingProof("pause state requires time, impediment, evidence and next condition")
        now_text = _utc(now)
        with self._transaction() as conn:
            self._event(
                conn, None, "TURN_STATE", actor,
                {"state": state, "impediment": impediment,
                 "evidence": evidence, "next_condition": next_condition,
                 "next_eligible_task": self._next_eligible_in(conn)},
                now_text,
            )

    def task(self, task_id: str) -> dict:
        with self._connection() as conn:
            row = self._task(conn, task_id)
            result = dict(row)
            result["dependencies"] = json.loads(result.pop("dependencies_json"))
            return result

    def eligible_tasks(self) -> list[str]:
        with self._connection() as conn:
            return self._eligible_tasks_in(conn)

    def next_eligible_task(self) -> str | None:
        with self._connection() as conn:
            return self._next_eligible_in(conn)

    def events(self, task_id: str | None = None) -> list[dict]:
        with self._connection() as conn:
            if task_id is None:
                rows = conn.execute("SELECT * FROM events ORDER BY seq").fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM events WHERE task_id=? ORDER BY seq", (task_id,)
                ).fetchall()
            result = []
            for row in rows:
                item = dict(row)
                item["payload"] = json.loads(item.pop("payload_json"))
                result.append(item)
            return result
