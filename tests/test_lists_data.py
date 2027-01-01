"""Prueba la capa de datos de «Mis listas» ejecutando con Node el mismo código que sirve la página."""

import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from silent_download import web

START, END = "// <lists-data>", "// </lists-data>"


def page_source():
    return TestClient(web.create_app()).get("/").text


def data_block():
    html = page_source()
    assert html.count(START) == 1 and html.count(END) == 1
    return html.split(START, 1)[1].split(END, 1)[0]


def test_data_block_is_pure_logic_without_dom_access():
    block = data_block()
    for forbidden in ("document.", "window.", "localStorage", "fetch("):
        assert forbidden not in block  # recibe el almacenamiento por parámetro


@pytest.mark.skipif(shutil.which("node") is None, reason="Node no está instalado")
def test_lists_data_layer_with_node():
    cases = (Path(__file__).parent / "lists_data_cases.js").read_text()
    result = subprocess.run(
        ["node", "-"], input=data_block() + "\n" + cases, text=True, capture_output=True, timeout=30
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "TODOS OK" in result.stdout


def test_page_has_lists_section_and_add_controls():
    html = page_source()
    for marker in ('id="lists-section"', 'id="list-new"', 'id="list-create"', 'id="add-menu"', 'id="add-selected"',
                   'id="player-add"', 'id="list-play-video"', 'id="list-play-audio"', 'id="list-rename"',
                   'id="list-delete"', 'id="list-tracks"', "openAddMenu", "＋ Lista", "Crear y añadir"):
        assert marker in html


def test_continuous_video_uses_official_playlist_parameter():
    html = page_source()
    assert 'q.set("playlist", target.tracks.slice(1).map((t) => t.id).join(","))' in html
    assert "watch_videos" in html  # «Abrir en YouTube» de una lista propia
