import sys
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from experiments.omega_v21_pilot.ledger import (
    DependencyBlocked,
    DeliveryConflict,
    InMemoryDestination,
    InvalidTransition,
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



def test_delivery_accepted_then_response_lost_reconciles_without_second_send(tmp_path):
    db = tmp_path / "pilot-ambiguous-ack.sqlite"
    ledger = PilotLedger(db)
    _create(ledger, "TASK-DELIVERY-AMBIGUOUS")
    ledger.reserve(
        "TASK-DELIVERY-AMBIGUOUS",
        actor=EXECUTOR,
        now=T0,
        expires_at="2026-12-16T03:10:00Z",
    )
    fingerprint = "a" * 64
    evidence = "evidence:accepted-but-response-lost"
    ledger.record_result(
        "TASK-DELIVERY-AMBIGUOUS",
        actor=EXECUTOR,
        fingerprint=fingerprint,
        evidence=evidence,
        now="2026-12-16T03:01:00Z",
    )

    class LostResponseDestination(InMemoryDestination):
        def __init__(self):
            super().__init__()
            self.drop_response = True

        def deliver(self, task_id, fingerprint, payload):
            receipt = super().deliver(task_id, fingerprint, payload)
            if self.drop_response:
                self.drop_response = False
                raise TimeoutError("simulated lost response after accepted delivery")
            return receipt

    destination = LostResponseDestination()
    with pytest.raises(TimeoutError, match="simulated lost response"):
        ledger.ensure_delivery(
            "TASK-DELIVERY-AMBIGUOUS",
            actor=EXECUTOR,
            destination=destination,
            now="2026-12-16T03:02:00Z",
        )

    after_lost_response = ledger.task("TASK-DELIVERY-AMBIGUOUS")
    assert after_lost_response["status"] == "RESULT_PENDING_ACK"
    assert after_lost_response["receipt_id"] is None
    assert destination.delivery_count == 1
    assert [event["event_type"] for event in ledger.events("TASK-DELIVERY-AMBIGUOUS")] == [
        "TASK_CREATED", "TASK_RESERVED", "RESULT_RECORDED"
    ]

    receipt = ledger.ensure_delivery(
        "TASK-DELIVERY-AMBIGUOUS",
        actor=CUSTODIAN,
        destination=destination,
        now="2026-12-16T03:03:00Z",
    )
    assert receipt == f"receipt:TASK-DELIVERY-AMBIGUOUS:{fingerprint[:12]}"
    assert destination.delivery_count == 1
    final_task = ledger.task("TASK-DELIVERY-AMBIGUOUS")
    assert final_task["status"] == "ACKNOWLEDGED"
    assert final_task["receipt_id"] == receipt
    event_types = [event["event_type"] for event in ledger.events("TASK-DELIVERY-AMBIGUOUS")]
    assert "DESTINATION_RECONCILED" in event_types
    assert "ACK_RECORDED" in event_types
    assert "DESTINATION_DELIVERED" not in event_types



def test_delivery_fingerprint_conflict_blocks_without_overwrite(tmp_path):
    db = tmp_path / "pilot-fingerprint-conflict.sqlite"
    ledger = PilotLedger(db)
    task_id = "TASK-DELIVERY-CONFLICT"
    _create(ledger, task_id)
    ledger.reserve(
        task_id,
        actor=EXECUTOR,
        now=T0,
        expires_at="2026-12-16T03:10:00Z",
    )
    expected_fingerprint = "a" * 64
    conflicting_fingerprint = "b" * 64
    expected_evidence = "evidence:expected-result"
    conflicting_evidence = "evidence:already-at-destination"
    ledger.record_result(
        task_id,
        actor=EXECUTOR,
        fingerprint=expected_fingerprint,
        evidence=expected_evidence,
        now="2026-12-16T03:01:00Z",
    )

    destination = InMemoryDestination()
    existing_receipt = destination.deliver(
        task_id, conflicting_fingerprint, conflicting_evidence
    )
    with pytest.raises(DeliveryConflict):
        ledger.ensure_delivery(
            task_id,
            actor=CUSTODIAN,
            destination=destination,
            now="2026-12-16T03:02:00Z",
        )

    task = ledger.task(task_id)
    assert task["status"] == "BLOCKED"
    assert task["result_fingerprint"] == expected_fingerprint
    assert task["result_evidence"] == expected_evidence
    assert task["receipt_id"] is None
    assert task["reserved_by"] is None
    assert "fingerprint conflict" in task["blocker"]
    assert "do not resend" in task["next_condition"]
    assert destination.lookup(task_id) == {
        "fingerprint": conflicting_fingerprint,
        "payload": conflicting_evidence,
        "receipt_id": existing_receipt,
    }
    assert destination.delivery_count == 1
    event_types = [event["event_type"] for event in ledger.events(task_id)]
    assert "DELIVERY_CONFLICT" in event_types
    assert "DESTINATION_RECONCILED" not in event_types
    assert "DESTINATION_DELIVERED" not in event_types
    assert "ACK_RECORDED" not in event_types


def test_relevo_handoff_preserves_independent_eligible_task(tmp_path):
    ledger = PilotLedger(tmp_path / "pilot-turn-pause.sqlite")
    _create(ledger, "BLOCKED-DEPENDENCY")
    _create(ledger, "INDEPENDENT-TASK")
    ledger.block(
        "BLOCKED-DEPENDENCY",
        actor=EXECUTOR,
        reason="source evidence unavailable",
        next_condition="source evidence restored and hash verified",
        now="2026-12-16T03:01:00Z",
    )
    assert ledger.next_eligible_task() == "INDEPENDENT-TASK"

    ledger.set_turn_state(
        "RELEVO EN ESPERA",
        actor=EXECUTOR,
        now="2026-12-16T03:02:00Z",
        impediment="one task blocked",
        evidence="event:BLOCKED-DEPENDENCY",
        next_condition="source evidence restored",
    )
    handoff = ledger.events()[-1]
    assert handoff["event_type"] == "TURN_STATE"
    assert handoff["payload"]["state"] == "RELEVO EN ESPERA"
    assert handoff["payload"]["next_eligible_task"] == "INDEPENDENT-TASK"
    assert ledger.next_eligible_task() == "INDEPENDENT-TASK"


def test_objective_cannot_be_declared_complete_with_open_tasks(tmp_path):
    ledger = PilotLedger(tmp_path / "pilot-objective-gate.sqlite")
    _create(ledger, "OPEN-TASK")
    before_events = ledger.events()

    with pytest.raises(InvalidTransition):
        ledger.set_turn_state(
            "OBJETIVO CUMPLIDO",
            actor=EXECUTOR,
            now="2026-12-16T03:02:00Z",
        )

    assert ledger.events() == before_events


def test_stored_eligible_status_cannot_bypass_blocked_dependency(tmp_path):
    ledger = PilotLedger(tmp_path / "pilot-derived-eligibility.sqlite")
    _create(ledger, "BLOCKED-SOURCE")
    _create(ledger, "WAITING-TASK", dependencies=("BLOCKED-SOURCE",))
    _create(ledger, "INDEPENDENT-TASK")
    ledger.block(
        "BLOCKED-SOURCE",
        actor=EXECUTOR,
        reason="source evidence unavailable",
        next_condition="source evidence restored and hash verified",
        now="2026-12-16T03:01:00Z",
    )

    assert ledger.task("WAITING-TASK")["status"] == "ELIGIBLE"
    assert ledger.next_eligible_task() == "INDEPENDENT-TASK"
    with pytest.raises(DependencyBlocked):
        ledger.reserve(
            "WAITING-TASK",
            actor=EXECUTOR,
            now="2026-12-16T03:02:00Z",
            expires_at="2026-12-16T03:12:00Z",
        )
    assert ledger.task("WAITING-TASK")["status"] == "ELIGIBLE"
    assert [event["event_type"] for event in ledger.events("WAITING-TASK")] == [
        "TASK_CREATED"
    ]
