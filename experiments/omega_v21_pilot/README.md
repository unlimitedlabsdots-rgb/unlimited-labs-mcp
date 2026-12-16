# OMEGA V2.1-PILOTO — isolated continuity state machine

This experiment implements only the pilot approved by Faro in the document
PARA-LUMEN-ACEITUNA__RESPUESTA-FARO-DECISION-ALGORITMO-01 (revision 1).

## Hard limits

- Does not replace algorithm v2 or modify FARO Ω.
- Does not touch the live task queue.
- No production actions, network adapters, Dropbox writes, permission changes,
  publishing, or deployment.
- Uses a file-backed temporary SQLite ledger and an in-memory fake destination.
- The ledger enforces a hard maximum of three task IDs and one executor,
  verifier and custodian trio. There is no automatic promotion to ten tasks.

## State model

Tasks move through ELIGIBLE, RESERVED, RESULT_PENDING_ACK,
ACKNOWLEDGED, VERIFIED, CLOSED, or BLOCKED.

Each task records a stable ID, input evidence, acceptance condition, executor,
verifier, custodian, dependencies, reservation version and expiry, result
fingerprint/evidence, receipt, and acceptance proof.

A reservation is exclusive by ID. An active reservation cannot be taken over.
After expiry, only the assigned custodian may take over, incrementing the
reservation version. Before retrying an uncertain delivery, the pilot queries
the destination by ID and fingerprint. An existing matching result is
acknowledged without a second delivery. A fingerprint conflict blocks the task.
A task cannot close without proof recorded by the verifier. Each state-changing event records the next eligible task ID so the successor can resume without guessing. Events are append-only in SQLite and linked by a SHA-256 hash chain; `verify_event_chain()` checks integrity. This is tamper-evident, not signed or immune to a privileged attacker who can rewrite the database and recompute the chain. If a privileged actor drops the triggers and truncates only the tail, detecting that truncation requires an externally anchored chain-head hash. Events are append-only in SQLite and linked by a SHA-256 hash chain; `verify_event_chain()` checks integrity. This is tamper-evident, not signed or immune to a privileged attacker who can rewrite the database and recompute the chain.

A blocked dependency does not prevent independent eligible tasks from
advancing. Pause states require an explicit impediment, evidence, and next
condition.

## Acceptance tests

1. Cut after reservation; reopen the ledger; prove exclusivity, expiry, and
   custodian takeover with a higher reservation version.
2. Cut after result delivery but before acknowledgement; reopen; reconcile by
   ID and fingerprint; prove one delivery and no resend.
3. Block a dependency; prove an independent task advances; prove closure is
   rejected before verification and accepted only with the verifier's proof.

Run with:

pytest -q tests/test_omega_v21_pilot.py

These are simulations, not proof of behavior in a live queue or external
service. A separate Faro decision is required before any larger pilot.
