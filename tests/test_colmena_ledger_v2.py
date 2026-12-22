import hashlib
import multiprocessing
import os
import sqlite3
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parents[1] / "skills" / "colmena-portable"))
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
import pytest
from colmena_ledger_v2 import Ledger, LedgerError, SimulatedCrash

KEY = b"synthetic-test-signing-key-not-for-production-32bytes"

def setup(tmp_path, key=KEY):
    l = Ledger(tmp_path / "ledger.sqlite", signing_key=key)
    l.provision("TENANT-A", "MISSION-1", "agent-A", now=100)
    c = l.claim("TENANT-A", "MISSION-1", "agent-A", 30, now=101)
    return l, c["epoch"]

def execute(l, epoch, **kw):
    base = dict(tenant_id="TENANT-A", mission_id="MISSION-1", principal="agent-A",
                task_id="TASK-1", idempotency_key="KEY-1", nonce="NONCE-1",
                payload="payload-A", epoch=epoch, now=102)
    base.update(kw)
    return l.execute(**base)

def test_apply_then_exact_retry_recovers_same_receipt(tmp_path):
    l, e = setup(tmp_path)
    first = execute(l, e)
    second = execute(l, e)
    assert first["status"] == "APPLIED"
    assert second["status"] == "RECONCILED"
    assert second["receipt_hash"] == first["receipt_hash"]
    assert second["receipt_mac"] == first["receipt_mac"]
    assert l.counts("TENANT-A", "MISSION-1") == {"receipts": 1, "outbox": 1}
    assert l.ack("TENANT-A", "MISSION-1", "agent-A", "TASK-1", e, first["receipt_hash"], now=103)["status"] == "ACKED"
    assert l.ack("TENANT-A", "MISSION-1", "agent-A", "TASK-1", e, first["receipt_hash"], now=104)["status"] == "ACK_RECONCILED"

def test_retry_after_reopen_recovers_receipt(tmp_path):
    l, e = setup(tmp_path)
    first = execute(l, e)
    reopened = Ledger(l.path, signing_key=KEY)
    second = execute(reopened, e)
    assert second["status"] == "RECONCILED"
    assert second["receipt_hash"] == first["receipt_hash"]

def test_crash_before_commit_rolls_back_receipt_and_outbox(tmp_path):
    l, e = setup(tmp_path)
    with pytest.raises(SimulatedCrash):
        execute(l, e, crash_before_commit=True)
    assert l.counts("TENANT-A", "MISSION-1") == {"receipts": 0, "outbox": 0}
    assert execute(l, e)["status"] == "APPLIED"

def test_same_task_different_payload_conflicts(tmp_path):
    l, e = setup(tmp_path)
    execute(l, e)
    with pytest.raises(LedgerError, match="context conflict"):
        execute(l, e, payload="payload-B")

def test_same_task_different_nonce_conflicts(tmp_path):
    l, e = setup(tmp_path)
    execute(l, e)
    with pytest.raises(LedgerError, match="context conflict"):
        execute(l, e, nonce="NONCE-2")

def test_idempotency_key_cannot_bind_two_tasks(tmp_path):
    l, e = setup(tmp_path)
    execute(l, e)
    with pytest.raises(LedgerError, match="idempotency key already bound"):
        execute(l, e, task_id="TASK-2", nonce="NONCE-2")

def test_nonce_replay_across_tasks_is_rejected(tmp_path):
    l, e = setup(tmp_path)
    execute(l, e)
    with pytest.raises(LedgerError, match="nonce replay"):
        execute(l, e, task_id="TASK-2", idempotency_key="KEY-2")

def test_tenant_crossing_is_not_found(tmp_path):
    l, e = setup(tmp_path)
    with pytest.raises(LedgerError, match="mission not found"):
        execute(l, e, tenant_id="TENANT-B")

def test_wrong_principal_is_rejected(tmp_path):
    l, e = setup(tmp_path)
    with pytest.raises(LedgerError, match="not authorized"):
        execute(l, e, principal="agent-B")

