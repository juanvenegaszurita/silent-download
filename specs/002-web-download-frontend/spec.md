# Feature Specification: Interfaz web para solicitar descargas

**Feature Branch**: `002-web-download-frontend`

**Created**: 2026-12-16

**Status**: Draft

**Input**: User description: "Crear un front web para ingresar los datos que requiere el servicio de descarga: URL de YouTube, tipo (video MP4 o audio MP3) y carpeta de destino opcional. Backend FastAPI con HTML simple sin build de JS, reutilizando la lógica existente. Sin autenticación en la app. Las descargas se guardan en el servidor, sin botón de descarga al navegador. Debe mostrar el estado/resultado de la descarga y errores claros. Actualizar el Dockerfile para arrancar el servidor web, exponer un puerto y healthcheck, y documentar en el README la advertencia de acceso sin protección."

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Solicitar una descarga desde el navegador (Priority: P1)

Como operador, quiero abrir una página web, pegar la URL de un video de YouTube, elegir video o audio y enviar el formulario, para descargar el contenido al servidor sin usar una terminal.

**Why this priority**: Es el objetivo de la feature: sustituir la terminal por un formulario.

**Independent Test**: Abrir la página, enviar una URL válida con tipo "audio" y comprobar que el archivo aparece en la carpeta de destino del servidor y que la página informa del éxito.

**Acceptance Scenarios**:

1. **Given** la página abierta, **When** el operador envía una URL de YouTube válida y elige "video", **Then** se descarga el MP4 en la carpeta de destino del servidor y la página muestra un mensaje de éxito con el nombre del archivo.
2. **Given** la página abierta, **When** el operador elige "audio" y envía, **Then** se guarda un MP3 y se informa del éxito.
3. **Given** una descarga en curso, **When** el operador mira la página, **Then** ve que la descarga está en progreso y no puede enviar una segunda solicitud hasta que termine.

---

### User Story 2 - Entender los errores (Priority: P2)

Como operador, quiero recibir mensajes claros cuando algo falla, para saber qué corregir sin leer registros.

**Why this priority**: Evita la frustración con entradas inválidas o fallos de carpeta o red.

**Independent Test**: Enviar una URL que no es de YouTube y comprobar que la página muestra un mensaje en español sin trazas técnicas.

**Acceptance Scenarios**:

1. **Given** el formulario, **When** se envía una URL que no es de YouTube, **Then** se muestra "No es una URL de YouTube válida" y no se inicia ninguna descarga.
2. **Given** el formulario, **When** se envía con la URL vacía, **Then** se indica que la URL es obligatoria.
3. **Given** una carpeta de destino sin permiso de escritura, **When** se envía, **Then** se muestra el mensaje de permisos y se conservan los datos del formulario.
4. **Given** un fallo de la descarga (red, video no disponible), **When** termina, **Then** se muestra un mensaje de error comprensible, sin trazas de Python.

---

### User Story 3 - Elegir la carpeta de destino (Priority: P3)

Como operador, quiero indicar opcionalmente una carpeta de destino, para organizar las descargas.

**Why this priority**: Hay un valor por defecto funcional; es una comodidad.

**Independent Test**: Enviar una descarga con una carpeta y comprobar que el archivo está en ella; sin carpeta, que está en la carpeta por defecto del servidor.

**Acceptance Scenarios**:

1. **Given** el formulario con carpeta de destino vacía, **When** se envía, **Then** se usa la carpeta configurada en el servidor (`SILENT_DOWNLOAD_DIR` o la de por defecto).
2. **Given** una carpeta indicada, **When** se envía, **Then** el archivo se guarda en ella y se crea si no existe.

---

### User Story 4 - Desplegar la interfaz en Coolify (Priority: P4)

Como operador, quiero que el contenedor arranque la interfaz web y compruebe su salud, para exponerla desde Coolify.

**Why this priority**: Sin despliegue la interfaz no está disponible en el servidor.

**Independent Test**: Construir y arrancar la imagen; la página responde y el contenedor figura como sano.

**Acceptance Scenarios**:

1. **Given** la imagen desplegada, **When** el operador abre la URL del servicio, **Then** ve el formulario.
2. **Given** el contenedor en ejecución, **When** Coolify comprueba su salud, **Then** el servicio figura como sano.
3. **Given** el README, **When** el operador lo lee, **Then** encuentra una advertencia clara de que cualquiera con acceso a la URL puede descargar desde el servidor y de que debe protegerse en el despliegue.

---

### Edge Cases

