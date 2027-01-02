"""Detección de versiones nuevas: la página conoce su versión, el servidor la publica y la recarga es segura."""

import re
import shutil
import subprocess

import pytest
from fastapi.testclient import TestClient

from silent_download import pwa, web


def version_in(html):
    return re.search(r'const APP_VERSION = "([^"]+)"', html).group(1)


def test_page_embeds_the_same_version_the_server_and_service_worker_publish():
    client = TestClient(web.create_app())
    html = client.get("/").text
    latest = client.get("/api/version").json()["version"]
    assert "@@" not in html
    assert version_in(html) == latest == pwa.version(web.PAGE, web.THEME_CSS, web.LOGIN_PAGE)
    assert f'"sd-shell-{latest}"' in client.get("/sw.js").text


def test_version_endpoint_is_never_cached_and_creates_no_session():
    resp = TestClient(web.create_app()).get("/api/version")
    assert resp.status_code == 200 and resp.headers["cache-control"] == "no-store"
    assert "set-cookie" not in resp.headers


def test_page_is_revalidated_every_time():
    assert TestClient(web.create_app()).get("/").headers["cache-control"] == "no-cache"


def test_new_app_content_means_new_version_everywhere(monkeypatch):
    before = TestClient(web.create_app())
    old = before.get("/api/version").json()["version"]
    monkeypatch.setattr(web, "PAGE", web.PAGE + "<!-- cambio -->")
    after = TestClient(web.create_app())
    new = after.get("/api/version").json()["version"]
    assert new != old
    assert version_in(after.get("/").text) == new and f'"sd-shell-{new}"' in after.get("/sw.js").text


def test_install_step_bypasses_the_http_cache():
    sw = TestClient(web.create_app()).get("/sw.js").text
    assert '{ cache: "reload" }' in sw and "cache.addAll" not in sw


def test_page_checks_for_updates_and_never_reloads_while_busy():
    html = TestClient(web.create_app()).get("/").text
    for marker in ('fetch("/api/version", { cache: "no-store" })', "swReg.update()", "setInterval(checkForUpdate",
                   'document.addEventListener("visibilitychange"', 'window.addEventListener("online", checkForUpdate)',
                   '"controllerchange"', 'id="update-banner"', "Actualizar ahora", "applyUpdateIfIdle();"):
        assert marker in html, marker
    assert "P.playing || activeSaves > 0" in html  # ni con música sonando ni con un guardado a medias


@pytest.mark.skipif(shutil.which("node") is None, reason="Node no está instalado")
def test_update_decision_logic_with_node():
    html = TestClient(web.create_app()).get("/").text
    block = html.split("// <update-logic>")[1].split("// </update-logic>")[0]
    script = block + """
const assert = require("assert");
assert.strictEqual(updateDecision("a", "a", false, ""), "none");
assert.strictEqual(updateDecision("a", "", false, ""), "none");          // sin respuesta del servidor
assert.strictEqual(updateDecision("a", "b", false, ""), "reload");       // versión nueva y nada en curso
assert.strictEqual(updateDecision("a", "b", true, ""), "wait");          // suena música o se guarda
assert.strictEqual(updateDecision("a", "b", false, "a"), "reload");      // se recargó por otra versión anterior
assert.strictEqual(updateDecision("a", "b", false, "b"), "stuck");       // ya se recargó por esta y sigue vieja: sin bucles
assert.strictEqual(updateDecision("a", "b", true, "b"), "stuck");
console.log("OK");
"""
    result = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0 and "OK" in result.stdout, result.stdout + result.stderr
