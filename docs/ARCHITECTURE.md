# Arquitectura v0.1

Unlimited LABS MCP es un coordinador, no un sustituto de cada aplicación. La capa de control mantiene contratos y evidencia; los adaptadores delegan en Dropbox API v2, FFmpeg/medios, TTS, el validador oficial de skills y herramientas Android disponibles en el entorno.

Los dominios se separan en: archivos/proyectos; Dropbox; APK/Android; media/Premiere; TTS; skills; QA/seguridad/rendimiento; y mejora continua. El contrato transversal exige un estado de verdad (`detectado`, `probado`, `implementado`, `publicado`, `verificado_en_dispositivo`), inventario, hash, pruebas, métricas y rollback.

La primera versión prioriza operaciones read-only y dry-run. La integración Dropbox cubre cuenta, búsqueda, listado, metadatos, revisiones, enlaces compartidos y creación básica. El adaptador puede ampliarse con sesiones de upload, restore, Paper y extracción usando las capacidades del conector Dropbox disponible, sin duplicarlas dentro del núcleo.

El caso SÚPER APP Mascotas queda modelado como proyecto de reconstrucción: con la APK actual se permiten auditoría e inventario; para implementar se requiere fuente identificable, build reproducible y gates de seguridad, rendimiento, calidad, accesibilidad y release.
