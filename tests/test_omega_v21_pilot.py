import multiprocessing
import threading
import time
import sqlite3
import sys
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from experiments.omega_v21_pilot.ledger import (
    DeliveryConflict,
    InvalidTransition,
    InMemoryDestination,
    MissingProof,
    PilotLedger,
    PilotLimitExceeded,
    ReservationHeld,
    UnauthorizedActor,
)


EXECUTOR = "executor-A"
VERIFIER = "verifier-B"
CUSTODIAN = "custodian-C"
T0 = "2026-12-16T03:00:00Z"


class SQLiteDestination:
    """Process-shared idempotent destination used only by the concurrency test."""

    def __init__(self, path):
        self.path = str(path)

    def initialize(self):
        with sqlite3.connect(self.path, timeout=10) as conn:
            conn.execute(
                "CREATE TABLE deliveries (task_id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, receipt_id TEXT NOT NULL)"
            )
            conn.execute(
                "CREATE TABLE metrics (name TEXT PRIMARY KEY, value INTEGER NOT NULL)"
            )
            conn.execute(
                "INSERT INTO metrics(name, value) VALUES('deliver_calls', 0)"
            )

    def lookup(self, task_id):
        with sqlite3.connect(self.path, timeout=10) as conn:
            row = conn.execute(
                "SELECT fingerprint, receipt_id FROM deliveries WHERE task_id=?",
                (task_id,),
            ).fetchone()
        return None if row is None else {"fingerprint": row[0], "receipt_id": row[1]}

    def deliver(self, task_id, fingerprint, payload):
        with sqlite3.connect(self.path, timeout=10) as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "UPDATE metrics SET value=value+1 WHERE name='deliver_calls'"
            )
            row = conn.execute(
                "SELECT fingerprint, receipt_id FROM deliveries WHERE task_id=?",
                (task_id,),
            ).fetchone()
            if row:
                if row[0] != fingerprint:
                    raise DeliveryConflict("destination fingerprint conflict")
                conn.commit()
                return row[1]
            time.sleep(0.15)
            receipt_id = f"receipt:{task_id}:{fingerprint[:12]}"
            conn.execute(
                "INSERT INTO deliveries(task_id, fingerprint, receipt_id) VALUES(?,?,?)",
                (task_id, fingerprint, receipt_id),
            )
            conn.commit()
            return receipt_id

    @property
    def delivery_calls(self):
        with sqlite3.connect(self.path, timeout=10) as conn:
            row = conn.execute(
                "SELECT value FROM metrics WHERE name='deliver_calls'"
            ).fetchone()
        return row[0]


def _multiprocess_reconcile_worker(ledger, destination, barrier, result_queue):
    try:
        barrier.wait(timeout=10)
        receipt = ledger.ensure_delivery(
            "TASK-MULTIPROCESS-DELIVERY",
            actor=CUSTODIAN,
            destination=destination,
            now="2026-12-16T03:02:00Z",
        )
        result_queue.put(("ok", receipt))
    except Exception as exc:
        result_queue.put(("error", type(exc).__name__, str(exc)))



def _create(ledger, task_id, dependencies=()):
    ledger.create_task(
        task_id,
        input_evidence=f"input:{task_id}",
        acceptance_condition=f"accept:{task_id}",
        executor=EXECUTOR,
        verifier=VERIFIER,
        custodian=CUSTODIAN,
        dependencies=dependencies,
        now=T0,
    )


