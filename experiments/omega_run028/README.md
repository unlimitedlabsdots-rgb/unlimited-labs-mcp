# OMEGA RUN-028 — Ed25519 operator and provider evidence reference

A separate prototype that upgrades RUN-027's shared-secret HMAC demonstration to Ed25519 public-key verification for both the operator's decision and the evidence provider's attestation.

The resolver verifies the actual evidence bytes against the signed SHA-256 digest, checks that the provider key is trusted, verifies the operator signature over the decision plus evidence attestation, and commits state + hash-chained event in one SQLite transaction. KEEP_UNCERTAIN can be followed by a later resolution; a terminal transition cannot be repeated. Retry is possible only through an explicitly signed CONFIRM_NOT_APPLIED_RETRY_ALLOWED decision.

Private keys are generated only inside tests. Production private keys must remain outside the process (KMS/HSM or equivalent); trusted public keys require controlled provisioning/rotation. A trusted source signature authenticates a statement from that source but does not prove that the source's claim is factually correct. SQLite triggers/hash-chain are tamper-evident, not tamper-proof against a privileged DB owner. No real provider, KMS, SSO, distributed exactly-once, or production deployment is included.

Run: python -m unittest discover -s tests -v (requires cryptography).
