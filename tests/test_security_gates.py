import pytest
from pathlib import Path

def test_qa_probe_rejects_arbitrary_commands_before_execution(monkeypatch, tmp_path):
    import unlimited_labs_mcp.server as server
    monkeypatch.setenv("UNLIMITED_LABS_WORKSPACE", str(tmp_path))
    called = []
    monkeypatch.setattr(server, "run_probe", lambda *a, **k: called.append(a) or {"returncode": 0})
    with pytest.raises(ValueError, match="Comando no permitido"):
        server.qa_probe(["python3", "-c", "print('unsafe')"])
    assert called == []

def test_qa_probe_confines_working_directory(monkeypatch, tmp_path):
    import unlimited_labs_mcp.server as server
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    monkeypatch.setenv("UNLIMITED_LABS_WORKSPACE", str(workspace))
    with pytest.raises(ValueError, match="fuera del workspace"):
        server.qa_probe(["pytest"], str(outside))

def test_qa_probe_allows_only_fixed_pytest_runner(monkeypatch, tmp_path):
    import unlimited_labs_mcp.server as server
    monkeypatch.setenv("UNLIMITED_LABS_WORKSPACE", str(tmp_path))
    seen = {}
    def fake_run(command, cwd, timeout):
        seen.update(command=command, cwd=cwd, timeout=timeout)
        return {"returncode": 0}
    monkeypatch.setattr(server, "run_probe", fake_run)
    result = server.qa_probe(["pytest"])
    assert result["ok"] and result["probe"]["returncode"] == 0
    assert seen == {"command": ["pytest"], "cwd": str(tmp_path.resolve()), "timeout": 30}

def test_dropbox_shared_link_fails_closed():
    import unlimited_labs_mcp.server as server
    with pytest.raises(ValueError, match="shared_link bloqueado"):
        server.dropbox_call("shared_link", "/private/file.txt", dry_run=False)

def test_dropbox_write_requires_environment_approval(monkeypatch):
    import unlimited_labs_mcp.server as server
    monkeypatch.delenv("UNLIMITED_LABS_DROPBOX_WRITE_APPROVAL", raising=False)
    with pytest.raises(PermissionError, match="falta aprobación"):
        server.dropbox_call("create_folder", "/safe", dry_run=False, approval_token="")

def test_dropbox_dry_run_remains_non_mutating(monkeypatch):
    import unlimited_labs_mcp.server as server
    monkeypatch.delenv("UNLIMITED_LABS_DROPBOX_WRITE_APPROVAL", raising=False)
    result = server.dropbox_call("create_folder", "/safe", dry_run=True)
    assert result["dry_run"] is True and result["would_change"] is True