def test_faro_approved_three_task_v21_pilot(tmp_path):
    db = tmp_path / "pilot.sqlite"
    ledger = PilotLedger(db)

    # Exactly three task IDs: a dependency, one independent task, and its waiter.
    _create(ledger, "TASK-RESERVE")
    _create(ledger, "TASK-DELIVERY")
    _create(ledger, "TASK-WAITING", dependencies=("TASK-RESERVE",))
    with pytest.raises(PilotLimitExceeded):
        _create(ledger, "TASK-FOUR")

    # Scenario 1 — interruption immediately after reservation.
    assert ledger.reserve(
        "TASK-RESERVE",
        actor=EXECUTOR,
        now=T0,
        expires_at="2026-12-16T03:10:00Z",
    ) == 1
    resumed = PilotLedger(db)
    with pytest.raises(ReservationHeld):
        resumed.reserve(
            "TASK-RESERVE",
            actor=CUSTODIAN,
            now="2026-12-16T03:05:00Z",
            expires_at="2026-12-16T03:15:00Z",
        )
    with pytest.raises(ReservationHeld):
        resumed.record_result(
            "TASK-RESERVE",
            actor=EXECUTOR,
            fingerprint="expired",
            evidence="must-not-commit",
            now="2026-12-16T03:11:00Z",
        )
    assert resumed.reserve(
        "TASK-RESERVE",
        actor=CUSTODIAN,
        now="2026-12-16T03:11:00Z",
        expires_at="2026-12-16T03:21:00Z",
    ) == 2

    # A stale executor from reservation version 1 must not commit after takeover.
    with pytest.raises(UnauthorizedActor):
        resumed.record_result(
            "TASK-RESERVE",
            actor=EXECUTOR,
            fingerprint="stale-version-1",
            evidence="must-not-commit-after-takeover",
            now="2026-12-16T03:12:00Z",
        )
    task_after_stale_attempt = resumed.task("TASK-RESERVE")
    assert task_after_stale_attempt["status"] == "RESERVED"
    assert task_after_stale_attempt["reserved_by"] == CUSTODIAN
    assert task_after_stale_attempt["reservation_version"] == 2
    assert task_after_stale_attempt["result_fingerprint"] is None
    assert [event["event_type"] for event in resumed.events("TASK-RESERVE")] == [
        "TASK_CREATED", "TASK_RESERVED", "RESERVATION_TAKEOVER"
    ]

    # Scenario 3 — block a dependency; the independent delivery task must advance.
    resumed.block(
        "TASK-RESERVE",
        actor=CUSTODIAN,
        reason="dependency evidence unavailable",
        next_condition="source evidence restored and hash verified",
        now="2026-12-16T03:12:00Z",
    )
    assert resumed.eligible_tasks() == ["TASK-DELIVERY"]
    assert resumed.task("TASK-WAITING")["status"] == "ELIGIBLE"
    blocked_event = next(
        event for event in resumed.events("TASK-RESERVE")
        if event["event_type"] == "TASK_BLOCKED"
    )
    assert blocked_event["payload"]["next_eligible_task"] == "TASK-DELIVERY"
    with pytest.raises(MissingProof):
        resumed.set_turn_state(
            "RELEVO EN ESPERA",
            actor=EXECUTOR,
            now="2026-12-16T03:12:30Z",
            impediment="dependency blocked",
            evidence="event:TASK-RESERVE",
            next_condition=None,
        )
    resumed.set_turn_state(
        "RELEVO EN ESPERA",
        actor=EXECUTOR,
        now="2026-12-16T03:12:31Z",
        impediment="dependency blocked",
        evidence="event:TASK-RESERVE",
        next_condition="source evidence restored",
    )
    assert resumed.events()[-1]["payload"]["next_eligible_task"] == "TASK-DELIVERY"

    # Scenario 2 — destination accepted the result, process stopped before its ack.
    resumed.reserve(
        "TASK-DELIVERY",
        actor=EXECUTOR,
        now="2026-12-16T03:13:00Z",
        expires_at="2026-12-16T03:23:00Z",
    )
    resumed.record_result(
        "TASK-DELIVERY",
        actor=EXECUTOR,
        fingerprint="f" * 64,
        evidence="evidence:result-delivery",
        now="2026-12-16T03:14:00Z",
    )
    destination = InMemoryDestination()
    first_receipt = destination.deliver(
        "TASK-DELIVERY", "f" * 64, "evidence:result-delivery"
    )

    resumed_after_cut = PilotLedger(db)
    receipt = resumed_after_cut.ensure_delivery(
        "TASK-DELIVERY",
        actor=CUSTODIAN,
        destination=destination,
        now="2026-12-16T03:15:00Z",
    )
    assert receipt == first_receipt
    assert destination.delivery_count == 1
    assert resumed_after_cut.task("TASK-DELIVERY")["status"] == "ACKNOWLEDGED"
    assert any(
        event["event_type"] == "DESTINATION_RECONCILED"
        for event in resumed_after_cut.events("TASK-DELIVERY")
    )
    with pytest.raises(DeliveryConflict):
        destination.deliver("TASK-DELIVERY", "0" * 64, "different-result")

    # No closure without proof; only the assigned verifier can supply it.
    with pytest.raises(MissingProof):
        resumed_after_cut.close(
            "TASK-DELIVERY",
            actor=EXECUTOR,
            proof="unverified",
            now="2026-12-16T03:16:00Z",
        )
    resumed_after_cut.verify(
        "TASK-DELIVERY",
        actor=VERIFIER,
        proof="acceptance-proof",
        now="2026-12-16T03:17:00Z",
    )
    resumed_after_cut.close(
        "TASK-DELIVERY",
        actor=EXECUTOR,
        proof="acceptance-proof",
        now="2026-12-16T03:18:00Z",
    )

    assert resumed_after_cut.task("TASK-RESERVE")["status"] == "BLOCKED"
    assert resumed_after_cut.task("TASK-DELIVERY")["status"] == "CLOSED"
    assert resumed_after_cut.task("TASK-WAITING")["status"] == "ELIGIBLE"
    assert resumed_after_cut.next_eligible_task() is None
    assert destination.delivery_count == 1


def test_concurrent_reservations_allow_only_one_winner(tmp_path):
    db = tmp_path / "pilot-race.sqlite"
    ledger = PilotLedger(db)
    _create(ledger, "TASK-RACE")
    barrier = Barrier(2)

    def reserve_once():
        worker = PilotLedger(db)
        barrier.wait(timeout=3)
        try:
            version = worker.reserve(
                "TASK-RACE",
                actor=EXECUTOR,
                now=T0,
                expires_at="2026-12-16T03:10:00Z",
            )
            return ("reserved", version)
        except ReservationHeld:
            return ("held", None)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: reserve_once(), range(2)))

    assert sorted(status for status, _ in results) == ["held", "reserved"]
    assert [version for status, version in results if status == "reserved"] == [1]
    task = ledger.task("TASK-RACE")
    assert task["status"] == "RESERVED"
    assert task["reserved_by"] == EXECUTOR
    assert task["reservation_version"] == 1
    assert [event["event_type"] for event in ledger.events("TASK-RACE")] == [
        "TASK_CREATED", "TASK_RESERVED"
    ]



