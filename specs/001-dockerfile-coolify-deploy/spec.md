# Feature Specification: Despliegue en contenedor para Coolify

**Feature Branch**: `001-dockerfile-coolify-deploy`

**Created**: 2026-12-16

**Status**: Draft

**Input**: User description: "crear dockerfile para desplegarlo en coolify. si es necesario un docker compose solo hazlo"

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Desplegar la herramienta en Coolify (Priority: P1)

Como operador, quiero conectar el repositorio a Coolify y que construya y levante la herramienta sin pasos manuales adicionales, para tenerla disponible en mi servidor.

**Why this priority**: Sin una imagen que se construya y arranque correctamente en Coolify no existe despliegue.

**Independent Test**: Crear un recurso en Coolify apuntando al repositorio; la construcción termina con éxito y el servicio queda en estado "en ejecución" sin reinicios continuos.

**Acceptance Scenarios**:

1. **Given** un repositorio limpio y un servidor Coolify, **When** el operador lanza el despliegue, **Then** la construcción finaliza sin errores y el servicio permanece en ejecución.
2. **Given** el servicio desplegado, **When** el operador abre una terminal en el contenedor, **Then** el comando `silent-download` está disponible junto con sus dependencias (incluido ffmpeg).

---

### User Story 2 - Descargar contenido y conservarlo (Priority: P2)

Como operador, quiero ejecutar descargas de video o audio dentro del contenedor y que los archivos sobrevivan a reinicios y nuevos despliegues.

**Why this priority**: Descargar es el propósito de la herramienta; perder los archivos en cada redespliegue la haría inútil.

**Independent Test**: Descargar un audio desde la terminal del contenedor, redesplegar y comprobar que el archivo sigue en la carpeta de destino.

**Acceptance Scenarios**:

1. **Given** el servicio en ejecución, **When** el operador ejecuta una descarga de video o audio, **Then** el archivo se guarda en la carpeta de destino persistente.
2. **Given** archivos descargados, **When** se redespliega o reinicia el servicio, **Then** los archivos siguen presentes.

---

### User Story 3 - Configurar sin modificar código (Priority: P3)

Como operador, quiero ajustar la carpeta de destino mediante variables de entorno desde el panel de Coolify.

**Why this priority**: Mejora la comodidad, pero hay un valor por defecto funcional.

**Independent Test**: Definir `SILENT_DOWNLOAD_DIR` en el panel, redesplegar y verificar que las descargas van a esa carpeta.

**Acceptance Scenarios**:

1. **Given** una variable `SILENT_DOWNLOAD_DIR` definida en Coolify, **When** se ejecuta una descarga sin `--output`, **Then** el archivo se guarda en esa carpeta.

---

### Edge Cases

- Si el volumen persistente no es escribible por el usuario del contenedor, la descarga MUST fallar con un mensaje claro, no con una traza.
- Si el servidor no tiene acceso a Internet durante la construcción, la construcción falla con un error identificable.
- Si el contenedor se reinicia en mitad de una descarga, los archivos completos previos se conservan y la descarga interrumpida puede repetirse.
- Si no se define ninguna variable de entorno, se usa la carpeta por defecto persistente.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: El repositorio MUST incluir lo necesario para que Coolify construya una imagen de la herramienta sin pasos manuales.
- **FR-002**: La imagen MUST incluir la herramienta, sus dependencias y ffmpeg, de modo que video (MP4) y audio (MP3) funcionen.
- **FR-003**: El servicio MUST permanecer en ejecución tras el despliegue para poder abrir una terminal y lanzar descargas, ya que la herramienta es de línea de comandos y termina tras cada descarga.
- **FR-004**: Las descargas MUST guardarse en una carpeta persistente que sobreviva a reinicios y redespliegues.
- **FR-005**: La carpeta de destino MUST poder configurarse con `SILENT_DOWNLOAD_DIR`, respetando la precedencia `--output` > variable > valor por defecto.
- **FR-006**: El contenedor MUST ejecutarse sin privilegios de administrador.
- **FR-007**: La imagen MUST excluir archivos innecesarios o sensibles (entornos virtuales, `.git`, cachés, secretos).
- **FR-008**: El repositorio MUST incluir una definición multi-servicio solo si Coolify la necesita para declarar el volumen persistente y el servicio; en otro caso, no se añadirá.
- **FR-009**: El README MUST documentar cómo desplegar en Coolify, configurar variables, montar el almacenamiento persistente y ejecutar una descarga.
- **FR-010**: El despliegue MUST NOT exponer puertos ni servicios de red, porque la herramienta no ofrece interfaz de red.

### Key Entities

- **Imagen de la herramienta**: artefacto construido con la CLI y sus dependencias.
- **Almacenamiento persistente de descargas**: carpeta que conserva los archivos entre despliegues.
- **Configuración de entorno**: variables definidas por el operador, principalmente la carpeta de destino.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: Un operador despliega la herramienta desde cero en Coolify en menos de 10 minutos sin editar archivos.
- **SC-002**: El 100 % de los despliegues sobre un repositorio sin cambios termina en estado "en ejecución".
- **SC-003**: Tras 3 redespliegues consecutivos, el 100 % de los archivos descargados sigue disponible.
- **SC-004**: Un operador ejecuta su primera descarga en menos de 2 minutos desde que el servicio está en ejecución, siguiendo solo el README.
- **SC-005**: Ninguna ejecución del contenedor usa privilegios de administrador.

## Assumptions

- El operador tiene un servidor Coolify con acceso al repositorio y a Internet.
- La herramienta se usa como CLI mediante una terminal en el contenedor; no se añade API web ni programación de descargas.
- En la fase de plan se decide si basta un solo contenedor o si Coolify requiere una definición multi-servicio.
- Se mantiene el uso legítimo: contenido propio o con derecho a descarga, según la constitución.
- El operador monta el volumen persistente en Coolify sobre la carpeta de descargas del contenedor.
