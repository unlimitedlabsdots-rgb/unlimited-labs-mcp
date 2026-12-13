# Unlimited LABS MCP

Servidor MCP coordinador modular para Unlimited LABS. Integra una puerta Dropbox opcional mediante la API oficial v2, inventarios y snapshots con hash, auditoría estática de APK, gates de reconstrucción, rutas de media/Premiere, preparación TTS, validación de skills, QA acotado y mejora continua.

## Alcance honesto

Este servidor no inventa acceso a Premiere, credenciales, endpoints ni fuente de la APK. Premiere queda enrutado por estado durable y solo se considera automatizado cuando existe un runtime/bridge probado con una postcondición observable. Si solo existe una APK compilada, el gate bloquea implementación, build y publicación de una release corregida.

## Instalación

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -e .
cp .env.example .env
```

Configura `UNLIMITED_LABS_WORKSPACE` con la raíz de trabajo. Para Dropbox, usa un token OAuth de una app propia en `DROPBOX_ACCESS_TOKEN`; no lo guardes en Git ni en informes. El servidor usa llamadas reales a Dropbox API v2 solo cuando se invoca `dropbox_call` y las mutaciones requieren `dry_run=false`.

## Ejecución MCP

```bash
unlimited-labs-mcp
# o
python -m unlimited_labs_mcp.server
```

En un host MCP por stdio, configura el comando con el entorno anterior. Para inspección local: `uv run mcp dev unlimited_labs_mcp/server.py`.

## Herramientas principales

`system_capabilities`, `project_inventory`, `project_snapshot`, `verify_hash`, `apk_static_audit`, `apk_reconstruction_gate`, `qa_probe`, `media_route`, `tts_job_spec`, `skill_validate`, `continuous_improvement_check` y `dropbox_call`.

## Pruebas multimedia

`python scripts/integration_media_smoke.py` genera únicamente fixtures efímeros, los concatena con FFmpeg, añade una pista de audio, inspecciona el resultado con ffprobe y verifica vídeo, audio, duración y ruta F1. La prueba no modifica medios del usuario ni afirma que exista un estado editable P1 de Premiere. Ese estado requiere Adobe Premiere, una versión comprobada y una postcondición observable dentro de un fixture real.

El workflow de GitHub Actions instala explícitamente FFmpeg/ffprobe antes de probar y ejecuta también `python scripts/continuity_check.py`. La ejecución remota de referencia `47204465655` terminó correctamente: `pytest` pasó con 4 pruebas y el gate de continuidad quedó en estado `probado`. El aviso de deprecación de Node.js de las acciones mantenidas por GitHub no afecta al resultado del proyecto y queda registrado como mantenimiento futuro.

## Dropbox cubierto

Cuenta actual, listado recursivo, búsqueda, metadatos, revisiones, carpetas y archivos de texto. La creación de enlaces compartidos queda temporalmente deshabilitada por seguridad hasta que el adaptador envíe una audiencia explícita y verifique los permisos efectivos devueltos por Dropbox. Para binarios grandes se recomienda conservar el Dropbox MCP oficial o un cliente SDK; esta primera versión evita reimplementar cargas por sesiones y deja esa ampliación como módulo compatible.

## Seguridad y evidencia

Las rutas locales quedan limitadas a `UNLIMITED_LABS_WORKSPACE`. Se registran eventos sin secretos en `.unlimited-labs/audit.jsonl`. `qa_probe` acepta solo los identificadores predefinidos `pytest`, `compileall`, `git_status` y `git_diff_check`; no acepta comandos arbitrarios del cliente y restringe `cwd` al workspace. `project_snapshot` crea archivos únicos con creación exclusiva y no sobrescribe snapshots previos. Antes de mutar proyectos usa `project_snapshot`; cada release debe añadir SBOM, hash, métricas, pruebas y rollback. Los informes distinguen estado de verdad y no convierten cadenas detectadas en funciones probadas.

La firma de `qa_probe` cambió: los clientes deben enviar `probe_id` en lugar de `command` y ya no deben enviar `destructive`. Consulta `SECURITY_HARDENING.md` para el alcance y las limitaciones.
