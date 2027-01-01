"""Interfaz web de Silent Download (FastAPI).

Solo recoge entradas y presenta resultados: la lógica vive en validators, downloader
y errors. El servidor descarga a un directorio temporal y entrega los archivos al
navegador de quien los pidió (se guardan en su equipo). No tiene autenticación.

- Video suelto: el archivo se entrega una sola vez y se borra del servidor.
- Lista de reproducción: se muestra cada video con su estado; los archivos quedan
  disponibles hasta que se inicia otra descarga.
"""

import logging
import math
import os
import re
import secrets
import shutil
import tempfile
import threading
import time
import zipfile
from collections import OrderedDict
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask

from silent_download import downloader, stream
from silent_download.errors import InvalidURLError, SilentDownloadError
from silent_download.limits import Scheduler, SlidingWindowLimiter, Ticket
from silent_download.theme import THEME_CSS
from silent_download.validators import validate_playlist_url, validate_url

log = logging.getLogger("silent_download.web")

MAX_PLAYLIST = 100
MAX_HISTORY = 20  # descargas recordadas por sesión
MAX_SESSIONS = 200  # sesiones en memoria; se expulsa la menos usada que no esté descargando
MAX_CONCURRENT = 3  # descargas simultáneas en todo el servidor; el resto espera en cola
MAX_QUEUE = 20  # descargas esperando turno; con la cola llena se responde 503
MAX_JOBS_PER_IP = 2  # descargas en cola o en curso por IP (aunque cambie de sesión/cookie)
RATE_WINDOW = 60  # segundos de la ventana de límite de peticiones
API_RATE_MAX = 240  # peticiones de cualquier tipo por IP y ventana (el sondeo usa ~30/min)
POST_RATE_MAX = 6  # peticiones que inician descargas o reintentos por IP y ventana
MAX_BODY_BYTES = 16 * 1024
MAX_SEARCH_RESULTS = 15
MAX_QUERY = 100  # caracteres de una búsqueda
SEARCH_RATE_MAX = 10  # búsquedas / lecturas de lista por IP y ventana (consultan YouTube)
MAX_SEARCHES = 2  # consultas a YouTube simultáneas en todo el servidor
MAX_STREAMS = 6  # audios reproduciéndose a la vez en todo el servidor (consumen ancho de banda)
MAX_STREAMS_PER_IP = 3  # un salto en la barra de tiempo abre una conexión nueva antes de cerrar la vieja
STREAM_LEASE = 1200  # segundos máximos por conexión; el navegador pide el resto con otra petición
AUDIO_RATE_MAX = 30  # peticiones de audio por IP y ventana (cada salto de reproducción cuenta)
VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}")
SESSION_COOKIE = "sd_session"
NO_SESSION_PATHS = {"/health", "/theme.css"}

GENERIC_ERROR = "Error inesperado durante la descarga. Revisa los registros del servidor."

