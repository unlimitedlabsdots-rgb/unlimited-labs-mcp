import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.continuity_check import evaluate_profile, main


def _write(path: Path, data: bytes) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return hashlib.sha256(data).hexdigest()


def _complete_profile(tmp_path: Path) -> dict:
    source = tmp_path / "cip"
    for rel in ("package.json", "app.config.ts", "app/_layout.tsx", "app/(tabs)/_layout.tsx"):
        _write(source / rel, b"source")
    baseline_hash = _write(source / "apk" / "baseline.apk", b"baseline-apk")
    pack1_hash = _write(source / "assets/knowledge/pack-001.pack", b"abc")
    pack2_hash = _write(source / "assets/knowledge/pack-002.pack", b"defg")
    manifest = {
        "packCount": 2,
        "totalBytes": 7,
        "packs": [
            {"path": "assets/knowledge/pack-001.pack", "bytes": 3, "sha256": pack1_hash},
            {"path": "assets/knowledge/pack-002.pack", "bytes": 4, "sha256": pack2_hash},
        ]
    }
    manifest_path = source / "assets/knowledge/manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    return {
        "project_id": "ELITE-TEST",
        "cip_root": str(source),
        "source_repository": "https://github.com/unlimitedlabsdots-rgb/supermascotas-next",
        "source_available": False,
        "source_required_paths": [
            "package.json", "app.config.ts", "app/_layout.tsx", "app/(tabs)/_layout.tsx"
        ],
        "baseline": {"apk": "apk/baseline.apk", "sha256": baseline_hash},
        "corpus": {
            "manifest": "assets/knowledge/manifest.json",
            "expected_pack_count": 2,
            "expected_total_bytes": 7,
        },
        "required_gates": ["security", "performance", "quality"],
        "gate_statuses": {
            "security": "verified",
            "performance": "verified",
            "quality": "verified",
        },
    }


def _all_tools(_name: str) -> str:
    return "/usr/bin/tool"


def test_continuity_gate_requires_real_source_baseline_corpus_and_gate_evidence(tmp_path):
    profile = _complete_profile(tmp_path)
    result = evaluate_profile(profile, tmp_path, which=_all_tools)
    assert result["declared_source_available"] is False
    assert result["source_repository_reference"] == profile["source_repository"]
    assert result["source_repository_checked_by_this_runner"] is False
    assert result["source_available"] is True
    assert result["baseline_verified"] is True
    assert result["corpus"]["verified"] is True
    assert result["release_gate"] == "ready"
    assert result["truth_status"] == "probado"


def test_declared_source_true_does_not_override_missing_source_directory(tmp_path):
    profile = _complete_profile(tmp_path)
    profile["cip_root"] = str(tmp_path / "missing-source")
    profile["source_available"] = True
    result = evaluate_profile(profile, tmp_path, which=_all_tools)
    assert result["source_available"] is False
    assert result["release_gate"] == "blocked_without_source"
    assert result["truth_status"] == "detectado"


def test_baseline_hash_mismatch_blocks_release(tmp_path):
    profile = _complete_profile(tmp_path)
    (Path(profile["cip_root"]) / "apk" / "baseline.apk").write_bytes(b"tampered")
    result = evaluate_profile(profile, tmp_path, which=_all_tools)
    assert result["baseline_verified"] is False
    assert result["release_gate"] == "blocked_without_baseline"


def test_corpus_hash_mismatch_blocks_release(tmp_path):
    profile = _complete_profile(tmp_path)
    (Path(profile["cip_root"]) / "assets/knowledge/pack-001.pack").write_bytes(b"tampered")
    result = evaluate_profile(profile, tmp_path, which=_all_tools)
    assert result["corpus"]["verified"] is False
    assert result["release_gate"] == "blocked_without_corpus"


