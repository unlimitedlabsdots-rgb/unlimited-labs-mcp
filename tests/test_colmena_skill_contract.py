from pathlib import Path

SKILL = Path(__file__).parents[1] / "skills" / "colmena" / "SKILL.md"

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