PAGE = """<!doctype html>
<html lang="es">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Silent Download</title>
<link rel="stylesheet" href="/theme.css">
<script>
function themeMode() {
  try { return localStorage.getItem("theme") || "system"; } catch (e) { return "system"; }
}
function applyTheme() {
  const m = themeMode();
  const dark = m === "dark" || (m === "system" && matchMedia("(prefers-color-scheme: dark)").matches);
  document.documentElement.classList.toggle("dark", dark);
}
applyTheme();
matchMedia("(prefers-color-scheme: dark)").addEventListener("change", applyTheme);
</script>
<style>
  body { font-family: system-ui, sans-serif; max-width: 46rem; margin: 1rem auto 2rem; padding: 0 1rem;
         background: var(--color-bg); color: var(--color-text); }
  [hidden] { display: none !important; }
  header.top { display: flex; justify-content: space-between; align-items: center; gap: 1rem; padding: .25rem 0 .75rem; }
  h1 { margin: 0; color: var(--color-primary); font-size: 1.6rem; }
  .card > h2:first-child { font-size: 1.05rem; margin: 1rem 0 .2rem; }
  .empty { color: var(--color-text-muted); margin: .6rem 0 0; }
  /* Pestañas: barra fija arriba; el reproductor queda fuera para que siga sonando al cambiar de pestaña */
  .tabbar { position: sticky; top: 0; z-index: 15; background: var(--color-bg); display: flex; flex-wrap: wrap;
            align-items: flex-end; justify-content: space-between; gap: .4rem .8rem; padding-top: .4rem;
            border-bottom: 1px solid var(--color-border); }
  .tabs { display: flex; gap: .2rem; flex-wrap: wrap; }
  .tabs button[role=tab] { margin: 0 0 -1px; padding: .6rem 1rem; font-weight: 600; background: transparent;
           color: var(--color-text-muted); border: 1px solid transparent; border-bottom: 0; border-radius: .5rem .5rem 0 0; }
  .tabs button[role=tab]:hover { color: var(--color-text); background: var(--color-surface-2); }
  .tabs button[role=tab][aria-selected=true] { background: var(--color-surface); color: var(--color-primary);
           border-color: var(--color-border); border-bottom: 1px solid var(--color-surface); }
  .badge { display: inline-block; min-width: 1.3rem; padding: 0 .4rem; margin-left: .2rem; border-radius: 1rem;
           background: var(--color-primary); color: rgb(var(--c-on-primary)); font-size: .75rem; line-height: 1.3rem; text-align: center; }
  .badge:empty { display: none; } .badge.err { background: rgb(var(--c-error)); color: rgb(var(--c-on-error)); }
  .format { display: flex; align-items: center; gap: .4rem; padding-bottom: .4rem; }
  .format label { margin: 0; font-size: .9rem; } .format select { width: auto; padding: .35rem .5rem; }
  .panel > .card:first-child { margin-top: 1rem; }
  #player-card[data-mode=audio]:not([data-compact]) { position: sticky; top: var(--tabbar-h, 3.2rem); z-index: 14; }
  #current, #history { scroll-margin-top: calc(var(--tabbar-h, 3rem) + .6rem); }
  .row.actions { flex-wrap: wrap; } .row.actions button { margin-top: .6rem; }
  #player-card[data-mode=audio] > small { display: none; }  /* la ayuda solo sirve con el video */
  @media (max-width: 30rem) {
    .tabs button[role=tab] { padding: .55rem .6rem; font-size: .9rem; }
    #player-card button { padding: .25rem .5rem; font-size: .85rem; }
    #player-card a { font-size: .85rem; }
  }
  label { display: block; margin-top: 1rem; font-weight: 600; }
  label.check { font-weight: normal; }
  input[type=text], select { width: 100%; padding: .5rem; box-sizing: border-box; color: var(--color-text);
         background: var(--color-surface); border: 1px solid var(--color-border-strong); border-radius: .4rem; }
  button { margin-top: 1.5rem; padding: .6rem 1.2rem; cursor: pointer; border-radius: .4rem;
           color: var(--color-text); background: var(--color-surface-3); border: 1px solid var(--color-border-strong); }
  button[type=submit] { color: rgb(var(--c-on-primary)); background: var(--color-primary); border-color: var(--color-primary); }
  button:disabled { opacity: .55; cursor: not-allowed; }
  :focus-visible { outline: 2px solid var(--color-primary); outline-offset: 2px; }
  #theme-toggle { margin: 0; padding: .35rem .8rem; }
  .card { background: var(--color-surface); border: 1px solid var(--color-border); border-radius: .6rem;
          padding: 0 1rem 1rem; margin-top: 1rem; box-shadow: var(--shadow-1); }
  .row { display: flex; gap: .5rem; align-items: center; margin-top: .4rem; }
  .row.between { justify-content: space-between; flex-wrap: wrap; margin-top: 1rem; }
  .row select { width: auto; } .row button { margin: 0; }
  button.primary { color: rgb(var(--c-on-primary)); background: var(--color-primary); border-color: var(--color-primary); }
  #folder-options { margin-top: .6rem; } #folder-options .row { margin-bottom: .4rem; flex-wrap: wrap; }
  #folder-name { font-weight: 600; overflow-wrap: anywhere; }
  #folder-msg { margin-top: .4rem; color: var(--color-text-muted); } #folder-msg.err { color: rgb(var(--c-error)); }
  #player-card { padding-top: 1rem; } #player-card .row.between { margin-top: 0; }
  #player-card button, #player-card a { margin: 0 0 0 .4rem; } #player-card button { padding: .3rem .7rem; }
  #lists-section { padding-top: 1rem; } #lists-section .row.between { margin-top: 0; }
  #lists-section .row { flex-wrap: wrap; } #lists-section button, #lists-section input { margin-top: 0; }
  #lists-section button { padding: .3rem .7rem; } #lists-section input[type=text] { flex: 1; min-width: 10rem; }
  #lists-msg { margin-top: .5rem; color: var(--color-text-muted); } #lists-msg.err { color: rgb(var(--c-error)); }
  #lists-index, #list-tracks { list-style: none; padding: 0; margin: .6rem 0 0; }
  #lists-index li, #list-tracks li { display: flex; gap: .5rem; align-items: center; padding: .45rem 0;
                                     border-bottom: 1px solid var(--color-border); }
  #lists-index .t, #list-tracks .t { flex: 1; overflow-wrap: anywhere; }
  #list-tracks .n { color: var(--color-text-muted); min-width: 1.6rem; text-align: right; }
  #list-tracks .meta, #lists-index .meta { color: var(--color-text-muted); font-size: .85rem; }
  #list-detail > .row { margin-top: .6rem; } #list-title { margin: 0 .4rem; }
  #add-menu { position: absolute; z-index: 20; width: min(20rem, 92vw); background: var(--color-surface);
              border: 1px solid var(--color-border-strong); border-radius: .5rem; box-shadow: var(--shadow-2); padding: .6rem; }
  #add-menu button { display: block; width: 100%; text-align: left; margin: .2rem 0; padding: .4rem .6rem; }
  #add-menu .hd { font-weight: 600; margin-bottom: .3rem; } #add-menu form { margin-top: .5rem; }
  #add-menu input { width: 100%; margin-bottom: .3rem; } #add-menu .err { color: rgb(var(--c-error)); font-size: .85rem; }
  #toast { position: fixed; left: 50%; bottom: 1.2rem; transform: translateX(-50%); z-index: 30; max-width: 90vw;
           background: var(--color-primary); color: rgb(var(--c-on-primary)); padding: .6rem 1rem; border-radius: .5rem;
           box-shadow: var(--shadow-2); }
  #toast.err { background: rgb(var(--c-error)); color: rgb(var(--c-on-error)); }
  #audio-bar { margin-top: .6rem; } #audio-bar audio { width: 100%; }
  /* YouTube exige un reproductor visible de al menos 200×200 px: por eso "compacto" no es "oculto" */
  #compact-frame iframe { width: min(100%, 356px); height: 200px; border: 0; border-radius: .4rem; background: #000; display: block; }
  #audio-bar .row.between { margin-top: .4rem; } #audio-bar button { padding: .25rem .7rem; }
  #audio-track { overflow-wrap: anywhere; }
  #audio-msg { margin-top: .4rem; color: var(--color-text-muted); } #audio-msg.err { color: rgb(var(--c-error)); }
  #player-card button[aria-pressed=true] { background: var(--color-primary); color: rgb(var(--c-on-primary)); border-color: var(--color-primary); }
  #player-frame iframe { width: 100%; aspect-ratio: 16 / 9; border: 0; border-radius: .4rem; margin: .6rem 0; background: #000; }
  #result-list button.view { padding: .2rem .6rem; }
  #search-msg { margin-top: .6rem; color: var(--color-text-muted); }
  #search-msg.err { color: rgb(var(--c-error)); }
  #result-list { list-style: none; padding: 0; margin: .5rem 0 0; max-height: 55vh; overflow-y: auto; }
  #result-list li { display: flex; gap: .6rem; align-items: center; padding: .45rem 0; border-bottom: 1px solid var(--color-border); }
  #result-list .t { flex: 1; overflow-wrap: anywhere; }
  #result-list .meta { color: var(--color-text-muted); font-size: .85rem; }
  #result-list button { margin: 0; padding: .2rem .6rem; }
  #selection-bar button { margin: 0; padding: .4rem .8rem; }
  #status { margin-top: .8rem; padding: .8rem; border-radius: .4rem; display: none; }
  .running { background: rgb(var(--c-tertiary-fixed) / 35%); color: var(--color-text); border: 1px solid rgb(var(--c-tertiary)); }
  .done { background: rgb(var(--c-primary-container) / 25%); color: var(--color-text); border: 1px solid rgb(var(--c-primary)); }
  .error { background: rgb(var(--c-error-container)); color: rgb(var(--c-on-error-container)); border: 1px solid rgb(var(--c-error)); }
  small, .legal { color: var(--color-text-muted); }
  progress { accent-color: var(--color-primary); }
  a { color: var(--color-primary); }
  #history-list { list-style: none; padding: 0; margin: .5rem 0 0; }
  #history-list li { display: flex; gap: .6rem; align-items: baseline; padding: .4rem 0; border-bottom: 1px solid var(--color-border); }
  #history-list .t { flex: 1; overflow-wrap: anywhere; }
  #items, #history-list { list-style: none; }
  #items { list-style: none; padding: 0; margin: 1rem 0 0; }
  #items li { display: flex; gap: .6rem; align-items: baseline; padding: .4rem 0; border-bottom: 1px solid var(--color-border); }
  #items .t { flex: 1; overflow-wrap: anywhere; }
  #items progress { width: 6rem; } #items .retry { margin: 0; padding: .15rem .6rem; }
  .st-pending { color: var(--color-text-muted); } .st-running { color: rgb(var(--c-tertiary)); }
  .st-done { color: var(--color-primary); } .st-error { color: rgb(var(--c-error)); }
</style>
</head>
<body>
<header class="top">
  <h1>Silent Download</h1>
  <button type="button" id="theme-toggle" aria-label="Cambiar tema"></button>
</header>
<div class="tabbar">
  <div class="tabs" role="tablist" aria-label="Secciones">
    <button type="button" role="tab" id="tab-btn-buscar" aria-controls="tab-buscar" aria-selected="true" data-tab="buscar">
      <span aria-hidden="true">🔎</span> Buscar</button>
    <button type="button" role="tab" id="tab-btn-listas" aria-controls="tab-listas" aria-selected="false" tabindex="-1" data-tab="listas">
      <span aria-hidden="true">🎵</span> Mis listas <span class="badge" id="badge-listas"></span></button>
    <button type="button" role="tab" id="tab-btn-descargas" aria-controls="tab-descargas" aria-selected="false" tabindex="-1" data-tab="descargas">
      <span aria-hidden="true">⬇</span> Descargas <span class="badge" id="badge-descargas"></span></button>
  </div>
  <div class="format">
    <label for="mode">Formato</label>
    <select id="mode" name="mode" title="Formato de las descargas">
      <option value="video">Video (MP4)</option>
      <option value="audio">Audio (MP3)</option>
    </select>
  </div>
</div>
<section class="card" id="player-card" style="display:none">
  <div class="row between">
    <strong id="player-title"></strong>
    <span>
      <button type="button" id="mode-video" aria-pressed="true">▶ Video</button>
      <button type="button" id="mode-audio" aria-pressed="false">🎧 Solo audio</button>
      <button type="button" id="player-add">＋ Lista</button>
      <button type="button" id="player-download" class="primary needs-idle">Descargar</button>
      <a id="player-open" href="#" target="_blank" rel="noopener noreferrer">Abrir en YouTube</a>
      <button type="button" id="player-close" aria-label="Cerrar el reproductor">✕</button>
    </span>
  </div>
  <div id="player-frame"></div>
  <div id="audio-bar" style="display:none">
    <audio id="audio" controls preload="none"></audio>
    <div id="compact-frame" style="display:none"></div>
    <div class="row between">
      <span id="audio-track"></span>
      <span>
        <button type="button" id="audio-prev">⏮ Anterior</button>
        <button type="button" id="audio-next">Siguiente ⏭</button>
      </span>
    </div>
    <div id="audio-msg" role="status" aria-live="polite"></div>
  </div>
  <small>El video usa el reproductor de YouTube, que se carga desde sus servidores al pulsar «▶ Ver». En «Solo
  audio» el servidor te reenvía únicamente el sonido (sin imagen). Si un video no se reproduce, ábrelo en YouTube.</small>
</section>
<main>
<section class="panel" role="tabpanel" id="tab-buscar" aria-labelledby="tab-btn-buscar">
<section class="card" id="search-section">
  <form id="search-form">
    <label for="q">Buscar en YouTube</label>
    <div class="row">
      <input type="text" id="q" maxlength="100" placeholder="p. ej. música para estudiar" autocomplete="off">
      <select id="kind" aria-label="Qué buscar">
        <option value="video">Videos</option>
        <option value="playlist">Listas</option>
      </select>
      <button type="submit" id="search-btn">Buscar</button>
    </div>
  </form>
  <div id="search-msg" role="status" aria-live="polite"></div>
  <div id="results" style="display:none">
    <div class="row between">
      <strong id="results-title"></strong>
      <button type="button" id="back-btn" style="display:none">← Resultados</button>
    </div>
    <ul id="result-list"></ul>
    <div id="selection-bar" class="row between" style="display:none">
      <label class="check"><input type="checkbox" id="select-all"> Seleccionar todo <span id="sel-count"></span></label>
      <span>
        <button type="button" id="add-selected">＋ A una lista</button>
        <button type="button" id="dl-selected" class="primary">Descargar seleccionados</button>
        <button type="button" id="dl-zip">Todo en un ZIP</button>
      </span>
    </div>
  </div>
</section>
</section>
<section class="panel" role="tabpanel" id="tab-listas" aria-labelledby="tab-btn-listas" hidden>
<section class="card" id="lists-section">
  <div class="row between">
    <strong>Mis listas de reproducción</strong>
    <button type="button" id="list-new">＋ Nueva lista</button>
  </div>
  <form id="list-create" class="row" style="display:none">
    <input type="text" id="list-create-name" maxlength="60" placeholder="Nombre de la lista" autocomplete="off"
           aria-label="Nombre de la nueva lista">
    <button type="submit" class="primary">Crear</button>
    <button type="button" id="list-create-cancel">Cancelar</button>
  </form>
  <div id="lists-msg" role="status" aria-live="polite"></div>
  <ul id="lists-index"></ul>
  <div id="list-detail" style="display:none">
    <div class="row between">
      <button type="button" id="list-back">← Mis listas</button>
      <span>
        <strong id="list-title"></strong>
        <button type="button" id="list-rename">✎ Renombrar</button>
        <button type="button" id="list-delete">🗑 Eliminar</button>
      </span>
    </div>
    <form id="list-rename-form" class="row" style="display:none">
      <input type="text" id="list-rename-name" maxlength="60" autocomplete="off" aria-label="Nuevo nombre de la lista">
      <button type="submit" class="primary">Guardar</button>
      <button type="button" id="list-rename-cancel">Cancelar</button>
    </form>
    <div class="row">
      <button type="button" id="list-play-video" class="primary">▶ Reproducir video</button>
      <button type="button" id="list-play-audio" class="primary">🎧 Reproducir audio</button>
      <button type="button" id="list-download" class="needs-idle">Descargar</button>
    </div>
    <small>La lista suena seguida, sin detenerse, hasta el final. Se guarda en este navegador.</small>
    <ul id="list-tracks"></ul>
  </div>
</section>
</section>
<section class="panel" role="tabpanel" id="tab-descargas" aria-labelledby="tab-btn-descargas" hidden>
<form id="form" class="card">
  <h2>Descargar desde un enlace</h2>
  <label for="url">URL de un video o de una lista de YouTube</label>
  <input type="text" id="url" name="url" placeholder="https://youtu.be/..." autocomplete="off">
  <label class="check"><input type="checkbox" id="playlist" name="playlist"> Es una lista de reproducción</label>
  <label class="check"><input type="checkbox" id="bundle" name="bundle"> Juntar todo en un único ZIP (listas)</label>
  <button type="submit" id="submit">Descargar</button>
  <button type="button" id="view-url">▶ Ver</button>
  <button type="button" id="listen-url">🎧 Escuchar</button>
</form>
<section class="card" id="current">
  <h2>Descarga actual</h2>
  <p class="empty" id="current-empty">No hay ninguna descarga en curso. Pega un enlace arriba o usa «Descargar» en el buscador o en tus listas.</p>
  <div id="status" role="status" aria-live="polite"></div>
  <progress id="bar" max="100" value="0" style="display:none;width:100%;margin-top:.5rem"></progress>
  <div class="row actions">
    <button type="button" id="zip-btn" style="display:none">Descargar todo en un ZIP</button>
    <button type="button" id="retry-all" style="display:none">Reintentar</button>
    <button type="button" id="cancel-queued" style="display:none">Salir de la cola</button>
  </div>
  <ul id="items"></ul>
</section>
<section class="card" id="history" style="display:none">
  <h2>Historial de esta sesión</h2>
  <ul id="history-list"></ul>
</section>
<div class="card" id="save-options">
  <h2>Dónde se guardan los archivos</h2>
  <div id="folder-box" style="display:none">
    <label class="check"><input type="radio" name="dest" value="device" checked> Descarga normal del navegador</label>
    <label class="check"><input type="radio" name="dest" value="folder" id="dest-folder"> Una carpeta de mi equipo</label>
    <div id="folder-options" style="display:none">
      <div class="row">
        <span id="folder-name"></span>
        <button type="button" id="folder-pick">Elegir carpeta</button>
        <button type="button" id="folder-grant" style="display:none">Permitir acceso</button>
        <button type="button" id="folder-forget" style="display:none">Olvidar</button>
      </div>
      <small>Cada archivo se guarda directamente en esa carpeta. Si eliges la carpeta de
      <em>Google Drive para escritorio</em>, se sube a tu Drive solo. La página solo escribe en la carpeta
      que elijas; el navegador te pedirá permiso.</small>
    </div>
    <div id="folder-msg" role="status" aria-live="polite"></div>
  </div>
  <small id="folder-unsupported" style="display:none">Elegir una carpeta solo está disponible en Chrome o
  Edge con HTTPS. En este navegador los archivos van a la carpeta de descargas (puedes cambiarla en sus ajustes).</small>
</div>
</section>
</main>
<div id="add-menu" role="dialog" aria-label="Añadir a una lista" style="display:none"></div>
<div id="toast" role="status" aria-live="polite" style="display:none"></div>
<p class="legal">Usa la herramienta solo con contenido propio o que tengas derecho a descargar,
y respeta los términos de servicio de YouTube. Los archivos se guardan en tu equipo (en la carpeta de descargas o en la que elijas).</p>
<script>
const form = document.getElementById("form");
const box = document.getElementById("status");
const submit = document.getElementById("submit");
const LABELS = { pending: "En espera", running: "Descargando…", done: "Listo", error: "Error" };
// Qué archivos de la descarga actual ya se guardaron: sobrevive a recargar la página
// (sessionStorage) para no volver a disparar descargas automáticas.
let savedState = { job: 0, keys: [] };
try { savedState = JSON.parse(sessionStorage.getItem("saved")) || savedState; } catch (e) { /* vacío */ }
let currentJob = 0;
function wasSaved(key) { return savedState.job === currentJob && savedState.keys.includes(key); }
function markSaved(key) {
  if (savedState.job !== currentJob) { savedState = { job: currentJob, keys: [] }; }
  if (!savedState.keys.includes(key)) { savedState.keys.push(key); }
  persistSaved();
}
function unmarkSaved(key) {
  if (savedState.job === currentJob) { savedState.keys = savedState.keys.filter((k) => k !== key); persistSaved(); }
}
function persistSaved() {
  try { sessionStorage.setItem("saved", JSON.stringify(savedState)); } catch (e) { /* sin almacenamiento */ }
}
const THEME_LABELS = { system: "🖥 Sistema", light: "☀ Día", dark: "🌙 Noche" };
const THEME_ORDER = ["system", "light", "dark"];
const themeBtn = document.getElementById("theme-toggle");
themeBtn.textContent = THEME_LABELS[themeMode()];
themeBtn.addEventListener("click", () => {
  const next = THEME_ORDER[(THEME_ORDER.indexOf(themeMode()) + 1) % THEME_ORDER.length];
  try { localStorage.setItem("theme", next); } catch (e) { /* sin almacenamiento */ }
  themeBtn.textContent = THEME_LABELS[next];
  applyTheme();
});
let timer = null;
let lastBody = null;
try { lastBody = JSON.parse(sessionStorage.getItem("lastBody")); } catch (e) { /* vacío */ }
if (lastBody) {
  document.getElementById("url").value = lastBody.url || "";
  document.getElementById("mode").value = lastBody.mode || "video";
  document.getElementById("playlist").checked = !!lastBody.playlist && !lastBody.videos;
  document.getElementById("bundle").checked = !!lastBody.bundle;
}

function show(kind, text) {
  box.className = kind;
  box.textContent = text;
  box.style.display = "block";
}

function browserSave(href) {
  const a = document.createElement("a");
  a.href = href;
  a.download = "";
  document.body.appendChild(a);
  a.click();
  a.remove();
}

// ---- Guardar en una carpeta elegida (File System Access API: Chrome/Edge con HTTPS) ----
const folderSupported = "showDirectoryPicker" in window && window.isSecureContext;
let folder = null;  // FileSystemDirectoryHandle elegido (se recuerda en IndexedDB)

function openDb() {
  return new Promise((resolve, reject) => {
    const req = indexedDB.open("silent-download", 1);
    req.onupgradeneeded = () => req.result.createObjectStore("kv");
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error);
  });
}

async function dbGet(key) {
  try {
    const db = await openDb();
    return await new Promise((resolve, reject) => {
      const r = db.transaction("kv").objectStore("kv").get(key);
      r.onsuccess = () => resolve(r.result);
      r.onerror = () => reject(r.error);
    });
  } catch (e) { return undefined; }
}

async function dbSet(key, value) {
  try {
    const db = await openDb();
    await new Promise((resolve, reject) => {
      const store = db.transaction("kv", "readwrite").objectStore("kv");
      const r = value === undefined ? store.delete(key) : store.put(value, key);
      r.onsuccess = () => resolve();
      r.onerror = () => reject(r.error);
    });
  } catch (e) { /* sin almacenamiento: la carpeta solo vale en esta visita */ }
}

function folderMode() { return folderSupported && document.getElementById("dest-folder").checked; }

async function folderReady() {
  if (!folderMode() || !folder) { return false; }
  try { return (await folder.queryPermission({ mode: "readwrite" })) === "granted"; }
  catch (e) { return false; }
}

function folderNotice(text, isError) {
  const el = document.getElementById("folder-msg");
  el.textContent = text || "";
  el.className = isError ? "err" : "";
}

async function updateFolderUi() {
  document.getElementById("folder-box").style.display = folderSupported ? "block" : "none";
  document.getElementById("folder-unsupported").style.display = folderSupported ? "none" : "block";
  document.getElementById("folder-options").style.display = folderMode() ? "block" : "none";
  document.getElementById("folder-name").textContent = folder ? "📁 " + folder.name : "Ninguna carpeta elegida";
  const granted = await folderReady();
  document.getElementById("folder-grant").style.display = folder && !granted ? "inline-block" : "none";
  document.getElementById("folder-forget").style.display = folder ? "inline-block" : "none";
  document.getElementById("folder-pick").textContent = folder ? "Cambiar carpeta" : "Elegir carpeta";
}

async function pickFolder() {
  try {
    folder = await window.showDirectoryPicker({ id: "silent-download", mode: "readwrite" });
    await dbSet("folder", folder);
    folderNotice("");
  } catch (e) {
    if (e.name !== "AbortError") { folderNotice("No se pudo elegir la carpeta: " + e.message, true); }
  }
  await updateFolderUi();
}

async function grantFolder() {
  try { await folder.requestPermission({ mode: "readwrite" }); } catch (e) { /* se verá en la interfaz */ }
  await updateFolderUi();
}

async function forgetFolder() {
  folder = null;
  await dbSet("folder", undefined);
  folderNotice("");
  await updateFolderUi();
}

function headerFilename(cd) {
  if (!cd) { return ""; }
  const star = cd.toLowerCase().indexOf("filename*=");
  if (star >= 0) {
    const parts = cd.slice(star + 10).split(";")[0].trim().split("'");  // codificación'idioma'valor
    try { return decodeURIComponent(parts.slice(2).join("'")); } catch (e) { /* prueba el nombre simple */ }
  }
  const plain = cd.indexOf("filename=");
  return plain >= 0 ? cd.slice(plain + 9).split(";")[0].trim().replace(/^"|"$/g, "") : "";
}

async function uniqueName(raw) {
  const bad = '/:*?"<>|' + String.fromCharCode(92);
  let clean = Array.from(raw || "").map((ch) => (ch.charCodeAt(0) < 32 || bad.includes(ch) ? "_" : ch)).join("");
  while (clean.startsWith(".")) { clean = clean.slice(1); }
  clean = clean.trim().slice(0, 200) || "descarga";
  const dot = clean.lastIndexOf(".");
  const stem = dot > 0 ? clean.slice(0, dot) : clean;
  const ext = dot > 0 ? clean.slice(dot) : "";
  for (let n = 0; n < 100; n++) {
    const candidate = n ? stem + " (" + n + ")" + ext : clean;  // nunca pisa un archivo existente
    try { await folder.getFileHandle(candidate); }
    catch (e) { if (e.name === "NotFoundError") { return candidate; } throw e; }
  }
  throw new Error("hay demasiados archivos con el mismo nombre");
}

async function saveToFolder(href) {
  const url = new URL(href, location.href);
  if (url.pathname === "/api/file") { url.searchParams.set("keep", "1"); }  // conservarlo por si falla
  const resp = await fetch(url);
  if (!resp.ok) { throw new Error("el servidor ya no tiene el archivo"); }
  const name = await uniqueName(headerFilename(resp.headers.get("content-disposition")));
  const handle = await folder.getFileHandle(name, { create: true });
  try { await resp.body.pipeTo(await handle.createWritable()); }  // se confirma al cerrar: sin archivos a medias
  catch (e) { try { await folder.removeEntry(name); } catch (_) { /* ya no existe */ } throw e; }
  return name;
}

async function save(href) {
  if (!folderMode()) { browserSave(href); return; }
  if (!(await folderReady())) {
    folderNotice("Sin acceso a la carpeta elegida: se usó la descarga normal del navegador.", true);
    browserSave(href);
    return;
  }
  try {
    const name = await saveToFolder(href);
    folderNotice("Guardado en «" + folder.name + "»: " + name, false);
  } catch (e) {
    folderNotice("No se pudo guardar en la carpeta (" + (e.message || e) + "). Usa «Guardar» o el ZIP.", true);
  }
}

async function retryItem(i) {
  try {
    const resp = await fetch("/api/downloads/" + i + "/retry", { method: "POST" });
    if (resp.status === 202) {
      unmarkSaved("item" + i); submit.disabled = true;
      show("running", "Reintentando el video " + (i + 1) + "…");
      start(); poll(); return;
    }
    const data = await resp.json();
    show("error", typeof data.detail === "string" ? data.detail : "No se pudo reintentar.");
  } catch (e) { show("error", "No se pudo contactar con el servidor."); }
}

async function retryAll() {
  if (!lastBody) { return; }
  await send(lastBody);
}

function renderItems(items, busy, bundle) {
  const ul = document.getElementById("items");
  ul.replaceChildren();
  items.forEach((it, i) => {
    const li = document.createElement("li");
    const t = document.createElement("span");
    t.className = "t";
    t.textContent = (i + 1) + ". " + it.title;
    const st = document.createElement("span");
    st.className = "st-" + it.state;
    st.textContent = it.state === "error" && it.message ? "Error: " + it.message
      : it.state === "running" ? LABELS.running + " " + it.progress + "%" : LABELS[it.state];
    li.append(t, st);
    if (it.state === "running") {
      const bar = document.createElement("progress");
      bar.max = 100; bar.value = it.progress;
      li.append(bar);
    }
    if (it.state === "error") {
      const b = document.createElement("button");
      b.type = "button"; b.textContent = "Reintentar"; b.className = "retry";
      b.disabled = busy;
      b.addEventListener("click", () => retryItem(i));
      li.append(b);
    }
    if (it.state === "done") {
      const a = document.createElement("a");
      a.href = "/api/file/" + i;
      a.download = "";
      a.textContent = "Guardar";
      li.append(a);
      // con "todo en un ZIP" no se guardan los archivos sueltos: se pide el ZIP al terminar
      if (!bundle && !wasSaved("item" + i)) { markSaved("item" + i); save(a.href); }
    }
    ul.append(li);
  });
}

// Insignia de la pestaña «Descargas»: progreso, cola o resultado sin tener que abrirla.
let currentTab = "buscar";
let lastSnap = null;
let badgeSeen = "";

function snapKey(s) { return s.job + ":" + s.state; }

function updateDownloadsBadge(s) {
  lastSnap = s;
  const el = document.getElementById("badge-descargas");
  const items = s.items || [];
  const finished = s.state === "done" || s.state === "error";
  if (finished && (currentTab === "descargas" || badgeSeen === snapKey(s))) {  // ya visto: se limpia
    badgeSeen = snapKey(s);
    el.textContent = "";
    return;
  }
  let text = "";
  let label = "";
  if (s.state === "running") {
    text = s.playlist && items.length ? items.filter((i) => i.state === "done").length + "/" + items.length : (s.progress || 0) + "%";
    label = "Descarga en curso " + text;
  } else if (s.state === "queued") { text = "⏳"; label = "Descarga en cola"; }
  else if (s.state === "done") { text = "✓"; label = "Descarga terminada"; }
  else if (s.state === "error") { text = "!"; label = "Descarga con error"; }
  el.textContent = text;
  el.className = "badge" + (s.state === "error" ? " err" : "");
  if (label) { el.setAttribute("aria-label", label); } else { el.removeAttribute("aria-label"); }
}

function render(s) {
  const items = s.items || [];
  updateDownloadsBadge(s);
  document.getElementById("current-empty").hidden = s.state !== "idle";
  // al ver por primera vez una descarga terminada se refresca el historial (puede acabar entre dos sondeos)
  if ((s.state === "done" || s.state === "error") && s.job !== historyJob) { historyJob = s.job; loadHistory(); }
  currentJob = s.job || 0;
  setCancel(false);
  const doneCount = items.filter((i) => i.state === "done").length;
  const zipReady = s.state === "done" && s.playlist && doneCount > 0;
  document.getElementById("zip-btn").style.display = zipReady ? "inline-block" : "none";
  if (zipReady && s.bundle && !wasSaved("zip")) { markSaved("zip"); save("/api/zip"); }
  busy = s.state === "queued" || s.state === "running";
  updateSelection();
  renderItems(items, s.state === "running", s.bundle);
  if (s.state === "running") {
    show("running", s.playlist
      ? (items.length ? "Descargando la lista…" : "Leyendo la lista de reproducción…")
      : "Descargando… " + (s.progress || 0) + "%");
    submit.disabled = true;
    setRetry(false);
    if (!s.playlist) { bar(s.progress || 0); } else { bar(null); }
  } else if (s.state === "queued") {
    show("running", s.position
      ? "En cola: posición " + s.position + " de " + s.queue_length
        + ". Tu descarga empezará cuando haya un hueco libre."
      : "Esperando turno…");
    submit.disabled = true; setRetry(false); bar(null);
    setCancel(!items.length);  // los reintentos de un video de la lista no se cancelan
  } else if (s.state === "done") {
    show("done", s.playlist ? s.message : "Descarga completada: " + s.file);
    if (!s.playlist && s.file && folderMode()) {  // en modo carpeta el archivo se conserva: se puede repetir
      const again = document.createElement("a");
      again.href = "/api/file?keep=1"; again.download = ""; again.textContent = "Descargar de nuevo";
      box.append(" ", again);
    }
    submit.disabled = false; stop(); bar(null); setRetry(false);
    if (!s.playlist && s.file && !wasSaved("single")) { markSaved("single"); save("/api/file"); }
  } else if (s.state === "error") {
    show("error", s.message);
    submit.disabled = false; stop(); bar(null);
    // sin lista de videos (video suelto o lista que no se pudo leer) se reintenta todo
    setRetry(!items.length && !!lastBody);
  } else {
    submit.disabled = false; stop(); bar(null); setRetry(false);
    box.style.display = "none";  // reposo (p. ej. tras salir de la cola)
  }
}

function bar(value) {
  const p = document.getElementById("bar");
  p.style.display = value === null ? "none" : "block";
  if (value !== null) { p.value = value; }
}

function setCancel(visible) {
  document.getElementById("cancel-queued").style.display = visible ? "inline-block" : "none";
}

async function cancelQueued() {
  try { await fetch("/api/downloads/cancel", { method: "POST" }); } catch (e) { /* se verá en el sondeo */ }
  poll();
}

function setRetry(visible) {
  document.getElementById("retry-all").style.display = visible ? "inline-block" : "none";
}

function stop() { if (timer) { clearInterval(timer); timer = null; } }

async function poll() {
  try {
    const resp = await fetch("/api/status");
    if (resp.status === 429) { show("running", (await resp.json()).detail); return; }
    render(await resp.json());
  } catch (e) { show("error", "No se pudo consultar el estado del servidor."); stop(); }
}

function start() { if (!timer) { timer = setInterval(poll, 2000); } }

form.addEventListener("submit", (ev) => {
  ev.preventDefault();
  send({
    url: document.getElementById("url").value,
    mode: document.getElementById("mode").value,
    playlist: document.getElementById("playlist").checked,
    bundle: document.getElementById("bundle").checked,
  });
});

async function send(body) {
  // el progreso y los errores se ven en «Descargas»: se pasa allí desde cualquier pestaña
  showTab("descargas");
  document.getElementById("current").scrollIntoView({ behavior: "smooth", block: "start" });
  lastBody = body;
  try { sessionStorage.setItem("lastBody", JSON.stringify(body)); } catch (e) { /* sin almacenamiento */ }
  setRetry(false);
  try {
    const resp = await fetch("/api/downloads", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
    });
    if (resp.status === 202) {
      show("running", "Descargando… esto puede tardar unos minutos.");
      submit.disabled = true; start(); return;
    }
    const data = await resp.json();
    show("error", typeof data.detail === "string" ? data.detail : "Datos no válidos. Revisa el formulario.");
    if (resp.status === 409) { start(); }
  } catch (e) { show("error", "No se pudo contactar con el servidor."); }
}

document.getElementById("retry-all").addEventListener("click", retryAll);
document.getElementById("cancel-queued").addEventListener("click", cancelQueued);

// ---- Buscador y selección múltiple ----
let busy = false;
let view = [];            // videos mostrados ahora: [{id, title, meta}]
let lastPlaylists = null; // resultados de listas, para volver desde "Ver videos"
const selected = new Set();

function fmtDuration(sec) {
  if (!sec) { return ""; }
  const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
  const pad = (n) => String(n).padStart(2, "0");
  return h ? h + ":" + pad(m) + ":" + pad(s) : m + ":" + pad(s);
}

function setSearchMsg(text, isError) {
  const el = document.getElementById("search-msg");
  el.textContent = text || "";
  el.className = isError ? "err" : "";
}

async function lookup(url) {
  const resp = await fetch(url);
  let data = null;
  try { data = await resp.json(); } catch (e) { /* respuesta sin JSON */ }
  if (!resp.ok) {
    throw new Error(data && typeof data.detail === "string" ? data.detail : "No se pudo consultar YouTube.");
  }
  return data;
}

function updateSelection() {
  const n = selected.size;
  document.getElementById("sel-count").textContent = n ? "(" + n + ")" : "";
  document.getElementById("dl-selected").disabled = busy || n === 0;
  document.getElementById("dl-zip").disabled = busy || n === 0;
  document.getElementById("add-selected").disabled = n === 0;
  document.getElementById("select-all").checked = view.length > 0 && n === view.length;
  document.querySelectorAll(".needs-idle").forEach((b) => { b.disabled = busy || b.dataset.empty === "1"; });
}

function resultRow(title, meta) {
  const li = document.createElement("li");
  const t = document.createElement("span");
  t.className = "t";
  t.textContent = title;
  if (meta) {
    const m = document.createElement("div");
    m.className = "meta";
    m.textContent = meta;
    t.append(m);
  }
  return [li, t];
}

function showResults(title) {
  document.getElementById("results").style.display = "block";
  document.getElementById("results-title").textContent = title;
  document.getElementById("result-list").replaceChildren();
}

function showVideos(title, items, canGoBack) {
  view = items;
  selected.clear();
  showResults(title);
  document.getElementById("back-btn").style.display = canGoBack ? "inline-block" : "none";
  document.getElementById("selection-bar").style.display = items.length ? "flex" : "none";
  const ul = document.getElementById("result-list");
  items.forEach((v, i) => {
    const [li, t] = resultRow(v.title, v.meta);
    const cb = document.createElement("input");
    cb.type = "checkbox";
    cb.setAttribute("aria-label", "Seleccionar " + v.title);
    cb.addEventListener("change", () => { cb.checked ? selected.add(i) : selected.delete(i); updateSelection(); });
    const watch = document.createElement("button");
    watch.type = "button"; watch.textContent = "▶ Ver"; watch.className = "view";
    watch.addEventListener("click", () => play({ id: v.id }, v.title));
    const listen = document.createElement("button");
    listen.type = "button"; listen.textContent = "🎧"; listen.className = "view";
    listen.title = "Escuchar solo el audio"; listen.setAttribute("aria-label", "Escuchar solo el audio de " + v.title);
    listen.addEventListener("click", () => playAudioQueue(view, i));  // y sigue con los siguientes de la lista
    const add = document.createElement("button");
    add.type = "button"; add.textContent = "＋ Lista"; add.className = "view";
    add.title = "Guardar en una lista de reproducción";
    add.setAttribute("aria-label", "Añadir a una lista de reproducción: " + v.title);
    add.addEventListener("click", () => openAddMenu(add, () => [trackOf(v)]));
    li.append(cb, t, watch, listen, add);
    ul.append(li);
  });
  updateSelection();
}

function showPlaylists(list) {
  view = [];
  selected.clear();
  showResults("Listas encontradas");
  document.getElementById("back-btn").style.display = "none";
  document.getElementById("selection-bar").style.display = "none";
  const ul = document.getElementById("result-list");
  list.forEach((p) => {
    const meta = [p.channel, p.count ? p.count + " videos" : ""].filter(Boolean).join(" · ");
    const [li, t] = resultRow(p.title, meta);
    li.append(t);
    [
      ["▶ Ver", () => play({ list: p.id }, p.title)],
      ["🎧 Escuchar", () => listenPlaylist(p.url)],
      ["Ver videos", () => openPlaylist(p)],
      ["Descargar", () => sendList(p.url, false)],
      ["ZIP", () => sendList(p.url, true)],
    ].forEach(([label, fn]) => {
      const b = document.createElement("button");
      b.type = "button"; b.textContent = label; b.className = label.startsWith("▶") || label.startsWith("🎧") ? "view" : "needs-idle";
      b.addEventListener("click", fn);
      li.append(b);
    });
    ul.append(li);
  });
  updateSelection();
}

async function openPlaylist(p) {
  setSearchMsg("Leyendo la lista…");
  try {
    const entries = await lookup("/api/playlist?" + new URLSearchParams({ url: p.url }));
    setSearchMsg("");
    showVideos(p.title, entries.map((e) => ({ id: e.id, title: e.title })), true);
  } catch (e) { setSearchMsg(e.message, true); }
}

// ---- Mis listas de reproducción: datos (sin DOM; se guardan en este navegador) ----
// <lists-data>
const LISTS_KEY = "sd.lists.v1";
const MAX_LISTS = 50;
const MAX_TRACKS = 100;  // igual que el máximo de una descarga por lotes y de la URL del reproductor
const MAX_NAME = 60;
const TRACK_ID = /^[A-Za-z0-9_-]{11}$/;

function cleanName(name) {
  const chars = Array.from(String(name || "")).map((ch) => (ch.charCodeAt(0) < 32 ? " " : ch));
  return chars.join("").split(" ").filter(Boolean).join(" ").slice(0, MAX_NAME);
}

function cleanTrack(t) {
  if (!t || typeof t.id !== "string" || !TRACK_ID.test(t.id)) { return null; }
  return { id: t.id, title: String(t.title || t.id).slice(0, 200), meta: String(t.meta || "").slice(0, 120) };
}

// Lo guardado puede estar corrupto o manipulado: se valida todo al leerlo.
function loadLists(store) {
  let raw = null;
  try { raw = JSON.parse(store.getItem(LISTS_KEY)); } catch (e) { return []; }
  if (!Array.isArray(raw)) { return []; }
  const out = [];
  for (const l of raw.slice(0, MAX_LISTS)) {
    const name = cleanName(l && l.name);
    if (!name || typeof l.id !== "string") { continue; }
    const seen = new Set();
    const tracks = [];
    for (const t of Array.isArray(l.tracks) ? l.tracks : []) {
      const c = cleanTrack(t);
      if (c && !seen.has(c.id) && tracks.length < MAX_TRACKS) { seen.add(c.id); tracks.push(c); }
    }
    out.push({ id: l.id.slice(0, 40), name, tracks });
  }
  return out;
}

function saveLists(store, lists) {
  try { store.setItem(LISTS_KEY, JSON.stringify(lists)); return true; } catch (e) { return false; }
}

function newListId() { return "l" + Date.now().toString(36) + Math.random().toString(36).slice(2, 8); }

function nameTaken(lists, name, exceptId) {
  const n = name.toLowerCase();
  return lists.some((l) => l.id !== exceptId && l.name.toLowerCase() === n);
}

// Las operaciones modifican `lists` en el sitio y devuelven { error } o el resultado.
function createList(lists, rawName) {
  const name = cleanName(rawName);
  if (!name) { return { error: "Escribe un nombre para la lista." }; }
  if (lists.length >= MAX_LISTS) { return { error: "Has llegado al máximo de " + MAX_LISTS + " listas." }; }
  if (nameTaken(lists, name, null)) { return { error: "Ya tienes una lista con ese nombre." }; }
  const list = { id: newListId(), name, tracks: [] };
  lists.push(list);
  return { list };
}

function renameList(lists, id, rawName) {
  const list = lists.find((l) => l.id === id);
  const name = cleanName(rawName);
  if (!list) { return { error: "La lista ya no existe." }; }
  if (!name) { return { error: "Escribe un nombre para la lista." }; }
  if (nameTaken(lists, name, id)) { return { error: "Ya tienes una lista con ese nombre." }; }
  list.name = name;
  return { list };
}

function deleteList(lists, id) {
  const at = lists.findIndex((l) => l.id === id);
  if (at >= 0) { lists.splice(at, 1); }
  return at >= 0;
}

// Añade sin repetir; devuelve cuántas entraron, cuántas ya estaban y si se llenó la lista.
function addTracks(lists, id, tracks) {
  const list = lists.find((l) => l.id === id);
  if (!list) { return { error: "La lista ya no existe." }; }
  let added = 0;
  let duplicates = 0;
  let full = false;
  for (const raw of tracks) {
    const t = cleanTrack(raw);
    if (!t) { continue; }
    if (list.tracks.some((x) => x.id === t.id)) { duplicates++; continue; }
    if (list.tracks.length >= MAX_TRACKS) { full = true; break; }
    list.tracks.push(t);
    added++;
  }
  return { added, duplicates, full, list };
}

function removeTrack(lists, id, trackId) {
  const list = lists.find((l) => l.id === id);
  if (!list) { return false; }
  const before = list.tracks.length;
  list.tracks = list.tracks.filter((t) => t.id !== trackId);
  return list.tracks.length < before;
}

function moveTrack(lists, id, from, to) {
  const list = lists.find((l) => l.id === id);
  if (!list || from < 0 || from >= list.tracks.length || to < 0 || to >= list.tracks.length) { return false; }
  list.tracks.splice(to, 0, list.tracks.splice(from, 1)[0]);
  return true;
}
// </lists-data>

// ---- Reproductor de YouTube incrustado ----
const VIDEO_ID = /^[A-Za-z0-9_-]{11}$/;
const LIST_ID = /^[A-Za-z0-9_-]{10,64}$/;
let playing = null;  // { id?, list?, title }

// Extrae el id de video y/o de lista de una URL de YouTube; null si no es una.
function parseYoutube(text) {
  let u;
  try { u = new URL(String(text).trim()); } catch (e) { return null; }
  if (u.protocol !== "https:" && u.protocol !== "http:") { return null; }
  let host = u.hostname.toLowerCase();
  for (const prefix of ["www.", "m.", "music."]) { if (host.startsWith(prefix)) { host = host.slice(prefix.length); } }
  if (host !== "youtube.com" && host !== "youtu.be") { return null; }
  const parts = u.pathname.split("/").filter(Boolean);
  let id = null;
  if (host === "youtu.be") { id = parts[0]; }
  else if (parts[0] === "watch") { id = u.searchParams.get("v"); }
  else if (["shorts", "embed", "live"].includes(parts[0])) { id = parts[1]; }
  const list = u.searchParams.get("list");
  const out = { id: id && VIDEO_ID.test(id) ? id : null, list: list && LIST_ID.test(list) ? list : null };
  return out.id || out.list ? out : null;
}

function embedUrl(target, autoplay) {
  const base = "https://www.youtube-nocookie.com/embed/";
  if (target.id) {
    const q = new URLSearchParams({ rel: "0" });
    if (autoplay || (target.tracks && target.tracks.length > 1)) { q.set("autoplay", "1"); }
    if (target.list) { q.set("list", target.list); }
    // lista propia: el parámetro `playlist` encadena los siguientes videos sin detenerse
    if (target.tracks && target.tracks.length > 1) {
      q.set("playlist", target.tracks.slice(1).map((t) => t.id).join(","));
    }
    return base + target.id + "?" + q;
  }
  return base + "videoseries?" + new URLSearchParams({ list: target.list });
}

function watchUrl(target) {
  if (target.tracks && target.tracks.length > 1) {
    return "https://www.youtube.com/watch_videos?" + new URLSearchParams({ video_ids: target.tracks.map((t) => t.id).join(",") });
  }
  return target.id
    ? "https://www.youtube.com/watch?" + new URLSearchParams({ v: target.id })
    : "https://www.youtube.com/playlist?" + new URLSearchParams({ list: target.list });
}

function closePlayer() {
  playing = null;
  stopAudio();
  document.getElementById("player-frame").replaceChildren();  // quitar el iframe detiene la reproducción
  document.getElementById("player-card").style.display = "none";
}

// ---- Solo audio: el servidor reenvía únicamente el sonido (/api/audio/ID) al <audio> ----
let audioQueue = [];
let audioIndex = -1;
const audioEl = document.getElementById("audio");

function audioMsg(text, isError) {
  const el = document.getElementById("audio-msg");
  el.textContent = text || "";
  el.className = isError ? "err" : "";
}

function setModeButtons(mode) {
  document.getElementById("mode-video").setAttribute("aria-pressed", String(mode === "video"));
  document.getElementById("mode-audio").setAttribute("aria-pressed", String(mode === "audio"));
  document.getElementById("player-card").dataset.mode = mode;  // en audio el reproductor queda fijo al navegar
}

// ---- Híbrido: si el servidor no puede enviar el audio, la pista pasa al reproductor compacto de YouTube ----
// (todo el trabajo lo hace el navegador; el video se ve en pequeño porque YouTube no permite ocultarlo)
let compactMode = false;  // true: el servidor está lleno o falló; el resto de la cola usa el compacto
let compactToken = 0;     // descarta respuestas tardías si la pista cambió mientras se cargaba
let ytPlayer = null;
let ytApi = null;
const COMPACT_BUSY = "El servidor está ocupado con otros audios: se usa el reproductor compacto de YouTube "
  + "(muestra el video en pequeño; el audio sale de YouTube, no del servidor).";

function loadYtApi() {
  if (window.YT && window.YT.Player) { return Promise.resolve(true); }
  if (!ytApi) {
    ytApi = new Promise((resolve) => {
      const previous = window.onYouTubeIframeAPIReady;
      window.onYouTubeIframeAPIReady = () => { if (previous) { previous(); } resolve(true); };
      const s = document.createElement("script");
      s.src = "https://www.youtube.com/iframe_api";
      s.async = true;
      s.onerror = () => { ytApi = null; resolve(false); };
      document.head.appendChild(s);
      setTimeout(() => resolve(false), 5000);
    });
  }
  return ytApi;
}

function destroyCompact() {
  compactToken++;
  if (ytPlayer && ytPlayer.destroy) { try { ytPlayer.destroy(); } catch (e) { /* ya no existe */ } }
  ytPlayer = null;
  const box = document.getElementById("compact-frame");
  box.replaceChildren();
  box.style.display = "none";
  audioEl.style.display = "";
  delete document.getElementById("player-card").dataset.compact;
}

async function startCompact(id) {
  const token = ++compactToken;
  audioEl.pause();
  audioEl.removeAttribute("src");
  audioEl.load();
  audioEl.style.display = "none";
  const box = document.getElementById("compact-frame");
  box.style.display = "block";
  document.getElementById("player-card").dataset.compact = "1";  // con video visible ya no se fija arriba
  const api = await loadYtApi();
  if (token !== compactToken) { return; }
  if (api && ytPlayer && ytPlayer.loadVideoById) { ytPlayer.loadVideoById(id); return; }
  box.replaceChildren();
  if (api) {  // con la API oficial se sabe cuándo termina y la cola sigue sola
    const holder = document.createElement("div");
    holder.id = "yt-holder";
    box.append(holder);
    ytPlayer = new window.YT.Player("yt-holder", {
      host: "https://www.youtube-nocookie.com",
      width: "356", height: "200", videoId: id,
      playerVars: { autoplay: 1, rel: 0, playsinline: 1, origin: location.origin },
      events: {
        onStateChange: (e) => {
          if (e.data === window.YT.PlayerState.ENDED && audioIndex + 1 < audioQueue.length) { playAudioAt(audioIndex + 1); }
        },
        onError: () => audioMsg("YouTube no permite reproducir este video aquí. Usa «Abrir en YouTube».", true),
      },
    });
  } else {  // sin la API (bloqueada o sin conexión) basta un iframe; para la siguiente pista, «Siguiente»
    const frame = document.createElement("iframe");
    frame.src = embedUrl({ id: id }, true);
    frame.title = "Reproductor compacto de YouTube";
    frame.allow = "autoplay; encrypted-media; picture-in-picture; fullscreen";
    frame.allowFullscreen = true;
    frame.referrerPolicy = "strict-origin-when-cross-origin";
    frame.setAttribute("sandbox", "allow-scripts allow-same-origin allow-presentation allow-popups");
    box.append(frame);
    const current = document.getElementById("audio-msg").textContent;  // conserva el motivo ya mostrado
    if (audioQueue.length > 1 && !current.includes("Siguiente")) {
      audioMsg(current + " Pasa a la siguiente pista con «Siguiente ⏭».", false);
    }
  }
}

function stopAudio() {
  audioEl.pause();
  audioEl.removeAttribute("src");
  audioEl.load();
  destroyCompact();
  compactMode = false;
  document.getElementById("audio-bar").style.display = "none";
  audioQueue = [];
  audioIndex = -1;
  audioMsg("");
}

function playAudioQueue(queue, start) {
  destroyCompact();
  compactMode = false;  // cada lista nueva vuelve a intentarlo primero por el servidor
  audioQueue = queue.map((t) => ({ id: t.id, title: t.title || "" }));
  playAudioAt(start);
}

function playAudioAt(i) {
  const t = audioQueue[i];
  if (!t || !VIDEO_ID.test(t.id)) { return; }
  audioIndex = i;
  playing = { id: t.id, list: null, title: t.title, mode: "audio" };
  document.getElementById("player-frame").replaceChildren();  // sin imagen: se quita el iframe
  document.getElementById("audio-bar").style.display = "block";
  audioMsg(compactMode ? COMPACT_BUSY : "", false);
  if (compactMode) { startCompact(t.id); }
  else {
    destroyCompact();  // si la pista anterior usó el compacto, se quita y vuelve el <audio>
    audioEl.src = "/api/audio/" + t.id;
    audioEl.play().catch(() => { /* si el navegador lo bloquea, basta con pulsar ▶ del reproductor */ });
  }
  document.getElementById("player-title").textContent = t.title || "Audio";
  document.getElementById("audio-track").textContent =
    (audioQueue.length > 1 ? (i + 1) + " de " + audioQueue.length + " · " : "") + (t.title || "");
  document.getElementById("player-open").href = watchUrl(playing);
  document.getElementById("player-download").textContent = "Descargar MP3";
  document.getElementById("audio-prev").disabled = i <= 0;
  document.getElementById("audio-next").disabled = i >= audioQueue.length - 1;
  setModeButtons("audio");
  document.getElementById("player-card").style.display = "block";
  updateSelection();
}

async function listenPlaylist(url) {
  setSearchMsg("Leyendo la lista…");
  try {
    const entries = await lookup("/api/playlist?" + new URLSearchParams({ url: url }));
    if (!entries.length) { setSearchMsg("La lista está vacía.", true); return; }
    setSearchMsg("");
    playAudioQueue(entries.map((e) => ({ id: e.id, title: e.title })), 0);
  } catch (e) { setSearchMsg(e.message, true); }
}

audioEl.addEventListener("ended", () => { if (audioIndex + 1 < audioQueue.length) { playAudioAt(audioIndex + 1); } });
audioEl.addEventListener("error", async () => {
  const src = audioEl.getAttribute("src");
  if (!src) { return; }  // se vació a propósito al cerrar o cambiar de modo
  let msg = "No se pudo reproducir el audio.";
  let status = 0;
  try {  // el <audio> no muestra el motivo: se pide el primer byte para leer el estado y el mensaje
    const r = await fetch(src, { headers: { Range: "bytes=0-0" } });
    status = r.status;
    if (!r.ok) { const d = await r.json(); if (d && typeof d.detail === "string") { msg = d.detail; } }
    else if (r.body) { r.body.cancel(); }
  } catch (e) { /* se mantiene el mensaje genérico */ }
  if (src !== audioEl.getAttribute("src")) { return; }  // mientras tanto cambió de pista o se cerró
  if ([429, 502, 503].includes(status) && audioQueue[audioIndex]) {
    // servidor lleno, limitado o sin poder obtener el audio: la carga pasa al navegador
    // 429/503: el servidor no da más, el resto de la cola también va por el navegador.
    // 502: falló solo este video; la siguiente pista vuelve a intentarlo por el servidor.
    compactMode = status !== 502;
    audioMsg(status === 502 ? msg + " Se usa el reproductor compacto de YouTube." : COMPACT_BUSY, false);
    startCompact(audioQueue[audioIndex].id);
    return;
  }
  audioMsg(msg + " Prueba «▶ Video» o «Abrir en YouTube».", true);
});
document.getElementById("audio-prev").addEventListener("click", () => playAudioAt(audioIndex - 1));
document.getElementById("audio-next").addEventListener("click", () => playAudioAt(audioIndex + 1));
document.getElementById("mode-video").addEventListener("click", () => {
  if (!playing || !playing.id) { return; }
  // si se escuchaba una cola, el video sigue con la misma cola desde la pista actual
  if (audioQueue.length > 1) { playVideoQueue(audioQueue.slice(audioIndex), playing.title); }
  else { play({ id: playing.id }, playing.title); }
});
document.getElementById("mode-audio").addEventListener("click", () => {
  if (!playing) { return; }
  if (playing.tracks) { playAudioQueue(playing.tracks, 0); }  // lista propia en video: audio desde el principio
  else if (playing.id) {
    const at = view.findIndex((v) => v.id === playing.id);
    if (at >= 0) { playAudioQueue(view, at); } else { playAudioQueue([{ id: playing.id, title: playing.title }], 0); }
  } else if (playing.list) { listenPlaylist(watchUrl(playing)); }
});

function play(target, title) {
  if ((target.id && !VIDEO_ID.test(target.id)) || (!target.id && !(target.list && LIST_ID.test(target.list)))) {
    setSearchMsg("No se pudo abrir ese video.", true);
    return;
  }
  stopAudio();
  setModeButtons("video");
  document.getElementById("audio-bar").style.display = "none";
  // lista propia: `tracks` son todos los videos a encadenar (el primero es target.id)
  const tracks = (target.tracks || []).filter((t) => VIDEO_ID.test(t.id));
  playing = { id: target.id || null, list: target.list || null, title: title || "", mode: "video",
              tracks: tracks.length > 1 ? tracks : null };
  const frame = document.createElement("iframe");
  frame.src = embedUrl(playing);
  frame.title = "Reproductor de YouTube";
  frame.allow = "autoplay; encrypted-media; picture-in-picture; fullscreen";
  frame.allowFullscreen = true;
  frame.referrerPolicy = "strict-origin-when-cross-origin";
  frame.setAttribute("sandbox", "allow-scripts allow-same-origin allow-presentation allow-popups");
  document.getElementById("player-frame").replaceChildren(frame);
  document.getElementById("player-title").textContent = title || (target.id ? "Video" : "Lista de reproducción");
  document.getElementById("player-open").href = watchUrl(playing);
  document.getElementById("player-download").textContent =
    playing.tracks || !target.id ? "Descargar la lista" : "Descargar este video";
  const card = document.getElementById("player-card");
  card.style.display = "block";
  updateSelection();
  card.scrollIntoView({ block: "nearest", behavior: "smooth" });
}

function downloadPlaying() {
  if (!playing) { return; }
  // escuchando solo el audio, «Descargar» baja el MP3 aunque el formato elegido sea video
  const mode = playing.mode === "audio" ? "audio" : document.getElementById("mode").value;
  if (playing.tracks) {  // lista propia reproduciéndose en video: se baja completa
    send({ videos: playing.tracks.map((t) => ({ id: t.id, title: t.title })), mode: mode });
  } else if (playing.id) { send({ videos: [{ id: playing.id, title: playing.title }], mode: mode }); }
  else { sendList(watchUrl(playing), false); }
}

document.getElementById("player-close").addEventListener("click", closePlayer);
document.getElementById("player-download").addEventListener("click", downloadPlaying);
document.getElementById("listen-url").addEventListener("click", () => {
  const target = parseYoutube(document.getElementById("url").value);
  if (!target) {
    show("error", "Pega una URL de un video o lista de YouTube para poder escucharla.");
    return;
  }
  if (target.id) { playAudioQueue([{ id: target.id, title: "" }], 0); }
  else { listenPlaylist("https://www.youtube.com/playlist?" + new URLSearchParams({ list: target.list })); }
});
document.getElementById("view-url").addEventListener("click", () => {
  const target = parseYoutube(document.getElementById("url").value);
  if (!target) {
    show("error", "Pega una URL de un video o lista de YouTube para poder verla.");
    return;
  }
  play(target, "");
});

function sendList(url, bundle) {
  send({ url: url, mode: document.getElementById("mode").value, playlist: true, bundle: bundle });
}

function downloadSelected(bundle) {
  const videos = [...selected].sort((a, b) => a - b).map((i) => ({ id: view[i].id, title: view[i].title }));
  if (!videos.length) { return; }
  send({ videos: videos, mode: document.getElementById("mode").value, bundle: bundle });
}

document.getElementById("search-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const q = document.getElementById("q").value.trim();
  if (!q) { setSearchMsg("Escribe qué buscar.", true); return; }
  const kind = document.getElementById("kind").value;
  const btn = document.getElementById("search-btn");
  btn.disabled = true;
  setSearchMsg("Buscando…");
  try {
    const found = await lookup("/api/search?" + new URLSearchParams({ q: q, kind: kind }));
    setSearchMsg(found.length ? "" : "Sin resultados.");
    if (kind === "playlist") { lastPlaylists = found; showPlaylists(found); }
    else {
      lastPlaylists = null;
      showVideos("Resultados: " + q, found.map((v) => ({
        id: v.id, title: v.title, meta: [v.channel, fmtDuration(v.duration)].filter(Boolean).join(" · "),
      })), false);
    }
  } catch (e) { setSearchMsg(e.message, true); }
  finally { btn.disabled = false; }
});

document.getElementById("select-all").addEventListener("change", (ev) => {
  selected.clear();
  if (ev.target.checked) { view.forEach((_, i) => selected.add(i)); }
  document.querySelectorAll("#result-list input[type=checkbox]").forEach((cb) => { cb.checked = ev.target.checked; });
  updateSelection();
});
document.getElementById("dl-selected").addEventListener("click", () => downloadSelected(false));
document.getElementById("dl-zip").addEventListener("click", () => downloadSelected(true));
document.getElementById("back-btn").addEventListener("click", () => { if (lastPlaylists) { showPlaylists(lastPlaylists); } });
document.getElementById("zip-btn").addEventListener("click", () => save("/api/zip"));

// ---- Mis listas de reproducción: interfaz ----
const memoryStore = {
  data: {},
  getItem(k) { return k in this.data ? this.data[k] : null; },
  setItem(k, v) { this.data[k] = v; },
};
function listStore() { try { return window.localStorage; } catch (e) { return memoryStore; } }
let lists = loadLists(listStore());
let openListId = null;
let toastTimer = null;
let menuAnchor = null;

function toast(text, isError) {
  const el = document.getElementById("toast");
  el.textContent = text;
  el.className = isError ? "err" : "";
  el.style.display = "block";
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.style.display = "none"; }, 3500);
}

function listsMsg(text, isError) {
  const el = document.getElementById("lists-msg");
  el.textContent = text || "";
  el.className = isError ? "err" : "";
}

function persistLists() {
  if (saveLists(listStore(), lists)) { return true; }
  toast("No se pudieron guardar las listas (almacenamiento lleno o bloqueado).", true);
  return false;
}

function trackOf(v) { return { id: v.id, title: v.title, meta: v.meta || "" }; }

// Reproducción seguida: el audio usa la cola con avance automático; el video encadena con `playlist=`.
function playVideoQueue(tracks, name) {
  if (!tracks.length) { return; }
  play({ id: tracks[0].id, tracks: tracks.slice(0, MAX_TRACKS) }, name || tracks[0].title);
}

function listButton(label, title, onClick, disabled) {
  const b = document.createElement("button");
  b.type = "button"; b.textContent = label; b.title = title; b.setAttribute("aria-label", title);
  b.disabled = !!disabled;
  b.addEventListener("click", onClick);
  return b;
}

function countLabel(n) { return n + (n === 1 ? " canción" : " canciones"); }

function renderLists() {
  document.getElementById("badge-listas").textContent = lists.length ? String(lists.length) : "";
  const open = lists.find((l) => l.id === openListId) || null;
  if (!open) { openListId = null; }
  document.getElementById("list-detail").style.display = open ? "block" : "none";
  document.getElementById("lists-index").style.display = open ? "none" : "block";
  document.getElementById("list-new").style.display = open ? "none" : "";
  if (open) { document.getElementById("list-create").style.display = "none"; renderListDetail(open); }
  else { renderListsIndex(); }
  updateSelection();
}

function renderListsIndex() {
  const ul = document.getElementById("lists-index");
  ul.replaceChildren();
  if (!lists.length) {
    const li = document.createElement("li");
    li.textContent = "Aún no tienes listas. Crea una con «＋ Nueva lista» o pulsa «＋ Lista» en cualquier canción.";
    ul.append(li);
    return;
  }
  lists.forEach((l) => {
    const li = document.createElement("li");
    const t = document.createElement("span");
    t.className = "t";
    t.textContent = l.name;
    const meta = document.createElement("div");
    meta.className = "meta";
    meta.textContent = countLabel(l.tracks.length);
    t.append(meta);
    const empty = l.tracks.length === 0;
    li.append(t,
      listButton("Abrir", "Abrir la lista " + l.name, () => { openListId = l.id; listsMsg(""); renderLists(); }),
      listButton("▶", "Reproducir en video la lista " + l.name, () => playVideoQueue(l.tracks, l.name), empty),
      listButton("🎧", "Reproducir solo el audio de la lista " + l.name, () => playAudioQueue(l.tracks, 0), empty));
    ul.append(li);
  });
}

function renderListDetail(list) {
  document.getElementById("list-title").textContent = list.name + " · " + countLabel(list.tracks.length);
  document.getElementById("list-rename-form").style.display = "none";
  const empty = list.tracks.length === 0;
  document.getElementById("list-play-video").disabled = empty;
  document.getElementById("list-play-audio").disabled = empty;
  document.getElementById("list-download").dataset.empty = empty ? "1" : "0";
  document.getElementById("list-download").disabled = empty || busy;
  const ul = document.getElementById("list-tracks");
  ul.replaceChildren();
  if (empty) {
    const li = document.createElement("li");
    li.textContent = "Esta lista está vacía. Busca canciones y pulsa «＋ Lista» para añadirlas.";
    ul.append(li);
    return;
  }
  list.tracks.forEach((t, i) => {
    const li = document.createElement("li");
    const n = document.createElement("span");
    n.className = "n";
    n.textContent = String(i + 1);
    const text = document.createElement("span");
    text.className = "t";
    text.textContent = t.title;
    if (t.meta) {
      const meta = document.createElement("div");
      meta.className = "meta";
      meta.textContent = t.meta;
      text.append(meta);
    }
    li.append(n, text,
      listButton("▶", "Ver en video desde «" + t.title + "» y seguir con el resto", () => playVideoQueue(list.tracks.slice(i), list.name)),
      listButton("🎧", "Escuchar desde «" + t.title + "» y seguir con el resto", () => playAudioQueue(list.tracks, i)),
      listButton("↑", "Subir «" + t.title + "»", () => { if (moveTrack(lists, list.id, i, i - 1) && persistLists()) { renderLists(); } }, i === 0),
      listButton("↓", "Bajar «" + t.title + "»", () => { if (moveTrack(lists, list.id, i, i + 1) && persistLists()) { renderLists(); } }, i === list.tracks.length - 1),
      listButton("✕", "Quitar «" + t.title + "» de la lista", () => { if (removeTrack(lists, list.id, t.id) && persistLists()) { renderLists(); } }));
    ul.append(li);
  });
}

// Menú «añadir a una lista»: elegir una existente o crear una nueva en ese mismo momento.
function closeAddMenu() {
  document.getElementById("add-menu").style.display = "none";
  menuAnchor = null;
}

function finishAdd(result, listName) {
  if (result.error) { toast(result.error, true); return; }
  if (!persistLists()) { return; }
  renderLists();
  if (!result.added && result.duplicates) { toast("Ya estaba en «" + listName + "»."); }
  else {
    toast("Añadido a «" + listName + "» (" + countLabel(result.added) + ")"
      + (result.duplicates ? ", " + result.duplicates + " ya estaban" : "")
      + (result.full ? ". La lista se llenó (máximo " + MAX_TRACKS + ")." : "."), !!result.full && !result.added);
  }
  closeAddMenu();
}

function openAddMenu(anchor, getTracks) {
  const tracks = getTracks().map(cleanTrack).filter(Boolean);
  if (!tracks.length) { toast("No hay canciones para añadir.", true); return; }
  const menu = document.getElementById("add-menu");
  menu.replaceChildren();
  const head = document.createElement("div");
  head.className = "hd";
  head.textContent = tracks.length === 1 ? "Añadir a una lista" : "Añadir " + tracks.length + " canciones a una lista";
  menu.append(head);
  lists.forEach((l) => {
    const b = document.createElement("button");
    b.type = "button";
    b.textContent = l.name + " (" + l.tracks.length + ")";
    b.addEventListener("click", () => finishAdd(addTracks(lists, l.id, tracks), l.name));
    menu.append(b);
  });
  const form = document.createElement("form");
  const input = document.createElement("input");
  input.type = "text"; input.maxLength = MAX_NAME; input.autocomplete = "off";
  input.placeholder = lists.length ? "＋ Nueva lista…" : "Nombre de tu primera lista";
  input.setAttribute("aria-label", "Nombre de la nueva lista");
  const err = document.createElement("div");
  err.className = "err";
  const create = document.createElement("button");
  create.type = "submit"; create.className = "primary"; create.textContent = "Crear y añadir";
  form.append(input, err, create);
  form.addEventListener("submit", (ev) => {
    ev.preventDefault();
    const made = createList(lists, input.value);
    if (made.error) { err.textContent = made.error; return; }
    finishAdd(addTracks(lists, made.list.id, tracks), made.list.name);
  });
  menu.append(form);
  const box = anchor.getBoundingClientRect();
  menu.style.display = "block";
  menu.style.top = (window.scrollY + box.bottom + 4) + "px";
  menu.style.left = Math.max(8, Math.min(window.scrollX + box.left, window.scrollX + document.documentElement.clientWidth - menu.offsetWidth - 8)) + "px";
  menuAnchor = anchor;
  (lists.length ? menu.querySelector("button") : input).focus();
}

document.addEventListener("click", (ev) => {
  const menu = document.getElementById("add-menu");
  if (menu.style.display !== "none" && !menu.contains(ev.target) && !(menuAnchor && menuAnchor.contains(ev.target))) { closeAddMenu(); }
});
document.addEventListener("keydown", (ev) => { if (ev.key === "Escape") { closeAddMenu(); } });

document.getElementById("list-new").addEventListener("click", () => {
  const form = document.getElementById("list-create");
  form.style.display = "flex";
  document.getElementById("list-create-name").focus();
});
document.getElementById("list-create-cancel").addEventListener("click", () => {
  document.getElementById("list-create").style.display = "none";
  listsMsg("");
});
document.getElementById("list-create").addEventListener("submit", (ev) => {
  ev.preventDefault();
  const input = document.getElementById("list-create-name");
  const made = createList(lists, input.value);
  if (made.error) { listsMsg(made.error, true); return; }
  if (!persistLists()) { return; }
  input.value = "";
  document.getElementById("list-create").style.display = "none";
  listsMsg("Lista «" + made.list.name + "» creada. Añade canciones con «＋ Lista» en el buscador.");
  renderLists();
});
document.getElementById("list-back").addEventListener("click", () => { openListId = null; listsMsg(""); renderLists(); });
document.getElementById("list-rename").addEventListener("click", () => {
  const list = lists.find((l) => l.id === openListId);
  if (!list) { return; }
  const form = document.getElementById("list-rename-form");
  form.style.display = "flex";
  const input = document.getElementById("list-rename-name");
  input.value = list.name;
  input.focus();
  input.select();
});
document.getElementById("list-rename-cancel").addEventListener("click", () => {
  document.getElementById("list-rename-form").style.display = "none";
});
document.getElementById("list-rename-form").addEventListener("submit", (ev) => {
  ev.preventDefault();
  const result = renameList(lists, openListId, document.getElementById("list-rename-name").value);
  if (result.error) { listsMsg(result.error, true); return; }
  if (persistLists()) { listsMsg("Lista renombrada."); renderLists(); }
});
document.getElementById("list-delete").addEventListener("click", () => {
  const list = lists.find((l) => l.id === openListId);
  if (!list || !window.confirm("¿Eliminar la lista «" + list.name + "» y sus " + countLabel(list.tracks.length) + "?")) { return; }
  deleteList(lists, list.id);
  openListId = null;
  if (persistLists()) { listsMsg("Lista «" + list.name + "» eliminada."); renderLists(); }
});
document.getElementById("list-play-video").addEventListener("click", () => {
  const list = lists.find((l) => l.id === openListId);
  if (list) { playVideoQueue(list.tracks, list.name); }
});
document.getElementById("list-play-audio").addEventListener("click", () => {
  const list = lists.find((l) => l.id === openListId);
  if (list) { playAudioQueue(list.tracks, 0); }
});
document.getElementById("list-download").addEventListener("click", () => {
  const list = lists.find((l) => l.id === openListId);
  if (list && list.tracks.length) {
    send({ videos: list.tracks.map((t) => ({ id: t.id, title: t.title })), mode: document.getElementById("mode").value });
  }
});
document.getElementById("add-selected").addEventListener("click", (ev) => {
  openAddMenu(ev.currentTarget, () => [...selected].sort((a, b) => a - b).map((i) => trackOf(view[i])));
});
document.getElementById("player-add").addEventListener("click", (ev) => {
  if (!playing) { return; }
  openAddMenu(ev.currentTarget, () => playing.tracks ? playing.tracks : (playing.id ? [{ id: playing.id, title: playing.title }] : []));
});
window.addEventListener("storage", (ev) => {  // otra pestaña cambió las listas
  if (ev.key === LISTS_KEY) { lists = loadLists(listStore()); renderLists(); }
});
renderLists();

const HIST_LABELS = { done: "Completada", error: "Con error" };

async function loadHistory() {
  let list = [];
  try { list = await (await fetch("/api/history")).json(); } catch (e) { return; }
  const ul = document.getElementById("history-list");
  ul.replaceChildren();
  document.getElementById("history").style.display = list.length ? "block" : "none";
  list.forEach((h) => {
    const li = document.createElement("li");
    const t = document.createElement("span");
    t.className = "t";
    const kind = h.playlist ? "Lista" : (h.mode === "audio" ? "Audio" : "Video");
    t.textContent = kind + ": " + h.title;
    const st = document.createElement("span");
    st.className = "st-" + h.state;
    let label = HIST_LABELS[h.state] || h.state;
    if (h.playlist && h.items.length) {
      label += " (" + h.items.filter((i) => i.state === "done").length + "/" + h.items.length + ")";
    }
    st.textContent = label;
    li.append(t, st);
    if (h.state === "error" && h.message) { li.title = h.message; }
    ul.append(li);
  });
}

let historyJob = 0;  // última descarga terminada cuyo historial ya se cargó
loadHistory();
// ---- Pestañas ----
const TABS = ["buscar", "listas", "descargas"];
const tabBar = document.querySelector(".tabbar");

function showTab(name, focus) {
  if (!TABS.includes(name)) { name = "buscar"; }
  currentTab = name;
  TABS.forEach((t) => {
    const btn = document.getElementById("tab-btn-" + t);
    const on = t === name;
    btn.setAttribute("aria-selected", String(on));
    btn.tabIndex = on ? 0 : -1;
    document.getElementById("tab-" + t).hidden = !on;
    if (on && focus) { btn.focus(); }
  });
  if (name === "descargas" && lastSnap) { updateDownloadsBadge(lastSnap); }  // al abrirla, el resultado ya está visto
  closeAddMenu();
  if (location.hash !== "#" + name) { history.replaceState(null, "", "#" + name); }
}

function syncTabbarHeight() {
  document.documentElement.style.setProperty("--tabbar-h", tabBar.offsetHeight + "px");
}

document.querySelectorAll(".tabs button[role=tab]").forEach((b) => b.addEventListener("click", () => {
  showTab(b.dataset.tab);
  window.scrollTo({ top: 0 });
}));
document.querySelector(".tabs").addEventListener("keydown", (ev) => {
  const at = TABS.indexOf(currentTab);
  const moves = { ArrowRight: (at + 1) % TABS.length, ArrowLeft: (at + TABS.length - 1) % TABS.length, Home: 0, End: TABS.length - 1 };
  if (ev.key in moves) { ev.preventDefault(); showTab(TABS[moves[ev.key]], true); }
});
window.addEventListener("hashchange", () => showTab(location.hash.slice(1)));
window.addEventListener("resize", syncTabbarHeight);
showTab(location.hash.slice(1));
syncTabbarHeight();

async function initFolder() {
  if (folderSupported) {
    try { document.getElementById("dest-folder").checked = localStorage.getItem("dest") === "folder"; }
    catch (e) { /* sin almacenamiento: descarga normal */ }
    folder = (await dbGet("folder")) || null;
  }
  await updateFolderUi();
}

document.querySelectorAll("input[name=dest]").forEach((r) => r.addEventListener("change", () => {
  try { localStorage.setItem("dest", folderMode() ? "folder" : "device"); } catch (e) { /* sin almacenamiento */ }
  updateFolderUi();
}));
document.getElementById("folder-pick").addEventListener("click", pickFolder);
document.getElementById("folder-grant").addEventListener("click", grantFolder);
document.getElementById("folder-forget").addEventListener("click", forgetFolder);

// la carpeta se restaura antes del primer sondeo: si hay algo por guardar, ya se sabe dónde
initFolder().then(poll).then(() => { if (submit.disabled) start(); });
</script>
</body>
</html>
"""


