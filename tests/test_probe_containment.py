import os, sys
import pytest

def test_state_dir_is_confined_to_workspace(monkeypatch, tmp_path):
    from unlimited_labs_mcp.core import state_dir
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    monkeypatch.setenv("UNLIMITED_LABS_WORKSPACE", str(workspace))
    monkeypatch.setenv("UNLIMITED_LABS_STATE_DIR", "../outside")
    with pytest.raises(ValueError, match="fuera del workspace"):
        state_dir()

def test_state_dir_rejects_symlink_escape(monkeypatch, tmp_path):
    from unlimited_labs_mcp.core import state_dir
    workspace = tmp_path / "workspace"
    outside = tmp_path / "outside"
    workspace.mkdir(); outside.mkdir()
    (workspace / "state-link").symlink_to(outside, target_is_directory=True)
    monkeypatch.setenv("UNLIMITED_LABS_WORKSPACE", str(workspace))
    monkeypatch.setenv("UNLIMITED_LABS_STATE_DIR", "state-link")
    with pytest.raises(ValueError, match="fuera del workspace"):
        state_dir()

def test_state_dir_accepts_workspace_relative_path(monkeypatch, tmp_path):
    from unlimited_labs_mcp.core import state_dir
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    monkeypatch.setenv("UNLIMITED_LABS_WORKSPACE", str(workspace))
    monkeypatch.setenv("UNLIMITED_LABS_STATE_DIR", ".state")
    result = state_dir()
    assert result == (workspace / ".state").resolve()
    assert result.is_dir()

def test_run_probe_bounds_captured_output():
    from unlimited_labs_mcp.core import run_probe
    result = run_probe([sys.executable, "-c", "print('x' * 30000)"], timeout=10)
    assert result["returncode"] == 0
    assert len(result["stdout"].encode("utf-8")) <= 8192
    assert result["output_truncated"] is True

def test_run_probe_enforces_timeout():
    from unlimited_labs_mcp.core import run_probe
    result = run_probe([sys.executable, "-c", "import time; time.sleep(5)"], timeout=1)
    assert result["timeout"] is True
    assert result["returncode"] is None

def test_run_probe_rejects_excessive_timeout():
    from unlimited_labs_mcp.core import run_probe
    with pytest.raises(ValueError, match="timeout"):
        run_probe([sys.executable, "-c", "pass"], timeout=999)
