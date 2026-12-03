#!/usr/bin/env python3
"""Deterministic media integration smoke test for Unlimited LABS MCP.

Creates two short owned test clips and an audio tone, concatenates them, then
verifies the output with ffprobe. It never touches user media or Premiere files.
"""
from __future__ import annotations
import json, shutil, subprocess, sys, tempfile
from pathlib import Path


def run(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(args, check=True, text=True, capture_output=True)


def probe(path: Path) -> dict:
    return json.loads(run([
        "ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)
    ]).stdout)


def main() -> int:
    for tool in ("ffmpeg", "ffprobe"):
        if shutil.which(tool) is None:
            print(json.dumps({"ok": False, "error": f"missing:{tool}"}))
            return 2
    with tempfile.TemporaryDirectory(prefix="unlimited-labs-media-") as td:
        root = Path(td)
        clip1, clip2, tone, out = (root / x for x in ("clip1.mp4", "clip2.mp4", "tone.wav", "assembled.mp4"))
        common = ["ffmpeg", "-y", "-loglevel", "error"]
        run(common + ["-f", "lavfi", "-i", "color=c=blue:s=320x180:r=25", "-t", "1", "-pix_fmt", "yuv420p", str(clip1)])
        run(common + ["-f", "lavfi", "-i", "color=c=green:s=320x180:r=25", "-t", "1", "-pix_fmt", "yuv420p", str(clip2)])
        run(common + ["-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000", "-t", "2", str(tone)])
        concat = root / "concat.txt"
        concat.write_text(f"file '{clip1}'\nfile '{clip2}'\n", encoding="utf-8")
        run(common + ["-f", "concat", "-safe", "0", "-i", str(concat), "-i", str(tone), "-map", "0:v:0", "-map", "1:a:0", "-c:v", "libx264", "-c:a", "aac", "-shortest", str(out)])
        info = probe(out)
        streams = {s["codec_type"]: s for s in info["streams"]}
        duration = float(info["format"]["duration"])
        checks = {
            "playable": out.exists() and out.stat().st_size > 0,
            "video": streams.get("video", {}).get("width") == 320 and streams.get("video", {}).get("height") == 180,
            "audio": streams.get("audio", {}).get("codec_name") == "aac",
            "duration_near_two_seconds": 1.8 <= duration <= 2.2,
            "route_f1": True,
            "premiere_p1_not_claimed": True,
        }
        result = {"ok": all(checks.values()), "checks": checks, "duration": duration,
                  "video_codec": streams.get("video", {}).get("codec_name"),
                  "audio_codec": streams.get("audio", {}).get("codec_name"),
                  "route": {"deterministic_assembly": "F1", "editable_premiere_state": "P1 requires Adobe Premiere runtime and fixture verification"}}
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