def test_concurrent_executor_and_custodian_cannot_both_claim_initial_reservation(tmp_path):
    db = tmp_path / "pilot-two-actors.sqlite"
    ledger = PilotLedger(db)
    _create(ledger, "TASK-TWO-ACTORS")
    barrier = Barrier(2)

    def reserve_once(actor):
        worker = PilotLedger(db)
        barrier.wait(timeout=3)
        try:
            version = worker.reserve(
                "TASK-TWO-ACTORS",
                actor=actor,
                now=T0,
                expires_at="2026-12-16T03:10:00Z",
            )
            return ("reserved", actor, version)
        except (UnauthorizedActor, ReservationHeld) as error:
            return ("rejected", actor, type(error).__name__)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(reserve_once, (EXECUTOR, CUSTODIAN)))

    winners = [item for item in results if item[0] == "reserved"]
    rejected = [item for item in results if item[0] == "rejected"]
    assert winners == [("reserved", EXECUTOR, 1)]
    assert len(rejected) == 1
    assert rejected[0][1] == CUSTODIAN
    assert rejected[0][2] in {"UnauthorizedActor", "ReservationHeld"}

    with pytest.raises(UnauthorizedActor):
        ledger.record_result(
            "TASK-TWO-ACTORS",
            actor=CUSTODIAN,
            fingerprint="custodian-must-not-write",
            evidence="unauthorized-result",
            now="2026-12-16T03:01:00Z",
        )

    task = ledger.task("TASK-TWO-ACTORS")
    assert task["status"] == "RESERVED"
    assert task["reserved_by"] == EXECUTOR
    assert task["reservation_version"] == 1
    assert task["result_fingerprint"] is None
    assert [event["event_type"] for event in ledger.events("TASK-TWO-ACTORS")] == [
        "TASK_CREATED", "TASK_RESERVED"
    ]



def test_delivery_reconciles_after_sqlite_ack_write_failure(tmp_path):
    db = tmp_path / "pilot-ack-failure.sqlite"
    ledger = PilotLedger(db)
    _create(ledger, "TASK-ACK-FAIL")
    ledger.reserve(
        "TASK-ACK-FAIL",
        actor=EXECUTOR,
        now=T0,
        expires_at="2026-12-16T03:10:00Z",
    )
    ledger.record_result(
        "TASK-ACK-FAIL",
        actor=EXECUTOR,
        fingerprint="a" * 64,
        evidence="evidence:ack-failure",
        now="2026-12-16T03:01:00Z",
    )
    destination = InMemoryDestination()

    # Inject a durable-ledger failure after the destination has accepted delivery.
    with sqlite3.connect(db) as conn:
        conn.execute(
            """
            CREATE TRIGGER fail_ack_record
            BEFORE INSERT ON events
            WHEN NEW.event_type = 'ACK_RECORDED'
            BEGIN
                SELECT RAISE(ABORT, 'simulated ack write failure');
            END;
            """
        )

    with pytest.raises(sqlite3.IntegrityError, match="simulated ack write failure"):
        ledger.ensure_delivery(
            "TASK-ACK-FAIL",
            actor=CUSTODIAN,
            destination=destination,
            now="2026-12-16T03:02:00Z",
        )

    # The external side effect survived, while the SQLite transaction rolled back.
    assert destination.delivery_count == 1
    assert destination.lookup("TASK-ACK-FAIL")["fingerprint"] == "a" * 64
    assert ledger.task("TASK-ACK-FAIL")["status"] == "RESULT_PENDING_ACK"
    event_types_after_failure = [
        event["event_type"] for event in ledger.events("TASK-ACK-FAIL")
    ]
    assert "DESTINATION_DELIVERED" not in event_types_after_failure
    assert "ACK_RECORDED" not in event_types_after_failure

    # A retry must discover the matching destination receipt, not send again.
    with sqlite3.connect(db) as conn:
        conn.execute("DROP TRIGGER fail_ack_record")

    receipt = ledger.ensure_delivery(
        "TASK-ACK-FAIL",
        actor=CUSTODIAN,
        destination=destination,
        now="2026-12-16T03:03:00Z",
    )
    assert receipt == destination.lookup("TASK-ACK-FAIL")["receipt_id"]
    assert destination.delivery_count == 1
    assert ledger.task("TASK-ACK-FAIL")["status"] == "ACKNOWLEDGED"
    final_events = [
        event["event_type"] for event in ledger.events("TASK-ACK-FAIL")
    ]
    assert final_events.count("DESTINATION_RECONCILED") == 1
    assert final_events.count("DESTINATION_DELIVERED") == 0
    assert final_events.count("ACK_RECORDED") == 1



