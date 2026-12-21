"""COLMENA Transparency Ledger Ω: deterministic, offline-verifiable evidence log.

Reference implementation only. HMAC is a shared-secret MAC, not a public-key
signature or identity provider. The file backend is single-writer/local; it is
not a distributed consensus protocol and does not guarantee exactly-once effects.
"""
from __future__ import annotations
import hashlib, hmac, json, os, tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

def canonical_bytes(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")

def sha(data: bytes) -> bytes:
    return hashlib.sha256(data).digest()

def leaf_hash(value: Any) -> bytes:
    return sha(b"\x00" + canonical_bytes(value))

def node_hash(left: bytes, right: bytes) -> bytes:
    return sha(b"\x01" + left + right)

def _split(n: int) -> int:
    if n < 2: raise ValueError("n must be >= 2")
    return 1 << ((n - 1).bit_length() - 1)

def merkle_root(leaves: list[bytes]) -> bytes:
    if not leaves: return sha(b"")
    if len(leaves) == 1: return leaves[0]
    k = _split(len(leaves))
    return node_hash(merkle_root(leaves[:k]), merkle_root(leaves[k:]))

def inclusion_proof(leaves: list[bytes], index: int) -> list[tuple[str, str]]:
    if index < 0 or index >= len(leaves): raise IndexError(index)
    if len(leaves) == 1: return []
    k = _split(len(leaves))
    if index < k:
        return inclusion_proof(leaves[:k], index) + [("R", merkle_root(leaves[k:]).hex())]
    return inclusion_proof(leaves[k:], index-k) + [("L", merkle_root(leaves[:k]).hex())]

def verify_inclusion(leaf: bytes, index: int, size: int,
                     proof: list[tuple[str, str]], root: bytes) -> bool:
    if size < 1 or index < 0 or index >= size: return False
    value = leaf
    # Proof is bottom-up; recursively reconstruct shape from (index,size).
    def walk(i: int, n: int, p: list[tuple[str, str]], offset: int = 0):
        if n == 1: return value, offset
        k = _split(n)
        if i < k:
            child, offset = walk(i, k, p, offset)
            if offset >= len(p) or p[offset][0] != "R": raise ValueError
            return node_hash(child, bytes.fromhex(p[offset][1])), offset+1
        child, offset = walk(i-k, n-k, p, offset)
        if offset >= len(p) or p[offset][0] != "L": raise ValueError
        return node_hash(bytes.fromhex(p[offset][1]), child), offset+1
    try:
        calculated, used = walk(index, size, proof)
        return used == len(proof) and hmac.compare_digest(calculated, root)
    except (ValueError, IndexError):
        return False

def event_chain(events: list[dict]) -> list[bytes]:
    previous = bytes(32)
    result = []
    for expected_seq, event in enumerate(events, 1):
        if event.get("seq") != expected_seq: raise ValueError("sequence gap/reorder")
        body = {k:v for k,v in event.items() if k not in {"event_hash","previous_hash"}}
        if event.get("previous_hash") != previous.hex(): raise ValueError("previous hash mismatch")
        current = sha(b"\x02" + previous + leaf_hash(body))
        if event.get("event_hash") != current.hex(): raise ValueError("event hash mismatch")
        result.append(leaf_hash(event))
        previous = current
    return result

@dataclass(frozen=True)
class Checkpoint:
    size: int
    root: str
    previous_checkpoint_hash: str
    key_id: str
    mac: str

    def unsigned(self) -> dict:
        return {"size":self.size,"root":self.root,
                "previous_checkpoint_hash":self.previous_checkpoint_hash,
                "key_id":self.key_id}

    def digest(self) -> str:
        return sha(canonical_bytes({**self.unsigned(),"mac":self.mac})).hex()

def make_checkpoint(events: list[dict], key: bytes, key_id: str,
                    previous: Checkpoint | None = None) -> Checkpoint:
    leaves = event_chain(events)
    fields = {"size":len(events),"root":merkle_root(leaves).hex(),
              "previous_checkpoint_hash":previous.digest() if previous else "",
              "key_id":key_id}
    mac = hmac.new(key, canonical_bytes(fields), hashlib.sha256).hexdigest()
    return Checkpoint(**fields, mac=mac)

def verify_checkpoint(events: list[dict], cp: Checkpoint, keys: dict[str,bytes]) -> bool:
    key = keys.get(cp.key_id)
    if key is None: return False
    try:
        leaves = event_chain(events)
    except (ValueError, TypeError):
        return False
    if len(events) != cp.size or merkle_root(leaves).hex() != cp.root: return False
    expected = hmac.new(key, canonical_bytes(cp.unsigned()), hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, cp.mac)

def verify_extension(old_events: list[dict], new_events: list[dict]) -> bool:
    """Offline consistency check: new log must retain old event prefix byte-for-byte."""
    return len(new_events) >= len(old_events) and new_events[:len(old_events)] == old_events

class FileLedger:
    """Single-writer JSONL reference log. Protect the file with OS-level ACL/locking."""
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists(): self.path.write_bytes(b"")

    def read(self) -> list[dict]:
        raw = self.path.read_bytes()
        if not raw: return []
        rows = [json.loads(line) for line in raw.splitlines()]
        event_chain(rows)
        return rows

    def append(self, payload: dict) -> dict:
        events = self.read()
        body = {"seq":len(events)+1,"payload":payload}
        previous = bytes.fromhex(events[-1]["event_hash"]) if events else bytes(32)
        record = {"seq":body["seq"],"payload":payload,"previous_hash":previous.hex(),
                  "event_hash":sha(b"\x02"+previous+leaf_hash(body)).hex()}
        encoded = canonical_bytes(record)+b"\n"
        with self.path.open("ab") as stream:
            stream.write(encoded); stream.flush(); os.fsync(stream.fileno())
        return record
