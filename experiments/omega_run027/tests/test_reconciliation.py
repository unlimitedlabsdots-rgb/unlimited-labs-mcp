import hashlib, sqlite3, tempfile, unittest
from pathlib import Path
from reconciliation import Reconciler, Resolution, ReconciliationError, sign_resolution

KEY=b"test-only-secret-do-not-use-in-production"
KEYS={"op-key-1":("operator-1",KEY)}
NOW=1_800_000_000

def make_r(**overrides):
    fields=dict(resolution_id="res-1",job_id="job-1",operator_id="operator-1",key_id="op-key-1",decision="CONFIRM_APPLIED",evidence_id="ticket-991",evidence_sha256=hashlib.sha256(b"external receipt").hexdigest(),evidence_source="provider-audit-api",observed_at=NOW-30,issued_at=NOW,signature="")
    fields.update(overrides)
    r=Resolution(**fields)
    return Resolution(**{**fields,"signature":sign_resolution(r.signed_payload(),KEY)})

class ReconciliationTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.db=str(Path(self.tmp.name)/"state.sqlite")
        self.r=Reconciler(self.db,KEYS,max_age_seconds=300); self.r.register_uncertain_job("job-1")
    def tearDown(self): self.tmp.cleanup()
    def test_signed_confirm_applied(self): self.assertEqual(self.r.resolve(make_r(),now=NOW),"SUCCEEDED")
    def test_signed_retry_is_explicit_and_queues(self): self.assertEqual(self.r.resolve(make_r(decision="CONFIRM_NOT_APPLIED_RETRY_ALLOWED"),now=NOW),"QUEUED")
    def test_keep_uncertain_does_not_retry(self): self.assertEqual(self.r.resolve(make_r(decision="KEEP_UNCERTAIN"),now=NOW),"NEEDS_RECONCILIATION")
    def test_invalid_signature_rejected(self):
        r=make_r(); bad=Resolution(**{**r.__dict__,"signature":"0"*64})
        with self.assertRaisesRegex(ReconciliationError,"invalid signature"): self.r.resolve(bad,now=NOW)
    def test_missing_evidence_digest_rejected(self):
        with self.assertRaises(ReconciliationError): self.r.resolve(make_r(evidence_sha256=""),now=NOW)
    def test_untrusted_operator_rejected(self):
        with self.assertRaisesRegex(ReconciliationError,"not trusted"): self.r.resolve(make_r(operator_id="intruder"),now=NOW)
    def test_expired_decision_rejected(self):
        with self.assertRaisesRegex(ReconciliationError,"expired"): self.r.resolve(make_r(issued_at=NOW-301),now=NOW)
    def test_ambiguous_decision_rejected(self):
        with self.assertRaisesRegex(ReconciliationError,"unsupported"): self.r.resolve(make_r(decision="RETRY_MAYBE"),now=NOW)
    def test_exact_replay_is_idempotent(self):
        r=make_r(); self.assertEqual(self.r.resolve(r,now=NOW),"SUCCEEDED"); self.assertEqual(self.r.resolve(r,now=NOW),"SUCCEEDED")
    def test_same_id_different_payload_rejected(self):
        self.r.resolve(make_r(),now=NOW)
        with self.assertRaisesRegex(ReconciliationError,"different payload"):
            self.r.resolve(make_r(decision="KEEP_UNCERTAIN"),now=NOW)
    def test_second_resolution_for_job_rejected(self):
        self.r.resolve(make_r(),now=NOW)
        with self.assertRaisesRegex(ReconciliationError,"not awaiting"):
            self.r.resolve(make_r(resolution_id="res-2"),now=NOW)
    def test_keep_uncertain_allows_later_new_resolution(self):
        self.assertEqual(self.r.resolve(make_r(decision="KEEP_UNCERTAIN"),now=NOW),"NEEDS_RECONCILIATION")
        self.assertEqual(self.r.resolve(make_r(resolution_id="res-2",decision="CONFIRM_APPLIED"),now=NOW),"SUCCEEDED")
    def test_ledger_verifies_and_is_append_only(self):
        self.r.resolve(make_r(),now=NOW); self.assertTrue(self.r.verify_ledger())
        con=sqlite3.connect(self.db)
        with self.assertRaises(sqlite3.IntegrityError): con.execute("UPDATE resolution_events SET event_type='FAKE'")
        con.close()
    def test_no_automatic_transition_without_signed_decision(self):
        with sqlite3.connect(self.db) as con:
            self.assertEqual(con.execute("SELECT state FROM jobs WHERE job_id='job-1'").fetchone()[0],"NEEDS_RECONCILIATION")
            self.assertEqual(con.execute("SELECT count(*) FROM resolution_events").fetchone()[0],0)

if __name__=='__main__': unittest.main()