def test_stale_epoch_is_rejected(tmp_path):
    l, e = setup(tmp_path)
    new = l.claim("TENANT-A", "MISSION-1", "agent-A", 30, now=140)
    with pytest.raises(LedgerError, match="stale fencing epoch"):
        execute(l, e, now=141)
    assert new["epoch"] == e + 1

def test_lease_expiry_blocks_effect(tmp_path):
    l, e = setup(tmp_path)
    with pytest.raises(LedgerError, match="lease expired"):
        execute(l, e, now=132)

def test_revoke_blocks_effect_and_retry(tmp_path):
    l, e = setup(tmp_path)
    execute(l, e)
    l.revoke("TENANT-A", "MISSION-1", "agent-A", "authorization withdrawn", now=103)
    with pytest.raises(LedgerError, match="mission revoked"):
        execute(l, e, now=104)

def test_hmac_detects_wrong_key(tmp_path):
    l, e = setup(tmp_path)
    result = execute(l, e)
    receipt = l.receipt("TENANT-A", "MISSION-1", "TASK-1")
    assert receipt["valid"] is True
    wrong = Ledger(l.path, signing_key=b"X" * 32)
    assert wrong.receipt("TENANT-A", "MISSION-1", "TASK-1")["valid"] is False
    assert result["receipt_mac"]

def test_event_chain_and_sqlite_integrity(tmp_path):
    l, e = setup(tmp_path)
    execute(l, e)
    assert l.verify_events()["valid"] is True
    with sqlite3.connect(l.path) as db:
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            db.execute("UPDATE events SET event='ALTERED' WHERE seq=1")

def test_concurrent_duplicate_submission_has_one_apply(tmp_path):
    l, e = setup(tmp_path)
    barrier = Barrier(20)
    def worker(i):
        barrier.wait()
        return execute(l, e)
    with ThreadPoolExecutor(max_workers=20) as pool:
        results = list(pool.map(worker, range(20)))
    assert sum(r["status"] == "APPLIED" for r in results) == 1
    assert sum(r["status"] == "RECONCILED" for r in results) == 19
    assert len({r["receipt_hash"] for r in results}) == 1
    assert l.counts("TENANT-A", "MISSION-1") == {"receipts": 1, "outbox": 1}


def _process_execute(path, barrier, output):
    ledger = Ledger(path, signing_key=KEY)
    barrier.wait()
    result = execute(ledger, 1)
    output.put(result["status"])

def _commit_then_exit(path):
    ledger = Ledger(path, signing_key=KEY)
    execute(ledger, 1)
    os._exit(23)

def test_receipt_tampering_is_detected(tmp_path):
    l, e = setup(tmp_path)
    execute(l, e)
    with sqlite3.connect(l.path) as db:
        db.execute("DROP TRIGGER receipts_no_update")
        db.execute("UPDATE receipts SET receipt_json='{}' WHERE task_id='TASK-1'")
    assert l.receipt("TENANT-A", "MISSION-1", "TASK-1")["valid"] is False

def test_event_chain_detects_tampering_after_trigger_removal(tmp_path):
    l, e = setup(tmp_path)
    execute(l, e)
    assert l.verify_events()["valid"] is True
    with sqlite3.connect(l.path) as db:
        db.execute("DROP TRIGGER events_no_update")
        db.execute("UPDATE events SET detail_json='{}' WHERE seq=1")
    assert l.verify_events()["valid"] is False

def test_process_death_after_commit_recovers_same_receipt(tmp_path):
    l, e = setup(tmp_path)
    ctx = multiprocessing.get_context("spawn")
    p = ctx.Process(target=_commit_then_exit, args=(l.path,))
    p.start(); p.join(15)
    assert p.exitcode == 23
    reopened = Ledger(l.path, signing_key=KEY)
    result = execute(reopened, e)
    assert result["status"] == "RECONCILED"
    assert reopened.counts("TENANT-A", "MISSION-1") == {"receipts": 1, "outbox": 1}