def test_corpus_path_traversal_is_rejected(tmp_path):
    profile = _complete_profile(tmp_path)
    manifest_path = Path(profile["cip_root"]) / "assets/knowledge/manifest.json"
    manifest_path.write_text(json.dumps({
        "packs": [{"path": "../outside.pack", "bytes": 1, "sha256": "0" * 64},
                  {"path": "assets/knowledge/pack-002.pack", "bytes": 4, "sha256": "0" * 64}]
    }), encoding="utf-8")
    result = evaluate_profile(profile, tmp_path, which=_all_tools)
    assert result["corpus"]["verified"] is False
    assert any("unsafe_pack_path" in item for item in result["corpus"]["errors"])


def test_manifest_root_must_be_an_object(tmp_path):
    profile = _complete_profile(tmp_path)
    manifest_path = Path(profile["cip_root"]) / "assets/knowledge/manifest.json"
    manifest_path.write_text("[]", encoding="utf-8")
    result = evaluate_profile(profile, tmp_path, which=_all_tools)
    assert result["corpus"]["verified"] is False
    assert result["corpus"]["error"] == "manifest_root_not_object"


def test_duplicate_pack_paths_are_rejected_even_if_totals_match(tmp_path):
    profile = _complete_profile(tmp_path)
    profile["corpus"]["expected_total_bytes"] = 6
    manifest_path = Path(profile["cip_root"]) / "assets/knowledge/manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    first = manifest["packs"][0]
    manifest["packs"] = [first, dict(first)]
    manifest["packCount"] = 2
    manifest["totalBytes"] = 6
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    result = evaluate_profile(profile, tmp_path, which=_all_tools)
    assert result["corpus"]["verified"] is False
    assert any("duplicate_pack_path" in item for item in result["corpus"]["errors"])


def test_manifest_declared_totals_must_match_profile(tmp_path):
    profile = _complete_profile(tmp_path)
    manifest_path = Path(profile["cip_root"]) / "assets/knowledge/manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["packCount"] = 1
    manifest["totalBytes"] = 6
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    result = evaluate_profile(profile, tmp_path, which=_all_tools)
    assert result["corpus"]["verified"] is False
    assert "manifest_pack_count_mismatch" in result["corpus"]["errors"]
    assert "manifest_total_bytes_mismatch" in result["corpus"]["errors"]


def test_missing_required_gate_evidence_is_not_reported_as_proven(tmp_path):
    profile = _complete_profile(tmp_path)
    profile["gate_statuses"]["quality"] = "not_run"
    result = evaluate_profile(profile, tmp_path, which=_all_tools)
    assert result["release_gate"] == "requires_full_gates"
    assert result["truth_status"] == "detectado"


def test_missing_tool_is_reported_as_blocker(tmp_path):
    profile = _complete_profile(tmp_path)
    result = evaluate_profile(profile, tmp_path, which=lambda name: None if name == "ffprobe" else "/usr/bin/tool")
    assert result["release_gate"] == "blocked_missing_tools"
    assert result["tools"]["ffprobe"] is False


def test_cli_default_records_blocked_gate_without_failing_ci(tmp_path):
    profile = _complete_profile(tmp_path)
    profile["cip_root"] = str(tmp_path / "missing-source")
    profile_path = tmp_path / "profile.json"
    profile_path.write_text(json.dumps(profile), encoding="utf-8")
    assert main(["--profile", str(profile_path)]) == 0
    assert main(["--profile", str(profile_path), "--strict-release"]) == 1



def test_permission_denied_source_files_are_reported_as_missing_not_crashing(tmp_path, monkeypatch):
    profile = _complete_profile(tmp_path)

    def deny(_self):
        raise PermissionError("test permission boundary")

    monkeypatch.setattr(Path, "is_file", deny)
    result = evaluate_profile(profile, tmp_path, which=_all_tools)
    assert result["source_available"] is False
    assert result["release_gate"] == "blocked_without_source"
    assert result["truth_status"] == "detectado"