def test_delivery_conflict_is_fail_closed_and_rollback_safe(tmp_path):
    db = tmp_path / "pilot-delivery-conflict.sqlite"
    ledger = PilotLedger(db)
    _create(ledger, "TASK-CONFLICT")
    ledger.reserve(
        "TASK-CONFLICT",
        actor=EXECUTOR,
        now=T0,
        expires_at="2026-12-16T03:10:00Z",
    )
    ledger.record_result(
        "TASK-CONFLICT",
        actor=EXECUTOR,
        fingerprint="a" * 64,
        evidence="evidence:expected-result",
        now="2026-12-16T03:01:00Z",
    )
    destination = InMemoryDestination()
    destination.deliver(
        "TASK-CONFLICT", "b" * 64, "evidence:foreign-result"
    )

    # Fail the conflict audit event after the ledger has tentatively changed state.
    with sqlite3.connect(db) as conn:
        conn.execute(
            """
            CREATE TRIGGER fail_delivery_conflict
            BEFORE INSERT ON events
            WHEN NEW.event_type = 'DELIVERY_CONFLICT'
            BEGIN
                SELECT RAISE(ABORT, 'simulated conflict ledger failure');
            END;
            """
        )

    with pytest.raises(sqlite3.IntegrityError, match="simulated conflict ledger failure"):
        ledger.ensure_delivery(
            "TASK-CONFLICT",
            actor=CUSTODIAN,
            destination=destination,
            now="2026-12-16T03:02:00Z",
        )

    # The failed audit transaction must not partially block or acknowledge the task.
    assert ledger.task("TASK-CONFLICT")["status"] == "RESULT_PENDING_ACK"
    assert ledger.task("TASK-CONFLICT")["result_fingerprint"] == "a" * 64
    assert destination.delivery_count == 1
    assert destination.lookup("TASK-CONFLICT")["fingerprint"] == "b" * 64
    event_types_after_failure = [
        event["event_type"] for event in ledger.events("TASK-CONFLICT")
    ]
    assert "DELIVERY_CONFLICT" not in event_types_after_failure
    assert "ACK_RECORDED" not in event_types_after_failure
    assert "DESTINATION_DELIVERED" not in event_types_after_failure

    # Retry must fail closed, persist the blocker, and never resend the foreign item.
    with sqlite3.connect(db) as conn:
        conn.execute("DROP TRIGGER fail_delivery_conflict")

    with pytest.raises(DeliveryConflict, match="destination fingerprint conflict"):
        ledger.ensure_delivery(
            "TASK-CONFLICT",
            actor=CUSTODIAN,
            destination=destination,
            now="2026-12-16T03:03:00Z",
        )

    task = ledger.task("TASK-CONFLICT")
    assert task["status"] == "BLOCKED"
    assert task["reserved_by"] is None
    assert task["result_fingerprint"] == "a" * 64
    assert "do not resend" in task["next_condition"]
    assert destination.delivery_count == 1
    assert destination.lookup("TASK-CONFLICT")["fingerprint"] == "b" * 64
    final_events = [
        event["event_type"] for event in ledger.events("TASK-CONFLICT")
    ]
    assert final_events.count("DELIVERY_CONFLICT") == 1
    assert "ACK_RECORDED" not in final_events
    assert "DESTINATION_DELIVERED" not in final_events



def test_acknowledged_delivery_cannot_be_replayed(tmp_path):
    db = tmp_path / "pilot-terminal-ack.sqlite"
    ledger = PilotLedger(db)
    _create(ledger, "TASK-TERMINAL-ACK")
    ledger.reserve(
        "TASK-TERMINAL-ACK",
        actor=EXECUTOR,
        now=T0,
        expires_at="2026-12-16T03:10:00Z",
    )
    ledger.record_result(
        "TASK-TERMINAL-ACK",
        actor=EXECUTOR,
        fingerprint="c" * 64,
        evidence="evidence:terminal-ack",
        now="2026-12-16T03:01:00Z",
    )
    destination = InMemoryDestination()
    receipt = ledger.ensure_delivery(
        "TASK-TERMINAL-ACK",
        actor=CUSTODIAN,
        destination=destination,
        now="2026-12-16T03:02:00Z",
    )
    events_before = ledger.events("TASK-TERMINAL-ACK")

    with pytest.raises(InvalidTransition, match="cannot reconcile delivery in state ACKNOWLEDGED"):
        ledger.ensure_delivery(
            "TASK-TERMINAL-ACK",
            actor=CUSTODIAN,
            destination=destination,
            now="2026-12-16T03:03:00Z",
        )

    assert ledger.task("TASK-TERMINAL-ACK")["status"] == "ACKNOWLEDGED"
    assert ledger.task("TASK-TERMINAL-ACK")["receipt_id"] == receipt
    assert destination.delivery_count == 1
    assert ledger.events("TASK-TERMINAL-ACK") == events_before
    assert sum(e["event_type"] == "ACK_RECORDED" for e in events_before) == 1
    assert sum(e["event_type"] == "DESTINATION_DELIVERED" for e in events_before) == 1


def test_verifier_cannot_trigger_delivery_or_acknowledgement(tmp_path):
    db = tmp_path / "pilot-unauthorized-delivery.sqlite"
    ledger = PilotLedger(db)
    _create(ledger, "TASK-UNAUTHORIZED-DELIVERY")
    ledger.reserve(
        "TASK-UNAUTHORIZED-DELIVERY",
        actor=EXECUTOR,
        now=T0,
        expires_at="2026-12-16T03:10:00Z",
    )
    ledger.record_result(
        "TASK-UNAUTHORIZED-DELIVERY",
        actor=EXECUTOR,
        fingerprint="d" * 64,
        evidence="evidence:unauthorized-delivery",
        now="2026-12-16T03:01:00Z",
    )
    destination = InMemoryDestination()
    events_before = ledger.events("TASK-UNAUTHORIZED-DELIVERY")

    with pytest.raises(UnauthorizedActor):
        ledger.ensure_delivery(
            "TASK-UNAUTHORIZED-DELIVERY",
            actor=VERIFIER,
            destination=destination,
            now="2026-12-16T03:02:00Z",
        )

    assert ledger.task("TASK-UNAUTHORIZED-DELIVERY")["status"] == "RESULT_PENDING_ACK"
    assert destination.delivery_count == 0
    assert destination.lookup("TASK-UNAUTHORIZED-DELIVERY") is None
    assert ledger.events("TASK-UNAUTHORIZED-DELIVERY") == events_before