def test_multiprocess_duplicate_submission_has_one_apply(tmp_path):
    l, e = setup(tmp_path)
    ctx = multiprocessing.get_context("spawn")
    barrier = ctx.Barrier(8)
    output = ctx.Queue()
    workers = [ctx.Process(target=_process_execute, args=(l.path, barrier, output)) for _ in range(8)]
    for p in workers: p.start()
    for p in workers: p.join(20)
    assert all(p.exitcode == 0 for p in workers)
    statuses = [output.get(timeout=2) for _ in workers]
    assert statuses.count("APPLIED") == 1
    assert statuses.count("RECONCILED") == 7
    assert l.counts("TENANT-A", "MISSION-1") == {"receipts": 1, "outbox": 1}

def test_non_owner_cannot_revoke(tmp_path):
    l, e = setup(tmp_path)
    with pytest.raises(LedgerError, match="not authorized to revoke"):
        l.revoke("TENANT-A", "MISSION-1", "agent-B", "unauthorized", now=102)

def test_ack_after_revocation_is_rejected(tmp_path):
    l, e = setup(tmp_path)
    result = execute(l, e)
    l.revoke("TENANT-A", "MISSION-1", "agent-A", "revoked before ack", now=103)
    with pytest.raises(LedgerError, match="mission revoked"):
        l.ack("TENANT-A", "MISSION-1", "agent-A", "TASK-1", e, result["receipt_hash"], now=104)
    assert l.counts("TENANT-A", "MISSION-1") == {"receipts": 1, "outbox": 1}

def test_ack_rejects_stale_epoch_after_reclaim(tmp_path):
    l, e = setup(tmp_path)
    result = execute(l, e)
    new = l.claim("TENANT-A", "MISSION-1", "agent-A", 30, now=140)
    with pytest.raises(LedgerError, match="stale fencing epoch"):
        l.ack("TENANT-A", "MISSION-1", "agent-A", "TASK-1", e, result["receipt_hash"], now=141)
    assert new["epoch"] == e + 1

def test_ack_requires_exact_receipt_and_committed_effect(tmp_path):
    l, e = setup(tmp_path)
    with pytest.raises(LedgerError, match="without committed receipt"):
        l.ack("TENANT-A", "MISSION-1", "agent-A", "TASK-1", e, "0" * 64, now=102)
    result = execute(l, e)
    with pytest.raises(LedgerError, match="binding mismatch"):
        l.ack("TENANT-A", "MISSION-1", "agent-A", "TASK-1", e, "0" * 64, now=103)
    assert l.ack("TENANT-A", "MISSION-1", "agent-A", "TASK-1", e, result["receipt_hash"], now=103)["status"] == "ACKED"

def test_ack_requires_owner_but_reconciles_committed_receipt_after_expiry(tmp_path):
    l, e = setup(tmp_path)
    result = execute(l, e)
    with pytest.raises(LedgerError, match="not authorized"):
        l.ack("TENANT-A", "MISSION-1", "agent-B", "TASK-1", e, result["receipt_hash"], now=103)
    assert l.ack("TENANT-A", "MISSION-1", "agent-A", "TASK-1", e, result["receipt_hash"], now=132)["status"] == "ACKED"

def test_exact_receipt_retry_survives_lease_expiry_without_new_epoch(tmp_path):
    l, e = setup(tmp_path)
    first = execute(l, e, now=102)
    recovered = execute(l, e, now=132)
    assert recovered["status"] == "RECONCILED"
    assert recovered["receipt_hash"] == first["receipt_hash"]
    assert l.counts("TENANT-A", "MISSION-1") == {"receipts": 1, "outbox": 1}

def test_ack_reconciliation_survives_lease_expiry_but_not_revocation(tmp_path):
    l, e = setup(tmp_path)
    result = execute(l, e, now=102)
    assert l.ack("TENANT-A", "MISSION-1", "agent-A", "TASK-1", e, result["receipt_hash"], now=132)["status"] == "ACKED"
    assert l.ack("TENANT-A", "MISSION-1", "agent-A", "TASK-1", e, result["receipt_hash"], now=133)["status"] == "ACK_RECONCILED"
    l.revoke("TENANT-A", "MISSION-1", "agent-A", "after ack", now=134)
    with pytest.raises(LedgerError, match="mission revoked"):
        l.ack("TENANT-A", "MISSION-1", "agent-A", "TASK-1", e, result["receipt_hash"], now=135)

