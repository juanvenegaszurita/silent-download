"""PWA: manifiesto, iconos, service worker y enlaces de la página."""

import json
import shutil
import struct
import subprocess
import zlib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from silent_download import pwa, web


@pytest.fixture
def client():
    return TestClient(web.create_app())


# ---------------- PNG ----------------

def decode_png(data):
    """Lee un PNG RGBA de 8 bits: valida firma, CRC y datos; devuelve (ancho, alto, filas de píxeles)."""
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    pos, chunks = 8, {}
    while pos < len(data):
        (length,) = struct.unpack(">I", data[pos:pos + 4])
        tag, body = data[pos + 4:pos + 8], data[pos + 8:pos + 8 + length]
        (crc,) = struct.unpack(">I", data[pos + 8 + length:pos + 12 + length])
        assert crc == zlib.crc32(tag + body) & 0xFFFFFFFF, tag
        chunks.setdefault(tag, []).append(body)
        pos += 12 + length
    width, height, depth, ctype, *_ = struct.unpack(">IIBBBBB", chunks[b"IHDR"][0])
    assert (depth, ctype) == (8, 6)
    raw = zlib.decompress(b"".join(chunks[b"IDAT"]))
    stride = 1 + width * 4
    assert len(raw) == height * stride
    rows = []
    for y in range(height):
        assert raw[y * stride] == 0
        row = raw[y * stride + 1:(y + 1) * stride]
        rows.append([tuple(row[x * 4:x * 4 + 4]) for x in range(width)])
    return width, height, rows


@pytest.mark.parametrize("name,size", [(n, s) for n, (s, _) in pwa.ICONS.items()])
def test_icons_are_valid_pngs_with_the_declared_size(client, name, size):
    resp = client.get("/icons/" + name)
    assert resp.status_code == 200 and resp.headers["content-type"] == "image/png"
    assert "max-age" in resp.headers["cache-control"]
    w, h, _ = decode_png(resp.content)
    assert (w, h) == (size, size)


def test_icon_design_brand_color_ring_and_white_play_triangle():
    _, _, px = decode_png(pwa.render_icon(256, "any"))
    assert px[0][0][3] == 0  # esquinas transparentes (cuadrado redondeado)
    assert px[128][128][:3] == (255, 255, 255)  # triángulo «play» blanco en el centro
    assert px[128][int(256 * 0.5 + 256 * 0.32)][:3] == pwa.ACCENT_RGB  # anillo claro
    assert px[128][int(256 * 0.08)][:3] == pwa.BRAND_RGB and px[128][int(256 * 0.08)][3] == 255  # fondo


def test_maskable_and_apple_icons_are_full_bleed_and_opaque():
    for kind in ("maskable", "apple"):
        _, _, px = decode_png(pwa.render_icon(128, kind))
        assert px[0][0][3] == 255 and px[127][127][3] == 255  # sin esquinas transparentes: el sistema recorta
    # maskable: el dibujo queda dentro de la zona segura (círculo central del 80 %)
    _, _, px = decode_png(pwa.render_icon(200, "maskable"))
    margin = int(200 * 0.1)
    for y in list(range(margin)) + list(range(200 - margin, 200)):
        assert all(p[:3] in (pwa.BRAND_RGB, ) for p in px[y][:: 5]), y


def test_unknown_icon_is_404_and_does_not_leak_paths(client):
    for name in ("nada.png", "..%2Fweb.py", "icon-512.svg"):
        assert client.get("/icons/" + name).status_code in (404, 422)


def test_favicon_is_served_to_avoid_404_noise(client):
    resp = client.get("/favicon.ico")
    assert resp.status_code == 200 and resp.headers["content-type"] == "image/png"
    assert decode_png(resp.content)[:2] == (64, 64)


# ---------------- manifiesto ----------------

def test_manifest_has_what_browsers_require_to_offer_install(client):
    resp = client.get("/manifest.webmanifest")
    assert resp.status_code == 200 and resp.headers["content-type"].startswith("application/manifest+json")
    m = resp.json()
    for key in ("name", "short_name", "start_url", "scope", "display", "icons", "background_color", "theme_color", "id"):
        assert m.get(key), key
    assert m["display"] == "standalone" and m["start_url"].startswith(m["scope"])
    sizes = {(i["sizes"], i["purpose"]) for i in m["icons"]}
    assert ("192x192", "any") in sizes and ("512x512", "any") in sizes and ("512x512", "maskable") in sizes