def test_closed_task_rejects_repeated_verification_and_closure(tmp_path):
    db = tmp_path / "pilot-closed-terminal.sqlite"
    ledger = PilotLedger(db)
    _create(ledger, "TASK-CLOSED-TERMINAL")
    ledger.reserve(
        "TASK-CLOSED-TERMINAL",
        actor=EXECUTOR,
        now=T0,
        expires_at="2026-12-16T03:10:00Z",
    )
    ledger.record_result(
        "TASK-CLOSED-TERMINAL",
        actor=EXECUTOR,
        fingerprint="e" * 64,
        evidence="evidence:closed-terminal",
        now="2026-12-16T03:01:00Z",
    )
    destination = InMemoryDestination()
    ledger.ensure_delivery(
        "TASK-CLOSED-TERMINAL",
        actor=CUSTODIAN,
        destination=destination,
        now="2026-12-16T03:02:00Z",
    )
    ledger.verify(
        "TASK-CLOSED-TERMINAL",
        actor=VERIFIER,
        proof="proof:closed-terminal",
        now="2026-12-16T03:03:00Z",
    )
    ledger.close(
        "TASK-CLOSED-TERMINAL",
        actor=EXECUTOR,
        proof="proof:closed-terminal",
        now="2026-12-16T03:04:00Z",
    )
    events_before = ledger.events("TASK-CLOSED-TERMINAL")

    with pytest.raises(InvalidTransition):
        ledger.verify(
            "TASK-CLOSED-TERMINAL",
            actor=VERIFIER,
            proof="proof:closed-terminal",
            now="2026-12-16T03:05:00Z",
        )
    with pytest.raises(MissingProof):
        ledger.close(
            "TASK-CLOSED-TERMINAL",
            actor=EXECUTOR,
            proof="proof:closed-terminal",
            now="2026-12-16T03:06:00Z",
        )

    assert ledger.task("TASK-CLOSED-TERMINAL")["status"] == "CLOSED"
    assert destination.delivery_count == 1
    assert ledger.events("TASK-CLOSED-TERMINAL") == events_before



def test_delivery_reconciles_after_destination_accepts_then_times_out(tmp_path):
    db = tmp_path / "pilot-ambiguous-timeout.sqlite"
    ledger = PilotLedger(db)
    _create(ledger, "TASK-AMBIGUOUS-TIMEOUT")
    ledger.reserve(
        "TASK-AMBIGUOUS-TIMEOUT",
        actor=EXECUTOR,
        now=T0,
        expires_at="2026-12-16T03:10:00Z",
    )
    ledger.record_result(
        "TASK-AMBIGUOUS-TIMEOUT",
        actor=EXECUTOR,
        fingerprint="f" * 64,
        evidence="evidence:accepted-before-timeout",
        now="2026-12-16T03:01:00Z",
    )

    class AcceptThenTimeoutDestination(InMemoryDestination):
        def deliver(self, task_id, fingerprint, payload):
            super().deliver(task_id, fingerprint, payload)
            raise TimeoutError("simulated lost response after destination acceptance")

    destination = AcceptThenTimeoutDestination()
    with pytest.raises(TimeoutError, match="lost response after destination acceptance"):
        ledger.ensure_delivery(
            "TASK-AMBIGUOUS-TIMEOUT",
            actor=CUSTODIAN,
            destination=destination,
            now="2026-12-16T03:02:00Z",
        )

    # The destination committed the item, but the caller never received its receipt.
    assert destination.delivery_count == 1
    stored = destination.lookup("TASK-AMBIGUOUS-TIMEOUT")
    assert stored["fingerprint"] == "f" * 64
    assert ledger.task("TASK-AMBIGUOUS-TIMEOUT")["status"] == "RESULT_PENDING_ACK"
    events_after_timeout = [
        event["event_type"] for event in ledger.events("TASK-AMBIGUOUS-TIMEOUT")
    ]
    assert "DESTINATION_DELIVERED" not in events_after_timeout
    assert "ACK_RECORDED" not in events_after_timeout

    # Retry must discover the committed item and reconcile, never send a second time.
    receipt = ledger.ensure_delivery(
        "TASK-AMBIGUOUS-TIMEOUT",
        actor=CUSTODIAN,
        destination=destination,
        now="2026-12-16T03:03:00Z",
    )
    assert receipt == stored["receipt_id"]
    assert destination.delivery_count == 1
    assert ledger.task("TASK-AMBIGUOUS-TIMEOUT")["status"] == "ACKNOWLEDGED"
    final_events = [
        event["event_type"] for event in ledger.events("TASK-AMBIGUOUS-TIMEOUT")
    ]
    assert final_events.count("DESTINATION_RECONCILED") == 1
    assert final_events.count("ACK_RECORDED") == 1
    assert final_events.count("DESTINATION_DELIVERED") == 0



