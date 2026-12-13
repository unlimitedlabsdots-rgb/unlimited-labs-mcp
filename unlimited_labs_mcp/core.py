from __future__ import annotations
import hashlib, json, os, subprocess, tempfile, time
from pathlib import Path
from typing import Any

STATUSES = ("detectado", "probado", "implementado", "publicado", "verificado_en_dispositivo")

def state_dir() -> Path:
    root = workspace_root()
    configured = Path(os.getenv("UNLIMITED_LABS_STATE_DIR", str(root / ".unlimited-labs"))).expanduser()
    p = configured.resolve()
    if p != root and root not in p.parents:
        raise ValueError(f"UNLIMITED_LABS_STATE_DIR fuera del workspace: {p}")
    p.mkdir(parents=True, exist_ok=True)
    return p

def workspace_root() -> Path:
    raw = os.getenv("UNLIMITED_LABS_WORKSPACE")
    return Path(raw).expanduser().resolve() if raw else Path.cwd().resolve()

def safe_path(path: str | Path) -> Path:
    p = Path(path).expanduser().resolve()
    root = workspace_root()
    if p != root and root not in p.parents:
        raise ValueError(f"Ruta fuera del workspace permitido: {p}")
    return p

def sha256_file(path: str | Path, chunk: int = 1024 * 1024) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while b := f.read(chunk): h.update(b)
    return h.hexdigest()

def manifest(path: str | Path) -> dict[str, Any]:
    p = safe_path(path)
    if not p.exists(): raise FileNotFoundError(p)
    item = {"path": str(p), "name": p.name, "bytes": p.stat().st_size,
            "mtime_ns": p.stat().st_mtime_ns, "sha256": sha256_file(p) if p.is_file() else None}
    if p.is_dir():
        item["files"] = [manifest(x) for x in sorted(p.rglob("*")) if x.is_file()]
    return item

def audit_event(event: dict[str, Any]) -> None:
    f = state_dir() / "audit.jsonl"
    event = {"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), **event}
    with f.open("a", encoding="utf-8") as out: out.write(json.dumps(event, ensure_ascii=False) + "\n")

def write_json(name: str, data: Any) -> str:
    p = state_dir() / name
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return str(p)

def write_json_exclusive(name: str, data: Any) -> str:
    """Create a JSON evidence file once; never overwrite an existing snapshot."""
    if Path(name).name != name or name in {".", ".."}:
        raise ValueError("Nombre de snapshot inválido")
    p = state_dir() / name
    payload = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as out:
        out.write(payload)
        out.flush()
        os.fsync(out.fileno())
    return str(p)

def run_probe(command: list[str], cwd: str | None = None, timeout: int = 30) -> dict[str, Any]:
    # Redirect process output to temporary files: memory use stays bounded even
    # when a probe emits a very large stdout/stderr stream.
    try:
        with tempfile.TemporaryFile() as stdout_file, tempfile.TemporaryFile() as stderr_file:
            try:
                completed = subprocess.run(
                    command, cwd=cwd, stdin=subprocess.DEVNULL,
                    stdout=stdout_file, stderr=stderr_file, timeout=timeout,
                    check=False, close_fds=True,
                )
            except FileNotFoundError:
                return {"command": command, "returncode": None, "error": "not_found"}
            except subprocess.TimeoutExpired:
                return {"command": command, "returncode": None, "error": "timeout"}
            def tail_text(stream):
                stream.seek(0, os.SEEK_END)
                size = stream.tell()
                stream.seek(max(0, size - 8000))
                return stream.read(8000).decode("utf-8", errors="replace")
            return {
                "command": command, "returncode": completed.returncode,
                "stdout": tail_text(stdout_file), "stderr": tail_text(stderr_file),
            }