def test_receipts_and_outbox_cannot_be_erased_or_rewritten(tmp_path):
    l, e = setup(tmp_path)
    execute(l, e)
    with sqlite3.connect(l.path) as db:
        with pytest.raises(sqlite3.IntegrityError, match="immutable receipt"):
            db.execute("DELETE FROM receipts WHERE task_id='TASK-1'")
        with pytest.raises(sqlite3.IntegrityError, match="immutable receipt"):
            db.execute("UPDATE receipts SET result='forged' WHERE task_id='TASK-1'")
        with pytest.raises(sqlite3.IntegrityError, match="immutable outbox"):
            db.execute("DELETE FROM outbox WHERE task_id='TASK-1'")

def test_outbox_delivery_flag_is_monotonic(tmp_path):
    l, e = setup(tmp_path)
    result = execute(l, e)
    l.ack("TENANT-A", "MISSION-1", "agent-A", "TASK-1", e, result["receipt_hash"], now=103)
    with sqlite3.connect(l.path) as db:
        with pytest.raises(sqlite3.IntegrityError, match="0->1"):
            db.execute("UPDATE outbox SET delivered=0")
        with pytest.raises(sqlite3.IntegrityError, match="0->1"):
            db.execute("UPDATE outbox SET receipt_hash='bad'")

def test_expired_lease_still_cannot_create_new_effect(tmp_path):
    l, e = setup(tmp_path)
    with pytest.raises(LedgerError, match="lease expired"):
        execute(l, e, task_id="TASK-NEW", idempotency_key="KEY-NEW", nonce="NONCE-NEW", now=132)

def test_receipt_canonical_json_prevents_delimiter_ambiguity():
    left = Ledger._canonical({"tenant": "T1", "mission": "M1", "actor": "A|B", "task": "C"})
    right = Ledger._canonical({"tenant": "T1", "mission": "M1", "actor": "A", "task": "B|C"})
    assert left != right
    assert hashlib.sha256(left.encode()).digest() != hashlib.sha256(right.encode()).digest()

def test_receipt_binds_version_algorithm_and_serialization(tmp_path):
    l, e = setup(tmp_path)
    execute(l, e)
    import json
    receipt = l.receipt("TENANT-A", "MISSION-1", "TASK-1")
    parsed = json.loads(receipt["receipt_json"])
    assert parsed["receipt_version"] == 1
    assert parsed["hash_algorithm"] == "sha256"
    assert parsed["serialization"] == "canonical-json-v1"
    assert receipt["valid"] is True

def test_receipt_verifier_rejects_bad_payload_hash_and_unknown_version(tmp_path):
    l, e = setup(tmp_path)
    receipt = {"receipt_version": 1, "hash_algorithm": "sha256", "serialization": "canonical-json-v1",
               "tenant_id": "TENANT-A", "mission_id": "MISSION-1", "task_id": "TASK-X",
               "actor": "agent-A", "idempotency_key": "KEY-X", "nonce": "NONCE-X",
               "payload_hash": "not-a-sha256", "epoch": 1, "result": "fixture", "seq": 1, "created_ns": 1}
    encoded = l._canonical(receipt)
    digest = hashlib.sha256(b"COLMENA-RECEIPT-V1\\0" + encoded.encode()).hexdigest()
    mac = __import__("hmac").new(KEY, b"COLMENA-RECEIPT-MAC-V1\\0" + digest.encode(), hashlib.sha256).hexdigest()
    assert l.verify_receipt(encoded, digest, mac) is False
    receipt["payload_hash"] = hashlib.sha256(b"x").hexdigest()
    receipt["receipt_version"] = 2
    encoded = l._canonical(receipt)
    digest = hashlib.sha256(b"COLMENA-RECEIPT-V1\\0" + encoded.encode()).hexdigest()
    mac = __import__("hmac").new(KEY, b"COLMENA-RECEIPT-MAC-V1\\0" + digest.encode(), hashlib.sha256).hexdigest()
    assert l.verify_receipt(encoded, digest, mac) is False
