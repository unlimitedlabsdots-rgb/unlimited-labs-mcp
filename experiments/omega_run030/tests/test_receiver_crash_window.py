import multiprocessing as mp, os, sqlite3, tempfile, unittest
from contextlib import closing
from pathlib import Path
from receiver import PersistentReceiver, ReceiverError
def crash_after_remote_accept(receiver_db,resource,key,payload,fence):
 PersistentReceiver(receiver_db).apply(resource,key,payload,fence)
 os._exit(88)
class ReceiverCrashWindowTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory(); root=Path(self.tmp.name)
  self.receiver_db=str(root/'receiver.sqlite'); self.dispatcher_db=str(root/'dispatcher.sqlite')
  self.receiver=PersistentReceiver(self.receiver_db)
  with closing(sqlite3.connect(self.dispatcher_db)) as c:
   c.execute('CREATE TABLE jobs(job_id TEXT PRIMARY KEY,state TEXT NOT NULL,idempotency_key TEXT NOT NULL,fence INTEGER NOT NULL)')
   c.execute("INSERT INTO jobs VALUES('job1','RUNNING','effect-1',1)"); c.commit()
  self.payload={'sku':'DALMA-001','quantity':1,'price_cents':500}
 def tearDown(self): self.tmp.cleanup()
 def test_crash_after_receiver_commit_replay_returns_same_receipt(self):
  p=mp.get_context('spawn').Process(target=crash_after_remote_accept,args=(self.receiver_db,'job1','effect-1',self.payload,1))
  p.start(); p.join(10); self.assertEqual(p.exitcode,88)
  with closing(sqlite3.connect(self.dispatcher_db)) as c:
   self.assertEqual(c.execute("SELECT state FROM jobs WHERE job_id='job1'").fetchone()[0],'RUNNING')
   c.execute("UPDATE jobs SET state='NEEDS_RECONCILIATION' WHERE job_id='job1'"); c.commit()
  first=self.receiver.lookup('effect-1')[0]; self.assertEqual(self.receiver.effect_count(),1)
  replay=self.receiver.apply('job1','effect-1',self.payload,1)
  self.assertEqual(replay,first); self.assertEqual(self.receiver.effect_count(),1)
  with closing(sqlite3.connect(self.dispatcher_db)) as c:
   c.execute("UPDATE jobs SET state='SUCCEEDED' WHERE job_id='job1' AND state='NEEDS_RECONCILIATION'"); c.commit()
   self.assertEqual(c.execute("SELECT state FROM jobs WHERE job_id='job1'").fetchone()[0],'SUCCEEDED')
 def test_stale_fencing_token_rejected_after_newer_operation(self):
  self.receiver.apply('job1','effect-new',{'value':2},2)
  with self.assertRaisesRegex(ReceiverError,'stale fencing token'): self.receiver.apply('job1','effect-old',{'value':1},1)
  self.assertEqual(self.receiver.effect_count(),1)
 def test_idempotency_key_payload_conflict_rejected(self):
  self.receiver.apply('job1','same-key',{'value':1},1)
  with self.assertRaisesRegex(ReceiverError,'different payload'): self.receiver.apply('job1','same-key',{'value':2},1)
  self.assertEqual(self.receiver.effect_count(),1)
if __name__=='__main__': unittest.main()