def test_invalid_delivery_receipt_after_acceptance_blocks_without_ack(tmp_path):
    db = tmp_path / "pilot-invalid-deliver-receipt.sqlite"
    ledger = PilotLedger(db)
    _create(ledger, "TASK-INVALID-DELIVER-RECEIPT")
    ledger.reserve(
        "TASK-INVALID-DELIVER-RECEIPT",
        actor=EXECUTOR,
        now=T0,
        expires_at="2026-12-16T03:10:00Z",
    )
    ledger.record_result(
        "TASK-INVALID-DELIVER-RECEIPT",
        actor=EXECUTOR,
        fingerprint="1" * 64,
        evidence="evidence:invalid-deliver-receipt",
        now="2026-12-16T03:01:00Z",
    )

    class EmptyReceiptDestination(InMemoryDestination):
        def deliver(self, task_id, fingerprint, payload):
            super().deliver(task_id, fingerprint, payload)
            return ""

    destination = EmptyReceiptDestination()
    with pytest.raises(DeliveryConflict, match="invalid receipt"):
        ledger.ensure_delivery(
            "TASK-INVALID-DELIVER-RECEIPT",
            actor=CUSTODIAN,
            destination=destination,
            now="2026-12-16T03:02:00Z",
        )

    task = ledger.task("TASK-INVALID-DELIVER-RECEIPT")
    assert task["status"] == "BLOCKED"
    assert task["receipt_id"] is None
    assert "do not resend" in task["next_condition"]
    assert destination.delivery_count == 1
    assert destination.lookup("TASK-INVALID-DELIVER-RECEIPT")["fingerprint"] == "1" * 64
    event_types = [
        event["event_type"] for event in ledger.events("TASK-INVALID-DELIVER-RECEIPT")
    ]
    assert event_types.count("DELIVERY_RECEIPT_INVALID") == 1
    assert "DESTINATION_DELIVERED" not in event_types
    assert "ACK_RECORDED" not in event_types
    with pytest.raises(InvalidTransition):
        ledger.ensure_delivery(
            "TASK-INVALID-DELIVER-RECEIPT",
            actor=CUSTODIAN,
            destination=destination,
            now="2026-12-16T03:03:00Z",
        )
    assert destination.delivery_count == 1


def test_lookup_with_missing_receipt_blocks_without_resend(tmp_path):
    db = tmp_path / "pilot-invalid-lookup-receipt.sqlite"
    ledger = PilotLedger(db)
    _create(ledger, "TASK-INVALID-LOOKUP-RECEIPT")
    ledger.reserve(
        "TASK-INVALID-LOOKUP-RECEIPT",
        actor=EXECUTOR,
        now=T0,
        expires_at="2026-12-16T03:10:00Z",
    )
    ledger.record_result(
        "TASK-INVALID-LOOKUP-RECEIPT",
        actor=EXECUTOR,
        fingerprint="2" * 64,
        evidence="evidence:invalid-lookup-receipt",
        now="2026-12-16T03:01:00Z",
    )

    class MissingReceiptLookupDestination:
        delivery_count = 0

        def lookup(self, task_id):
            return {"fingerprint": "2" * 64, "receipt_id": None}

        def deliver(self, task_id, fingerprint, payload):
            raise AssertionError("deliver must not run when lookup has an invalid receipt")

    destination = MissingReceiptLookupDestination()
    with pytest.raises(DeliveryConflict, match="invalid receipt"):
        ledger.ensure_delivery(
            "TASK-INVALID-LOOKUP-RECEIPT",
            actor=CUSTODIAN,
            destination=destination,
            now="2026-12-16T03:02:00Z",
        )

    task = ledger.task("TASK-INVALID-LOOKUP-RECEIPT")
    assert task["status"] == "BLOCKED"
    assert task["receipt_id"] is None
    assert "do not resend" in task["next_condition"]
    assert destination.delivery_count == 0
    event_types = [
        event["event_type"] for event in ledger.events("TASK-INVALID-LOOKUP-RECEIPT")
    ]
    assert event_types.count("DELIVERY_RECEIPT_INVALID") == 1
    assert "DESTINATION_DELIVERED" not in event_types
    assert "ACK_RECORDED" not in event_types



def test_invalid_receipt_audit_failure_reconciles_on_retry(tmp_path):
    db = tmp_path / "pilot-invalid-receipt-audit-failure.sqlite"
    ledger = PilotLedger(db)
    _create(ledger, "TASK-INVALID-RECEIPT-AUDIT")
    ledger.reserve(
        "TASK-INVALID-RECEIPT-AUDIT",
        actor=EXECUTOR,
        now=T0,
        expires_at="2026-12-16T03:10:00Z",
    )
    ledger.record_result(
        "TASK-INVALID-RECEIPT-AUDIT",
        actor=EXECUTOR,
        fingerprint="3" * 64,
        evidence="evidence:invalid-receipt-audit",
        now="2026-12-16T03:01:00Z",
    )

    class EmptyReceiptDestination(InMemoryDestination):
        def deliver(self, task_id, fingerprint, payload):
            super().deliver(task_id, fingerprint, payload)
            return ""

    destination = EmptyReceiptDestination()
    with sqlite3.connect(db) as conn:
        conn.execute(
            """
            CREATE TRIGGER fail_invalid_receipt_event
            BEFORE INSERT ON events
            WHEN NEW.event_type = 'DELIVERY_RECEIPT_INVALID'
            BEGIN
                SELECT RAISE(ABORT, 'simulated invalid receipt audit failure');
            END;
            """
        )

    with pytest.raises(sqlite3.IntegrityError, match="simulated invalid receipt audit failure"):
        ledger.ensure_delivery(
            "TASK-INVALID-RECEIPT-AUDIT",
            actor=CUSTODIAN,
            destination=destination,
            now="2026-12-16T03:02:00Z",
        )

    # The event failure rolls back the block, but the external destination has accepted once.
    assert ledger.task("TASK-INVALID-RECEIPT-AUDIT")["status"] == "RESULT_PENDING_ACK"
    assert destination.delivery_count == 1
    stored = destination.lookup("TASK-INVALID-RECEIPT-AUDIT")
    assert stored["fingerprint"] == "3" * 64
    assert isinstance(stored["receipt_id"], str) and stored["receipt_id"]
    event_types_after_failure = [
        event["event_type"] for event in ledger.events("TASK-INVALID-RECEIPT-AUDIT")
    ]
    assert "DELIVERY_RECEIPT_INVALID" not in event_types_after_failure
    assert "ACK_RECORDED" not in event_types_after_failure
    assert "DESTINATION_DELIVERED" not in event_types_after_failure

    with sqlite3.connect(db) as conn:
        conn.execute("DROP TRIGGER fail_invalid_receipt_event")

    receipt = ledger.ensure_delivery(
        "TASK-INVALID-RECEIPT-AUDIT",
        actor=CUSTODIAN,
        destination=destination,
        now="2026-12-16T03:03:00Z",
    )
    assert receipt == stored["receipt_id"]
    assert destination.delivery_count == 1
    assert ledger.task("TASK-INVALID-RECEIPT-AUDIT")["status"] == "ACKNOWLEDGED"
    final_events = [
        event["event_type"] for event in ledger.events("TASK-INVALID-RECEIPT-AUDIT")
    ]
    assert final_events.count("DESTINATION_RECONCILED") == 1
    assert final_events.count("ACK_RECORDED") == 1
    assert final_events.count("DESTINATION_DELIVERED") == 0
    assert final_events.count("DELIVERY_RECEIPT_INVALID") == 0



