# OMEGA RUN-029 — Spawn concurrency and crash rollback reference

Adds two independent-process tests to the Ed25519 prototype inherited from RUN-028: conflicting signed resolutions from two `spawn` workers must commit exactly once; a process that exits after an uncommitted SQLite update must leave the job and event ledger unchanged.

This validates local SQLite process concurrency and rollback only. It does not simulate a provider-side effect followed by process death and does not establish distributed exactly-once. Run the tests from this repository with `PYTHONPATH=experiments/omega_run028 python -m unittest discover -s experiments/omega_run029/tests -v`.