class VideoRef(BaseModel):
    id: str = Field(pattern=r"^[A-Za-z0-9_-]{11}$")
    title: str = Field("", max_length=200)


class DownloadRequest(BaseModel):
    url: str = Field("", max_length=2048)
    mode: Literal["video", "audio"] = "video"
    playlist: bool = False
    # Selección de videos sueltos (p. ej. marcados en el buscador); sustituye a `url`.
    videos: list[VideoRef] | None = Field(None, max_length=100)
    # True: además de los archivos, la página pide todo junto en un único ZIP al terminar.
    bundle: bool = False


class DownloadState:
    """Estado en memoria de la única descarga activa (un video o una lista)."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.state: Literal["idle", "queued", "running", "done", "error"] = "idle"
        self.ticket: Ticket | None = None  # puesto en la cola de espera (privado)
        self.new_job = False  # True si el puesto es de una descarga nueva (se puede cancelar)
        self.message: str | None = None
        self.file: str | None = None
        self.progress: int | None = None
        self.playlist = False
        self.bundle = False
        self.items: list[dict] = []
        # privado: nunca se expone al cliente
        self.path: Path | None = None
        self.item_paths: dict[int, Path] = {}
        self.item_urls: list[str] = []
        self.mode = "video"
        self.root: Path | None = None
        self.url = ""
        self.job = 0  # número de descarga dentro de la sesión (sube en cada una nueva)
        self.history: list[dict] = []

    def snapshot(self) -> dict:
        with self.lock:
            return {
                "state": self.state,
                "message": self.message,
                "file": self.file,
                "progress": self.progress,
                "playlist": self.playlist,
                "bundle": self.bundle,
                "job": self.job,
                "items": [dict(it) for it in self.items],
            }

    def history_snapshot(self) -> list[dict]:
        with self.lock:
            return [dict(h, items=[dict(i) for i in h["items"]]) for h in reversed(self.history)]

    def is_busy(self) -> bool:
        """Hay una descarga esperando turno o en curso."""
        with self.lock:
            return self.state in ("queued", "running")

    def mark_running(self) -> None:
        with self.lock:
            if self.state == "queued":
                self.state = "running"

    def cancel_queued(self) -> Ticket | None:
        """Cancela una descarga nueva que aún espera turno. Devuelve su ticket, o None."""
        with self.lock:
            if self.state == "queued" and self.new_job and self.ticket is not None:
                return self.ticket
            return None

    def abort_queued(self) -> Path | None:
        """Deja la sesión en reposo tras cancelar. Devuelve el directorio a borrar."""
        with self.lock:
            root = self.root
            self.state, self.message, self.progress = "idle", None, None
            self.items, self.ticket, self.root, self.path = [], None, None, None
            return root

    def _record(self) -> None:
        """Anota (o actualiza) la descarga actual en el historial. Requiere el lock."""
        if self.job == 0:
            return
        entry = {
            "job": self.job,
            "url": self.url,
            "mode": self.mode,
            "playlist": self.playlist,
            "state": self.state,
            "message": self.message,
            "title": self.file or self.url,
            "items": [{"title": i["title"], "state": i["state"]} for i in self.items],
            "finished_at": int(time.time()),
        }
        if self.history and self.history[-1]["job"] == self.job:
            self.history[-1] = entry
        else:
            self.history.append(entry)
            del self.history[:-MAX_HISTORY]

    def zip_sources(self) -> list[tuple[int, Path]]:
        """Archivos listos de la descarga actual, en orden (vacío si aún hay trabajo en curso)."""
        with self.lock:
            if self.state in ("queued", "running"):
                return []
            return [(i, p) for i, p in sorted(self.item_paths.items()) if p.is_file()]

    def try_start(
        self,
        playlist: bool = False,
        mode: str = "video",
        url: str = "",
        ticket: Ticket | None = None,
        bundle: bool = False,
    ) -> tuple[bool, Path | None]:
        """Reserva la descarga (queda en cola). Devuelve (ok, directorio anterior sin recoger)."""
        with self.lock:
            if self.state in ("queued", "running"):
                return False, None
            stale = self.root
            self.state, self.message, self.file, self.progress = "queued", None, None, 0
            self.ticket, self.new_job = ticket, True
            self.playlist, self.items, self.mode, self.url = playlist, [], mode, url
            self.bundle = bundle
            self.job += 1
            self.path, self.item_paths, self.item_urls, self.root = None, {}, [], None
            return True, stale

    def set_progress(self, pct: float, i: int | None = None) -> None:
        """Avance de un video (i) o del video suelto (None). Nunca retrocede."""
        with self.lock:
            value = int(pct)
            if i is None:
                self.progress = max(self.progress or 0, value)
            else:
                self.items[i]["progress"] = max(self.items[i]["progress"], value)

    def try_retry(
        self, i: int, ticket: Ticket | None = None
    ) -> tuple[str, str | None, str, Path | None]:
        """Reserva el reintento de un video con error de la lista (queda en cola).

        Devuelve (resultado, url, modo, raíz); resultado: "ok", "missing" o "busy".
        """
        with self.lock:
            if not self.playlist or not 0 <= i < len(self.items):
                return "missing", None, self.mode, None
            if (
                self.state in ("queued", "running")
                or self.items[i]["state"] != "error"
                or self.root is None
            ):
                return "busy", None, self.mode, None
            self.state, self.message = "queued", None
            self.ticket, self.new_job = ticket, False
            self.items[i].update(state="pending", message=None, progress=0)
            return "ok", self.item_urls[i], self.mode, self.root

    def set_root(self, root: Path) -> None:
        with self.lock:
            self.root = root

    def finish(
        self,
        state: str,
        message: str | None = None,
        file: str | None = None,
        path: Path | None = None,
    ) -> None:
        with self.lock:
            self.state, self.message, self.file, self.path = state, message, file, path  # type: ignore[assignment]
            if state == "done" and not self.playlist:
                self.progress = 100
            self._record()

    def take_file(self) -> Path | None:
        """Entrega la ruta del video suelto una sola vez y vuelve a reposo."""
        with self.lock:
            path = self.path
            if path is not None:
                self.state, self.message, self.file, self.path = "idle", None, None, None
                self.root = None
            return path

    def peek_file(self) -> Path | None:
        """Ruta del video suelto ya descargado, sin consumirlo ni cambiar el estado."""
        with self.lock:
            return self.path if self.state == "done" else None

    def set_items(self, entries: list[downloader.PlaylistEntry]) -> None:
        with self.lock:
            self.items = [
                {"title": e.title, "state": "pending", "message": None, "progress": 0}
                for e in entries
            ]
            self.item_urls = [e.url for e in entries]

    def update_item(
        self, i: int, state: str, message: str | None = None, path: Path | None = None
    ) -> None:
        with self.lock:
            item = self.items[i]
            item["state"], item["message"] = state, message
            if state == "running":
                item["progress"] = 0
            elif state == "done":
                item["progress"] = 100
            if path is not None:
                self.item_paths[i] = path

    def summary(self) -> tuple[int, int]:
        with self.lock:
            return sum(it["state"] == "done" for it in self.items), len(self.items)

    def item_file(self, i: int) -> Path | None:
        with self.lock:
            return self.item_paths.get(i)


def _run(state: DownloadState, url: str, mode: str, dest: Path) -> None:
    try:
        result = Path(
            downloader.download(url, mode, dest, on_progress=state.set_progress)  # type: ignore[arg-type]
        )
    except SilentDownloadError as exc:
        shutil.rmtree(dest, ignore_errors=True)
        state.finish("error", message=str(exc))
    except Exception:  # noqa: BLE001 - nunca exponer trazas al cliente
        log.exception("Fallo inesperado en la descarga")
        shutil.rmtree(dest, ignore_errors=True)
        state.finish("error", message=GENERIC_ERROR)
    else:
        state.finish("done", file=result.name, path=result)


def _run_playlist(state: DownloadState, url: str, mode: str, root: Path) -> None:
    _run_entries(state, lambda: downloader.list_playlist(url, MAX_PLAYLIST), mode, root)


def _run_batch(state: DownloadState, entries: list, mode: str, root: Path) -> None:
    """Descarga una selección de videos ya conocida (sin leer ninguna lista)."""
    _run_entries(state, lambda: entries, mode, root)


def _run_entries(state: DownloadState, get_entries, mode: str, root: Path) -> None:
    try:
        entries = get_entries()
        state.set_items(entries)
        for i, entry in enumerate(entries):
            _download_item(state, i, entry.url, mode, root)
    except SilentDownloadError as exc:
        shutil.rmtree(root, ignore_errors=True)
        state.finish("error", message=str(exc))
        return
    except Exception:  # noqa: BLE001
        log.exception("Fallo inesperado en la lista de reproducción")
        shutil.rmtree(root, ignore_errors=True)
        state.finish("error", message=GENERIC_ERROR)
        return
    _finish_playlist(state)


def _download_item(state: DownloadState, i: int, url: str, mode: str, root: Path) -> None:
    """Descarga un video de la lista y anota su resultado; nunca lanza."""
    state.update_item(i, "running")
    dest = root / str(i)
    shutil.rmtree(dest, ignore_errors=True)  # restos de un intento anterior
    dest.mkdir()
    try:
        result = Path(
            downloader.download(
                url, mode, dest, on_progress=lambda pct: state.set_progress(pct, i)  # type: ignore[arg-type]
            )
        )
    except SilentDownloadError as exc:
        state.update_item(i, "error", message=str(exc))
    except Exception:  # noqa: BLE001 - nunca exponer trazas al cliente
        log.exception("Fallo inesperado en el video %d de la lista", i)
        state.update_item(i, "error", message=GENERIC_ERROR)
    else:
        state.update_item(i, "done", path=result)


def _finish_playlist(state: DownloadState) -> None:
    ok, total = state.summary()
    if ok == 0:
        state.finish("error", message="No se pudo descargar ningún video de la lista.")
    else:
        state.finish("done", message=f"Lista completada: {ok} de {total} videos descargados.")


def _retry_item(state: DownloadState, i: int, url: str, mode: str, root: Path) -> None:
    try:
        _download_item(state, i, url, mode, root)
    finally:
        _finish_playlist(state)


class Sessions:
    """Una DownloadState por sesión de navegador (cookie), con tope y expulsión LRU."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self._by_id: OrderedDict[str, DownloadState] = OrderedDict()

    def get(self, sid: str | None) -> tuple[str, DownloadState]:
        evicted: list[Path] = []
        with self.lock:
            if sid is not None and sid in self._by_id:
                self._by_id.move_to_end(sid)
                return sid, self._by_id[sid]
            sid = secrets.token_urlsafe(24)  # nunca se reutiliza un id que mande el cliente
            state = self._by_id[sid] = DownloadState()
            for old in list(self._by_id):
                if len(self._by_id) <= MAX_SESSIONS:
                    break
                candidate = self._by_id[old]
                if old != sid and not candidate.is_busy():
                    del self._by_id[old]
                    if candidate.root is not None:
                        evicted.append(candidate.root)
        for root in evicted:
            shutil.rmtree(root, ignore_errors=True)
        return sid, state


