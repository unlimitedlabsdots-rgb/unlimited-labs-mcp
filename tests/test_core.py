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

