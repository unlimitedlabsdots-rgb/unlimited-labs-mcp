#!/usr/bin/env python3
"""Evaluate ELITE continuity gates from filesystem evidence, not declarations."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sys
from pathlib import Path


def _is_file(path: Path) -> bool:
    try:
        return path.is_file()
    except OSError:
        return False


def _is_dir(path: Path) -> bool:
    try:
        return path.is_dir()
    except OSError:
        return False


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
    for candidate in candidates:
        try:
            if candidate.exists():
                return candidate
        except OSError:
            continue
    return candidates[0]


def _verify_corpus(source_root: Path, config: dict) -> dict:
    manifest_rel = config.get("manifest")
    if not isinstance(manifest_rel, str) or not manifest_rel:
        return {"verified": False, "error": "manifest_path_not_configured"}
    try:
        source_root_resolved = source_root.resolve()
        manifest_candidate = source_root / manifest_rel
        if manifest_candidate.is_symlink():
            return {"verified": False, "error": "manifest_symlink_not_allowed"}
        manifest_path = manifest_candidate.resolve()
        manifest_path.relative_to(source_root_resolved)
    except (OSError, RuntimeError, ValueError):
        return {"verified": False, "error": "manifest_path_unresolvable_or_outside_source_root"}
    if not _is_file(manifest_path):
        return {"verified": False, "manifest_path": str(manifest_path), "error": "manifest_missing"}
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        return {"verified": False, "manifest_path": str(manifest_path), "error": f"manifest_unreadable:{type(exc).__name__}"}
    if not isinstance(manifest, dict):
        return {"verified": False, "manifest_path": str(manifest_path), "error": "manifest_root_not_object"}

    packs = manifest.get("packs")
    if not isinstance(packs, list):
        return {"verified": False, "manifest_path": str(manifest_path), "error": "manifest_packs_not_list"}
    try:
        expected_count = int(config.get("expected_pack_count", -1))
        expected_bytes = int(config.get("expected_total_bytes", -1))
    except (TypeError, ValueError):
        return {"verified": False, "manifest_path": str(manifest_path), "error": "invalid_expected_corpus_limits"}
    if expected_count < 0 or expected_bytes < 0:
        return {"verified": False, "manifest_path": str(manifest_path), "error": "invalid_expected_corpus_limits"}

    actual_bytes = 0
    errors = []
    declared_count = manifest.get("packCount")
    declared_bytes = manifest.get("totalBytes")
    if type(declared_count) is not int or declared_count != expected_count:
        errors.append("manifest_pack_count_mismatch")
    if type(declared_bytes) is not int or declared_bytes != expected_bytes:
        errors.append("manifest_total_bytes_mismatch")

    seen_paths = set()
    for item in packs:
        if not isinstance(item, dict) or not isinstance(item.get("path"), str):
            errors.append("invalid_pack_entry")
            continue
        raw_path = item["path"]
        rel = Path(raw_path)
        if (
            not raw_path
            or rel.is_absolute()
            or "\\" in raw_path
            or chr(0) in raw_path
            or any(part in ("", ".", "..") for part in raw_path.split("/"))
        ):
            errors.append(f"unsafe_pack_path:{raw_path}")
            continue
        normalized_path = rel.as_posix()
        if normalized_path in seen_paths:
            errors.append(f"duplicate_pack_path:{raw_path}")
            continue
        seen_paths.add(normalized_path)
        try:
            candidate = source_root / rel
            current = source_root
            for part in rel.parts:
                current = current / part
                if current.is_symlink():
                    raise ValueError("symlink pack path")
            pack_path = candidate.resolve()
            pack_path.relative_to(source_root_resolved)
        except (OSError, RuntimeError, ValueError):
            errors.append(f"pack_outside_or_unresolvable:{raw_path}")
            continue
        if not _is_file(pack_path):
            errors.append(f"pack_missing_or_unreadable:{raw_path}")
            continue
        try:
            size = pack_path.stat().st_size
            actual_bytes += size
            item_bytes = item.get("bytes")
            if type(item_bytes) is not int or item_bytes < 0:
                errors.append(f"invalid_pack_size:{raw_path}")
            elif size != item_bytes:
                errors.append(f"pack_size_mismatch:{raw_path}")
            expected_hash = item.get("sha256")
            if not isinstance(expected_hash, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", expected_hash):
                errors.append(f"invalid_pack_hash:{raw_path}")
            elif _sha256(pack_path) != expected_hash.lower():
                errors.append(f"pack_hash_mismatch:{raw_path}")
        except OSError:
            errors.append(f"pack_read_error:{raw_path}")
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
    missing_source_paths = []
    try:
        source_root_resolved = source_root.resolve()
    except (OSError, RuntimeError):
        source_root_resolved = None
    for rel in required_paths:
        relative = Path(rel)
        if relative.is_absolute() or ".." in relative.parts or source_root_resolved is None:
            missing_source_paths.append(rel)
            continue
        try:
            candidate = (source_root / relative).resolve()
            candidate.relative_to(source_root_resolved)
        except (OSError, RuntimeError, ValueError):
            missing_source_paths.append(rel)
            continue
        if not _is_file(candidate):
            missing_source_paths.append(rel)
    source_available = _is_dir(source_root) and bool(required_paths) and not missing_source_paths

    baseline = profile.get("baseline", {})
    baseline_path = _resolve_profile_path(baseline.get("apk", ""), root, source_root)
    expected_baseline_hash = str(baseline.get("sha256", "")).lower()
    try:
        baseline_actual_hash = _sha256(baseline_path) if _is_file(baseline_path) else None
    except OSError:
        baseline_actual_hash = None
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
        "source_repository_reference": profile.get("source_repository"),
        "source_repository_checked_by_this_runner": False,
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
