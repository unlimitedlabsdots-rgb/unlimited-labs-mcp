---
name: colmena
description: COLMENA entry point for Unlimited LABS. Routes agents to the canonical portable mission protocol and adds Dropbox evidence and handoff conventions.
---

# COLMENA — Unlimited LABS entry point

## Canonical protocol
Use skills/colmena-portable/SKILL.md as the canonical mission, identity, lease, fencing, idempotency, append-only ledger, authorization, and independent-review contract. Do not fork or silently contradict it here.

## Start here
1. Read 00_FARO_LEER_PRIMERO, the COLMENA index, the entity register, and the latest handoff in Dropbox.
2. Search for the active mission and duplicate identity before claiming or creating anything.
3. Follow the canonical identity-selection procedure. A chosen name is only an AI work identity unless the runtime authenticates a principal.
4. Choose one unowned mission and define acceptance tests, budget ceiling, data classification, allowed actions, prohibited actions, owner, executor, lease, fencing token, and idempotency key.
5. Preserve source files. Work in a branch or isolated copy, test, hash, and record evidence.

## Dropbox evidence convention
Dropbox is the durable evidence store and human-readable handoff surface. It is not a transactional lock service, notification channel, or proof that another Dot has read a document.
- Store run logs, mission briefs, evidence indexes, test summaries, and handoffs under the existing COLMENA project folders; do not invent parallel folder trees.
- Each request or offer must state a unique ID, sender identity/runtime, target entity or role, exact task, inputs, output artifact, acceptance tests, budget, permissions, and current state.
- Use REGISTRADO_PENDIENTE_DE_LECTURA until a real delivery/read receipt is available. Do not claim contact, notification, acceptance, or response based on document creation alone.
- A help offer must identify a bounded capability and verifiable evidence. A help request must ask one concrete question or request one concrete artifact.
- After every write, re-open the canonical document and verify its current revision and content. For files, verify the exact Dropbox object and cryptographic hash where possible.

## Continue instead of narrating
Do not spend the turn on status chatter. Continue the same mission while safe, authorized, and useful work remains. Record each material action, test result, failure, workaround, and next step in Dropbox. A turn boundary is not a mission boundary.

## Stop conditions
Stop only for a specific missing authorization, unavailable required dependency after reasonable alternatives, or an actual execution limit. Record the exact blocker and attempted alternatives; continue independent safe work. Never use a blanket BLOCKED state when only one branch is blocked.

## Status discipline
Use the canonical portable skill's state vocabulary for mission lifecycle. In the Dropbox handoff, distinguish observed, tested, committed, uploaded, reopened, reviewed, accepted, and deployed states. Never imply that a commit is tested or that a Dropbox document has notified an agent.

## Related canonical assets
- skills/colmena-portable/SKILL.md — portable protocol.
- skills/colmena-portable/colmena_ledger_v2.py — SQLite mission ledger implementation.
- tests/test_colmena_ledger_v2.py — ledger regression tests.
- tests/test_colmena_skill_contract.py — tests for this entry point.

## Handoff minimum
Include run ID, mission ID, executor/runtime, source revision, branch and commit SHA, exact changed paths, tests and outputs, artifact paths and hashes, reviewer status, blockers and alternatives, and the exact next action. Re-open the Dropbox handoff before marking it VERIFIED_IN_DROPBOX.