def _make_zip(sources: list[tuple[int, Path]]) -> Path:
    """Empaqueta los archivos en un ZIP sin comprimir (MP3/MP4 ya van comprimidos)."""
    root = sources[0][1].parent.parent
    archive = root / f"bundle-{secrets.token_hex(6)}.zip"
    try:
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_STORED, allowZip64=True) as zf:
            for i, path in sources:
                zf.write(path, f"{i + 1:02d} - {path.name}")
    except OSError:
        archive.unlink(missing_ok=True)
        raise
    return archive


def client_ip(request: Request) -> str:
    """IP del cliente. Tras un proxy de confianza (TRUST_FORWARDED_FOR=1) se usa la última
    entrada de X-Forwarded-For, la que añadió el propio proxy; las anteriores las controla
    el cliente y se ignoran."""
    if os.environ.get("TRUST_FORWARDED_FOR") == "1":
        last = request.headers.get("x-forwarded-for", "").split(",")[-1].strip()
        if last:
            return last
    return request.client.host if request.client else "desconocido"


def _worker(state: DownloadState, scheduler: Scheduler, ticket: Ticket, done, fn, *args) -> None:
    """Espera el turno en la cola, ejecuta la descarga y libera el hueco y el cupo de la IP."""
    try:
        if not scheduler.wait_turn(ticket):
            root = state.abort_queued()
            if root is not None:
                shutil.rmtree(root, ignore_errors=True)
            return
        try:
            state.mark_running()
            fn(*args)
        finally:
            scheduler.release()
    finally:
        done()