def test_every_manifest_icon_and_shortcut_resolves(client):
    m = client.get("/manifest.webmanifest").json()
    for icon in m["icons"]:
        resp = client.get(icon["src"])
        assert resp.status_code == 200 and resp.headers["content-type"] == icon["type"]
        side = int(icon["sizes"].split("x")[0])
        assert decode_png(resp.content)[:2] == (side, side)
    tabs = {"#buscar", "#listas", "#descargas"}
    assert {s["url"].removeprefix("/") for s in m["shortcuts"]} == tabs  # cada acceso directo abre una pestaña real
    assert all(s["url"].startswith(m["scope"]) for s in m["shortcuts"])


# ---------------- service worker ----------------

def test_service_worker_headers_and_scope(client):
    resp = client.get("/sw.js")
    assert resp.status_code == 200 and resp.headers["content-type"].startswith("application/javascript")
    assert resp.headers["cache-control"] == "no-cache"  # el navegador debe comprobar si hay una versión nueva
    assert resp.headers["service-worker-allowed"] == "/"


def test_service_worker_version_follows_the_app_content(client):
    one = client.get("/sw.js").text
    assert "@@" not in one
    ver = pwa.version(web.PAGE, web.THEME_CSS, web.LOGIN_PAGE)
    assert f'"sd-shell-{ver}"' in one
    assert pwa.version(web.PAGE + " cambio", web.THEME_CSS, web.LOGIN_PAGE) != ver  # otra página, otra caché (y la vieja se borra)
    assert client.get("/sw.js").text == one  # estable entre peticiones


def test_service_worker_never_caches_api_or_auth(client):
    sw = client.get("/sw.js").text
    assert 'const NETWORK_ONLY = ["/api/", "/auth/", "/health"]' in sw
    assert "cache.put" in sw and "/api" not in sw.split("const NETWORK_ONLY")[0].split("const SHELL")[1]


@pytest.mark.skipif(shutil.which("node") is None, reason="Node no está instalado")
def test_service_worker_behaviour_with_node(client, tmp_path):
    source = tmp_path / "sw.js"
    source.write_text(client.get("/sw.js").text)
    result = subprocess.run(
        ["node", str(Path(__file__).parent / "sw_cases.js"), str(source)],
        capture_output=True, text=True, timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "TODOS OK" in result.stdout


# ---------------- página ----------------

def test_static_pwa_files_do_not_create_sessions(client):
    for path in ("/manifest.webmanifest", "/sw.js", "/favicon.ico", "/icons/icon-192.png"):
        resp = client.get(path)
        assert resp.status_code == 200 and "set-cookie" not in resp.headers, path


def test_page_links_manifest_icons_and_registers_the_service_worker(client):
    html = client.get("/").text
    for marker in ('<link rel="manifest" href="/manifest.webmanifest">', 'id="theme-color"',
                   '<link rel="apple-touch-icon" href="/icons/apple-touch-icon.png">',
                   'name="apple-mobile-web-app-capable"', 'name="mobile-web-app-capable"', "viewport-fit=cover",
                   'navigator.serviceWorker.register("/sw.js", { scope: "/" })', 'id="install-btn"',
                   "beforeinstallprompt", "appinstalled", 'id="offline-banner"'):
        assert marker in html, marker
    assert "window.isSecureContext" in html.split("navigator.serviceWorker.register")[0].split("PWA: service worker")[1]


def test_theme_color_follows_light_and_dark_theme(client):
    html = client.get("/").text
    assert 'meta.content = dark ? "#0f1415" : "#f7fafa"' in html
    assert pwa.THEME_LIGHT == "#f7fafa" and pwa.THEME_DARK == "#0f1415"


def test_offline_behaviour_keeps_local_music_available(client):
    html = client.get("/").text
    assert "Puedes seguir escuchando tus canciones descargadas" in html
    assert "Sin conexión con el servidor: ahora no se puede buscar" in html  # y no el «Failed to fetch» técnico
    assert "setConnection(false)" in html and "setConnection(true)" in html
    assert 'window.addEventListener("online"' in html and 'window.addEventListener("offline"' in html
    # sin conexión no se tapa la pantalla con errores si no había una descarga en curso
    assert "if (timer || submit.disabled) { show(\"error\", \"Se perdió la conexión" in html


def test_install_button_handles_ios_and_standalone(client):
    html = client.get("/").text
    assert "Añadir a pantalla de inicio" in html  # iOS no tiene el evento de instalación: se explica el paso a mano
    assert 'matchMedia("(display-mode: standalone)")' in html
    assert "installEvent.prompt()" in html and "installEvent = null" in html
