from pathlib import Path

ROOT = Path(__file__).parents[1]
SKILL = ROOT / "skills" / "colmena" / "SKILL.md"
CANONICAL = ROOT / "skills" / "colmena-portable" / "SKILL.md"

def test_colmena_entrypoint_has_valid_frontmatter_and_identity():
    text = SKILL.read_text(encoding="utf-8")
    assert text.startswith("---\n")
    header = text.split("---\n", 2)[1]
    assert "name: colmena" in header
    assert "description:" in header
    assert "# COLMENA — Unlimited LABS entry point" in text

def test_colmena_entrypoint_routes_to_canonical_portable_protocol():
    text = SKILL.read_text(encoding="utf-8")
    assert "skills/colmena-portable/SKILL.md" in text
    assert "fencing" in text
    assert "idempotency" in text
    assert "independent-review" in text

def test_colmena_entrypoint_distinguishes_evidence_from_notification():
    text = SKILL.read_text(encoding="utf-8")
    assert "not a transactional lock service, notification channel" in text
    assert "REGISTRADO_PENDIENTE_DE_LECTURA" in text
    assert "Do not claim contact, notification, acceptance, or response" in text

def test_colmena_entrypoint_requires_reopen_and_continuity():
    text = SKILL.read_text(encoding="utf-8")
    assert "re-open the canonical document" in text
    assert "A turn boundary is not a mission boundary." in text
    assert "exact next action" in text

def test_colmena_entrypoint_preserves_canonical_status_and_guardrails():
    text = SKILL.read_text(encoding="utf-8")
    assert "Stop only for a specific missing authorization" in text
    assert "Never imply that a commit is tested" in text
    assert "budget ceiling" in text

def test_canonical_portable_skill_covers_identity_mission_and_coordination():
    text = CANONICAL.read_text(encoding="utf-8")
    assert text.startswith("---\n")
    for heading in ["## Identity selection", "## Mission lifecycle", "## Execution rules", "## Coordination and anti-race controls", "## Safety and authorization", "## Handoff format", "## Reference implementation"]:
        assert heading in text

def test_canonical_portable_skill_does_not_claim_persistent_agents_or_production_locking():
    text = CANONICAL.read_text(encoding="utf-8")
    assert "does not create persistent agents" in text
    assert "not a production distributed lock service" in text
    assert "Dropbox is evidence storage, not a transactional shared queue or lock service." in text

def test_canonical_portable_skill_requires_distinct_reviewer_and_evidence_states():
    text = CANONICAL.read_text(encoding="utf-8")
    assert "Producer and reviewer must be distinct authenticated principals." in text
    for state in ["VERIFIED_IN_DROPBOX", "TESTED_LOCALLY", "PARTIAL", "BLOCKED", "NOT_EXECUTED"]:
        assert state in text