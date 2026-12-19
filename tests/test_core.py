import os, json
from pathlib import Path

def test_import_and_hash(tmp_path, monkeypatch):
    monkeypatch.setenv("UNLIMITED_LABS_WORKSPACE", str(tmp_path))
    from unlimited_labs_mcp.core import sha256_file, manifest
    p=tmp_path/"x.txt"; p.write_text("hola", encoding="utf-8")
    assert len(sha256_file(p)) == 64
    assert manifest(p)["bytes"] == 4

def test_tts_spec():
    from unlimited_labs_mcp.server import tts_job_spec
    r=tts_job_spec("hola"*3000)
    assert r["ok"] and r["chunks"] == 2

def test_dropbox_dry_run(monkeypatch):
    monkeypatch.delenv("DROPBOX_ACCESS_TOKEN", raising=False)
    from unlimited_labs_mcp.server import dropbox_call
    r=dropbox_call("create_folder", "/x", dry_run=True)
    assert r["dry_run"] and r["would_change"]

def test_public_qa_probe_is_not_exposed():
    # The server may retain its fixed-command run_probe helper for skill_validate,
    # but must not export a client-controlled arbitrary command runner.
    import unlimited_labs_mcp.server as server
    assert not hasattr(server, "qa_probe")


def test_mcp_tool_registry_does_not_expose_qa_probe():
    import asyncio
    import unlimited_labs_mcp.server as server

    tools = asyncio.run(server.mcp.list_tools())
    names = {tool.name for tool in tools}
    assert "qa_probe" not in names
    assert "skill_validate" in names


def test_skill_validator_uses_isolated_interpreter_and_minimal_environment(tmp_path, monkeypatch):
    import json
    import sys
    import unlimited_labs_mcp.server as server

    validator_dir = tmp_path / "validator"
    validator_dir.mkdir()
    validator = validator_dir / "quick_validate.py"
    validator.write_text(
        "import json, os, sys\n"
        "print(json.dumps({'isolated': sys.flags.isolated, 'cwd': os.getcwd(), "
        "'env': dict(os.environ), 'args': sys.argv[1:]}))\n",
        encoding="utf-8",
    )
    skill = tmp_path / "skill"
    skill.mkdir()
    monkeypatch.setattr(server, "SKILL_VALIDATOR_PATH", validator)
    monkeypatch.setattr(server, "SKILL_VALIDATOR_TIMEOUT", 5)
    monkeypatch.setenv("UNLIMITED_LABS_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("DROPBOX_ACCESS_TOKEN", "must-not-leak")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "must-not-leak")
    monkeypatch.setenv("PYTHONPATH", "/attacker-controlled")

    probe = server.run_skill_validator(skill, validator)
    assert probe["returncode"] == 0, probe
    payload = json.loads(probe["stdout"])
    assert payload["isolated"] == 1
    assert payload["cwd"] == str(validator_dir)
    assert payload["args"] == ["--path", str(skill)]
    assert "DROPBOX_ACCESS_TOKEN" not in payload["env"]
    assert "AWS_SECRET_ACCESS_KEY" not in payload["env"]
    assert "PYTHONPATH" not in payload["env"]
    assert payload["env"]["PYTHONNOUSERSITE"] == "1"


def test_skill_validator_timeout_is_reported(tmp_path, monkeypatch):
    import unlimited_labs_mcp.server as server

    validator = tmp_path / "slow_validator.py"
    validator.write_text("import time; time.sleep(2)\n", encoding="utf-8")
    monkeypatch.setattr(server, "SKILL_VALIDATOR_TIMEOUT", 0.05)
    probe = server.run_skill_validator(tmp_path, validator)
    assert probe["returncode"] is None
    assert probe["error"] == "timeout"


def test_dropbox_shared_link_uses_no_one_audience(monkeypatch):
    from unlimited_labs_mcp.dropbox_adapter import DropboxAdapter

    captured = {}
    def fake_call(self, endpoint, payload):
        captured["endpoint"] = endpoint
        captured["payload"] = payload
        return {"ok": True}

    monkeypatch.setattr(DropboxAdapter, "call", fake_call)
    result = DropboxAdapter(token="test-token").shared_link("/private/report.txt")

    assert result == {"ok": True}
    assert captured["endpoint"] == "sharing/create_shared_link_with_settings"
    assert captured["payload"]["path"] == "/private/report.txt"
    assert captured["payload"]["settings"]["audience"] == {".tag": "no_one"}
    assert captured["payload"]["settings"]["access"] == {".tag": "viewer"}
    assert captured["payload"]["settings"]["allow_download"] is False


def test_dropbox_shared_links_is_read_only_inspection(monkeypatch):
    from unlimited_labs_mcp.dropbox_adapter import DropboxAdapter
    from unlimited_labs_mcp.server import dropbox_call

    captured = {}
    def fake_call(self, endpoint, payload):
        captured["endpoint"] = endpoint
        captured["payload"] = payload
        return {"links": [], "has_more": False}

    monkeypatch.setattr(DropboxAdapter, "call", fake_call)
    result = dropbox_call("shared_links", "/private/report.txt")

    assert result["ok"] is True
    assert result["data"] == {"links": [], "has_more": False}
    assert captured["endpoint"] == "sharing/list_shared_links"
    assert captured["payload"] == {"path": "/private/report.txt", "direct_only": True}
