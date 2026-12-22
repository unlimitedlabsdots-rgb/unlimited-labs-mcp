# COLMENA portable reference 0.1.0

A small, dependency-free SQLite reference ledger and portable operating skill.

- skills/colmena-portable/SKILL.md: agent operating contract, identity, handoff, safety, and coordination rules.
- skills/colmena-portable/colmena_ledger.py: transactional local reference implementation.
- tests/test_colmena_ledger.py: synthetic tests for leases, fencing, revocation, review separation, hashes, and event history.

## Scope
This is an isolated prototype, not a production-ready distributed coordinator. It does not authenticate principals or integrate with Dropbox, ChatGPT, Dots, Manus, or other runtimes. The host must provide authentication, authorization, tenant isolation, signatures, backup/restore, and external-effect idempotency.

## Test
python -m pip install pytest
python -m pytest -q
