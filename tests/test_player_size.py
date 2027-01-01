"""Prueba el cálculo del tamaño del video ejecutando con Node el mismo código que sirve la página."""

import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from silent_download import web

START, END = "// <player-size>", "// </player-size>"


def size_block():
    html = TestClient(web.create_app()).get("/").text
    assert html.count(START) == 1 and html.count(END) == 1
    return html.split(START, 1)[1].split(END, 1)[0]


def test_size_block_is_pure_logic():
    block = size_block()
    for forbidden in ("document.", "window.", "localStorage"):
        assert forbidden not in block


@pytest.mark.skipif(shutil.which("node") is None, reason="Node no está instalado")
def test_player_size_calculation_with_node():
    cases = (Path(__file__).parent / "player_size_cases.js").read_text()
    result = subprocess.run(
        ["node", "-"], input=size_block() + "\n" + cases, text=True, capture_output=True, timeout=30
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "TODOS OK" in result.stdout
