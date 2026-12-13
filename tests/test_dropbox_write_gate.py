import pytest

def test_dropbox_mutation_denied_without_environment_approval(monkeypatch):
    from unlimited_labs_mcp.server import dropbox_call
    monkeypatch.delenv("UNLIMITED_LABS_DROPBOX_WRITE_APPROVAL", raising=False)
    with pytest.raises(PermissionError, match="falta aprobación"):
        dropbox_call("create_folder", "/candidate", dry_run=False)

def test_dropbox_mutation_requires_matching_approval(monkeypatch):
    from unlimited_labs_mcp.server import dropbox_call
    monkeypatch.setenv("UNLIMITED_LABS_DROPBOX_WRITE_APPROVAL", "test-only-approval")
    with pytest.raises(PermissionError, match="falta aprobación"):
        dropbox_call("create_text", "/candidate.txt", content="x", dry_run=False, approval_token="wrong")

def test_dropbox_mutation_calls_adapter_only_after_approval(monkeypatch):
    import unlimited_labs_mcp.server as server
    monkeypatch.setenv("UNLIMITED_LABS_DROPBOX_WRITE_APPROVAL", "test-only-approval")
    calls = []
    class FakeDropbox:
        def create_folder(self, path):
            calls.append(path)
            return {"id": "test"}
    monkeypatch.setattr(server, "DropboxAdapter", FakeDropbox)
    result = server.dropbox_call("create_folder", "/candidate", dry_run=False, approval_token="test-only-approval")
    assert result["ok"] and result["data"] == {"id": "test"}
    assert calls == ["/candidate"]

def test_dropbox_shared_link_stays_fail_closed():
    from unlimited_labs_mcp.server import dropbox_call
    with pytest.raises(PermissionError, match="shared_link deshabilitado"):
        dropbox_call("shared_link", "/private", dry_run=False)
