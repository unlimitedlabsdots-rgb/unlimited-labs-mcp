import hashlib, sqlite3, tempfile, unittest, multiprocessing as mp, os, sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "omega_run028"))
from reconciliation_ed25519 import Reconciler, EvidenceAttestation, SignedResolution, canonical, ReconciliationError
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
NOW=1_800_000_000
def rawpub(k): return k.public_key().public_bytes(Encoding.Raw,PublicFormat.Raw)
def spawned_resolve_worker(db,resolution,content,now,op_pub,provider_pub,queue):
 try: queue.put(("OK",Reconciler(db,{"op1":("alice",op_pub)},{"provider-a":provider_pub},max_age=300).resolve(resolution,content,now)))
 except ReconciliationError as e: queue.put(("REJECTED",str(e)))
def crash_uncommitted(db):
 c=sqlite3.connect(db); c.execute("BEGIN IMMEDIATE"); c.execute("UPDATE jobs SET state='SUCCEEDED' WHERE job_id='job1'"); os._exit(73)
class Run029Tests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory(); self.db=str(Path(self.tmp.name)/"s.sqlite")
  self.op=Ed25519PrivateKey.generate(); self.provider=Ed25519PrivateKey.generate(); self.content=b"provider receipt"
  self.r=Reconciler(self.db,{"op1":("alice",rawpub(self.op))},{"provider-a":rawpub(self.provider)},max_age=300); self.r.add_uncertain_job("job1")
 def tearDown(self): self.tmp.cleanup()
 def make(self,rid,decision):
  e0={"evidence_id":"e1","job_id":"job1","source_id":"provider-a","observed_at":NOW-2,"content_sha256":hashlib.sha256(self.content).hexdigest()}
  e=EvidenceAttestation(**e0,signature=self.provider.sign(canonical(e0)).hex())
  r0={"resolution_id":rid,"job_id":"job1","operator_id":"alice","operator_key_id":"op1","decision":decision,"issued_at":NOW,"evidence":e}
  return SignedResolution(**r0,signature=self.op.sign(canonical({**r0,"evidence":{**e.payload(),"signature":e.signature}})).hex())
 def test_spawn_two_processes_only_one_decision(self):
  ctx=mp.get_context("spawn"); q=ctx.Queue(); a=self.make("a","CONFIRM_APPLIED"); b=self.make("b","CONFIRM_NOT_APPLIED_RETRY_ALLOWED")
  args=(self.db,self.content,NOW,rawpub(self.op),rawpub(self.provider))
  ps=[ctx.Process(target=spawned_resolve_worker,args=(args[0],r,args[1],args[2],args[3],args[4],q)) for r in (a,b)]
  [p.start() for p in ps]; [p.join(10) for p in ps]
  self.assertTrue(all(not p.is_alive() and p.exitcode==0 for p in ps))
  outcomes=[q.get(timeout=3),q.get(timeout=3)]; self.assertEqual(sum(x[0]=="OK" for x in outcomes),1)
  with closing(sqlite3.connect(self.db)) as c: self.assertEqual(c.execute("SELECT count(*) FROM events").fetchone()[0],1)
 def test_crash_before_commit_rolls_back(self):
  p=mp.get_context("spawn").Process(target=crash_uncommitted,args=(self.db,)); p.start(); p.join(10)
  self.assertEqual(p.exitcode,73)
  with closing(sqlite3.connect(self.db)) as c:
   self.assertEqual(c.execute("SELECT state FROM jobs").fetchone()[0],"NEEDS_RECONCILIATION")
   self.assertEqual(c.execute("SELECT count(*) FROM events").fetchone()[0],0)
if __name__=="__main__": unittest.main()
