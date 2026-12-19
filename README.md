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

`system_capabilities`, `project_inventory`, `project_snapshot`, `verify_hash`, `apk_static_audit`, `apk_reconstruction_gate`, `media_route`, `tts_job_spec`, `skill_validate`, `continuous_improvement_check` y `dropbox_call`.

La herramienta pública `qa_probe` fue retirada: no se expone ejecución de comandos arbitrarios controlados por el cliente MCP. `skill_validate` ejecuta únicamente el validador fijo mediante `sys.executable -I`, desde el directorio del validador, con un entorno mínimo sin tokens del servidor ni `PYTHONPATH` heredado y un timeout de 30 segundos. No se expone ejecución de comandos arbitrarios; el helper anterior `run_probe` ya no participa en esta ruta.

## Pruebas multimedia

`python scripts/integration_media_smoke.py` genera únicamente fixtures efímeros, los concatena con FFmpeg, añade una pista de audio, inspecciona el resultado con ffprobe y verifica vídeo, audio, duración y ruta F1. La prueba no modifica medios del usuario ni afirma que exista un estado editable P1 de Premiere. Ese estado requiere Adobe Premiere, una versión comprobada y una postcondición observable dentro de un fixture real.

El workflow de GitHub Actions instala explícitamente FFmpeg/ffprobe antes de probar y ejecuta también `python scripts/continuity_check.py`. La ejecución remota de referencia `47204465655` terminó correctamente: `pytest` pasó con 4 pruebas y el gate de continuidad quedó en estado `probado`. El aviso de deprecación de Node.js de las acciones mantenidas por GitHub no afecta al resultado del proyecto y queda registrado como mantenimiento futuro.

## Dropbox cubierto

Cuenta actual, listado recursivo, búsqueda, metadatos, revisiones, enlaces compartidos, carpetas y archivos de texto. Para binarios grandes se recomienda conservar el Dropbox MCP oficial o un cliente SDK; esta primera versión evita reimplementar cargas por sesiones y deja esa ampliación como módulo compatible.

## Seguridad y evidencia

Las rutas locales quedan limitadas a `UNLIMITED_LABS_WORKSPACE`. Se registran eventos sin secretos en `.unlimited-labs/audit.jsonl`. Antes de mutar proyectos usa `project_snapshot`; cada release debe añadir SBOM, hash, métricas, pruebas y rollback. Los informes distinguen estado de verdad y no convierten cadenas detectadas en funciones probadas.

### Shared links de Dropbox — SEC-235
La operación de solo lectura `dropbox_call(shared_links)` consulta los enlaces directos existentes de una ruta (`direct_only=true`) para inspeccionar permisos y visibilidad resuelta; no crea ni modifica enlaces. Debe usarse antes de cualquier cambio de sharing y sin volcar URLs sensibles en registros públicos.


La operación `dropbox_call(shared_link)` crea enlaces con audiencia `no_one`, acceso `viewer` y descargas deshabilitadas. El enlace no concede acceso a personas nuevas: solo podrán abrirlo quienes ya tengan permiso sobre el archivo o carpeta. No se debe cambiar a audiencia pública, de equipo o con contraseña sin una decisión explícita de producto y revisión de seguridad. Dropbox establece que omitir `settings` hace que la visibilidad solicitada por defecto sea pública, sujeta a las políticas del equipo/carpeta.