- Una descarga larga: la página mantiene el estado "en curso" y muestra el resultado al terminar, aunque tarde minutos.
- Dos operadores a la vez: solo se admite una descarga simultánea; la segunda recibe el mensaje "Hay una descarga en curso, inténtalo de nuevo al terminar".
- El operador recarga o cierra la página durante la descarga: la descarga sigue en el servidor y, al volver, puede ver el estado actual.
- Carpeta de destino con una ruta relativa o fuera de lo permitido: se rechaza con un mensaje claro (ver Assumptions).
- URL de lista de reproducción o de un video con restricciones: se informa de que no se pudo descargar.
- Campos con espacios al inicio o final: se limpian antes de validar.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: El sistema MUST ofrecer una página web con un formulario para ingresar la URL de YouTube, elegir entre video (MP4) y audio (MP3), e indicar opcionalmente la carpeta de destino.
- **FR-002**: El sistema MUST validar la URL y la carpeta antes de iniciar la descarga, con las mismas reglas que la CLI.
- **FR-003**: El sistema MUST resolver la carpeta de destino con la misma precedencia que la CLI: carpeta indicada > `SILENT_DOWNLOAD_DIR` > valor por defecto, y crearla si no existe.
- **FR-004**: El sistema MUST guardar los archivos en el servidor y MUST NOT ofrecer su descarga al navegador.
- **FR-005**: El sistema MUST mostrar el estado de la descarga (en curso, completada, con error) y, al completar, el nombre del archivo guardado.
- **FR-006**: El sistema MUST mostrar los errores con un mensaje claro en español, sin trazas técnicas.
- **FR-007**: El sistema MUST admitir una sola descarga activa a la vez e informar claramente si se solicita otra.
- **FR-008**: La interfaz MUST reutilizar la lógica existente de la CLI sin duplicarla, y la CLI MUST seguir funcionando igual.
- **FR-009**: La interfaz MUST funcionar sin autenticación propia ni cuentas de usuario.
- **FR-010**: La imagen del contenedor MUST arrancar la interfaz web, exponer un único puerto y declarar una comprobación de salud.
- **FR-011**: El contenedor MUST seguir ejecutándose sin privilegios de administrador y conservar las descargas en la carpeta persistente.
- **FR-012**: El README MUST documentar cómo usar la interfaz, cómo desplegarla y la advertencia de que, sin protección en el despliegue, cualquiera con acceso a la URL puede descargar contenido desde el servidor. MUST mantener el aviso de uso legítimo.

### Key Entities

- **Solicitud de descarga**: URL, tipo (video o audio) y carpeta de destino opcional, enviadas por el operador.
- **Estado de la descarga**: en curso, completada o con error, con el nombre del archivo o el mensaje de error.
- **Carpeta de destino**: ubicación en el servidor donde se guarda el archivo.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: Un operador completa una solicitud (pegar URL, elegir tipo, enviar) en menos de 30 segundos, sin conocimientos de terminal.
- **SC-002**: El 100 % de las entradas inválidas (URL vacía, URL no de YouTube, carpeta sin permiso) muestra un mensaje comprensible sin trazas técnicas.
- **SC-003**: El resultado de cada descarga (éxito con el nombre del archivo, o error) se muestra en la página en menos de 5 segundos tras terminar.
- **SC-004**: El 100 % de las solicitudes mientras hay una descarga activa recibe un aviso claro y no inicia una segunda descarga.
- **SC-005**: La página carga en menos de 2 segundos en una conexión normal.
- **SC-006**: La CLI conserva el 100 % de su comportamiento anterior.
- **SC-007**: El servicio figura como sano en Coolify en menos de 1 minuto tras arrancar.

## Assumptions

- La interfaz está pensada para un solo operador o un grupo pequeño y de confianza; se admite una descarga simultánea.
- La carpeta de destino que escribe el operador MUST estar dentro de la carpeta de descargas del servidor; las rutas fuera de ella se rechazan, para evitar escribir en lugares arbitrarios del servidor.
- No se añaden cuentas, historial persistente, cola de descargas ni botón de descarga al navegador; el estado se conserva mientras el servicio esté en ejecución.
- La protección de acceso es responsabilidad del despliegue (Coolify o un proxy), según la constitución v1.1.0.
- El servicio se despliega en Coolify con el build pack Dockerfile y un volumen persistente en `/downloads`, como en la feature 001. Esta feature sustituye la regla "sin puertos" de la 001 por un único puerto web.
- El idioma de la interfaz es español.
- Se mantiene el uso legítimo: contenido propio o con derecho a descarga.