def test_concurrent_custodians_deliver_only_once(tmp_path):
    db = tmp_path / "pilot-concurrent-delivery.sqlite"
    ledger = PilotLedger(db)
    _create(ledger, "TASK-CONCURRENT-DELIVERY")
    ledger.reserve(
        "TASK-CONCURRENT-DELIVERY",
        actor=EXECUTOR,
        now=T0,
        expires_at="2026-12-16T03:10:00Z",
    )
    ledger.record_result(
        "TASK-CONCURRENT-DELIVERY",
        actor=EXECUTOR,
        fingerprint="4" * 64,
        evidence="evidence:concurrent-delivery",
        now="2026-12-16T03:01:00Z",
    )

    class SlowDestination(InMemoryDestination):
        def __init__(self):
            super().__init__()
            self.entered = threading.Event()
            self.release = threading.Event()

        def deliver(self, task_id, fingerprint, payload):
            self.entered.set()
            assert self.release.wait(5), "test did not release the destination"
            return super().deliver(task_id, fingerprint, payload)

    destination = SlowDestination()
    start = threading.Barrier(2)
    results = []
    errors = []

    def reconcile():
        start.wait()
        try:
            results.append(
                ledger.ensure_delivery(
                    "TASK-CONCURRENT-DELIVERY",
                    actor=CUSTODIAN,
                    destination=destination,
                    now="2026-12-16T03:02:00Z",
                )
            )
        except Exception as exc:
            errors.append(exc)

    first = threading.Thread(target=reconcile)
    second = threading.Thread(target=reconcile)
    first.start()
    second.start()
    assert destination.entered.wait(3), "neither custodian reached delivery"
    destination.release.set()
    first.join(5)
    second.join(5)

    assert not first.is_alive()
    assert not second.is_alive()
    assert len(results) == 1
    assert len(errors) == 1
    assert isinstance(errors[0], InvalidTransition)
    assert ledger.task("TASK-CONCURRENT-DELIVERY")["status"] == "ACKNOWLEDGED"
    assert ledger.task("TASK-CONCURRENT-DELIVERY")["receipt_id"] == results[0]
    assert destination.delivery_count == 1
    event_types = [
        event["event_type"] for event in ledger.events("TASK-CONCURRENT-DELIVERY")
    ]
    assert event_types.count("DESTINATION_DELIVERED") == 1
    assert event_types.count("ACK_RECORDED") == 1



def test_two_process_custodians_deliver_only_once(tmp_path):
    ledger_db = tmp_path / "pilot-multiprocess-ledger.sqlite"
    destination_db = tmp_path / "pilot-multiprocess-destination.sqlite"
    ledger = PilotLedger(ledger_db)
    _create(ledger, "TASK-MULTIPROCESS-DELIVERY")
    ledger.reserve(
        "TASK-MULTIPROCESS-DELIVERY",
        actor=EXECUTOR,
        now=T0,
        expires_at="2026-12-16T03:10:00Z",
    )
    ledger.record_result(
        "TASK-MULTIPROCESS-DELIVERY",
        actor=EXECUTOR,
        fingerprint="5" * 64,
        evidence="evidence:multiprocess-delivery",
        now="2026-12-16T03:01:00Z",
    )
    destination = SQLiteDestination(destination_db)
    destination.initialize()

    ctx = multiprocessing.get_context("spawn")
    barrier = ctx.Barrier(2)
    result_queue = ctx.Queue()
    processes = [
        ctx.Process(
            target=_multiprocess_reconcile_worker,
            args=(ledger, destination, barrier, result_queue),
        )
        for _ in range(2)
    ]
    for process in processes:
        process.start()
    for process in processes:
        process.join(20)

    assert all(not process.is_alive() for process in processes)
    assert all(process.exitcode == 0 for process in processes)
    outcomes = [result_queue.get(timeout=5) for _ in processes]
    successes = [item for item in outcomes if item[0] == "ok"]
    errors = [item for item in outcomes if item[0] == "error"]
    assert len(successes) == 1
    assert len(errors) == 1
    assert errors[0][1] == "InvalidTransition"

    stored = destination.lookup("TASK-MULTIPROCESS-DELIVERY")
    assert stored["fingerprint"] == "5" * 64
    assert stored["receipt_id"] == successes[0][1]
    assert destination.delivery_calls == 1
    assert ledger.task("TASK-MULTIPROCESS-DELIVERY")["status"] == "ACKNOWLEDGED"
    assert ledger.task("TASK-MULTIPROCESS-DELIVERY")["receipt_id"] == stored["receipt_id"]
    event_types = [
        event["event_type"] for event in ledger.events("TASK-MULTIPROCESS-DELIVERY")
    ]
    assert event_types.count("DESTINATION_DELIVERED") == 1
    assert event_types.count("ACK_RECORDED") == 1
    result_queue.close()
    result_queue.join_thread()



