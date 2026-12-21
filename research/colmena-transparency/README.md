# COLMENA Transparency Ledger Ω — reference prototype

Version 0.1.0 · research branch · synthetic data only · no production deployment.

## Scope
A deterministic append-only JSONL event chain, Merkle inclusion proofs, checkpoint authentication using HMAC-SHA256, checkpoint chaining and offline prefix comparison. Standard library implementation; tests run with pytest.

## Run
```bash
python -m pip install pytest
python -m pytest -q research/colmena-transparency
```

## Security boundaries
- HMAC is symmetric: any verifier holding the key can also forge checkpoints. This is not non-repudiation or a public-key signature.
- Key storage/rotation/KMS is not implemented. `key_id` is a label, not a key-management system.
- FileLedger is single-writer and local. No distributed consensus, cross-host locking, atomic multi-host append, or Dropbox transaction is provided.
- A hash chain/Merkle root detects modification only when a trusted checkpoint is retained independently. A privileged actor who can rewrite the log and checkpoint key may rewrite history.
- The event log proves recorded claims, not that a real-world external effect happened.
- Prefix comparison verifies a supplied old prefix; this is not a succinct RFC6962 consistency proof.
- Use only synthetic records. Do not store credentials, personal data or raw tool output.

## Evidence vocabulary
Tests are synthetic/local. A green test suite does not establish production readiness or real multi-runtime operation.
