import pytest

def test_qa_probe_rejects_arbitrary_command():
    from unlimited_labs_mcp.server import qa_probe
    with pytest.raises(ValueError, match="probe_id no permitido"):
        qa_probe("python -c print-pwned")

def test_qa_probe_rejects_cwd_outside_workspace(tmp_path, monkeypatch):
    from unlimited_labs_mcp.server import qa_probe
    workspace = tmp_path / "workspace"
    outside = tmp_path / "outside"
    workspace.mkdir()
    outside.mkdir()
    monkeypatch.setenv("UNLIMITED_LABS_WORKSPACE", str(workspace))
    with pytest.raises(ValueError, match="Ruta fuera del workspace"):
        qa_probe("git_status", str(outside))

def test_snapshot_write_is_create_only(tmp_path, monkeypatch):
    from unlimited_labs_mcp.core import write_json_exclusive
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    monkeypatch.setenv("UNLIMITED_LABS_WORKSPACE", str(workspace))
    monkeypatch.setenv("UNLIMITED_LABS_STATE_DIR", str(workspace / ".state"))
    first = write_json_exclusive("evidence.json", {"version": 1})
    with pytest.raises(FileExistsError):
        write_json_exclusive("evidence.json", {"version": 2})
    import json
    assert json.loads(open(first, encoding="utf-8").read()) == {"version": 1}

def test_shared_link_fails_closed():
    from unlimited_labs_mcp.dropbox_adapter import DropboxAdapter
    adapter = DropboxAdapter(token="test-token")
    with pytest.raises(RuntimeError, match="Creación de enlaces deshabilitada"):
        adapter.shared_link("/private/report.pdf", audience="team")

def test_shared_link_rejects_unknown_audience():
    from unlimited_labs_mcp.dropbox_adapter import DropboxAdapter
    adapter = DropboxAdapter(token="test-token")
    with pytest.raises(ValueError, match="audience debe ser"):
        adapter.shared_link("/private/report.pdf", audience="anyone")

def test_state_dir_rejects_path_outside_workspace(tmp_path, monkeypatch):
    from unlimited_labs_mcp.core import state_dir
    workspace = tmp_path / "workspace"
    outside = tmp_path / "outside"
    workspace.mkdir()
    outside.mkdir()
    monkeypatch.setenv("UNLIMITED_LABS_WORKSPACE", str(workspace))
    monkeypatch.setenv("UNLIMITED_LABS_STATE_DIR", str(outside))
    with pytest.raises(ValueError, match="fuera del workspace"):
        state_dir()

def test_dropbox_mutation_requires_second_authorization():
    from unlimited_labs_mcp.server import dropbox_call
    with pytest.raises(PermissionError, match="authorize_mutation=true"):
        dropbox_call("create_folder", path="/tmp/test", dry_run=False)

def test_git_probe_rejects_non_repository_directory(tmp_path):
    from unlimited_labs_mcp.server import qa_probe
    with pytest.raises(ValueError, match="requiere un directorio dentro de un repositorio Git"):
        qa_probe("git_status", str(tmp_path))

def test_run_probe_bounds_returned_output():
    from unlimited_labs_mcp.core import run_probe
    result = run_probe(["python3", "-c", "print('x' * 20000)"])
    assert result["returncode"] == 0
    assert len(result["stdout"]) == 8000
