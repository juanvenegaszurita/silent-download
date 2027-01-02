"""Estructura de la página: pestañas, paneles y que el script no apunte a elementos inexistentes."""

import re
from collections import Counter
from html.parser import HTMLParser

from fastapi.testclient import TestClient

from silent_download import web

VOID = {"meta", "link", "input", "br", "img", "hr", "source", "area", "base", "col", "embed", "track", "wbr"}
# ids que el script crea o usa sin estar en el HTML inicial
DYNAMIC_IDS = {"yt-holder"}
TABS = ["buscar", "listas", "descargas"]


class Collector(HTMLParser):
    def __init__(self):
        super().__init__()
        self.stack, self.errors, self.ids, self.elements = [], [], [], []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        self.elements.append((tag, attrs))
        if "id" in attrs:
            self.ids.append(attrs["id"])
        if tag not in VOID:
            self.stack.append(tag)

    def handle_endtag(self, tag):
        if tag in VOID:
            return
        if not self.stack or self.stack[-1] != tag:
            self.errors.append(f"</{tag}> inesperado; abierto: {self.stack[-3:]}")
            if tag in self.stack:
                while self.stack and self.stack.pop() != tag:
                    pass
            return
        self.stack.pop()


def parsed():
    html = TestClient(web.create_app()).get("/").text
    parser = Collector()
    parser.feed(html)
    return html, parser


def by_id(parser, ident):
    return next(attrs for _, attrs in parser.elements if attrs.get("id") == ident)


def test_html_is_balanced_and_ids_are_unique():
    _, p = parsed()
    assert p.errors == [] and p.stack == []
    dup = [i for i, n in Counter(p.ids).items() if n > 1]
    assert dup == []


def test_script_only_references_existing_elements():
    html, p = parsed()
    script = "\n".join(re.findall(r"<script>(.*?)</script>", html, re.S))
    used = set(re.findall(r'getElementById\("([^"]+)"\)', script))
    used |= {"tab-btn-" + t for t in TABS} | {"tab-" + t for t in TABS}
    missing = sorted(i for i in used if i not in set(p.ids) | DYNAMIC_IDS)
    assert missing == []


def test_three_tabs_linked_to_their_panels():
    _, p = parsed()
    tabs = [a for t, a in p.elements if a.get("role") == "tab"]
    assert [a["data-tab"] for a in tabs] == TABS
    assert sum(a["aria-selected"] == "true" for a in tabs) == 1  # una sola activa al cargar
    assert [a.get("tabindex") for a in tabs].count("-1") == 2  # solo la activa entra por tabulador
    for a in tabs:
        panel = by_id(p, a["aria-controls"])
        assert panel["role"] == "tabpanel" and panel["aria-labelledby"] == a["id"]
    panels = [by_id(p, "tab-" + t) for t in TABS]
    assert [("hidden" in pa) for pa in panels] == [False, True, True]  # solo «Buscar» visible al inicio
    assert [a for t, a in p.elements if a.get("role") == "tablist"]


def test_each_feature_lives_in_its_tab():
    html, _ = parsed()
    sections = {t: html.split(f'id="tab-{t}"', 1)[1].split("</section>\n<section class=\"panel\"", 1)[0] for t in TABS}
    sections["descargas"] = html.split('id="tab-descargas"', 1)[1].split("</main>", 1)[0]
    assert 'id="search-form"' in sections["buscar"] and 'id="result-list"' in sections["buscar"]
    assert 'id="lists-index"' in sections["listas"] and 'id="list-detail"' in sections["listas"]
    for ident in ("form", "status", "items", "history-list", "folder-box", "zip-btn", "retry-all"):
        assert f'id="{ident}"' in sections["descargas"], ident
    # lo que es global no depende de la pestaña activa: reproductor, formato, menú y aviso
    for ident in ("player-card", "mode", "add-menu", "toast"):
        assert all(f'id="{ident}"' not in sections[t] for t in TABS), ident
        assert f'id="{ident}"' in html


def test_player_is_outside_the_panels_so_audio_keeps_playing():
    html, _ = parsed()
    main = html.split("<main>", 1)[1].split("</main>", 1)[0]
    assert "player-card" not in main
    assert html.index('id="player-card"') < html.index("<main>")


def test_tab_behaviour_is_wired():
    html, _ = parsed()
    for marker in ("function showTab", "hashchange", "ArrowRight", "ArrowLeft", "Home", "End",
                   "updateDownloadsBadge", 'showTab("descargas")', "history.replaceState(null, \"\", \"#\" + name)"):
        assert marker in html


def test_long_titles_stay_readable_on_narrow_phones():
    """En celular los botones de cada fila pasan juntos a la línea de abajo y el título usa todo el ancho.

    Con `overflow-wrap: anywhere` y sin `min-width: 0`, el título se estrechaba hasta ~100 px y se partía letra a letra.
    """
    page = TestClient(web.create_app()).get("/").text
    css = page.split("<style>")[1].split("</style>")[0]
    for selector in ("#lists-index .t, #list-tracks .t", "#result-list .t", "#history-list .t", "#items .t"):
        rule = css.split(selector + " {")[1].split("}")[0]
        assert "flex: 1 1 12rem" in rule and "min-width: 0" in rule and "overflow-wrap: break-word" in rule, selector
    assert not [ln for ln in css.splitlines() if ".t {" in ln and "overflow-wrap: anywhere" in ln]  # ninguna regla de título lo usa
    for selector in ("#lists-index li, #list-tracks li", "#result-list li", "#history-list li", "#items li"):
        assert "flex-wrap: wrap" in css.split(selector + " {")[1].split("}")[0], selector
    assert ".acts { display: flex;" in css
    # las filas de la biblioteca y de los resultados agrupan sus botones
    assert page.count("ul.append(groupActions(li))") == 5 and "function groupActions(li)" in page
