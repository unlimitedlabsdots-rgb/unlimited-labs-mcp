from __future__ import annotations
import hashlib, json, os, signal, subprocess, threading, time
from pathlib import Path
from typing import Any

STATUSES = ("detectado", "probado", "implementado", "publicado", "verificado_en_dispositivo")
_MAX_PROBE_OUTPUT = 8192
_MAX_PROBE_TIMEOUT = 120

def workspace_root() -> Path:
    raw = os.getenv("UNLIMITED_LABS_WORKSPACE")
    return Path(raw).expanduser().resolve() if raw else Path.cwd().resolve()

def state_dir() -> Path:
    root = workspace_root()
    configured = Path(os.getenv("UNLIMITED_LABS_STATE_DIR", ".unlimited-labs")).expanduser()
    candidate = configured if configured.is_absolute() else root / configured
    # Resolve before and after mkdir: reject traversal and symlinks escaping the workspace.
    resolved = candidate.resolve()
    if resolved != root and root not in resolved.parents:
        raise ValueError(f"Directorio de estado fuera del workspace permitido: {resolved}")
    resolved.mkdir(parents=True, exist_ok=True)
    resolved = resolved.resolve()
    if resolved != root and root not in resolved.parents:
        raise ValueError(f"Directorio de estado fuera del workspace permitido: {resolved}")
    try:
        resolved.chmod(0o700)
    except OSError:
        pass
    return resolved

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
    with f.open("a", encoding="utf-8") as out: out.write(json.dumps(event, ensure_ascii=False) + "\\n")

def write_json(name: str, data: Any) -> str:
    p = state_dir() / name
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\\n", encoding="utf-8")
    return str(p)

def write_json_exclusive(name: str, data: Any) -> str:
    """Create a JSON evidence file once; never overwrite an existing snapshot."""
    if Path(name).name != name or name in {".", ".."}:
        raise ValueError("Nombre de snapshot inválido")
    p = state_dir() / name
    payload = json.dumps(data, ensure_ascii=False, indent=2) + "\\n"
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as out:
        out.write(payload)
        out.flush()
        os.fsync(out.fileno())
    return str(p)

def _drain_bounded(stream, sink: bytearray, limit: int) -> None:
    # Always drain the pipe to prevent child-process deadlock, but retain only a bounded prefix.
    while True:
        chunk = stream.read(4096)
        if not chunk:
            break
        remaining = limit - len(sink)
        if remaining > 0:
            sink.extend(chunk[:remaining])

def run_probe(command: list[str], cwd: str | None = None, timeout: int = 30) -> dict[str, Any]:
    if not isinstance(command, list) or not command or not all(isinstance(x, str) for x in command):
        raise ValueError("Comando de probe inválido")
    if not isinstance(timeout, (int, float)) or timeout <= 0 or timeout > _MAX_PROBE_TIMEOUT:
        raise ValueError(f"timeout debe estar entre 0 y {_MAX_PROBE_TIMEOUT} segundos")
    stdout, stderr = bytearray(), bytearray()
    try:
        proc = subprocess.Popen(
            command, cwd=cwd, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            start_new_session=(os.name == "posix")
        )
    except FileNotFoundError:
        return {"command": command, "returncode": None, "error": "not_found"}
    out_thread = threading.Thread(target=_drain_bounded, args=(proc.stdout, stdout, _MAX_PROBE_OUTPUT), daemon=True)
    err_thread = threading.Thread(target=_drain_bounded, args=(proc.stderr, stderr, _MAX_PROBE_OUTPUT), daemon=True)
    out_thread.start(); err_thread.start()
    timed_out = False
    try:
        returncode = proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        try:
            if os.name == "posix":
                os.killpg(proc.pid, signal.SIGKILL)
            else:
                proc.kill()
        except ProcessLookupError:
            pass
        proc.wait()
        returncode = None
    out_thread.join(timeout=2); err_thread.join(timeout=2)
    if proc.stdout: proc.stdout.close()
    if proc.stderr: proc.stderr.close()
    return {
        "command": command, "returncode": returncode,
        "stdout": stdout.decode("utf-8", errors="replace"),
        "stderr": stderr.decode("utf-8", errors="replace"),
        "output_truncated": len(stdout) >= _MAX_PROBE_OUTPUT or len(stderr) >= _MAX_PROBE_OUTPUT,
        "timeout": timed_out,
    }
