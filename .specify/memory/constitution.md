<!--
Sync Impact Report
- Version change: 1.0.0 → 1.1.0
- Principios modificados: I. "CLI de Texto Simple" → I. "Interfaces Delgadas sobre Lógica Compartida"
  (la CLI se mantiene; se permite además una interfaz web que reutiliza la misma lógica)
- Secciones añadidas: ninguna (se amplía "Restricciones Técnicas y de Seguridad" con reglas de la interfaz web)
- Secciones eliminadas: ninguna
- TODOs diferidos: ninguno
-->
# Silent Download Constitution

## Core Principles

### I. Interfaces Delgadas sobre Lógica Compartida
La herramienta MUST ofrecer una CLI: argumentos → stdout, errores → stderr, con códigos de salida
distintos de cero ante fallo. La CLI MUST seguir soportada y estable. Se PERMITE además una
interfaz web (FastAPI con HTML simple, sin paso de compilación de JavaScript). Toda interfaz
(`cli.py`, la web) MUST limitarse a recoger entradas y presentar salidas; la lógica vive en
módulos compartidos (`config`, `downloader`, `validators`, `errors`) y las interfaces MUST
reutilizarlos sin duplicarlos.
Rationale: separa responsabilidades, evita divergencias entre interfaces y mantiene cada módulo
comprobable por separado.

### II. Test-First (NON-NEGOTIABLE)
Todo comportamiento nuevo o corregido MUST tener pruebas pytest escritas antes de la
implementación y vistas fallar (Red-Green-Refactor). Las pruebas MUST mockear `yt-dlp` y
MUST NOT acceder a la red ni a YouTube.
Rationale: las pruebas deben ser rápidas, deterministas y ejecutables sin conexión.

### III. Validación de Entradas y Errores Claros
La URL y la ruta de salida MUST validarse en `validators.py` antes de invocar a `yt-dlp`. Los
fallos esperados MUST usar excepciones propias de `errors.py` y mostrar un mensaje accionable
al usuario, sin trazas de Python, en cualquier interfaz.
Rationale: el usuario debe entender qué corregir sin leer código.

### IV. Contrato de Destino Estable
La carpeta de destino MUST resolverse con la precedencia `--output` > `SILENT_DOWNLOAD_DIR` >
`~/Downloads/silent-download`, y crearse si no existe. Cambiar esta precedencia o las opciones
de la CLI (`--video`, `--audio`, `--output`) es un cambio incompatible y MUST seguir la política
de versionado de Governance.
Rationale: los scripts de los usuarios dependen de este comportamiento.

### V. Simplicidad y Uso Legítimo
Se MUST aplicar YAGNI: no añadir dependencias ni abstracciones sin necesidad demostrada;
`yt-dlp` es el único motor de descarga. La documentación MUST mantener el aviso de usar la
herramienta solo con contenido propio o con derecho a descarga y de respetar los términos de
servicio de YouTube. La herramienta MUST NOT incluir funciones para eludir DRM ni restricciones
de acceso.
Rationale: reduce el mantenimiento y el riesgo legal.

## Restricciones Técnicas y de Seguridad

- Python 3.11+; ffmpeg MUST estar en el PATH para MP3 y para unir video y audio.
- Formatos de salida: MP4 (video) y MP3 (audio).
- Las rutas y URLs MUST pasarse a `yt-dlp` mediante su API o como argumentos, nunca
  interpoladas en comandos de shell.
- MUST NOT almacenar credenciales ni cookies en el repositorio.
- La interfaz web MUST NOT incluir autenticación propia; la protección de acceso es
  responsabilidad del despliegue (p. ej. Coolify o un proxy). El README MUST advertir de que
  la interfaz web sin protección permite a cualquiera con acceso a la URL descargar contenido
  desde el servidor.
- La interfaz web MUST guardar las descargas en el servidor, en la carpeta resuelta según el
  principio IV, y MUST NOT ofrecer descarga de los archivos al navegador.

## Flujo de Desarrollo y Calidad

- Todo cambio MUST pasar `pytest` antes de fusionarse.
- Las funcionalidades MUST seguir el flujo Spec Kit: especificación → plan → tareas →
  implementación.
- Tras modificar código se MUST ejecutar `graphify update .` para mantener el grafo al día.
- Los cambios de comportamiento MUST reflejarse en `README.md`.

## Governance

Esta constitución prevalece sobre otras prácticas del proyecto. Las enmiendas MUST
documentarse en un cambio revisado, incluir el motivo y, si afectan a código existente, un plan
de migración. El versionado es semántico: MAJOR para eliminar o redefinir principios de forma
incompatible, MINOR para añadir principios o ampliar guía de forma material, PATCH para
aclaraciones. Cada revisión de cambios MUST verificar el cumplimiento de los principios y
justificar cualquier complejidad añadida. Guía operativa adicional: `CLAUDE.md` y `README.md`.

**Version**: 1.1.0 | **Ratified**: 2026-12-16 | **Last Amended**: 2026-12-16
