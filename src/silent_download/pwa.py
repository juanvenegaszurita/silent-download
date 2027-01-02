"""PWA: manifiesto, service worker e iconos.

Los iconos se dibujan en código (PNG RGBA escrito a mano, sin Pillow ni archivos binarios en el
repositorio) y se guardan en memoria tras la primera petición. Sin dependencias ni datos de paquete.
"""

import hashlib
import json
import struct
import zlib
from functools import lru_cache

THEME_LIGHT = "#f7fafa"
THEME_DARK = "#0f1415"
BRAND = "#005862"
BRAND_RGB = (0, 88, 98)
ACCENT_RGB = (133, 211, 223)
WHITE_RGB = (255, 255, 255)

# nombre de archivo -> (tamaño en px, tipo)
#   any: cuadrado redondeado con esquinas transparentes; maskable: a sangre (el sistema recorta);
#   apple: a sangre y opaco (iOS redondea él mismo)
ICONS = {
    "icon-192.png": (192, "any"),
    "icon-512.png": (512, "any"),
    "icon-maskable-512.png": (512, "maskable"),
    "apple-touch-icon.png": (180, "apple"),
    "favicon-64.png": (64, "any"),
}


def manifest() -> dict:
    return {
        "id": "/",
        "name": "Silent Download",
        "short_name": "Silent Download",
        "description": "Reproductor de música y descargas de YouTube: biblioteca, listas y reproducción sin conexión.",
        "lang": "es",
        "dir": "ltr",
        "start_url": "/",
        "scope": "/",
        "display": "standalone",
        "display_override": ["standalone", "minimal-ui"],
        "background_color": THEME_LIGHT,
        "theme_color": BRAND,
        "categories": ["music", "entertainment"],
        "icons": [
            {"src": "/icons/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
            {"src": "/icons/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
            {"src": "/icons/icon-maskable-512.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
        ],
        "shortcuts": [
            {"name": "Buscar", "short_name": "Buscar", "url": "/#buscar", "description": "Buscar música y videos"},
            {"name": "Biblioteca", "short_name": "Biblioteca", "url": "/#listas", "description": "Tus listas y descargas"},
            {"name": "Descargas", "short_name": "Descargas", "url": "/#descargas", "description": "Descargar desde un enlace"},
        ],
    }


def manifest_json() -> str:
    return json.dumps(manifest(), ensure_ascii=False, indent=2)


# ---------------------------------------------------------------------------
# Service worker
# ---------------------------------------------------------------------------

SHELL = ["/", "/theme.css", "/manifest.webmanifest", "/icons/icon-192.png", "/icons/icon-512.png"]

SW_TEMPLATE = """/* Silent Download - service worker (@@VERSION@@)
 * Guarda solo el «caparazón» de la página (HTML, tema e iconos) para abrirla sin conexión.
 * Nunca toca /api, /auth ni /health: los datos de cada sesión siempre se piden a la red. */
const CACHE = "sd-shell-@@VERSION@@";
const SHELL = @@SHELL@@;
const NETWORK_ONLY = ["/api/", "/auth/", "/health"];

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(CACHE).then((cache) => precache(cache)).then(() => self.skipWaiting()));
});

// Descarga forzada: «reload» se salta la caché HTTP del navegador, así lo guardado es siempre lo último del servidor.
async function precache(cache) {
  await Promise.all(SHELL.map(async (path) => {
    const resp = await fetch(new Request(self.location.origin + path, { cache: "reload" }));
    if (!resp || !resp.ok) { throw new Error("No se pudo descargar " + path); }
    if (!isLogin(resp)) { await cache.put(path, resp); }  // sin sesión «/» es el login: no se guarda como aplicación
  }));
}

function isLogin(resp) { return !!(resp.headers && resp.headers.get("X-SD-Page") === "login"); }

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => k.startsWith("sd-shell-") && k !== CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

async function networkFirst(request) {
  const cache = await caches.open(CACHE);
  try {
    const fresh = await fetch(request);
    // siempre se guarda como «/», sea cual sea la query o el #; la pantalla de login no (no es la aplicación)
    if (fresh && fresh.ok && !isLogin(fresh)) { cache.put("/", fresh.clone()); }
    return fresh;
  } catch (err) {
    const cached = await cache.match("/", { ignoreSearch: true });
    if (cached) { return cached; }
    throw err;
  }
}

async function staleWhileRevalidate(request) {
  const cache = await caches.open(CACHE);
  const cached = await cache.match(request, { ignoreSearch: true });
  const refresh = fetch(request)
    .then((resp) => { if (resp && resp.ok) { cache.put(request, resp.clone()); } return resp; })
    .catch(() => cached);
  return cached || refresh;
}

self.addEventListener("fetch", (event) => {
  const request = event.request;
  if (request.method !== "GET") { return; }
  const url = new URL(request.url);
  if (url.origin !== self.location.origin) { return; }  // YouTube y demás: no son nuestros
  if (NETWORK_ONLY.some((p) => url.pathname === p || url.pathname.startsWith(p))) { return; }
  if (request.mode === "navigate") { event.respondWith(networkFirst(request)); return; }
  if (SHELL.includes(url.pathname)) { event.respondWith(staleWhileRevalidate(request)); }
});
"""


def version(*parts: str) -> str:
    """Huella corta del contenido de la app: al cambiar la página cambia el service worker y se renueva la caché."""
    digest = hashlib.sha1()
    for part in parts:
        digest.update(part.encode())
    digest.update(manifest_json().encode())
    return digest.hexdigest()[:10]


def sw_source(ver: str) -> str:
    return SW_TEMPLATE.replace("@@VERSION@@", ver).replace("@@SHELL@@", json.dumps(SHELL))


# ---------------------------------------------------------------------------
# Iconos
# ---------------------------------------------------------------------------

def _clamp(v: float) -> float:
    return 0.0 if v < 0 else 1.0 if v > 1 else v


def _blend(dst, src, alpha):
    """Mezcla `src` (r, g, b) sobre `dst` (r, g, b, a) con cobertura `alpha`."""
    da = dst[3]
    out_a = alpha + da * (1 - alpha)
    if out_a <= 0:
        return (0.0, 0.0, 0.0, 0.0)
    return tuple((src[i] * alpha + dst[i] * da * (1 - alpha)) / out_a for i in range(3)) + (out_a,)


def render_icon(size: int, kind: str) -> bytes:
    """PNG RGBA del icono: anillo claro con un «play» blanco sobre el color de la marca."""
    full_bleed = kind in ("maskable", "apple")
    scale = 0.78 if kind == "maskable" else 1.0  # maskable: lo importante queda dentro del círculo seguro (80 %)
    radius_bg = 0.0 if full_bleed else 0.22
    ring_r, ring_t = 0.32 * scale, 0.05 * scale
    # triángulo «play» (convexo): vértices en coordenadas de 0 a 1, centrado ópticamente
    tri = [(0.5 - 0.09 * scale + 0.02, 0.5 - 0.17 * scale), (0.5 - 0.09 * scale + 0.02, 0.5 + 0.17 * scale),
           (0.5 + 0.17 * scale + 0.02, 0.5)]
    edges = []
    for i in range(3):
        (x1, y1), (x2, y2) = tri[i], tri[(i + 1) % 3]
        ex, ey = x2 - x1, y2 - y1
        length = (ex * ex + ey * ey) ** 0.5
        edges.append((ey / length, -ex / length, x1, y1))  # normal hacia fuera (orientación antihoraria en pantalla)
    # orientar las normales hacia fuera usando el centro del triángulo
    cx = sum(p[0] for p in tri) / 3
    cy = sum(p[1] for p in tri) / 3
    edges = [(nx, ny, x1, y1) if nx * (cx - x1) + ny * (cy - y1) < 0 else (-nx, -ny, x1, y1) for nx, ny, x1, y1 in edges]

    rows = bytearray()
    inv = 1.0 / size
    for py in range(size):
        rows.append(0)  # filtro PNG: ninguno
        y = (py + 0.5) * inv
        for px in range(size):
            x = (px + 0.5) * inv
            if full_bleed:
                bg_cov = 1.0
            else:  # cuadrado redondeado (distancia con signo)
                qx, qy = abs(x - 0.5) - (0.5 - radius_bg), abs(y - 0.5) - (0.5 - radius_bg)
                outside = (max(qx, 0) ** 2 + max(qy, 0) ** 2) ** 0.5
                d = outside + min(max(qx, qy), 0) - radius_bg
                bg_cov = _clamp(0.5 - d * size)
            pix = (BRAND_RGB[0], BRAND_RGB[1], BRAND_RGB[2], bg_cov) if bg_cov > 0 else (0.0, 0.0, 0.0, 0.0)
            if bg_cov > 0:
                dist = ((x - 0.5) ** 2 + (y - 0.5) ** 2) ** 0.5
                ring_cov = _clamp(0.5 - (abs(dist - ring_r) - ring_t / 2) * size)
                if ring_cov > 0:
                    pix = _blend(pix, ACCENT_RGB, ring_cov)
                d_tri = max(nx * (x - x1) + ny * (y - y1) for nx, ny, x1, y1 in edges)
                tri_cov = _clamp(0.5 - d_tri * size)
                if tri_cov > 0:
                    pix = _blend(pix, WHITE_RGB, tri_cov)
            rows += bytes((round(pix[0]), round(pix[1]), round(pix[2]), round(pix[3] * 255)))
    return _png(size, size, bytes(rows))


def _chunk(tag: bytes, data: bytes) -> bytes:
    body = tag + data
    return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)


def _png(width: int, height: int, raw_rows: bytes) -> bytes:
    header = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)  # 8 bits, RGBA
    return (b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", header) + _chunk(b"IDAT", zlib.compress(raw_rows, 9))
            + _chunk(b"IEND", b""))


@lru_cache(maxsize=None)
def icon_png(name: str) -> bytes | None:
    spec = ICONS.get(name)
    return render_icon(*spec) if spec else None
