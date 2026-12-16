import json
import os
import stat
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from experiments.omega_v21_pilot.ledger import (
    DeliveryConflict,
    InMemoryDestination,
    MissingProof,
    PilotLedger,
    PilotError,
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


def test_file_backed_ledger_reopens_with_durable_state_and_ordered_events(tmp_path):
    db = tmp_path / "pilot-persistence.sqlite"
    ledger = PilotLedger(db)
    _create(ledger, "TASK-PERSISTENCE")
    ledger.reserve(
        "TASK-PERSISTENCE",
        actor=EXECUTOR,
        now=T0,
        expires_at="2026-12-16T03:10:00Z",
    )

    after_restart = PilotLedger(db)
    fingerprint = "c" * 64
    evidence = "evidence:survives-reopen"
    after_restart.record_result(
        "TASK-PERSISTENCE",
        actor=EXECUTOR,
        fingerprint=fingerprint,
        evidence=evidence,
        now="2026-12-16T03:01:00Z",
    )
    after_second_restart = PilotLedger(db)
    after_second_restart.set_turn_state(
        "CONTINUAR",
        actor=EXECUTOR,
        now="2026-12-16T03:02:00Z",
    )

    final_ledger = PilotLedger(db)
    task = final_ledger.task("TASK-PERSISTENCE")
    events = final_ledger.events()
    seqs = [event["seq"] for event in events]

    assert task["status"] == "RESULT_PENDING_ACK"
    assert task["reservation_version"] == 1
    assert task["result_fingerprint"] == fingerprint
    assert task["result_evidence"] == evidence
    assert seqs == sorted(set(seqs))
    assert [event["event_type"] for event in events] == [
        "TASK_CREATED", "TASK_RESERVED", "RESULT_RECORDED", "TURN_STATE"
    ]
    assert events[1]["payload"]["reservation_version"] == 1
    assert events[2]["payload"]["fingerprint"] == fingerprint
    assert events[3]["payload"]["state"] == "CONTINUAR"

    with sqlite3.connect(db) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_failed_event_append_rolls_back_task_state_atomically(tmp_path, monkeypatch):
    db = tmp_path / "pilot-atomic-rollback.sqlite"
    ledger = PilotLedger(db)
    _create(ledger, "TASK-ATOMIC")
    original_event = PilotLedger._event

    def fail_on_reservation(conn, task_id, event_type, actor, payload, now):
        if event_type == "TASK_RESERVED":
            raise RuntimeError("simulated failure before event commit")
        return original_event(conn, task_id, event_type, actor, payload, now)

    monkeypatch.setattr(PilotLedger, "_event", staticmethod(fail_on_reservation))
    with pytest.raises(RuntimeError, match="simulated failure"):
        ledger.reserve(
            "TASK-ATOMIC",
            actor=EXECUTOR,
            now=T0,
            expires_at="2026-12-16T03:10:00Z",
        )

    resumed = PilotLedger(db)
    task = resumed.task("TASK-ATOMIC")
    assert task["status"] == "ELIGIBLE"
    assert task["reserved_by"] is None
    assert task["reservation_version"] == 0
    assert task["reservation_expires_at"] is None
    assert [event["event_type"] for event in resumed.events("TASK-ATOMIC")] == [
        "TASK_CREATED"
    ]


def test_task_block_event_matches_materialized_block_condition(tmp_path):
    ledger = PilotLedger(tmp_path / "pilot-block-event-projection.sqlite")
    _create(ledger, "TASK-BLOCK-PROJECTION")
    ledger.block(
        "TASK-BLOCK-PROJECTION",
        actor=EXECUTOR,
        reason="source unavailable",
        next_condition="source restored and hash verified",
        now="2026-12-16T03:01:00Z",
    )
    task = ledger.task("TASK-BLOCK-PROJECTION")
    event = next(
        item for item in ledger.events("TASK-BLOCK-PROJECTION")
        if item["event_type"] == "TASK_BLOCKED"
    )
    assert event["payload"]["reason"] == task["blocker"]
    assert event["payload"]["next_condition"] == task["next_condition"]


def test_delivery_conflict_event_matches_materialized_next_condition(tmp_path):
    ledger = PilotLedger(tmp_path / "pilot-conflict-event-projection.sqlite")
    task_id = "TASK-CONFLICT-PROJECTION"
    _create(ledger, task_id)
    ledger.reserve(
        task_id,
        actor=EXECUTOR,
        now=T0,
        expires_at="2026-12-16T03:10:00Z",
    )
    expected_fingerprint = "a" * 64
    ledger.record_result(
        task_id,
        actor=EXECUTOR,
        fingerprint=expected_fingerprint,
        evidence="evidence:expected",
        now="2026-12-16T03:01:00Z",
    )
    destination = InMemoryDestination()
    destination.deliver(task_id, "b" * 64, "evidence:conflicting")
    with pytest.raises(DeliveryConflict):
        ledger.ensure_delivery(
            task_id,
            actor=CUSTODIAN,
            destination=destination,
            now="2026-12-16T03:02:00Z",
        )

    task = ledger.task(task_id)
    event = next(
        item for item in ledger.events(task_id)
        if item["event_type"] == "DELIVERY_CONFLICT"
    )
    assert event["payload"]["next_condition"] == task["next_condition"]


def test_success_path_event_payloads_match_materialized_task(tmp_path):
    ledger = PilotLedger(tmp_path / "pilot-success-event-projection.sqlite")
    task_id = "TASK-SUCCESS-PROJECTION"
    _create(ledger, task_id)
    ledger.reserve(
        task_id,
        actor=EXECUTOR,
        now=T0,
        expires_at="2026-12-16T03:10:00Z",
    )
    fingerprint = "d" * 64
    evidence = "evidence:projection-success"
    ledger.record_result(
        task_id,
        actor=EXECUTOR,
        fingerprint=fingerprint,
        evidence=evidence,
        now="2026-12-16T03:01:00Z",
    )
    destination = InMemoryDestination()
    receipt = ledger.ensure_delivery(
        task_id,
        actor=EXECUTOR,
        destination=destination,
        now="2026-12-16T03:02:00Z",
    )
    ledger.verify(
        task_id,
        actor=VERIFIER,
        proof="verified-proof",
        now="2026-12-16T03:03:00Z",
    )
    ledger.close(
        task_id,
        actor=EXECUTOR,
        proof="verified-proof",
        now="2026-12-16T03:04:00Z",
    )

    final_ledger = PilotLedger(ledger.db_path)
    task = final_ledger.task(task_id)
    events = final_ledger.events(task_id)
    by_type = {event["event_type"]: event for event in events}

    assert task["status"] == "CLOSED"
    assert by_type["TASK_CREATED"]["payload"]["input_evidence"] == task["input_evidence"]
    assert by_type["TASK_CREATED"]["payload"]["acceptance_condition"] == task["acceptance_condition"]
    assert by_type["TASK_RESERVED"]["actor"] == task["reserved_by"]
    assert by_type["TASK_RESERVED"]["payload"]["reservation_version"] == task["reservation_version"]
    assert by_type["TASK_RESERVED"]["payload"]["expires_at"] == task["reservation_expires_at"]
    assert by_type["RESULT_RECORDED"]["payload"]["fingerprint"] == task["result_fingerprint"]
    assert by_type["RESULT_RECORDED"]["payload"]["evidence"] == task["result_evidence"]
    assert by_type["DESTINATION_DELIVERED"]["payload"]["receipt_id"] == task["receipt_id"] == receipt
    assert by_type["DESTINATION_DELIVERED"]["payload"]["fingerprint"] == task["result_fingerprint"]
    assert by_type["ACCEPTANCE_VERIFIED"]["payload"]["proof"] == task["acceptance_proof"]
    assert by_type["TASK_CLOSED"]["payload"]["proof"] == task["acceptance_proof"]
    assert [event["seq"] for event in events] == sorted(event["seq"] for event in events)


def test_task_created_event_projects_input_roles_dependencies_and_eligibility(tmp_path):
    ledger = PilotLedger(tmp_path / "pilot-created-projection.sqlite")
    _create(ledger, "TASK-CREATED")
    event = ledger.events("TASK-CREATED")[0]
    task = ledger.task("TASK-CREATED")

    assert event["event_type"] == "TASK_CREATED"
    assert event["payload"]["input_evidence"] == task["input_evidence"]
    assert event["payload"]["acceptance_condition"] == task["acceptance_condition"]
    assert event["payload"]["executor"] == task["executor"]
    assert event["payload"]["verifier"] == task["verifier"]
    assert event["payload"]["custodian"] == task["custodian"]
    assert event["payload"]["dependencies"] == task["dependencies"]
    assert event["payload"]["next_eligible_task"] == "TASK-CREATED"


def test_reservation_takeover_and_result_events_project_materialized_state(tmp_path):
    ledger = PilotLedger(tmp_path / "pilot-reservation-projection.sqlite")
    _create(ledger, "TASK-A")
    _create(ledger, "TASK-B")
    ledger.reserve(
        "TASK-A", actor=EXECUTOR, now=T0,
        expires_at="2026-12-16T03:10:00Z",
    )
    events = ledger.events("TASK-A")
    reserved = next(item for item in events if item["event_type"] == "TASK_RESERVED")
    task = ledger.task("TASK-A")
    assert reserved["payload"]["reservation_version"] == task["reservation_version"]
    assert reserved["payload"]["expires_at"] == task["reservation_expires_at"]
    assert reserved["payload"]["input_evidence"] == task["input_evidence"]
    assert reserved["payload"]["acceptance_condition"] == task["acceptance_condition"]
    assert reserved["payload"]["next_eligible_task"] == "TASK-B"

    ledger.reserve(
        "TASK-A", actor=CUSTODIAN, now="2026-12-16T03:11:00Z",
        expires_at="2026-12-16T03:21:00Z",
    )
    takeover = next(
        item for item in ledger.events("TASK-A")
        if item["event_type"] == "RESERVATION_TAKEOVER"
    )
    task = ledger.task("TASK-A")
    assert takeover["payload"]["reservation_version"] == task["reservation_version"]
    assert takeover["payload"]["expires_at"] == task["reservation_expires_at"]
    assert takeover["payload"]["next_eligible_task"] == "TASK-B"

    ledger.record_result(
        "TASK-A", actor=CUSTODIAN, fingerprint="a" * 64,
        evidence="evidence:task-a", now="2026-12-16T03:12:00Z",
    )
    result_event = next(
        item for item in ledger.events("TASK-A")
        if item["event_type"] == "RESULT_RECORDED"
    )
    task = ledger.task("TASK-A")
    assert result_event["payload"]["fingerprint"] == task["result_fingerprint"]
    assert result_event["payload"]["evidence"] == task["result_evidence"]
    assert result_event["payload"]["reservation_version"] == task["reservation_version"]
    assert result_event["payload"]["next_eligible_task"] == "TASK-B"


def test_delivery_ack_verification_and_close_events_project_receipt_and_proof(tmp_path):
    ledger = PilotLedger(tmp_path / "pilot-ack-projection.sqlite")
    task_id = "TASK-ACK-PROJECTION"
    _create(ledger, task_id)
    ledger.reserve(
        task_id, actor=EXECUTOR, now=T0,
        expires_at="2026-12-16T03:10:00Z",
    )
    fingerprint = "c" * 64
    evidence = "evidence:ack-projection"
    ledger.record_result(
        task_id, actor=EXECUTOR, fingerprint=fingerprint,
        evidence=evidence, now="2026-12-16T03:01:00Z",
    )
    destination = InMemoryDestination()
    receipt = destination.deliver(task_id, fingerprint, evidence)
    ledger.ensure_delivery(
        task_id, actor=CUSTODIAN, destination=destination,
        now="2026-12-16T03:02:00Z",
    )
    task = ledger.task(task_id)
    events = ledger.events(task_id)
    reconciled = next(
        item for item in events if item["event_type"] == "DESTINATION_RECONCILED"
    )
    ack = next(item for item in events if item["event_type"] == "ACK_RECORDED")
    assert task["receipt_id"] == receipt
    assert reconciled["payload"]["receipt_id"] == task["receipt_id"]
    assert reconciled["payload"]["fingerprint"] == task["result_fingerprint"]
    assert ack["payload"]["receipt_id"] == task["receipt_id"]

    proof = "acceptance:ack-projection"
    ledger.verify(
        task_id, actor=VERIFIER, proof=proof, now="2026-12-16T03:03:00Z"
    )
    verified = next(
        item for item in ledger.events(task_id)
        if item["event_type"] == "ACCEPTANCE_VERIFIED"
    )
    assert verified["payload"]["proof"] == ledger.task(task_id)["acceptance_proof"]

    ledger.close(
        task_id, actor=EXECUTOR, proof=proof, now="2026-12-16T03:04:00Z"
    )
    closed = next(
        item for item in ledger.events(task_id) if item["event_type"] == "TASK_CLOSED"
    )
    assert closed["payload"]["proof"] == ledger.task(task_id)["acceptance_proof"]
    assert ledger.task(task_id)["status"] == "CLOSED"


def test_turn_state_event_records_state_and_post_transition_eligibility(tmp_path):
    ledger = PilotLedger(tmp_path / "pilot-turn-state-projection.sqlite")
    _create(ledger, "TASK-TURN")
    ledger.set_turn_state("CONTINUAR", actor=EXECUTOR, now=T0)
    continuing = ledger.events()[-1]
    assert continuing["event_type"] == "TURN_STATE"
    assert continuing["task_id"] is None
    assert continuing["payload"]["state"] == "CONTINUAR"
    assert continuing["payload"]["next_eligible_task"] == "TASK-TURN"

    ledger.reserve(
        "TASK-TURN", actor=EXECUTOR, now="2026-12-16T03:01:00Z",
        expires_at="2026-12-16T03:10:00Z",
    )
    ledger.set_turn_state(
        "RELEVO EN ESPERA", actor=EXECUTOR, now="2026-12-16T03:02:00Z",
        impediment="synthetic pending handoff",
        evidence="event:TASK_RESERVED",
        next_condition="custodian reviews the reserved task",
    )
    paused = ledger.events()[-1]
    assert paused["payload"]["state"] == "RELEVO EN ESPERA"
    assert paused["payload"]["impediment"] == "synthetic pending handoff"
    assert paused["payload"]["evidence"] == "event:TASK_RESERVED"
    assert paused["payload"]["next_condition"] == "custodian reviews the reserved task"
    assert paused["payload"]["next_eligible_task"] is None


def test_task_created_event_includes_newly_created_eligible_task(tmp_path):
    ledger = PilotLedger(tmp_path / "pilot-created-next-eligible.sqlite")
    task_id = "TASK-CREATED-NEXT"
    _create(ledger, task_id)
    event = ledger.events(task_id)[0]
    assert event["event_type"] == "TASK_CREATED"
    assert event["payload"]["next_eligible_task"] == task_id


def test_reservation_event_points_to_next_task_after_reserving(tmp_path):
    ledger = PilotLedger(tmp_path / "pilot-reserve-next-eligible.sqlite")
    _create(ledger, "TASK-A")
    _create(ledger, "TASK-B")
    ledger.reserve(
        "TASK-A",
        actor=EXECUTOR,
        now=T0,
        expires_at="2026-12-16T03:10:00Z",
    )
    event = next(
        item for item in ledger.events("TASK-A")
        if item["event_type"] == "TASK_RESERVED"
    )
    assert event["payload"]["next_eligible_task"] == "TASK-B"


def test_block_event_points_to_next_task_after_blocking_eligible_task(tmp_path):
    ledger = PilotLedger(tmp_path / "pilot-block-next-eligible.sqlite")
    _create(ledger, "TASK-A")
    _create(ledger, "TASK-B")
    ledger.block(
        "TASK-A",
        actor=EXECUTOR,
        reason="source unavailable",
        next_condition="source restored",
        now="2026-12-16T03:01:00Z",
    )
    event = next(
        item for item in ledger.events("TASK-A")
        if item["event_type"] == "TASK_BLOCKED"
    )
    assert event["payload"]["next_eligible_task"] == "TASK-B"


def test_acknowledged_dependency_waits_for_verification_before_unblocking(tmp_path):
    ledger = PilotLedger(tmp_path / "pilot-ack-next-eligible.sqlite")
    _create(ledger, "TASK-DEPENDENCY")
    _create(ledger, "TASK-WAITING", dependencies=("TASK-DEPENDENCY",))
    ledger.reserve(
        "TASK-DEPENDENCY",
        actor=EXECUTOR,
        now=T0,
        expires_at="2026-12-16T03:10:00Z",
    )
    ledger.record_result(
        "TASK-DEPENDENCY",
        actor=EXECUTOR,
        fingerprint="e" * 64,
        evidence="evidence:dependency-result",
        now="2026-12-16T03:01:00Z",
    )
    destination = InMemoryDestination()
    ledger.ensure_delivery(
        "TASK-DEPENDENCY",
        actor=EXECUTOR,
        destination=destination,
        now="2026-12-16T03:02:00Z",
    )
    delivery_event = next(
        item for item in ledger.events("TASK-DEPENDENCY")
        if item["event_type"] == "DESTINATION_DELIVERED"
    )
    assert ledger.task("TASK-DEPENDENCY")["status"] == "ACKNOWLEDGED"
    assert ledger.next_eligible_task() is None
    assert delivery_event["payload"]["next_eligible_task"] is None

    ledger.verify(
        "TASK-DEPENDENCY",
        actor=VERIFIER,
        proof="dependency-verified",
        now="2026-12-16T03:03:00Z",
    )
    verification_event = next(
        item for item in ledger.events("TASK-DEPENDENCY")
        if item["event_type"] == "ACCEPTANCE_VERIFIED"
    )
    assert ledger.next_eligible_task() == "TASK-WAITING"
    assert verification_event["payload"]["next_eligible_task"] == "TASK-WAITING"

    ledger.close(
        "TASK-DEPENDENCY",
        actor=EXECUTOR,
        proof="dependency-verified",
        now="2026-12-16T03:04:00Z",
    )
    close_event = next(
        item for item in ledger.events("TASK-DEPENDENCY")
        if item["event_type"] == "TASK_CLOSED"
    )
    assert close_event["payload"]["next_eligible_task"] == "TASK-WAITING"



def test_deferred_sqlite_constraint_commit_failure_rolls_back_reservation(tmp_path):
    db = tmp_path / "pilot-deferred-commit-failure.sqlite"
    ledger = PilotLedger(db)
    task_id = "TASK-COMMIT-ROLLBACK"
    _create(ledger, task_id)

    with sqlite3.connect(db) as conn:
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute(
            """
            CREATE TABLE deferred_guard(
                task_id TEXT,
                FOREIGN KEY(task_id) REFERENCES tasks(task_id)
                    DEFERRABLE INITIALLY DEFERRED
            )
            """
        )
        conn.execute(
            """
            CREATE TRIGGER defer_invalid_reference_until_commit
            AFTER INSERT ON events
            WHEN NEW.event_type = 'TASK_RESERVED'
            BEGIN
                INSERT INTO deferred_guard(task_id) VALUES ('MISSING-TASK');
            END
            """
        )

    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY constraint failed"):
        ledger.reserve(
            task_id,
            actor=EXECUTOR,
            now=T0,
            expires_at="2026-12-16T03:10:00Z",
        )

    resumed = PilotLedger(db)
    task = resumed.task(task_id)
    assert task["status"] == "ELIGIBLE"
    assert task["reserved_by"] is None
    assert task["reservation_version"] == 0
    assert task["reservation_expires_at"] is None
    assert [event["event_type"] for event in resumed.events(task_id)] == [
        "TASK_CREATED"
    ]
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM deferred_guard").fetchone()[0] == 0
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_committed_ledger_state_survives_abrupt_writer_process_exit(tmp_path):
    db = tmp_path / "pilot-abrupt-process-exit.sqlite"
    task_id = "TASK-ABRUPT-EXIT"
    script = (
        "import os, sys; "
        "from experiments.omega_v21_pilot.ledger import PilotLedger; "
        "ledger = PilotLedger(sys.argv[1]); "
        "ledger.create_task(sys.argv[2], input_evidence='input', "
        "acceptance_condition='accept', executor='executor-A', "
        "verifier='verifier-B', custodian='custodian-C', "
        "now='2026-12-16T03:00:00Z'); "
        "ledger.reserve(sys.argv[2], actor='executor-A', "
        "now='2026-12-16T03:00:00Z', "
        "expires_at='2026-12-16T03:10:00Z'); "
        "os._exit(23)"
    )
    child = subprocess.run(
        [sys.executable, "-c", script, str(db), task_id],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert child.returncode == 23

    resumed = PilotLedger(db)
    task = resumed.task(task_id)
    assert task["status"] == "RESERVED"
    assert task["reserved_by"] == "executor-A"
    assert task["reservation_version"] == 1
    assert [event["event_type"] for event in resumed.events(task_id)] == [
        "TASK_CREATED", "TASK_RESERVED"
    ]


def test_file_backed_ledger_survives_separate_process_reopen(tmp_path):
    db = tmp_path / "pilot-separate-process.sqlite"
    ledger = PilotLedger(db)
    task_id = "TASK-SEPARATE-PROCESS"
    _create(ledger, task_id)
    ledger.reserve(
        task_id,
        actor=EXECUTOR,
        now=T0,
        expires_at="2026-12-16T03:10:00Z",
    )

    script = (
        "import json, sys; "
        "from experiments.omega_v21_pilot.ledger import PilotLedger; "
        "ledger = PilotLedger(sys.argv[1]); "
        "task = ledger.task(sys.argv[2]); "
        "events = [event['event_type'] for event in ledger.events(sys.argv[2])]; "
        "print(json.dumps({'task': task, 'events': events}))"
    )
    completed = subprocess.run(
        [sys.executable, "-c", script, str(db), task_id],
        cwd=Path(__file__).resolve().parents[1],
        check=True,
        capture_output=True,
        text=True,
        timeout=15,
    )
    reopened = json.loads(completed.stdout)
    assert reopened["task"]["status"] == "RESERVED"
    assert reopened["task"]["reserved_by"] == EXECUTOR
    assert reopened["task"]["reservation_version"] == 1
    assert reopened["events"] == ["TASK_CREATED", "TASK_RESERVED"]


@pytest.mark.skipif(os.name != "posix", reason="POSIX file permissions")
def test_event_log_is_append_only_and_detects_payload_tampering(tmp_path):
    db = tmp_path / "pilot-event-chain.sqlite"
    ledger = PilotLedger(db)
    _create(ledger, "TASK-HASH-CHAIN")
    assert ledger.verify_event_chain()

    with sqlite3.connect(db) as conn:
        with pytest.raises(sqlite3.IntegrityError, match="events are append-only"):
            conn.execute("UPDATE events SET actor='tampered' WHERE seq=1")
        with pytest.raises(sqlite3.IntegrityError, match="events are append-only"):
            conn.execute("DELETE FROM events WHERE seq=1")

    with sqlite3.connect(db) as conn:
        conn.execute("DROP TRIGGER events_no_update")
        conn.execute("UPDATE events SET actor='tampered' WHERE seq=1")

    assert not ledger.verify_event_chain()
    with pytest.raises(PilotError, match="event audit chain integrity check failed"):
        ledger.reserve(
            "TASK-HASH-CHAIN",
            actor=EXECUTOR,
            now=T0,
            expires_at="2026-12-16T03:10:00Z",
        )
    assert ledger.task("TASK-HASH-CHAIN")["status"] == "ELIGIBLE"
    with pytest.raises(PilotError, match="event audit chain integrity check failed"):
        ledger.events("TASK-HASH-CHAIN")

    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE events SET prev_hash='',event_hash='' WHERE seq=1")
    with pytest.raises(PilotError, match="event audit chain integrity check failed"):
        PilotLedger(db)


def test_legacy_event_rows_are_migrated_into_hash_chain(tmp_path):
    db = tmp_path / "pilot-legacy-events.sqlite"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE tasks(task_id TEXT PRIMARY KEY)")
        conn.execute(
            """
            CREATE TABLE events(
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id TEXT REFERENCES tasks(task_id),
                event_type TEXT NOT NULL,
                actor TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        conn.execute("INSERT INTO tasks(task_id) VALUES ('LEGACY-TASK')")
        conn.execute(
            "INSERT INTO events(task_id,event_type,actor,payload_json,created_at) VALUES (?,?,?,?,?)",
            ("LEGACY-TASK", "TASK_CREATED", "executor-A", '{"legacy": true}', "2026-12-16T03:00:00Z"),
        )

    ledger = PilotLedger(db)
    assert ledger.verify_event_chain()
    assert ledger.events("LEGACY-TASK")[0]["payload"] == {"legacy": True}


def test_ledger_database_file_is_owner_only(tmp_path):
    db = tmp_path / "private-pilot-ledger.sqlite"
    PilotLedger(db)
    assert stat.S_IMODE(db.stat().st_mode) == 0o600


def test_ledger_rejects_database_path_outside_system_temp_directory(tmp_path):
    outside_path = Path(__file__).resolve().parents[1] / "outside-pilot-ledger.sqlite"
    with pytest.raises(ValueError, match="system temporary directory"):
        PilotLedger(outside_path)
    assert not outside_path.exists()


def test_sqlite_event_insert_failure_rolls_back_task_reservation(tmp_path):
    db = tmp_path / "pilot-sqlite-append-failure.sqlite"
    ledger = PilotLedger(db)
    _create(ledger, "TASK-SQLITE-ROLLBACK")

    with sqlite3.connect(db) as conn:
        conn.execute(
            """
            CREATE TRIGGER reject_reservation_event
            BEFORE INSERT ON events
            WHEN NEW.event_type = 'TASK_RESERVED'
            BEGIN
                SELECT RAISE(ABORT, 'simulated SQLite append failure');
            END;
            """
        )

    with pytest.raises(sqlite3.IntegrityError, match="simulated SQLite append failure"):
        ledger.reserve(
            "TASK-SQLITE-ROLLBACK",
            actor=EXECUTOR,
            now=T0,
            expires_at="2026-12-16T03:10:00Z",
        )

    resumed = PilotLedger(db)
    task = resumed.task("TASK-SQLITE-ROLLBACK")
    assert task["status"] == "ELIGIBLE"
    assert task["reserved_by"] is None
    assert task["reservation_version"] == 0
    assert task["reservation_expires_at"] is None
    assert [event["event_type"] for event in resumed.events("TASK-SQLITE-ROLLBACK")] == [
        "TASK_CREATED"
    ]
    with sqlite3.connect(db) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
