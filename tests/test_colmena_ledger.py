import hashlib
import importlib.util
from pathlib import Path
import pytest

MODULE = Path(__file__).parents[1] / "skills" / "colmena-portable" / "colmena_ledger.py"
SPEC = importlib.util.spec_from_file_location("colmena_ledger", MODULE)
MOD = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MOD)
Ledger, ColmenaError = MOD.Ledger, MOD.ColmenaError
HASH = hashlib.sha256(b"artifact fixture").hexdigest()

def setup_ledger(tmp_path):
    ledger = Ledger(tmp_path / "ledger.sqlite")
    ledger.create("M-1", {"goal": "fixture", "budget_eur": 0}, "coordinator", now=100)
    return ledger

def test_create_claim_submit_and_independent_review(tmp_path):
    l = setup_ledger(tmp_path)
    c = l.claim("M-1", "worker-A", 60, now=101)
    assert l.submit("M-1", "worker-A", c["fence"], "effect-1", HASH,
                     {"test": "PASS"}, now=102)["state"] == "SUBMITTED"
    with pytest.raises(ColmenaError, match="cannot independently review"):
        l.review("M-1", "worker-A", "ACCEPT", "self review", now=103)
    assert l.review("M-1", "reviewer-B", "ACCEPT", "reproduced", now=104)["state"] == "ACCEPTED"

def test_active_lease_prevents_second_claim(tmp_path):
    l = setup_ledger(tmp_path)
    l.claim("M-1", "worker-A", 30, now=101)
    with pytest.raises(ColmenaError, match="active lease"):
        l.claim("M-1", "worker-B", 30, now=102)

def test_expired_lease_increments_fence_and_rejects_stale_worker(tmp_path):
    l = setup_ledger(tmp_path)
    old = l.claim("M-1", "worker-A", 5, now=101)
    new = l.claim("M-1", "worker-B", 5, now=107)
    assert new["fence"] == old["fence"] + 1
    with pytest.raises(ColmenaError, match="claim owner/state mismatch"):
        l.submit("M-1", "worker-A", old["fence"], "old-effect", HASH, {"test": "PASS"}, now=108)

def test_duplicate_effect_cannot_be_submitted_twice(tmp_path):
    l = setup_ledger(tmp_path)
    c = l.claim("M-1", "worker-A", 30, now=101)
    l.submit("M-1", "worker-A", c["fence"], "effect-1", HASH, {"test": "PASS"}, now=102)
    with pytest.raises(ColmenaError, match="claim owner/state mismatch"):
        l.submit("M-1", "worker-A", c["fence"], "effect-1", HASH, {"test": "PASS"}, now=103)

def test_expired_lease_cannot_submit(tmp_path):
    l = setup_ledger(tmp_path)
    c = l.claim("M-1", "worker-A", 2, now=101)
    with pytest.raises(ColmenaError, match="lease expired"):
        l.submit("M-1", "worker-A", c["fence"], "effect-1", HASH, {"test": "PASS"}, now=104)

def test_revocation_invalidates_outstanding_worker(tmp_path):
    l = setup_ledger(tmp_path)
    c = l.claim("M-1", "worker-A", 30, now=101)
    l.revoke("M-1", "coordinator", "authorization withdrawn", now=102)
    assert l.get("M-1")["state"] == "REVOKED"
    with pytest.raises(ColmenaError, match="claim owner/state mismatch"):
        l.submit("M-1", "worker-A", c["fence"], "effect-1", HASH, {"test": "PASS"}, now=103)

def test_bad_hash_is_rejected(tmp_path):
    l = setup_ledger(tmp_path)
    c = l.claim("M-1", "worker-A", 30, now=101)
    with pytest.raises(ColmenaError, match="SHA-256"):
        l.submit("M-1", "worker-A", c["fence"], "effect-1", "bad", {"test": "PASS"}, now=102)

def test_event_history_is_ordered_and_append_only(tmp_path):
    l = setup_ledger(tmp_path)
    c = l.claim("M-1", "worker-A", 30, now=101)
    l.submit("M-1", "worker-A", c["fence"], "effect-1", HASH, {"test": "PASS"}, now=102)
    events = l.events("M-1")
    assert [e["event"] for e in events] == ["CREATED", "CLAIMED", "SUBMITTED"]
    assert [e["seq"] for e in events] == sorted(e["seq"] for e in events)
    assert l.verify_events()["valid"] is True

def test_same_worker_reclaim_invalidates_old_fencing_token(tmp_path):
    l = setup_ledger(tmp_path)
    old = l.claim("M-1", "worker-A", 2, now=101)
    new = l.claim("M-1", "worker-A", 10, now=104)
    assert new["fence"] > old["fence"]
    with pytest.raises(ColmenaError, match="stale fencing token"):
        l.submit("M-1", "worker-A", old["fence"], "old-effect", HASH, {"test": "PASS"}, now=105)

def test_idempotency_key_is_global_across_missions(tmp_path):
    l = setup_ledger(tmp_path)
    l.create("M-2", {"goal": "second fixture"}, "coordinator", now=100)
    c1 = l.claim("M-1", "worker-A", 30, now=101)
    c2 = l.claim("M-2", "worker-B", 30, now=101)
    l.submit("M-1", "worker-A", c1["fence"], "shared-effect-key", HASH, {"test": "PASS"}, now=102)
    with pytest.raises(ColmenaError, match="duplicate idempotency key"):
        l.submit("M-2", "worker-B", c2["fence"], "shared-effect-key", HASH, {"test": "PASS"}, now=102)

def test_concurrent_claims_serialize_to_one_winner(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    l = setup_ledger(tmp_path)
    barrier = Barrier(2)
    def attempt(worker):
        barrier.wait()
        try:
            return ("CLAIMED", l.claim("M-1", worker, 30, now=101)["worker"])
        except ColmenaError:
            return ("DENIED", worker)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(attempt, ["worker-A", "worker-B"]))
    assert sum(status == "CLAIMED" for status, _ in results) == 1
    assert sum(status == "DENIED" for status, _ in results) == 1

def test_event_hash_chain_detects_database_tampering(tmp_path):
    import sqlite3
    l = setup_ledger(tmp_path)
    l.claim("M-1", "worker-A", 30, now=101)
    assert l.verify_events()["valid"] is True
    with sqlite3.connect(l.path) as db:
        db.execute("DROP TRIGGER events_no_update")
        db.execute("UPDATE events SET detail_json='{}' WHERE seq=1")
    result = l.verify_events()
    assert result["valid"] is False
    assert result["bad_sequence"] == 1

def test_event_log_rejects_normal_update_and_delete(tmp_path):
    import sqlite3
    l = setup_ledger(tmp_path)
    with sqlite3.connect(l.path) as db:
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            db.execute("UPDATE events SET event='ALTERED' WHERE seq=1")
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            db.execute("DELETE FROM events WHERE seq=1")
