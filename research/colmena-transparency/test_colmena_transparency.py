import tempfile, unittest
from pathlib import Path
from colmena_transparency import (FileLedger, leaf_hash, merkle_root, inclusion_proof,
    verify_inclusion, make_checkpoint, verify_checkpoint, verify_extension, event_chain)

class TransparencyTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.path=Path(self.tmp.name)/"events.jsonl"
        self.ledger=FileLedger(self.path)
        self.key=b"test-only-secret-key"
        self.keys={"k1":self.key}
        for i in range(7): self.ledger.append({"mission":f"M{i}","status":"VERIFIED","seqdata":i})
        self.events=self.ledger.read()
    def tearDown(self): self.tmp.cleanup()
    def test_append_and_chain(self): self.assertEqual(len(event_chain(self.events)),7)
    def test_merkle_inclusion_all_leaves(self):
        leaves=event_chain(self.events); root=merkle_root(leaves)
        for i,leaf in enumerate(leaves):
            self.assertTrue(verify_inclusion(leaf,i,len(leaves),inclusion_proof(leaves,i),root))
    def test_wrong_leaf_rejected(self):
        leaves=event_chain(self.events); root=merkle_root(leaves)
        self.assertFalse(verify_inclusion(leaf_hash({"bad":1}),0,len(leaves),inclusion_proof(leaves,0),root))
    def test_wrong_index_rejected(self):
        leaves=event_chain(self.events); root=merkle_root(leaves)
        self.assertFalse(verify_inclusion(leaves[0],1,len(leaves),inclusion_proof(leaves,0),root))
    def test_tampered_payload_rejected(self):
        altered=[dict(x) for x in self.events]; altered[2]["payload"]={"x":"tampered"}
        with self.assertRaises(ValueError): event_chain(altered)
    def test_reordered_events_rejected(self):
        altered=list(self.events); altered[0],altered[1]=altered[1],altered[0]
        with self.assertRaises(ValueError): event_chain(altered)
    def test_truncated_checkpoint_rejected(self):
        cp=make_checkpoint(self.events,self.key,"k1")
        self.assertFalse(verify_checkpoint(self.events[:-1],cp,self.keys))
    def test_checkpoint_mac_rejects_tamper(self):
        cp=make_checkpoint(self.events,self.key,"k1")
        from dataclasses import replace
        self.assertFalse(verify_checkpoint(self.events,replace(cp,root="00"*32),self.keys))
    def test_unknown_key_rejected(self):
        cp=make_checkpoint(self.events,self.key,"k1")
        self.assertFalse(verify_checkpoint(self.events,cp,{}))
    def test_checkpoint_key_rotation_chain(self):
        cp1=make_checkpoint(self.events[:3],self.key,"k1")
        cp2=make_checkpoint(self.events,self.key,"k1",cp1)
        self.assertEqual(cp2.previous_checkpoint_hash,cp1.digest())
        self.assertTrue(verify_checkpoint(self.events,cp2,self.keys))
    def test_prefix_extension(self):
        before=self.events[:3]
        self.assertTrue(verify_extension(before,self.events))
    def test_rewrite_prefix_detected(self):
        changed=[dict(x) for x in self.events]
        changed[0]=dict(changed[0]); changed[0]["payload"]={"rewritten":True}
        self.assertFalse(verify_extension(self.events[:3],changed))
    def test_empty_tree_root_defined(self): self.assertEqual(merkle_root([]).hex(),__import__("hashlib").sha256(b"").hexdigest())
    def test_single_leaf_proof(self):
        leaf=leaf_hash({"a":1}); self.assertTrue(verify_inclusion(leaf,0,1,[],leaf))
    def test_bad_sequence_rejected(self):
        changed=[dict(x) for x in self.events]; changed[0]["seq"]=4
        with self.assertRaises(ValueError): event_chain(changed)
    def test_file_append_survives_reopen(self):
        reopened=FileLedger(self.path); self.assertEqual(len(reopened.read()),7)

if __name__=="__main__": unittest.main()
