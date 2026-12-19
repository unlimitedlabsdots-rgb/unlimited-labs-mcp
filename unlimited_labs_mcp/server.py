from __future__ import annotations
import json, os, re, subprocess, sys
from pathlib import Path
from typing import Any
from mcp.server.mcpserver import MCPServer
from .core import audit_event, manifest, safe_path, sha256_file, write_json, STATUSES, workspace_root
from .dropbox_adapter import DropboxAdapter

mcp = MCPServer("Unlimited LABS MCP", version="0.1.0")

def result(ok=True, **data): return {"ok": ok, **data}

@mcp.tool()
def system_capabilities() -> dict[str, Any]:
    """Devuelve capacidades configuradas y límites explícitos sin exponer secretos."""
    return result(capabilities={"dropbox": bool(os.getenv("DROPBOX_ACCESS_TOKEN")), "local_workspace": str(workspace_root()), "premiere_bridge": bool(os.getenv("PREMIERE_BRIDGE_COMMAND")), "tts_provider": bool(os.getenv("TTS_PROVIDER_COMMAND")), "statuses": list(STATUSES), "principle": "No se marca implementado/publicado/verificado sin evidencia."})

@mcp.tool()
def project_inventory(path: str) -> dict[str, Any]:
    """Crea un inventario con hashes de un archivo o directorio del workspace."""
    data = manifest(path); audit_event({"tool":"project_inventory", "path":data["path"]}); return result(manifest=data)

@mcp.tool()
def project_snapshot(path: str, label: str = "snapshot") -> dict[str, Any]:
    """Guarda un snapshot inmutable lógico (manifest + hash) antes de mutaciones."""
    data = manifest(path); filename = re.sub(r"[^a-zA-Z0-9_.-]", "_", label) + ".json"; saved = write_json(filename, data)
    audit_event({"tool":"project_snapshot", "source":data["path"], "snapshot":saved}); return result(snapshot=saved, manifest=data)

@mcp.tool()
def verify_hash(path: str, expected_sha256: str) -> dict[str, Any]:
    """Verifica SHA-256 sin alterar el artefacto."""
    actual = sha256_file(safe_path(path)); return result(match=actual.lower()==expected_sha256.lower(), actual=actual, expected=expected_sha256)

@mcp.tool()
def apk_static_audit(apk_path: str) -> dict[str, Any]:
    """Audita estáticamente una APK: hash, ZIP, tamaño, assets grandes, DEX y ABIs; no ejecuta ni modifica."""
    import zipfile
    p=safe_path(apk_path)
    if p.suffix.lower() != ".apk": raise ValueError("Se requiere una APK")
    with zipfile.ZipFile(p) as z:
        entries=z.infolist(); stored=sum(i.file_size for i in entries if i.compress_type==zipfile.ZIP_STORED)
        packs=[{"name":i.filename,"bytes":i.file_size,"compressed":i.compress_size,"method":i.compress_type} for i in entries if i.filename.endswith((".pack",".json",".ndjson"))]
        findings=[]
        if len(packs)>0 and sum(x["bytes"] for x in packs)>500_000_000: findings.append("corpus_offline_masivo")
        if any(x["method"]==0 for x in packs): findings.append("assets_sin_compresion")
        if any(i.filename.startswith("lib/armeabi-v7a/") for i in entries) and any(i.filename.startswith("lib/arm64-v8a/") for i in entries): findings.append("doble_ABI")
        report={"path":str(p),"bytes":p.stat().st_size,"sha256":sha256_file(p),"entries":len(entries),"stored_bytes":stored,"largest_entries":sorted(({"name":i.filename,"bytes":i.file_size,"compressed":i.compress_size} for i in entries), key=lambda x:x["bytes"], reverse=True)[:30],"pack_candidates":packs[:100],"findings":findings,"truth_status":"detectado"}
    out=write_json("apk-audit.json",report); audit_event({"tool":"apk_static_audit","path":str(p),"report":out}); return result(report=report, report_file=out)

@mcp.tool()
def apk_reconstruction_gate(source_available: bool, source_path: str | None = None) -> dict[str, Any]:
    """Decide qué acciones están permitidas: sin fuente solo auditoría, no release corregida."""
    allowed=["static_audit","inventory","hash","snapshot"]
    blocked=[]
    if not source_available or not source_path: blocked=["implement_fix","build_release","publish_release","device_verification"]
    else: allowed += ["tests","implementation","reproducible_build","release_candidate"]
    return result(source_available=source_available, source_path=source_path, allowed=allowed, blocked=blocked, reason="La APK compilada no permite reconstruir de forma fiable el proyecto fuente." if blocked else "Hay fuente declarada; validar identidad y reproducibilidad antes de mutar.")

@mcp.tool()
def media_route(durable_state: str, user_requested_premiere: bool = False) -> dict[str, Any]:
    """Clasifica un trabajo media según el estado que debe sobrevivir; no promete control de Premiere sin runtime probado."""
    routes={"transcript":"T0","subtitle_or_mp4":"F1","generated_clip":"G1","manus_scene":"M1","premiere_project":"P1"}
    if durable_state not in routes: raise ValueError(f"durable_state debe ser uno de {list(routes)}")
    card=routes[durable_state]; return result(route=card, durable_state=durable_state, premiere_required=bool(user_requested_premiere or card=="P1"), prerequisite="runtime/version/fixture-specific postcondition" if card=="P1" else "deterministic file verification")

