# OMEGA RUN-030 — Persistent receiver crash-window simulation

A local, separate SQLite receiver demonstrates idempotency keys and monotonic fencing. A child process commits a simulated external effect, then exits before the dispatcher receives an ACK. The dispatcher remains RUNNING, recovery moves it to NEEDS_RECONCILIATION, and replay with the same idempotency key returns the original receipt without creating a second effect.

Additional tests reject a stale fencing token and reject reuse of an idempotency key with a different payload. This is a local receiver simulation, not a real provider integration, and does not prove a remote vendor implements the same contract. No production changes.

Run: `python -m unittest discover -s tests -v`.