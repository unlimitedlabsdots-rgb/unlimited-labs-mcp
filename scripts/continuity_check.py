#!/usr/bin/env python3
"""Continuity gate for unattended Unlimited LABS checks."""
from __future__ import annotations
import json, shutil, subprocess, sys
from pathlib import Path


def main() -> int:
    root = Path(__file__).parents[1]
    profile = json.loads((root / "examples" / "elite-super-app-mascotas.json").read_text(encoding="utf-8"))
    tools = {name: shutil.which(name) is not None for name in ("python3", "ffmpeg", "ffprobe")}
    tests = subprocess.run([sys.executable, "-m", "pytest", "-q"], cwd=root, text=True, capture_output=True)
    result = {
        "project": profile["project_id"],
        "source_available": profile["source_available"],
        "allowed_phase": profile["next_allowed_phase"],
        "tools": tools,
        "tests_returncode": tests.returncode,
        "tests_tail": (tests.stdout + tests.stderr)[-2000:],
        "release_gate": "blocked_without_source" if not profile["source_available"] else "requires_full_gates",
        "truth_status": "probado" if tests.returncode == 0 and all(tools.values()) else "detectado",
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["truth_status"] == "probado" else 1


if __name__ == "__main__":
    sys.exit(main())
