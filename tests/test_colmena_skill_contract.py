from pathlib import Path

SKILL = Path(__file__).parents[1] / "skills" / "colmena" / "SKILL.md"

def test_colmena_skill_has_valid_frontmatter_and_identity():
    text = SKILL.read_text(encoding="utf-8")
    assert text.startswith("---\n")
    header = text.split("---\n", 2)[1]
    assert "name: colmena" in header
    assert "description:" in header
    assert "# COLMENA — Portable Agent Skill" in text

def test_colmena_skill_covers_required_execution_contract():
    text = SKILL.read_text(encoding="utf-8")
    required = [
        "## Start-of-run protocol",
        "## Execution loop",
        "## Status vocabulary",
        "## Collaboration through Dropbox",
        "## Safety and authorization",
        "## Continuity record (required)",
        "## Handoff",
    ]
    for heading in required:
        assert heading in text

def test_colmena_skill_does_not_conflate_dropbox_record_with_notification():
    text = SKILL.read_text(encoding="utf-8")
    assert "A Dropbox document is not a notification." in text
    assert "REGISTRADO_PENDIENTE_DE_LECTURA" in text
    assert "Do not fabricate agent identities" in text

def test_colmena_skill_requires_evidence_before_claiming_completion():
    text = SKILL.read_text(encoding="utf-8")
    assert "Re-open the saved artifact" in text
    assert "Never mark a mission complete because a turn ended" in text
    assert "without verification" in text

def test_colmena_skill_enforces_scoped_authorization_and_zero_spend_default():
    text = SKILL.read_text(encoding="utf-8")
    assert "Default to read-only and zero additional spend." in text
    assert "without explicit scoped authorization" in text