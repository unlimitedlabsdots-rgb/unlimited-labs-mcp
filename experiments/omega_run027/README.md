# OMEGA RUN-027 — Signed reconciliation reference

A fail-closed, stdlib-only SQLite reference for manually reconciling jobs in NEEDS_RECONCILIATION.

- Requires trusted operator/key mapping, explicit decision, evidence reference + SHA-256, observation timestamp, issued timestamp, and HMAC-SHA256 signature over canonical JSON.
- Decisions: CONFIRM_APPLIED → SUCCEEDED; CONFIRM_NOT_APPLIED_RETRY_ALLOWED → QUEUED (explicit signed human authorization); KEEP_UNCERTAIN → remains NEEDS_RECONCILIATION.
- No automatic retry or state transition occurs without a valid signed resolution.
- Resolution ID is idempotent for identical payloads and rejected for a different payload. One resolution per job.
- Resolution record and hash-chained event are committed atomically. Event updates/deletes are blocked by SQLite triggers.

## Security limitations
HMAC is a shared-secret MAC, not a public-key signature or a legal identity proof. Secrets must be provisioned outside this code and kept in a KMS/secret store. The SQLite append-only trigger and hash chain are tamper-evident only against ordinary application paths, not a privileged database owner who can rewrite the DB/schema and recompute hashes. This is a local reference prototype, not distributed exactly-once, not an external provider connector, and not production-approved.

## Tests
Run from this directory: python -m unittest discover -s tests -v
