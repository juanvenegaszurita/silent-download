"""Atajos, velocidad y «retomar donde se quedó»: la lógica pura se ejecuta con Node tal como la sirve la página."""

import shutil
import subprocess

import pytest
from fastapi.testclient import TestClient

from silent_download import web

START, END = "// <player-keys>", "// </player-keys>"


def html():
    return TestClient(web.create_app()).get("/").text


def block():
    page = html()
    assert page.count(START) == 1 and page.count(END) == 1
    return page.split(START, 1)[1].split(END, 1)[0]


def test_keys_block_is_pure_logic():
    for forbidden in ("document.", "window.", "localStorage", "navigator."):
        assert forbidden not in block()


CASES = r"""
const assert = require("assert");
const id = "abcdefghijk";
// velocidad
assert.strictEqual(parseSpeed("1.5"), 1.5);
assert.strictEqual(parseSpeed("3"), 1);            // valor raro -> normal
assert.strictEqual(parseSpeed("x"), 1);
assert.strictEqual(stepSpeed(1, 1), 1.25);
assert.strictEqual(stepSpeed(2, 1), 2);            // tope
assert.strictEqual(stepSpeed(0.5, -1), 0.5);       // tope
assert.strictEqual(cycleSpeed(2), 0.5);            // el botón da la vuelta
assert.strictEqual(cycleSpeed(1), 1.25);
assert.strictEqual(fmtSpeed(1), "1×");
assert.strictEqual(fmtSpeed(1.25), "1,25×");
assert.strictEqual(fmtSpeed(0.5), "0,5×");
// posición guardada
let st = {};
assert.deepStrictEqual(resumeSet(st, id, 3, 200, 1), {});                 // muy al principio: nada
assert.deepStrictEqual(resumeSet(st, id, 195, 200, 1), {});               // casi al final: nada
assert.deepStrictEqual(resumeSet(st, id, 50, NaN, 1), {});                // sin duración conocida: nada
st = resumeSet(st, id, 50.7, 200, 5);
assert.deepStrictEqual(st, { [id]: { t: 50, at: 5 } });
assert.strictEqual(resumeGet(st, id, 200), 50);
assert.strictEqual(resumeGet(st, id, NaN), 50);
assert.strictEqual(resumeGet(st, id, 55), 0);                              // el archivo es más corto: empezar de cero
assert.strictEqual(resumeGet(st, "zzzzzzzzzzz", 200), 0);
assert.strictEqual(resumeGet(st, "__proto__", 200), 0);
assert.deepStrictEqual(resumeSet(st, id, 199, 200, 6), {});                // al terminar se olvida
const before = JSON.stringify(st);
resumeSet(st, "bbbbbbbbbbb", 30, 100, 7);
assert.strictEqual(JSON.stringify(st), before);                            // no modifica el original
// tope de entradas: se descartan las más viejas
let big = {};
for (let i = 0; i < RESUME_MAX + 5; i++) { big = resumeSet(big, "v" + String(i).padStart(10, "0"), 30, 100, i); }
assert.strictEqual(Object.keys(big).length, RESUME_MAX);
assert.ok(!big["v0000000000"] && big["v" + String(RESUME_MAX + 4).padStart(10, "0")]);
// lo guardado puede estar corrupto
assert.deepStrictEqual(resumeParse("no es json"), {});
assert.deepStrictEqual(resumeParse("[1,2]"), {});
assert.deepStrictEqual(resumeParse(null), {});
assert.deepStrictEqual(resumeParse(JSON.stringify({ [id]: { t: 9, at: 1 }, malo: { t: 9, at: 1 }, bbbbbbbbbbb: { t: "x", at: 1 }, ccccccccccc: { t: -1, at: 1 } })), { [id]: { t: 9, at: 1 } });
// atajos
const ev = (key, extra) => Object.assign({ key, shift: false, mod: false, typing: false, onButton: false, onRange: false }, extra || {});
assert.strictEqual(shortcutAction(ev(" ")), "space");
assert.strictEqual(shortcutAction(ev(" ", { onButton: true })), null);     // sobre un botón lo activa el botón
assert.strictEqual(shortcutAction(ev("k")), "toggle");
assert.strictEqual(shortcutAction(ev("K", { shift: true })), "toggle");
assert.strictEqual(shortcutAction(ev("ArrowLeft")), "back5");
assert.strictEqual(shortcutAction(ev("ArrowRight")), "fwd5");
assert.strictEqual(shortcutAction(ev("ArrowLeft", { onRange: true })), null);  // el deslizador se mueve solo
assert.strictEqual(shortcutAction(ev("ArrowUp", { onButton: true })), "volup");
assert.strictEqual(shortcutAction(ev("j")), "back10");
assert.strictEqual(shortcutAction(ev("l")), "fwd10");
assert.strictEqual(shortcutAction(ev("m")), "mute");
assert.strictEqual(shortcutAction(ev("7")), "jump7");
assert.strictEqual(shortcutAction(ev("0")), "jump0");
assert.strictEqual(shortcutAction(ev("Home")), "start");
assert.strictEqual(shortcutAction(ev("End")), "end");
assert.strictEqual(shortcutAction(ev("n")), "next");
assert.strictEqual(shortcutAction(ev("N", { shift: true })), "next");
assert.strictEqual(shortcutAction(ev("p")), "prev");
assert.strictEqual(shortcutAction(ev(">", { shift: true })), "faster");
assert.strictEqual(shortcutAction(ev("<", { shift: true })), "slower");
assert.strictEqual(shortcutAction(ev("i")), "pip");
assert.strictEqual(shortcutAction(ev("f")), "fullscreen");
assert.strictEqual(shortcutAction(ev("/")), "search");
assert.strictEqual(shortcutAction(ev("q")), null);
assert.strictEqual(shortcutAction(ev("Enter")), null);
assert.strictEqual(shortcutAction(ev("k", { typing: true })), null);       // escribiendo: no se roba la tecla
assert.strictEqual(shortcutAction(ev(" ", { typing: true })), null);
assert.strictEqual(shortcutAction(ev("k", { mod: true })), null);          // Ctrl+K, Cmd+F... son del navegador
assert.strictEqual(shortcutAction(ev("f", { mod: true })), null);
// saltos
assert.strictEqual(clampSeek(10, -5, 100), 5);
assert.strictEqual(clampSeek(2, -5, 100), 0);
assert.strictEqual(clampSeek(98, 10, 100), 100);
assert.strictEqual(clampSeek(10, 5, NaN), 15);
console.log("OK");
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="Node no está instalado")
def test_speed_resume_and_shortcuts_with_node():
    result = subprocess.run(["node", "-e", block() + CASES], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0 and "OK" in result.stdout, result.stdout + result.stderr


def test_page_wires_shortcuts_speed_resume_and_pip():
    page = html()
    for marker in ('id="pb-speed"', 'id="pb-pip"', 'id="keys-help"', 'document.addEventListener("keydown"',
                   'document.addEventListener("keyup"', "requestPictureInPicture()", "document.pictureInPictureEnabled",
                   "setPlaybackRate(best)", "el.defaultPlaybackRate = el.playbackRate = prefs.speed",
                   "startSeconds: at", "start: at }", '"loadedmetadata"', "forgetResume(currentTrack())",
                   'localStorage.setItem("sd.resume"', "window.addEventListener(\"blur\""):
        assert marker in page, marker
    assert page.count("forgetResume(currentTrack())") == 2  # al terminar, tanto en local como en YouTube
