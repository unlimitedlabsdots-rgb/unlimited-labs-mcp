#!/usr/bin/env python3
"""Evaluate ELITE continuity gates from filesystem evidence, not declarations."""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from pathlib import Path


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _resolve_profile_path(value: str, root: Path, source_root: Path) -> Path:
    path = Path(value).expanduser()
    if path.is_absolute():
        return path
    candidates = (root / path, source_root / path)
    return next((candidate for candidate in candidates if candidate.exists()), candidates[0])


def _verify_corpus(source_root: Path, config: dict) -> dict:
    manifest_rel = config.get("manifest")
    if not manifest_rel:
        return {"verified": False, "error": "manifest_path_not_configured"}
    manifest_path = (source_root / manifest_rel).resolve()
    try:
        manifest_path.relative_to(source_root.resolve())
    except ValueError:
        return {"verified": False, "error": "manifest_path_outside_source_root"}
    if not manifest_path.is_file():
        return {"verified": False, "manifest_path": str(manifest_path), "error": "manifest_missing"}
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        return {"verified": False, "manifest_path": str(manifest_path), "error": f"manifest_unreadable:{type(exc).__name__}"}

    packs = manifest.get("packs")
    if not isinstance(packs, list):
        return {"verified": False, "manifest_path": str(manifest_path), "error": "manifest_packs_not_list"}
    expected_count = int(config.get("expected_pack_count", -1))
    expected_bytes = int(config.get("expected_total_bytes", -1))
    actual_bytes = 0
    errors = []
    for item in packs:
        if not isinstance(item, dict) or not isinstance(item.get("path"), str):
            errors.append("invalid_pack_entry")
            continue
        rel = Path(item["path"])
        if rel.is_absolute() or ".." in rel.parts:
            errors.append(f"unsafe_pack_path:{item['path']}")
            continue
        pack_path = (source_root / rel).resolve()
        try:
            pack_path.relative_to(source_root.resolve())
        except ValueError:
            errors.append(f"pack_outside_source_root:{item['path']}")
            continue
        if not pack_path.is_file():
            errors.append(f"pack_missing:{item['path']}")
            continue
        size = pack_path.stat().st_size
        actual_bytes += size
        if size != item.get("bytes"):
            errors.append(f"pack_size_mismatch:{item['path']}")
        expected_hash = item.get("sha256")
        if not isinstance(expected_hash, str) or _sha256(pack_path) != expected_hash.lower():
            errors.append(f"pack_hash_mismatch:{item['path']}")
    if len(packs) != expected_count:
        errors.append(f"pack_count_mismatch:{len(packs)}!={expected_count}")
    if actual_bytes != expected_bytes:
        errors.append(f"corpus_bytes_mismatch:{actual_bytes}!={expected_bytes}")
    return {
        "verified": not errors,
        "manifest_path": str(manifest_path),
        "pack_count": len(packs),
        "expected_pack_count": expected_count,
        "total_bytes": actual_bytes,
        "expected_total_bytes": expected_bytes,
        "errors": errors,
    }


def evaluate_profile(profile: dict, root: Path, which=shutil.which) -> dict:
    source_root = Path(profile["cip_root"]).expanduser()
    if not source_root.is_absolute():
        source_root = root / source_root
    required_paths = profile.get("source_required_paths", [])
    missing_source_paths = [
        rel for rel in required_paths if not (source_root / rel).is_file()
    ]
    source_available = source_root.is_dir() and bool(required_paths) and not missing_source_paths

    baseline = profile.get("baseline", {})
    baseline_path = _resolve_profile_path(baseline.get("apk", ""), root, source_root)
    expected_baseline_hash = str(baseline.get("sha256", "")).lower()
    baseline_actual_hash = _sha256(baseline_path) if baseline_path.is_file() else None
    baseline_verified = bool(
        baseline_actual_hash and expected_baseline_hash
        and baseline_actual_hash == expected_baseline_hash
    )

    corpus = _verify_corpus(source_root, profile.get("corpus", {}))
    tools = {name: which(name) is not None for name in ("python3", "ffmpeg", "ffprobe")}
    required_gates = list(profile.get("required_gates", []))
    gate_statuses = profile.get("gate_statuses", {})
    missing_gates = [gate for gate in required_gates if gate_statuses.get(gate) != "verified"]

    if not source_available:
        release_gate = "blocked_without_source"
    elif not baseline_verified:
        release_gate = "blocked_without_baseline"
    elif not corpus["verified"]:
        release_gate = "blocked_without_corpus"
    elif not all(tools.values()):
        release_gate = "blocked_missing_tools"
    elif missing_gates:
        release_gate = "requires_full_gates"
    else:
        release_gate = "ready"

    return {
        "project": profile.get("project_id"),
        "declared_source_available": profile.get("source_available"),
        "source_available": source_available,
        "source_path": str(source_root),
        "source_missing_paths": missing_source_paths,
        "baseline_path": str(baseline_path),
        "baseline_verified": baseline_verified,
        "baseline_sha256_actual": baseline_actual_hash,
        "corpus": corpus,
        "tools": tools,
        "required_gates": {gate: gate_statuses.get(gate, "not_run") for gate in required_gates},
        "missing_gates": missing_gates,
        "allowed_phase": profile.get("next_allowed_phase"),
        "release_gate": release_gate,
        "truth_status": "probado" if release_gate == "ready" else "detectado",
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", default="examples/elite-super-app-mascotas.json")
    parser.add_argument("--strict-release", action="store_true")
    args = parser.parse_args(argv)
    root = Path(__file__).resolve().parents[1]
    profile_path = Path(args.profile)
    if not profile_path.is_absolute():
        profile_path = root / profile_path
    profile = json.loads(profile_path.read_text(encoding="utf-8"))
    result = evaluate_profile(profile, root)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 1 if args.strict_release and result["release_gate"] != "ready" else 0


if __name__ == "__main__":
    sys.exit(main())