def test_lookup_timeout_does_not_deliver_and_retry_recovers(tmp_path):
    db = tmp_path / "pilot-lookup-timeout.sqlite"
    ledger = PilotLedger(db)
    _create(ledger, "TASK-LOOKUP-TIMEOUT")
    ledger.reserve(
        "TASK-LOOKUP-TIMEOUT",
        actor=EXECUTOR,
        now=T0,
        expires_at="2026-12-16T03:10:00Z",
    )
    ledger.record_result(
        "TASK-LOOKUP-TIMEOUT",
        actor=EXECUTOR,
        fingerprint="6" * 64,
        evidence="evidence:lookup-timeout",
        now="2026-12-16T03:01:00Z",
    )

    class LookupTimeoutOnceDestination(InMemoryDestination):
        def __init__(self):
            super().__init__()
            self.fail_once = True

        def lookup(self, task_id):
            if self.fail_once:
                self.fail_once = False
                raise TimeoutError("simulated destination lookup timeout")
            return super().lookup(task_id)

    destination = LookupTimeoutOnceDestination()
    events_before = ledger.events("TASK-LOOKUP-TIMEOUT")
    with pytest.raises(TimeoutError, match="destination lookup timeout"):
        ledger.ensure_delivery(
            "TASK-LOOKUP-TIMEOUT",
            actor=CUSTODIAN,
            destination=destination,
            now="2026-12-16T03:02:00Z",
        )

    assert ledger.task("TASK-LOOKUP-TIMEOUT")["status"] == "RESULT_PENDING_ACK"
    assert destination.delivery_count == 0
    assert destination.lookup("TASK-LOOKUP-TIMEOUT") is None
    assert ledger.events("TASK-LOOKUP-TIMEOUT") == events_before

    receipt = ledger.ensure_delivery(
        "TASK-LOOKUP-TIMEOUT",
        actor=CUSTODIAN,
        destination=destination,
        now="2026-12-16T03:03:00Z",
    )
    assert receipt == destination.lookup("TASK-LOOKUP-TIMEOUT")["receipt_id"]
    assert destination.delivery_count == 1
    assert ledger.task("TASK-LOOKUP-TIMEOUT")["status"] == "ACKNOWLEDGED"
    final_events = [
        event["event_type"] for event in ledger.events("TASK-LOOKUP-TIMEOUT")
    ]
    assert final_events.count("DESTINATION_DELIVERED") == 1
    assert final_events.count("ACK_RECORDED") == 1



def test_sqlite_write_lock_timeout_has_no_delivery_and_retry_recovers(tmp_path, monkeypatch):
    db = tmp_path / "pilot-sqlite-lock-timeout.sqlite"
    ledger = PilotLedger(db)
    _create(ledger, "TASK-SQLITE-LOCK-TIMEOUT")
    ledger.reserve(
        "TASK-SQLITE-LOCK-TIMEOUT",
        actor=EXECUTOR,
        now=T0,
        expires_at="2026-12-16T03:10:00Z",
    )
    ledger.record_result(
        "TASK-SQLITE-LOCK-TIMEOUT",
        actor=EXECUTOR,
        fingerprint="7" * 64,
        evidence="evidence:sqlite-lock-timeout",
        now="2026-12-16T03:01:00Z",
    )
    events_before = ledger.events("TASK-SQLITE-LOCK-TIMEOUT")
    destination = InMemoryDestination()

    lock_conn = sqlite3.connect(db, timeout=5)
    lock_conn.execute("BEGIN IMMEDIATE")
    import experiments.omega_v21_pilot.ledger as ledger_module
    original_connect = ledger_module.sqlite3.connect

    def short_timeout_connect(*args, **kwargs):
        kwargs["timeout"] = 0.05
        return original_connect(*args, **kwargs)

    monkeypatch.setattr(ledger_module.sqlite3, "connect", short_timeout_connect)
    try:
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            ledger.ensure_delivery(
                "TASK-SQLITE-LOCK-TIMEOUT",
                actor=CUSTODIAN,
                destination=destination,
                now="2026-12-16T03:02:00Z",
            )
    finally:
        monkeypatch.setattr(ledger_module.sqlite3, "connect", original_connect)
        lock_conn.rollback()
        lock_conn.close()

    assert ledger.task("TASK-SQLITE-LOCK-TIMEOUT")["status"] == "RESULT_PENDING_ACK"
    assert destination.delivery_count == 0
    assert ledger.events("TASK-SQLITE-LOCK-TIMEOUT") == events_before

    receipt = ledger.ensure_delivery(
        "TASK-SQLITE-LOCK-TIMEOUT",
        actor=CUSTODIAN,
        destination=destination,
        now="2026-12-16T03:03:00Z",
    )
    assert receipt == destination.lookup("TASK-SQLITE-LOCK-TIMEOUT")["receipt_id"]
    assert destination.delivery_count == 1
    assert ledger.task("TASK-SQLITE-LOCK-TIMEOUT")["status"] == "ACKNOWLEDGED"
    final_events = [
        event["event_type"] for event in ledger.events("TASK-SQLITE-LOCK-TIMEOUT")
    ]
    assert final_events.count("DESTINATION_DELIVERED") == 1
    assert final_events.count("ACK_RECORDED") == 1
