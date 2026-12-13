"""Ed25519-authenticated operator decisions and provider evidence (reference only)."""
from __future__ import annotations
import hashlib, hmac, json, re, sqlite3, time
from contextlib import closing
from dataclasses import dataclass
from typing import Mapping
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

HEX64=re.compile(r"^[0-9a-f]{64}$")
DECISIONS={"CONFIRM_APPLIED","CONFIRM_NOT_APPLIED_RETRY_ALLOWED","KEEP_UNCERTAIN"}
class ReconciliationError(ValueError): pass

def canonical(value: object)->bytes:
    return json.dumps(value,sort_keys=True,separators=(",",":"),ensure_ascii=False).encode()
def sha256(data:bytes)->str: return hashlib.sha256(data).hexdigest()

def evidence_payload(e):
    return {"evidence_id":e.evidence_id,"job_id":e.job_id,"source_id":e.source_id,"observed_at":e.observed_at,"content_sha256":e.content_sha256}

@dataclass(frozen=True)
class EvidenceAttestation:
    evidence_id:str; job_id:str; source_id:str; observed_at:int; content_sha256:str; signature:str
    def payload(self): return evidence_payload(self)

@dataclass(frozen=True)
class SignedResolution:
    resolution_id:str; job_id:str; operator_id:str; operator_key_id:str; decision:str
    issued_at:int; evidence:EvidenceAttestation; signature:str
    def payload(self):
        return {"resolution_id":self.resolution_id,"job_id":self.job_id,"operator_id":self.operator_id,
                "operator_key_id":self.operator_key_id,"decision":self.decision,"issued_at":self.issued_at,
                "evidence":{**self.evidence.payload(),"signature":self.evidence.signature}}

class Reconciler:
    def __init__(self,db:str,operator_keys:Mapping[str,tuple[str,bytes]],evidence_keys:Mapping[str,bytes],max_age:int=86400):
        self.db=db; self.operator_keys=dict(operator_keys); self.evidence_keys=dict(evidence_keys); self.max_age=max_age
        with closing(self._connect()) as c:
            c.executescript("""
            CREATE TABLE IF NOT EXISTS jobs(job_id TEXT PRIMARY KEY,state TEXT NOT NULL CHECK(state IN ('NEEDS_RECONCILIATION','SUCCEEDED','QUEUED')));
            CREATE TABLE IF NOT EXISTS resolutions(resolution_id TEXT PRIMARY KEY,job_id TEXT NOT NULL,payload_hash TEXT NOT NULL,result_state TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS events(seq INTEGER PRIMARY KEY AUTOINCREMENT,resolution_id TEXT NOT NULL,payload_hash TEXT NOT NULL,prev_hash TEXT NOT NULL,event_hash TEXT NOT NULL UNIQUE);
            CREATE TRIGGER IF NOT EXISTS events_no_update BEFORE UPDATE ON events BEGIN SELECT RAISE(ABORT,'append-only'); END;
            CREATE TRIGGER IF NOT EXISTS events_no_delete BEFORE DELETE ON events BEGIN SELECT RAISE(ABORT,'append-only'); END;
            """)
    def _connect(self):
        c=sqlite3.connect(self.db,timeout=10,isolation_level=None); c.row_factory=sqlite3.Row; return c
    def add_uncertain_job(self,job_id:str):
        if not job_id or len(job_id)>200: raise ReconciliationError("invalid job id")
        with closing(self._connect()) as c: c.execute("INSERT INTO jobs VALUES(?,'NEEDS_RECONCILIATION')",(job_id,))
    def resolve(self,r:SignedResolution,evidence_bytes:bytes,now:int|None=None)->str:
        now=int(time.time()) if now is None else now
        if not r.resolution_id or not r.job_id or r.decision not in DECISIONS: raise ReconciliationError("invalid resolution identity or decision")
        if r.job_id!=r.evidence.job_id: raise ReconciliationError("evidence job mismatch")
        e=r.evidence
        if type(e.observed_at) is not int or e.observed_at<=0 or e.observed_at>now+60: raise ReconciliationError("invalid evidence time")
        if type(r.issued_at) is not int or r.issued_at>now+60 or now-r.issued_at>self.max_age: raise ReconciliationError("expired resolution")
        actual=sha256(evidence_bytes)
        if not HEX64.fullmatch(e.content_sha256) or not hmac.compare_digest(actual,e.content_sha256): raise ReconciliationError("evidence content hash mismatch")
        source_key=self.evidence_keys.get(e.source_id)
        if source_key is None: raise ReconciliationError("untrusted evidence source")
        try: Ed25519PublicKey.from_public_bytes(source_key).verify(bytes.fromhex(e.signature),canonical(e.payload()))
        except (InvalidSignature,ValueError): raise ReconciliationError("invalid evidence attestation")
        op=self.operator_keys.get(r.operator_key_id)
        if op is None or op[0]!=r.operator_id: raise ReconciliationError("untrusted operator")
        try: Ed25519PublicKey.from_public_bytes(op[1]).verify(bytes.fromhex(r.signature),canonical(r.payload()))
        except (InvalidSignature,ValueError): raise ReconciliationError("invalid operator signature")
        payload_hash=sha256(canonical(r.payload()))
        state={"CONFIRM_APPLIED":"SUCCEEDED","CONFIRM_NOT_APPLIED_RETRY_ALLOWED":"QUEUED","KEEP_UNCERTAIN":"NEEDS_RECONCILIATION"}[r.decision]
        c=self._connect()
        try:
            c.execute("BEGIN IMMEDIATE")
            prior=c.execute("SELECT payload_hash,result_state FROM resolutions WHERE resolution_id=?",(r.resolution_id,)).fetchone()
            if prior:
                if prior['payload_hash']!=payload_hash: raise ReconciliationError("resolution replay differs")
                c.execute("COMMIT"); return prior['result_state']
            job=c.execute("SELECT state FROM jobs WHERE job_id=?",(r.job_id,)).fetchone()
            if job is None or job['state']!='NEEDS_RECONCILIATION': raise ReconciliationError("job not awaiting reconciliation")
            c.execute("UPDATE jobs SET state=? WHERE job_id=? AND state='NEEDS_RECONCILIATION'",(state,r.job_id))
            if c.execute("SELECT changes()").fetchone()[0]!=1: raise ReconciliationError("concurrent state change")
            c.execute("INSERT INTO resolutions VALUES(?,?,?,?)",(r.resolution_id,r.job_id,payload_hash,state))
            last=c.execute("SELECT event_hash FROM events ORDER BY seq DESC LIMIT 1").fetchone(); prev=last['event_hash'] if last else '0'*64
            event_hash=sha256(canonical({"resolution_id":r.resolution_id,"payload_hash":payload_hash,"prev_hash":prev}))
            c.execute("INSERT INTO events(resolution_id,payload_hash,prev_hash,event_hash) VALUES(?,?,?,?)",(r.resolution_id,payload_hash,prev,event_hash))
            c.execute("COMMIT"); return state
        except Exception:
            if c.in_transaction: c.execute("ROLLBACK")
            raise
        finally: c.close()
    def verify_ledger(self)->bool:
        with closing(self._connect()) as c: rows=c.execute("SELECT * FROM events ORDER BY seq").fetchall()
        prev='0'*64
        for x in rows:
            if x['prev_hash']!=prev: return False
            expected=sha256(canonical({"resolution_id":x['resolution_id'],"payload_hash":x['payload_hash'],"prev_hash":prev}))
            if not hmac.compare_digest(expected,x['event_hash']): return False
            prev=expected
        return True
