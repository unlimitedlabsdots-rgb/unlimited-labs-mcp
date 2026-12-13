import hashlib, sqlite3, tempfile, unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from reconciliation_ed25519 import Reconciler, EvidenceAttestation, SignedResolution, canonical, ReconciliationError

NOW=1_800_000_000
def rawpub(k): return k.public_key().public_bytes(Encoding.Raw,PublicFormat.Raw)
class Ed25519Tests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory(); self.db=str(Path(self.tmp.name)/'state.sqlite')
  self.op=Ed25519PrivateKey.generate(); self.provider=Ed25519PrivateKey.generate()
  self.r=Reconciler(self.db,{'op1':('alice',rawpub(self.op))},{'provider-a':rawpub(self.provider)},max_age=300)
  self.r.add_uncertain_job('job1'); self.content=b'provider receipt: request 7781 completed'
 def tearDown(self): self.tmp.cleanup()
 def make(self,decision='CONFIRM_APPLIED',rid='r1',alter_evidence=False,alter_operator=False):
  e0=dict(evidence_id='ev1',job_id='job1',source_id='provider-a',observed_at=NOW-10,content_sha256=hashlib.sha256(self.content).hexdigest())
  esig=self.provider.sign(canonical(e0)).hex()
  if alter_evidence: esig='00'*64
  e=EvidenceAttestation(**e0,signature=esig)
  r0=dict(resolution_id=rid,job_id='job1',operator_id='alice',operator_key_id='op1',decision=decision,issued_at=NOW,evidence=e)
  sig=self.op.sign(canonical({**r0,'evidence':{**e.payload(),'signature':e.signature}})).hex()
  if alter_operator: sig='11'*64
  return SignedResolution(**r0,signature=sig)
 def test_valid_signed_evidence_and_operator(self): self.assertEqual(self.r.resolve(self.make(),self.content,NOW),'SUCCEEDED')
 def test_provider_signature_invalid(self):
  with self.assertRaisesRegex(ReconciliationError,'evidence attestation'): self.r.resolve(self.make(alter_evidence=True),self.content,NOW)
 def test_operator_signature_invalid(self):
  with self.assertRaisesRegex(ReconciliationError,'operator signature'): self.r.resolve(self.make(alter_operator=True),self.content,NOW)
 def test_evidence_bytes_hash_mismatch(self):
  with self.assertRaisesRegex(ReconciliationError,'content hash'): self.r.resolve(self.make(),b'changed',NOW)
 def test_evidence_job_mismatch(self):
  r=self.make(); e=EvidenceAttestation('ev2','other-job','provider-a',NOW-10,hashlib.sha256(self.content).hexdigest(),r.evidence.signature)
  bad=SignedResolution(r.resolution_id,r.job_id,r.operator_id,r.operator_key_id,r.decision,r.issued_at,e,'')
  with self.assertRaisesRegex(ReconciliationError,'job mismatch'): self.r.resolve(bad,self.content,NOW)
 def test_unknown_provider_rejected(self):
  r=self.make(); e=EvidenceAttestation(r.evidence.evidence_id,r.evidence.job_id,'unknown',r.evidence.observed_at,r.evidence.content_sha256,r.evidence.signature)
  bad0=SignedResolution(r.resolution_id,r.job_id,r.operator_id,r.operator_key_id,r.decision,r.issued_at,e,'')
  sig=self.op.sign(canonical(bad0.payload())).hex(); bad=SignedResolution(r.resolution_id,r.job_id,r.operator_id,r.operator_key_id,r.decision,r.issued_at,e,sig)
  with self.assertRaisesRegex(ReconciliationError,'evidence source'): self.r.resolve(bad,self.content,NOW)
 def test_signed_retry_is_explicit(self): self.assertEqual(self.r.resolve(self.make('CONFIRM_NOT_APPLIED_RETRY_ALLOWED'),self.content,NOW),'QUEUED')
 def test_keep_uncertain_can_be_resolved_later(self):
  self.assertEqual(self.r.resolve(self.make('KEEP_UNCERTAIN'),self.content,NOW),'NEEDS_RECONCILIATION')
  self.assertEqual(self.r.resolve(self.make('CONFIRM_APPLIED','r2'),self.content,NOW),'SUCCEEDED')
 def test_replay_idempotent(self):
  r=self.make(); self.r.resolve(r,self.content,NOW); self.assertEqual(self.r.resolve(r,self.content,NOW),'SUCCEEDED')
 def test_same_id_changed_decision_rejected(self):
  self.r.resolve(self.make(),self.content,NOW)
  with self.assertRaisesRegex(ReconciliationError,'replay differs'): self.r.resolve(self.make('KEEP_UNCERTAIN'),self.content,NOW)
 def test_expired_operator_decision_rejected(self):
  r=self.make(); old=SignedResolution(r.resolution_id,r.job_id,r.operator_id,r.operator_key_id,r.decision,NOW-301,r.evidence,'')
  sig=self.op.sign(canonical(old.payload())).hex(); old=SignedResolution(old.resolution_id,old.job_id,old.operator_id,old.operator_key_id,old.decision,old.issued_at,old.evidence,sig)
  with self.assertRaisesRegex(ReconciliationError,'expired'): self.r.resolve(old,self.content,NOW)
 def test_two_concurrent_resolvers_only_commit_one_decision(self):
  a=self.make("CONFIRM_APPLIED","concurrent-a"); b=self.make("CONFIRM_NOT_APPLIED_RETRY_ALLOWED","concurrent-b")
  def run(r):
   try: return self.r.resolve(r,self.content,NOW)
   except ReconciliationError: return "REJECTED"
  with ThreadPoolExecutor(max_workers=2) as pool: results=list(pool.map(run,(a,b)))
  self.assertEqual(sum(x!="REJECTED" for x in results),1)
  with closing(sqlite3.connect(self.db)) as c:
   self.assertEqual(c.execute("SELECT count(*) FROM resolutions").fetchone()[0],1)
   self.assertEqual(c.execute("SELECT count(*) FROM events").fetchone()[0],1)
 def test_ledger_append_only(self):
  self.r.resolve(self.make(),self.content,NOW); self.assertTrue(self.r.verify_ledger())
  c=sqlite3.connect(self.db)
  with self.assertRaises(sqlite3.IntegrityError): c.execute("DELETE FROM events")
  c.close()
 def test_unsigned_decision_does_not_change_state(self):
  with closing(sqlite3.connect(self.db)) as c: self.assertEqual(c.execute("SELECT state FROM jobs").fetchone()[0],'NEEDS_RECONCILIATION')

if __name__=='__main__': unittest.main()
