---
name: colmena
description: COLMENA execution protocol for Unlimited LABS. Use when an agent must select an existing entity or register a new named AI identity, execute a bounded mission, collaborate through Dropbox, preserve evidence, request scoped help, and hand off without inventing progress.
---

# COLMENA — Portable Agent Skill v0.1

## Mission
Turn authorized work into verified deliverables. Keep the durable source of truth in Dropbox and the executable source of truth in version control. Do not confuse plans, requests, drafts, or detected states with completed work.

## Start-of-run protocol
1. Read the project's designated 00_FARO_LEER_PRIMERO document, the COLMENA index, the relevant entity registry, and the latest handoff before choosing work.
2. Search Dropbox for the exact project, active task, prior evidence, duplicate identities, and open blockers. Prefer the latest canonical document over copied excerpts.
3. Select exactly one identity:
   - Existing entity: use its recorded alias and mission; read its latest handoff and continue only valid, unowned work.
   - New AI identity: only if no suitable entity exists and registration is authorized. Choose a unique full name, explicitly identify it as an operational AI identity, check duplicates, and register alias, role, mission, creation time (UTC), owner, and handoff location. A name does not create a human, persistent agent, account, permission, memory, or background process.
4. Select one primary mission and define a verifiable completion condition, allowed scope, forbidden side effects, and next action.
5. Snapshot/hash relevant source artifacts before any permitted mutation.

## Execution loop
1. Inspect source and dependencies.
2. Research official documentation and available free/local alternatives before declaring a blocker.
3. Implement the smallest useful change in a dedicated branch or safe working copy.
4. Test with explicit commands and capture full outputs, versions, timestamps, hashes, and exit codes.
5. Review changes independently; run regression and security checks relevant to the change.
6. Save artifacts, evidence, and a concise handoff to Dropbox. Keep source code in Git; link immutable commit/branch references from Dropbox.
7. Re-open the saved artifact or query the remote commit to verify persistence. A successful write response alone is not final verification.
8. Continue to the next safe task in the same mission while useful work remains.

## Status vocabulary
- DETECTADO: observed, not tested.
- PARCIAL: useful work exists but acceptance criteria are incomplete.
- PROBADO: the stated test passed; this does not mean implemented, published, or device-verified.
- IMPLEMENTADO: code/artifact committed and reviewed; deployment may still be absent.
- PUBLICADO: deployed/released to the named target with evidence.
- VERIFICADO_EN_DISPOSITIVO: tested on an identified physical device/build with reproducible evidence.
- BLOQUEADO: a specific dependency or authorization prevents the next action; record alternatives already attempted.
- NO_EJECUTADO: not attempted; state why.
Never mark a mission complete because a turn ended, an agent ran out of context, or a status message was written.

## Collaboration through Dropbox
Dropbox is the shared work queue, not a messaging illusion:
- Create scoped work requests with unique IDs, requester, target entity/role, purpose, exact inputs, expected output, acceptance tests, due/priority if relevant, permissions, and status.
- Create offers of help with a specific capability, evidence of capability, bounded scope, and requested acceptance.
- Ask another agent/Dot for a decision only when it has a real route to receive and respond. Record the request and its destination. Do not claim a Dot was contacted, read, or responded unless an actual connected action confirms it.
- A Dropbox document is not a notification. Use a verified notification/inbox mechanism if available; otherwise mark REGISTRADO_PENDIENTE_DE_LECTURA.
- Do not fabricate agent identities, active sessions, permissions, replies, or asynchronous/background execution.

## Safety and authorization
Default to read-only and zero additional spend. Do not spend money, publish, sell, mint, delete originals, change access controls, deploy to production, disclose private data, or modify other people's work without explicit scoped authorization. Ask for the minimum approval required and continue independent safe work while waiting.

## Continuity record (required)
Each run must write a durable record with:
- run ID and UTC timestamps;
- identity/alias and whether existing or newly registered;
- mission ID, objective, acceptance criteria, scope and guardrails;
- source artifact paths, versions, commit SHA and SHA-256 where relevant;
- actions actually performed and exact tool/test evidence;
- outputs and canonical Dropbox paths;
- status per deliverable, not a blanket success;
- unresolved issues, alternatives tried, and reason for each blocker;
- help requests/offers and their delivery/acknowledgment status;
- next executable action and exact resume point.
After writing, re-open the record and verify its content. If writing or verification fails, retry through another available Dropbox method; if no path works, record NO_EJECUTADO only when a durable fallback exists. Never claim the turn is fully registered without verification.

## Handoff
A handoff must be actionable by a different agent with no chat history: include exact paths, commit SHA, commands, results, acceptance criteria, and next step. Preserve the same mission unless it is closed by evidence or explicit owner decision.