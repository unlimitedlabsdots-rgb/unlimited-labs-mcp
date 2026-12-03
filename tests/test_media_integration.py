import json
import subprocess
import sys
from pathlib import Path


def test_media_smoke():
    script = Path(__file__).parents[1] / "scripts" / "integration_media_smoke.py"
    completed = subprocess.run([sys.executable, str(script)], check=True, text=True, capture_output=True)
    report = json.loads(completed.stdout)
    assert report["ok"] is True
    assert report["checks"]["video"] is True
    assert report["checks"]["audio"] is True
    assert report["route"]["deterministic_assembly"] == "F1"
