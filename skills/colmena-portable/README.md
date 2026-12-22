# COLMENA portable reference

This isolated branch contains the portable operating skill and two generations of a local SQLite reference. It is not a production-ready distributed coordinator.

- SKILL.md: identity, mission, handoff, safety and coordination contract.
- colmena_ledger.py / test_colmena_ledger.py: v0.1 baseline.
- colmena-portable-sqlite-v0.2.zip: historical baseline.
- colmena-portable-sqlite-v0.2.1.zip: HMAC receipt, outbox, lease and ACK prototype.
- colmena-portable-sqlite-v0.2.2.zip: current countermodel with post-expiry receipt reconciliation and immutable receipt/outbox records.

## Current package

[Download v0.2.2 ZIP](https://github.com/unlimitedlabsdots-rgb/unlimited-labs-mcp/blob/colmena/portable-skill-v0.1/skills/colmena-portable/colmena-portable-sqlite-v0.2.2.zip)

SHA-256: `2d9e506d99a397fbbaf604e8206096d439e756736ae906ab7f6523f0eb834ae5`

The v0.2.2 package contains a standard-library SQLite ledger and 29 synthetic tests covering tenant scope, owner checks, expiring leases, renewal, fencing, receipt HMAC, idempotent retry, receipt+outbox atomicity, ACK/revocation, immutable records, hash-chain integrity, process death after COMMIT, and 8-process concurrency.

## Test

```bash
python -m pip install pytest
python -m pytest -q test_colmena_ledger_v2.py
```

## Boundaries

The host must authenticate principals and authorize provision/revoke/read operations. HMAC keys must be supplied by a secure host secret manager and must never be embedded in the archive or committed. The outbox is recorded atomically but has no external dispatcher; exactly-once external side effects are not claimed. SQLite tests use one host and do not prove a distributed lock service. The 8-process test is smaller than the 32-process evidence already recorded in RUN-113. The event hash chain detects edits but is not a digital signature or rollback-proof anchor. The simulated pre-commit crash is an explicit rollback hook; the process-exit test covers death after COMMIT and before acknowledgement.