@mcp.tool()
def tts_job_spec(script: str, language_code: str = "es-ES", voice_name: str = "Charon", style: str = "") -> dict[str, Any]:
    """Valida y prepara una especificación TTS; texto verbal separado de estilo y limitado a 6000 caracteres por lote."""
    if not script.strip(): raise ValueError("El guion está vacío")
    chunks=[script[i:i+6000] for i in range(0,len(script),6000)]
    jobs=[{"language_code":language_code,"voice_name":voice_name,"turns":[{"text":c,"style":style or None}]} for c in chunks]
    return result(jobs=jobs, chunks=len(jobs), checks={"verbatim_text":True,"no_speaker_labels":True,"max_chars_per_call":6000,"requires_voice_catalog_check":True})

SKILL_VALIDATOR_PATH = Path("/home/ubuntu/skills/skill-creator/scripts/quick_validate.py")
SKILL_VALIDATOR_TIMEOUT = 30
SKILL_VALIDATOR_ENV = {
    "PATH": os.defpath,
    "LANG": "C.UTF-8",
    "LC_ALL": "C.UTF-8",
    "PYTHONNOUSERSITE": "1",
    "PYTHONDONTWRITEBYTECODE": "1",
    "PYTHONIOENCODING": "utf-8",
}

def run_skill_validator(skill_path: Path, validator: Path | None = None) -> dict[str, Any]:
    """Run only the fixed validator with an isolated interpreter and minimal environment."""
    validator_path = (validator or SKILL_VALIDATOR_PATH).resolve()
    command = [sys.executable, "-I", str(validator_path), "--path", str(skill_path)]
    try:
        completed = subprocess.run(
            command,
            cwd=str(validator_path.parent),
            env=dict(SKILL_VALIDATOR_ENV),
            text=True,
            capture_output=True,
            timeout=SKILL_VALIDATOR_TIMEOUT,
            check=False,
        )
        return {
            "command": command,
            "returncode": completed.returncode,
            "stdout": completed.stdout[-8000:],
            "stderr": completed.stderr[-8000:],
        }
    except FileNotFoundError:
        return {"command": command, "returncode": None, "error": "not_found"}
    except subprocess.TimeoutExpired:
        return {"command": command, "returncode": None, "error": "timeout"}

@mcp.tool()
def skill_validate(skill_path: str) -> dict[str, Any]:
    """Valida una skill con el validador oficial si está instalado y devuelve evidencia."""
    p = safe_path(skill_path)
    if not SKILL_VALIDATOR_PATH.is_file():
        return result(valid=False, error="validator_not_found")
    out = run_skill_validator(p)
    return result(valid=out.get("returncode") == 0, probe=out)

@mcp.tool()
def continuous_improvement_check(project_path: str) -> dict[str, Any]:
    """Genera un registro de continuidad con baseline, estado y checks que deben repetirse en cada lote."""
    checks=["toolchain_current_versions","official_security_advisories","free_or_licensed_alternatives","compatibility","benchmark","rollback","tests","sbom","hash","release_verification"]
    data={"project":str(safe_path(project_path)),"checks":checks,"truth_status":"detectado","next_action":"research_then_select_smallest_verifiable_batch"}
    out=write_json("continuous-improvement.json",data); audit_event({"tool":"continuous_improvement_check","project":data["project"],"report":out}); return result(report=data, report_file=out)

@mcp.tool()
def dropbox_call(operation: str, path: str = "", query: str = "", recursive: bool = False, content: str = "", dry_run: bool = True) -> dict[str, Any]:
    """Puerta Dropbox opcional: account/list/search/metadata/revisions/shared_links/shared_link/create_folder/create_text; mutaciones exigen dry_run=false."""
    read_ops={"account","list","search","metadata","revisions","shared_links"}; write_ops={"shared_link","create_folder","create_text"}
    if operation not in read_ops|write_ops: raise ValueError(f"operation debe ser una de {sorted(read_ops|write_ops)}")
    if operation in write_ops and dry_run: return result(dry_run=True, operation=operation, would_change=True)
    d=DropboxAdapter()
    if operation=="account": data=d.account()
    elif operation=="list": data=d.list_folder(path,recursive)
    elif operation=="search": data=d.search(query,path)
    elif operation=="metadata": data=d.metadata(path)
    elif operation=="revisions": data=d.revisions(path)
    elif operation=="shared_links": data=d.shared_links(path)
    elif operation=="shared_link": data=d.shared_link(path)
    elif operation=="create_folder": data=d.create_folder(path)
    else: data=d.create_text(path,content)
    audit_event({"tool":"dropbox_call","operation":operation,"path":path}); return result(data=data, truth_status="probado")

@mcp.resource("unlimited-labs://policy")
def policy() -> str:
    return "Unlimited LABS separa detectado, probado, implementado, publicado y verificado_en_dispositivo; requiere hash, tests, evidencia y rollback."

def main(): mcp.run(transport="stdio")
if __name__ == "__main__": main()
