import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from experiments.omega_v21_pilot.ledger import (
    DeliveryConflict,
    InMemoryDestination,
    MissingProof,
    PilotLedger,
    PilotLimitExceeded,
    ReservationHeld,
)


EXECUTOR = "executor-A"
VERIFIER = "verifier-B"
CUSTODIAN = "custodian-C"
T0 = "2026-12-16T03:00:00Z"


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


def test_cut_after_reservation_resumes_exclusively_with_new_version(tmp_path):
    db = tmp_path / "pilot.sqlite"
    ledger = PilotLedger(db)
    _create(ledger, "TASK-001")

    first_version = ledger.reserve(
        "TASK-001",
        actor=EXECUTOR,
        now=T0,
        expires_at="2026-12-16T03:10:00Z",
    )
    assert first_version == 1

    # Simulated process interruption: a new ledger instance reads the durable checkpoint.
    resumed = PilotLedger(db)
    with pytest.raises(ReservationHeld):
        resumed.reserve(
            "TASK-001",
            actor=CUSTODIAN,
            now="2026-12-16T03:05:00Z",
            expires_at="2026-12-16T03:15:00Z",
        )

    with pytest.raises(ReservationHeld):
        resumed.record_result(
            "TASK-001",
            actor=EXECUTOR,
            fingerprint="expired",
            evidence="must-not-commit",
            now="2026-12-16T03:11:00Z",
        )

    second_version = resumed.reserve(
        "TASK-001",
        actor=CUSTODIAN,
        now="2026-12-16T03:11:00Z",
        expires_at="2026-12-16T03:21:00Z",
    )
    assert second_version == 2
    task = resumed.task("TASK-001")
    assert task["reserved_by"] == CUSTODIAN
    assert task["reservation_version"] == 2
    assert [event["event_type"] for event in resumed.events("TASK-001")] == [
        "TASK_CREATED", "TASK_RESERVED", "RESERVATION_TAKEOVER"
    ]


def test_cut_after_result_before_ack_reconciles_without_second_delivery(tmp_path):
    db = tmp_path / "pilot.sqlite"
    ledger = PilotLedger(db)
    _create(ledger, "TASK-002")
    ledger.reserve(
        "TASK-002",
        actor=EXECUTOR,
        now=T0,
        expires_at="2026-12-16T03:10:00Z",
    )
    ledger.record_result(
        "TASK-002",
        actor=EXECUTOR,
        fingerprint="f" * 64,
        evidence="evidence:result-002",
        now="2026-12-16T03:01:00Z",
    )

    destination = InMemoryDestination()
    # The destination accepted the delivery, then the process stopped before recording its ack.
    first_receipt = destination.deliver("TASK-002", "f" * 64, "evidence:result-002")
    resumed = PilotLedger(db)
    receipt = resumed.ensure_delivery(
        "TASK-002",
        actor=CUSTODIAN,
        destination=destination,
        now="2026-12-16T03:02:00Z",
    )

    assert receipt == first_receipt
    assert destination.delivery_count == 1
    assert resumed.task("TASK-002")["status"] == "ACKNOWLEDGED"
    assert resumed.task("TASK-002")["receipt_id"] == first_receipt
    assert any(event["event_type"] == "DESTINATION_RECONCILED"
               for event in resumed.events("TASK-002"))
    with pytest.raises(DeliveryConflict):
        destination.deliver("TASK-002", "0" * 64, "different-result")


def test_blocked_dependency_does_not_stop_independent_task_and_close_requires_proof(tmp_path):
    ledger = PilotLedger(tmp_path / "pilot.sqlite")
    _create(ledger, "DEPENDENCY")
    _create(ledger, "WAITING-TASK", dependencies=("DEPENDENCY",))
    _create(ledger, "INDEPENDENT-TASK")
    with pytest.raises(PilotLimitExceeded):
        _create(ledger, "FOURTH-TASK")

    ledger.block(
        "DEPENDENCY",
        actor=EXECUTOR,
        reason="source evidence unavailable",
        next_condition="source evidence restored and hash verified",
        now="2026-12-16T03:01:00Z",
    )
    assert ledger.eligible_tasks() == ["INDEPENDENT-TASK"]
    assert ledger.next_eligible_task() == "INDEPENDENT-TASK"
    assert ledger.task("WAITING-TASK")["status"] == "ELIGIBLE"
    blocked_event = next(
        event for event in ledger.events("DEPENDENCY")
        if event["event_type"] == "TASK_BLOCKED"
    )
    assert blocked_event["payload"]["next_eligible_task"] == "INDEPENDENT-TASK"
    with pytest.raises(MissingProof):
        ledger.set_turn_state(
            "RELEVO EN ESPERA",
            actor=EXECUTOR,
            now="2026-12-16T03:01:30Z",
            impediment="dependency blocked",
            evidence="event:DEPENDENCY",
            next_condition=None,
        )
    ledger.set_turn_state(
        "RELEVO EN ESPERA",
        actor=EXECUTOR,
        now="2026-12-16T03:01:31Z",
        impediment="dependency blocked",
        evidence="event:DEPENDENCY",
        next_condition="source evidence restored",
    )
    pause_event = ledger.events()[-1]
    assert pause_event["payload"]["next_eligible_task"] == "INDEPENDENT-TASK"

    ledger.reserve(
        "INDEPENDENT-TASK",
        actor=EXECUTOR,
        now="2026-12-16T03:02:00Z",
        expires_at="2026-12-16T03:12:00Z",
    )
    ledger.record_result(
        "INDEPENDENT-TASK",
        actor=EXECUTOR,
        fingerprint="a" * 64,
        evidence="evidence:independent-result",
        now="2026-12-16T03:03:00Z",
    )
    destination = InMemoryDestination()
    ledger.ensure_delivery(
        "INDEPENDENT-TASK",
        actor=EXECUTOR,
        destination=destination,
        now="2026-12-16T03:04:00Z",
    )
    with pytest.raises(MissingProof):
        ledger.close(
            "INDEPENDENT-TASK",
            actor=EXECUTOR,
            proof="unverified",
            now="2026-12-16T03:05:00Z",
        )

    ledger.verify(
        "INDEPENDENT-TASK",
        actor=VERIFIER,
        proof="acceptance-proof-003",
        now="2026-12-16T03:06:00Z",
    )
    ledger.close(
        "INDEPENDENT-TASK",
        actor=EXECUTOR,
        proof="acceptance-proof-003",
        now="2026-12-16T03:07:00Z",
    )
    assert ledger.task("INDEPENDENT-TASK")["status"] == "CLOSED"
    assert ledger.task("DEPENDENCY")["status"] == "BLOCKED"
    assert ledger.task("WAITING-TASK")["status"] == "ELIGIBLE"
    assert destination.delivery_count == 1
