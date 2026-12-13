"""Persistent idempotent/fenced receiver used only as a local failure simulator."""
import hashlib, json, sqlite3, uuid
from contextlib import closing
class ReceiverError(ValueError): pass
def canon(v): return json.dumps(v,sort_keys=True,separators=(',',':')).encode()
class PersistentReceiver:
 def __init__(self,db):
  self.db=db
  with closing(self.connect()) as c:
   c.executescript("""
   CREATE TABLE IF NOT EXISTS highwater(resource_id TEXT PRIMARY KEY, fence INTEGER NOT NULL);
   CREATE TABLE IF NOT EXISTS effects(idempotency_key TEXT PRIMARY KEY, resource_id TEXT NOT NULL, payload_hash TEXT NOT NULL, fence INTEGER NOT NULL, receipt TEXT NOT NULL);
   CREATE TABLE IF NOT EXISTS effect_log(seq INTEGER PRIMARY KEY AUTOINCREMENT,idempotency_key TEXT NOT NULL UNIQUE,payload_hash TEXT NOT NULL,receipt TEXT NOT NULL);
   """)
 def connect(self): return sqlite3.connect(self.db,timeout=10,isolation_level=None)
 def apply(self,resource_id,idempotency_key,payload,fence):
  if not resource_id or not idempotency_key or type(fence) is not int or fence<=0: raise ReceiverError('invalid request')
  digest=hashlib.sha256(canon(payload)).hexdigest(); c=self.connect()
  try:
   c.execute('BEGIN IMMEDIATE')
   prior=c.execute('SELECT payload_hash,receipt FROM effects WHERE idempotency_key=?',(idempotency_key,)).fetchone()
   if prior:
    if prior[0]!=digest: raise ReceiverError('idempotency key reused with different payload')
    c.execute('COMMIT'); return prior[1]
   hw=c.execute('SELECT fence FROM highwater WHERE resource_id=?',(resource_id,)).fetchone()
   if hw and fence<hw[0]: raise ReceiverError('stale fencing token')
   if hw: c.execute('UPDATE highwater SET fence=? WHERE resource_id=?',(fence,resource_id))
   else: c.execute('INSERT INTO highwater VALUES(?,?)',(resource_id,fence))
   receipt='rcpt_'+uuid.uuid4().hex
   c.execute('INSERT INTO effects VALUES(?,?,?,?,?)',(idempotency_key,resource_id,digest,fence,receipt))
   c.execute('INSERT INTO effect_log(idempotency_key,payload_hash,receipt) VALUES(?,?,?)',(idempotency_key,digest,receipt))
   c.execute('COMMIT'); return receipt
  except Exception:
   if c.in_transaction: c.execute('ROLLBACK')
   raise
  finally: c.close()
 def lookup(self,idempotency_key):
  with closing(self.connect()) as c: return c.execute('SELECT receipt FROM effects WHERE idempotency_key=?',(idempotency_key,)).fetchone()
 def effect_count(self):
  with closing(self.connect()) as c: return c.execute('SELECT count(*) FROM effect_log').fetchone()[0]
