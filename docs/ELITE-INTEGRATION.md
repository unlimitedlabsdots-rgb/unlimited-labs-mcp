# Integración ELITE — SÚPER APP Mascotas

El proyecto llega con una APK compilada y un CIP, pero no con el proyecto fuente. El servidor puede verificar la integridad, inventariar, auditar ZIP/DEX/ABI/assets, crear snapshots y registrar decisiones. El gate `apk_reconstruction_gate` bloquea correcciones, build, publicación y verificación en dispositivo hasta que exista una fuente identificable y un build reproducible.

La auditoría ejecutada contra la APK real produjo 1.159.036.398 bytes y 1.566 entradas. El MCP detectó un corpus offline masivo, assets sin compresión y doble ABI. El detalle queda en `fixtures/apk-audit-baseline.json` dentro del paquete.

El contenido editorial, sanitario, ubicación, audio, imágenes y PII no deben salir a proveedores externos sin consentimiento. El MCP no convierte la presencia de Firebase, Gemini, Maps, tRPC, WebSockets o rutas Expo en prueba de funcionamiento; solo reporta lo observado y exige pruebas de runtime.

Para Dropbox, se recomienda usar el conector Dropbox disponible para búsqueda, extracción, Paper, revisiones, restauración, enlaces y archivos grandes. El adaptador incluido cubre una base API v2 con cuenta, listado, búsqueda, metadatos, revisiones, enlaces compartidos y operaciones de texto. Las dos capas pueden coexistir: Dropbox como sistema documental y Unlimited LABS como plano de control, manifiestos, hashes, gates y rollback.

Para Premiere, el servidor conserva la clasificación T0/F1/G1/M1/P1. Un proyecto Premiere editable solo puede marcarse probado después de verificar versión, fixture y postcondición observable. Para TTS, `tts_job_spec` prepara texto verbal, estilo separado, idioma, voz y lotes de 6.000 caracteres; la generación final debe pasar por el proveedor/runtime disponible y su evidencia de audio.
