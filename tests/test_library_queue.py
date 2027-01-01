"""Prueba la biblioteca de descargas y la cola ejecutando con Node el mismo código que sirve la página."""

import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from silent_download import web

BLOCKS = ("lists-data", "library-data", "queue-data")  # library-data usa TRACK_ID de lists-data


def page_source():
    return TestClient(web.create_app()).get("/").text


def block(html, name):
    start, end = f"// <{name}>", f"// </{name}>"
    assert html.count(start) == 1 and html.count(end) == 1, name
    return html.split(start, 1)[1].split(end, 1)[0]


def test_library_and_queue_blocks_are_pure_logic():
    html = page_source()
    for name in ("library-data", "queue-data"):
        code = block(html, name)
        for forbidden in ("document.", "window.", "localStorage", "fetch(", "navigator."):
            assert forbidden not in code, (name, forbidden)


@pytest.mark.skipif(shutil.which("node") is None, reason="Node no está instalado")
def test_library_and_queue_with_node():
    html = page_source()
    code = "\n".join(block(html, n) for n in BLOCKS)
    cases = (Path(__file__).parent / "library_queue_cases.js").read_text()
    result = subprocess.run(["node", "-"], input=code + "\n" + cases, text=True, capture_output=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "TODOS OK" in result.stdout