def _too_many(detail: str, wait: float, status_code: int = 429) -> JSONResponse:
    seconds = max(1, math.ceil(wait))
    return JSONResponse(
        {"detail": f"{detail} Inténtalo de nuevo en {seconds} s."},
        status_code=status_code,
        headers={"Retry-After": str(seconds)},
    )


def create_app() -> FastAPI:
    app = FastAPI(title="Silent Download", docs_url=None, redoc_url=None, openapi_url=None)
    sessions = Sessions()
    app.state.sessions = sessions  # solo lectura; lo usan las pruebas
    scheduler = Scheduler(MAX_CONCURRENT)
    limiter = SlidingWindowLimiter()
    start_lock = threading.Lock()  # hace atómico "comprobar cupos + reservar + encolar"
    search_slots = threading.BoundedSemaphore(MAX_SEARCHES)
    streams = stream.StreamLimiter(MAX_STREAMS, MAX_STREAMS_PER_IP, STREAM_LEASE)
    # se busca `downloader.resolve_audio` en cada llamada para poder sustituirlo en las pruebas
    audio_cache = stream.ResolveCache(lambda vid: downloader.resolve_audio(vid))
    ip_jobs: dict[str, int] = {}  # descargas en cola o en curso por IP (todas sus sesiones)

    def release_ip(ip: str) -> None:
        with start_lock:
            ip_jobs[ip] = ip_jobs.get(ip, 1) - 1
            if ip_jobs[ip] <= 0:
                del ip_jobs[ip]

    @app.middleware("http")
    async def session_middleware(request: Request, call_next):
        path = request.url.path
        if path == "/health":
            return await call_next(request)
        try:
            too_big = int(request.headers.get("content-length", "0")) > MAX_BODY_BYTES
        except ValueError:
            too_big = True
        if too_big:
            return JSONResponse({"detail": "La petición es demasiado grande."}, status_code=413)
        ip = client_ip(request)
        wait = limiter.hit("api:" + ip, API_RATE_MAX, RATE_WINDOW)
        if not wait and request.method == "POST":
            wait = limiter.hit("post:" + ip, POST_RATE_MAX, RATE_WINDOW)
        if wait:
            return _too_many("Demasiadas peticiones.", wait)
        if path in NO_SESSION_PATHS:
            return await call_next(request)
        sid, request.state.dl = sessions.get(request.cookies.get(SESSION_COOKIE))
        response = await call_next(request)
        response.set_cookie(SESSION_COOKIE, sid, httponly=True, samesite="lax")
        return response

    @app.get("/", response_class=HTMLResponse)
    def index() -> str:
        return PAGE

    @app.get("/theme.css")
    def theme_css() -> Response:
        return Response(THEME_CSS, media_type="text/css")

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok"}

    @app.get("/api/status")
    def status(request: Request) -> dict:
        state: DownloadState = request.state.dl
        data = state.snapshot()
        if data["state"] == "queued" and state.ticket is not None:
            data["position"] = scheduler.position(state.ticket)
            data["queue_length"] = scheduler.waiting()
        return data

    @app.get("/api/history")
    def history(request: Request) -> list[dict]:
        return request.state.dl.history_snapshot()

    @app.post("/api/downloads", status_code=202)
    def create_download(req: DownloadRequest, request: Request) -> JSONResponse:
        state: DownloadState = request.state.dl
        batch: list[downloader.PlaylistEntry] | None = None
        if req.videos is not None:
            if not req.videos:
                return JSONResponse({"detail": "Selecciona al menos un video."}, status_code=422)
            seen: set[str] = set()
            batch = [
                downloader.PlaylistEntry(v.id, v.title.strip() or v.id)
                for v in req.videos
                if not (v.id in seen or seen.add(v.id))
            ]
            raw_url = f"Selección de {len(batch)} video(s)"
            url = raw_url
        else:
            raw_url = req.url.strip()
            try:
                if not raw_url:
                    raise InvalidURLError("La URL es obligatoria.")
                url = validate_playlist_url(raw_url) if req.playlist else validate_url(raw_url)
            except SilentDownloadError as exc:
                return JSONResponse({"detail": str(exc)}, status_code=422)
        is_list = req.playlist or batch is not None
        ip = client_ip(request)
        ticket = Ticket()
        with start_lock:
            if state.is_busy():
                return JSONResponse(
                    {"detail": "Hay una descarga en curso o en cola, inténtalo de nuevo al terminar."},
                    status_code=409,
                )
            if ip_jobs.get(ip, 0) >= MAX_JOBS_PER_IP:
                return _too_many("Ya tienes demasiadas descargas activas desde tu conexión.", 30)
            if scheduler.waiting() >= MAX_QUEUE:
                return _too_many("La cola de espera está llena.", 30, status_code=503)
            started, stale = state.try_start(is_list, req.mode, raw_url, ticket, req.bundle and is_list)
            if started:
                scheduler.enqueue(ticket)
                ip_jobs[ip] = ip_jobs.get(ip, 0) + 1
        if not started:  # no debería ocurrir: solo esta sesión puede iniciar la suya
            return JSONResponse({"detail": "Hay una descarga en curso."}, status_code=409)
        if stale is not None:  # archivos anteriores que nadie recogió
            shutil.rmtree(stale, ignore_errors=True)
        dest = Path(tempfile.mkdtemp(prefix="silent-download-"))
        state.set_root(dest)
        if batch is not None:
            target, payload = _run_batch, batch
        else:
            target, payload = (_run_playlist if req.playlist else _run), url
        threading.Thread(
            target=_worker,
            args=(state, scheduler, ticket, lambda: release_ip(ip), target, state, payload, req.mode, dest),
            daemon=True,
        ).start()
        return JSONResponse({"state": "queued"}, status_code=202)

    @app.post("/api/downloads/cancel", status_code=202)
    def cancel_download(request: Request) -> JSONResponse:
        ticket = request.state.dl.cancel_queued()
        if ticket is None:
            return JSONResponse(
                {"detail": "Solo se puede cancelar una descarga que sigue en la cola."}, status_code=409
            )
        scheduler.cancel(ticket)
        return JSONResponse({"state": "cancelling"}, status_code=202)

    @app.post("/api/downloads/{index}/retry", status_code=202)
    def retry_item(index: int, request: Request) -> JSONResponse:
        state: DownloadState = request.state.dl
        ip = client_ip(request)
        ticket = Ticket()
        with start_lock:
            if ip_jobs.get(ip, 0) >= MAX_JOBS_PER_IP:
                return _too_many("Ya tienes demasiadas descargas activas desde tu conexión.", 30)
            if scheduler.waiting() >= MAX_QUEUE:
                return _too_many("La cola de espera está llena.", 30, status_code=503)
            result, url, mode, root = state.try_retry(index, ticket)
            if result == "ok":
                scheduler.enqueue(ticket)
                ip_jobs[ip] = ip_jobs.get(ip, 0) + 1
        if result == "missing":
            return JSONResponse({"detail": "Ese video no existe en la lista."}, status_code=404)
        if result == "busy" or url is None or root is None:
            return JSONResponse(
                {"detail": "No se puede reintentar ahora: hay una descarga en curso o el video no falló."},
                status_code=409,
            )
        threading.Thread(
            target=_worker,
            args=(state, scheduler, ticket, lambda: release_ip(ip), _retry_item, state, index, url, mode, root),
            daemon=True,
        ).start()
        return JSONResponse({"state": "queued"}, status_code=202)

    def youtube_lookup(request: Request, work):
        """Ejecuta una consulta a YouTube con límite propio por IP y de consultas simultáneas."""
        wait = limiter.hit("search:" + client_ip(request), SEARCH_RATE_MAX, RATE_WINDOW)
        if wait:
            return _too_many("Demasiadas búsquedas.", wait)
        if not search_slots.acquire(blocking=False):
            return _too_many("Hay demasiadas búsquedas en curso.", 5, status_code=503)
        try:
            return JSONResponse(work())
        except SilentDownloadError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=502)
        except Exception:  # noqa: BLE001 - nunca exponer trazas al cliente
            log.exception("Fallo inesperado al consultar YouTube")
            return JSONResponse({"detail": GENERIC_ERROR}, status_code=502)
        finally:
            search_slots.release()

    @app.get("/api/search")
    def search_youtube(request: Request, q: str = "", kind: Literal["video", "playlist"] = "video"):
        query = " ".join(q.split())
        if not query or len(query) > MAX_QUERY or not query.isprintable():
            return JSONResponse(
                {"detail": f"Escribe qué buscar (máximo {MAX_QUERY} caracteres)."}, status_code=422
            )

        def work() -> list[dict]:
            found = downloader.search(query, kind, MAX_SEARCH_RESULTS)
            return [
                {"kind": r.kind, "id": r.id, "title": r.title, "channel": r.channel,
                 "duration": r.duration, "count": r.count, "url": r.url}
                for r in found
            ]

        return youtube_lookup(request, work)

    @app.get("/api/playlist")
    def playlist_videos(request: Request, url: str = Query("", max_length=2048)):
        try:
            clean = validate_playlist_url(url.strip())
        except SilentDownloadError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=422)
        return youtube_lookup(
            request,
            lambda: [{"id": e.id, "title": e.title} for e in downloader.list_playlist(clean, MAX_PLAYLIST)],
        )

    @app.get("/api/audio/{video_id}")
    def play_audio(video_id: str, request: Request):
        """Reenvía solo el audio de un video al `<audio>` del navegador (con soporte de Range)."""
        if not VIDEO_ID.fullmatch(video_id):
            return JSONResponse({"detail": "Video no válido."}, status_code=404)
        ip = client_ip(request)
        wait = limiter.hit("audio:" + ip, AUDIO_RATE_MAX, RATE_WINDOW)
        if wait:
            return _too_many("Demasiadas peticiones de audio.", wait)
        lease = streams.acquire(ip)
        if lease is None:
            return _too_many("Hay demasiados audios reproduciéndose.", 5, status_code=503)
        try:
            info = audio_cache.get(video_id)
            upstream = stream.open_upstream(info.url, info.headers, request.headers.get("range"))
        except SilentDownloadError as exc:
            lease.release()
            return JSONResponse({"detail": str(exc)}, status_code=502)
        except Exception:  # noqa: BLE001 - nunca exponer trazas al cliente
            lease.release()
            log.exception("Fallo inesperado al abrir el audio")
            return JSONResponse({"detail": "Error inesperado al reproducir el audio."}, status_code=502)
        code = stream.status_of(upstream)
        if code not in (200, 206, 416):
            upstream.close()
            lease.release()
            audio_cache.invalidate(video_id)  # la URL pudo caducar: la próxima vez se resuelve de nuevo
            return JSONResponse({"detail": "YouTube no entregó el audio. Inténtalo de nuevo."}, status_code=502)
        lease.attach(upstream)

        def chunks():
            try:
                while not lease.expired():
                    data = upstream.read(64 * 1024)
                    if not data:
                        break
                    yield data
            except (OSError, ValueError):  # origen cerrado o cupo reclamado: se corta el envío
                pass
            finally:
                lease.release()

        headers = {"Accept-Ranges": "bytes", "Cache-Control": "no-store"}
        for name in ("Content-Length", "Content-Range"):
            if name in upstream.headers:
                headers[name] = upstream.headers[name]
        return StreamingResponse(
            chunks(),
            status_code=code,
            media_type=upstream.headers.get("Content-Type") or info.content_type,
            headers=headers,
            background=BackgroundTask(lease.release),
        )

    @app.get("/api/zip")
    def get_zip(request: Request):
        sources = request.state.dl.zip_sources()
        if not sources:
            return JSONResponse({"detail": "No hay archivos listos para empaquetar."}, status_code=404)
        try:
            archive = _make_zip(sources)
        except OSError:
            log.exception("No se pudo crear el ZIP")
            return JSONResponse({"detail": GENERIC_ERROR}, status_code=500)
        return FileResponse(
            archive,
            filename="silent-download.zip",
            media_type="application/zip",
            background=BackgroundTask(archive.unlink, missing_ok=True),
        )

    @app.get("/api/file")
    def get_file(request: Request, keep: bool = False):
        state: DownloadState = request.state.dl
        # keep=1: el archivo se conserva (como los de una lista) hasta la siguiente descarga;
        # lo usa la página al guardar en una carpeta elegida, para poder reintentar si falla.
        path = state.peek_file() if keep else state.take_file()
        if path is None or not path.is_file():
            return JSONResponse({"detail": "No hay ningún archivo listo para descargar."}, status_code=404)
        if keep:
            return FileResponse(path, filename=path.name)
        return FileResponse(
            path,
            filename=path.name,
            background=BackgroundTask(shutil.rmtree, path.parent, ignore_errors=True),
        )

    @app.get("/api/file/{index}")
    def get_item_file(index: int, request: Request):
        path = request.state.dl.item_file(index)
        if path is None or not path.is_file():
            return JSONResponse({"detail": "Ese archivo no está disponible."}, status_code=404)
        return FileResponse(path, filename=path.name)

    return app


app = create_app()


def main() -> None:
    import uvicorn

    host = os.environ.get("HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "8000"))
    uvicorn.run(app, host=host, port=port)
