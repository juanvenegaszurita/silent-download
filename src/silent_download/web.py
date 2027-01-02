"""Interfaz web de Silent Download (FastAPI).

Solo recoge entradas y presenta resultados: la lógica vive en validators, downloader
y errors. El servidor descarga a un directorio temporal y entrega los archivos al
navegador de quien los pidió (se guardan en su equipo). No tiene autenticación.

- Video suelto: el archivo se entrega una sola vez y se borra del servidor.
- Lista de reproducción: se muestra cada video con su estado; los archivos quedan
  disponibles hasta que se inicia otra descarga.
"""

import json
import logging
import math
import os
import secrets
import shutil
import tempfile
import threading
import time
import zipfile
from collections import OrderedDict
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask

from silent_download import downloader
from silent_download.errors import DownloadCancelledError, InvalidURLError, SilentDownloadError
from silent_download import accounts, pwa
from silent_download.accounts import AccountError, User
from silent_download.limits import Scheduler, SlidingWindowLimiter, Ticket
from silent_download.theme import THEME_CSS
from silent_download.validators import validate_playlist_url, validate_url

log = logging.getLogger("silent_download.web")

MAX_PLAYLIST = 100
MAX_HISTORY = 20  # descargas recordadas por sesión
SESSION_TTL = 30 * 60  # segundos sin actividad tras los que se descarta una sesión inactiva (y sus archivos sin recoger)
SWEEP_EVERY = 60  # cada cuánto, como mucho, se buscan sesiones caducadas
STALE_TEMP_AGE = 3600  # los temporales de un arranque anterior se borran al pasar esta edad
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

SESSION_COOKIE = "sd_session"
# Recursos estáticos y de la PWA: no crean sesión ni cookie (el service worker y los iconos se piden sin ella)
NO_SESSION_PATHS = {"/health", "/theme.css", "/manifest.webmanifest", "/sw.js", "/favicon.ico", "/api/version"}
NO_SESSION_PREFIXES = ("/icons/",)

# Login y cuentas (ver accounts.py). Sin SILENT_DOWNLOAD_AUTH=off, el login es obligatorio.
ENV_MASTER_EMAIL = "SILENT_DOWNLOAD_MASTER_EMAIL"
ENV_MASTER_PASSWORD = "SILENT_DOWNLOAD_MASTER_PASSWORD"
ENV_AUTH = "SILENT_DOWNLOAD_AUTH"
ENV_DB = "SILENT_DOWNLOAD_DB"
AUTH_COOKIE = "sd_auth"
AUTH_PUBLIC_PATHS = {"/", "/api/auth/login"}  # lo único que se sirve sin haber iniciado sesión (aparte de lo estático)
LOGIN_IP_MAX = 20  # intentos de login por IP y ventana
LOGIN_EMAIL_MAX = 5  # intentos de login por email y ventana (frena adivinar una contraseña)
LOGIN_WINDOW = 300
NO_POST_LIMIT_PREFIXES = ("/api/auth/", "/api/admin/", "/api/lists")  # el límite de POST es para las descargas


def auth_enabled() -> bool:
    return os.environ.get(ENV_AUTH, "").strip().lower() not in ("off", "0", "false", "no")


def default_db_path() -> Path:
    return Path(os.environ.get(ENV_DB) or Path.home() / ".silent-download" / "silent-download.db")

CANCELLED_MESSAGE = "Descarga cancelada."
GENERIC_ERROR = "Error inesperado durante la descarga. Revisa los registros del servidor."

PAGE = """<!doctype html>
<html lang="es">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>Silent Download</title>
<meta name="description" content="Reproductor de música y descargas de YouTube, con biblioteca y reproducción sin conexión.">
<link rel="manifest" href="/manifest.webmanifest">
<meta name="theme-color" id="theme-color" content="#f7fafa">
<link rel="icon" type="image/png" sizes="64x64" href="/icons/favicon-64.png">
<link rel="icon" type="image/png" sizes="192x192" href="/icons/icon-192.png">
<link rel="apple-touch-icon" href="/icons/apple-touch-icon.png">
<meta name="mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-title" content="Silent Download">
<meta name="apple-mobile-web-app-status-bar-style" content="default">
<link rel="stylesheet" href="/theme.css">
<script>
function themeMode() {
  try { return localStorage.getItem("theme") || "system"; } catch (e) { return "system"; }
}
function applyTheme() {
  const m = themeMode();
  const dark = m === "dark" || (m === "system" && matchMedia("(prefers-color-scheme: dark)").matches);
  document.documentElement.classList.toggle("dark", dark);
  const meta = document.getElementById("theme-color");  // color de la barra del sistema (móvil / app instalada)
  if (meta) { meta.content = dark ? "#0f1415" : "#f7fafa"; }
}
applyTheme();
matchMedia("(prefers-color-scheme: dark)").addEventListener("change", applyTheme);
</script>
<style>
  body { font-family: system-ui, sans-serif; max-width: 46rem; margin: 1rem auto 2rem; padding: 0 1rem;
         background: var(--color-bg); color: var(--color-text); }
  [hidden] { display: none !important; }
  .hdr-actions { display: flex; gap: .5rem; align-items: center; } #install-btn { margin: 0; padding: .35rem .8rem; }
  #offline-banner { margin: 0 0 .6rem; padding: .5rem .8rem; border-radius: .4rem; font-size: .9rem;
                    background: rgb(var(--c-tertiary-fixed) / 35%); border: 1px solid rgb(var(--c-tertiary)); }
  #update-banner { margin: 0 0 .6rem; padding: .5rem .8rem; border-radius: .4rem; font-size: .9rem; display: flex; gap: .6rem;
                   align-items: center; justify-content: space-between; flex-wrap: wrap;
                   background: rgb(var(--c-primary-fixed, var(--c-tertiary-fixed)) / 35%); border: 1px solid rgb(var(--c-primary, var(--c-tertiary))); }
  #update-banner button { margin: 0; padding: .3rem .8rem; }
  .where-now { margin: .2rem 0 .6rem; padding: .45rem .7rem; border-radius: .4rem; border: 1px solid var(--color-border); font-size: .92rem; }
  .saved-where { margin: .5rem 0 0; font-size: .92rem; }
  #account-btn { margin: 0; padding: .35rem .8rem; max-width: 11rem; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  dialog { border: 1px solid var(--color-border); border-radius: .8rem; background: var(--color-bg); color: var(--color-text);
           width: min(30rem, calc(100vw - 2rem)); padding: 1rem 1.2rem; }
  dialog::backdrop { background: rgb(0 0 0 / 45%); }
  dialog h3 { margin: 0 0 .3rem; } dialog form { display: grid; gap: .5rem; margin: .8rem 0; }
  dialog input { padding: .5rem .6rem; }
  dialog label.force { border: 1px solid #b3261e; border-radius: .4rem; padding: .4rem .5rem; }
  dialog ul { list-style: none; padding: 0; margin: .5rem 0; display: grid; gap: .3rem; }
  dialog li { display: flex; gap: .4rem; align-items: center; justify-content: space-between; flex-wrap: wrap; }
  dialog .muted { color: var(--color-text-muted); font-size: .9rem; margin: .2rem 0; }
  dialog [role=status] { min-height: 1.2rem; font-size: .9rem; } dialog [role=status].err { color: #b3261e; }
  @media (display-mode: standalone) { body { padding-top: max(1rem, env(safe-area-inset-top)); } }
  #pbar { padding-bottom: env(safe-area-inset-bottom); }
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
  #current, #history { scroll-margin-top: calc(var(--tabbar-h, 3rem) + .6rem); }
  .row.actions { flex-wrap: wrap; } .row.actions button { margin-top: .6rem; }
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
  #lists-index li, #list-tracks li { display: flex; flex-wrap: wrap; justify-content: flex-end; gap: .4rem .5rem; align-items: center;
                                     padding: .45rem 0; border-bottom: 1px solid var(--color-border); }
  /* El título ocupa el ancho que haga falta (mínimo 12rem): si no caben los botones a su lado, pasan a la línea de abajo.
     Con «overflow-wrap: anywhere» el título se estrechaba hasta partirse letra a letra en pantallas pequeñas. */
  #lists-index .t, #list-tracks .t { flex: 1 1 12rem; min-width: 0; overflow-wrap: break-word; }
  .acts { display: flex; gap: .4rem; align-items: center; flex: 0 0 auto; }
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

  /* Tamaño del video: lo fija el control deslizante entre el mínimo (YouTube 356×200; archivo local 40×50) y el ancho disponible */
  #player-frame iframe { display: block; margin: .6rem auto; max-width: 100%; min-width: 200px; min-height: 200px;
                         border: 0; border-radius: .4rem; background: #000; }
  .size-control { display: flex; align-items: center; gap: .5rem; flex-wrap: wrap; margin-top: .6rem; }
  .size-control label { margin: 0; font-size: .9rem; } .size-control .lim { color: var(--color-text-muted); font-size: .8rem; }
  .size-control input[type=range] { flex: 1; min-width: 8rem; accent-color: var(--color-primary); }
  .size-note { flex-basis: 100%; color: var(--color-text-muted); font-size: .8rem; }
  .size-control output { min-width: 7.5rem; text-align: right; font-variant-numeric: tabular-nums; color: var(--color-text-muted); font-size: .85rem; }
  /* Barra inferior del reproductor y cola (estilo YouTube Music) */
  body.has-pbar { padding-bottom: calc(var(--pbar-h, 7rem) + 1rem); }
  #pbar { position: fixed; left: 0; right: 0; bottom: 0; z-index: 25; background: var(--color-surface);
          border-top: 1px solid var(--color-border-strong); box-shadow: 0 -4px 18px rgb(0 0 0 / 14%); }
  .pbar-inner { max-width: 46rem; margin: 0 auto; padding: .5rem 1rem .6rem; display: grid;
                grid-template-columns: 1fr auto; gap: .25rem .8rem; align-items: center; }
  .pbar-inner button { margin: 0; padding: .35rem .6rem; }
  .pb-track { min-width: 0; display: flex; flex-direction: column; } .pb-track strong { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  #pb-sub { color: var(--color-text-muted); font-size: .8rem; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .pb-ctrl { display: flex; gap: .3rem; align-items: center; }
  #pb-play { min-width: 2.6rem; font-size: 1.05rem; }
  .pb-ctrl button[aria-pressed=true] { background: var(--color-primary); color: rgb(var(--c-on-primary)); border-color: var(--color-primary); }
  .pb-seek { display: flex; gap: .5rem; align-items: center; font-size: .8rem; color: var(--color-text-muted); }
  .pb-seek input { flex: 1; accent-color: var(--color-primary); } .pb-seek span { min-width: 2.4rem; text-align: center; font-variant-numeric: tabular-nums; }
  .pb-right { display: flex; gap: .4rem; align-items: center; } .pb-right input { width: 5.5rem; accent-color: var(--color-primary); }
  #queue-panel { position: fixed; right: 0; bottom: var(--pbar-h, 6rem); z-index: 24; width: min(24rem, 100vw);
                 max-height: min(55vh, 28rem); overflow-y: auto; background: var(--color-surface);
                 border: 1px solid var(--color-border-strong); border-bottom: 0; border-radius: .6rem .6rem 0 0; box-shadow: var(--shadow-2); }
  .qhead { display: flex; gap: .5rem; align-items: center; padding: .6rem .8rem; position: sticky; top: 0; background: var(--color-surface);
           border-bottom: 1px solid var(--color-border); } .qhead span { flex: 1; color: var(--color-text-muted); font-size: .85rem; }
  .qhead button { margin: 0; padding: .2rem .55rem; }
  #queue-list { list-style: none; margin: 0; padding: 0; }
  #queue-list li { display: flex; align-items: center; border-bottom: 1px solid var(--color-border); }
  #queue-list li.now { background: rgb(var(--c-primary-container) / 25%); font-weight: 600; }
  #queue-list li button { flex: 1; margin: 0; border: 0; background: transparent; text-align: left; border-radius: 0; padding: .5rem .8rem; overflow-wrap: anywhere; }
  #queue-list .tag { margin-right: .8rem; }
  .tag { font-size: .72rem; color: var(--color-text-muted); border: 1px solid var(--color-border); border-radius: 1rem; padding: 0 .4rem; white-space: nowrap; }
  .tag.local { color: var(--color-primary); border-color: var(--color-primary); }
  #local-video { margin: .6rem auto; background: #000; border-radius: .4rem; max-width: 100%; min-width: 40px; min-height: 50px; }
  #local-art { margin: .6rem auto; max-width: 100%; min-width: 40px; min-height: 50px; overflow: hidden; border-radius: .4rem; align-items: center;
               justify-content: center; font-size: 5rem; color: rgb(var(--c-on-primary)); background: linear-gradient(135deg, var(--color-primary), rgb(var(--c-secondary))); }
  #yt-box { text-align: center; }
  .notice { margin: .6rem 0 .2rem; padding: .6rem .8rem; border-radius: .4rem; font-size: .9rem;
            background: rgb(var(--c-tertiary-fixed) / 35%); border: 1px solid rgb(var(--c-tertiary)); }
  .notice .row { flex-wrap: wrap; } .notice button { margin-top: .3rem; padding: .3rem .7rem; }
  #app-options { margin: .2rem 0 .6rem 1.6rem; } #app-options small { display: block; margin-top: .2rem; }
  #toast { bottom: calc(var(--pbar-h, 0px) + 1rem); }  /* el aviso queda encima de la barra del reproductor */
  @media (max-width: 34rem) { .pbar-inner { grid-template-columns: 1fr; } .pb-ctrl { justify-content: center; }
                              .pb-right { justify-content: center; } .pb-right input, .pb-right span { display: none; } }
  #result-list button.view { padding: .2rem .6rem; }
  #search-msg { margin-top: .6rem; color: var(--color-text-muted); }
  #search-msg.err { color: rgb(var(--c-error)); }
  #result-list { list-style: none; padding: 0; margin: .5rem 0 0; max-height: 55vh; overflow-y: auto; }
  #result-list li { display: flex; flex-wrap: wrap; justify-content: flex-end; gap: .4rem .6rem; align-items: center; padding: .45rem 0;
                    border-bottom: 1px solid var(--color-border); }
  #result-list .t { flex: 1 1 12rem; min-width: 0; overflow-wrap: break-word; }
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
  #history-list li { display: flex; flex-wrap: wrap; justify-content: flex-end; gap: .2rem .6rem; align-items: baseline; padding: .4rem 0;
                     border-bottom: 1px solid var(--color-border); }
  #history-list .t { flex: 1 1 12rem; min-width: 0; overflow-wrap: break-word; }
  #items, #history-list { list-style: none; }
  #items { list-style: none; padding: 0; margin: 1rem 0 0; }
  #items li { display: flex; flex-wrap: wrap; justify-content: flex-end; gap: .2rem .6rem; align-items: baseline; padding: .4rem 0;
              border-bottom: 1px solid var(--color-border); }
  #items .t { flex: 1 1 12rem; min-width: 0; overflow-wrap: break-word; }
  #items progress { width: 6rem; } #items .retry { margin: 0; padding: .15rem .6rem; }
  .st-pending { color: var(--color-text-muted); } .st-running { color: rgb(var(--c-tertiary)); }
  .st-done { color: var(--color-primary); } .st-error { color: rgb(var(--c-error)); }
</style>
</head>
<body>
<header class="top">
  <h1>Silent Download</h1>
  <span class="hdr-actions">
    <button type="button" id="install-btn" hidden title="Instalar la aplicación">📲 Instalar</button>
    <button type="button" id="account-btn" hidden title="Mi cuenta">👤 <span id="account-name"></span></button>
    <button type="button" id="theme-toggle" aria-label="Cambiar tema"></button>
  </span>
</header>
<div id="offline-banner" role="status" aria-live="polite" hidden></div>
<div id="update-banner" role="status" aria-live="polite" hidden><span id="update-text"></span><button type="button" id="update-now">Actualizar ahora</button></div>
<div class="tabbar">
  <div class="tabs" role="tablist" aria-label="Secciones">
    <button type="button" role="tab" id="tab-btn-buscar" aria-controls="tab-buscar" aria-selected="true" data-tab="buscar">
      <span aria-hidden="true">🔎</span> Buscar</button>
    <button type="button" role="tab" id="tab-btn-listas" aria-controls="tab-listas" aria-selected="false" tabindex="-1" data-tab="listas">
      <span aria-hidden="true">🎵</span> Biblioteca <span class="badge" id="badge-listas"></span></button>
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
      <button type="button" id="player-add">＋ Lista</button>
      <button type="button" id="player-download" class="primary needs-idle">Descargar</button>
      <a id="player-open" href="#" target="_blank" rel="noopener noreferrer">Abrir en YouTube</a>
      <button type="button" id="player-close" aria-label="Cerrar el reproductor">✕</button>
    </span>
  </div>
  <div id="player-hint" class="notice" hidden></div>
  <details id="keys-help"><summary>Atajos de teclado</summary>
    <p><kbd>Espacio</kbd>/<kbd>K</kbd> pausa (mantén <kbd>Espacio</kbd> para 2×) · <kbd>←</kbd>/<kbd>→</kbd> 5 s · <kbd>J</kbd>/<kbd>L</kbd> 10 s ·
    <kbd>↑</kbd>/<kbd>↓</kbd> volumen · <kbd>M</kbd> silencio · <kbd>0</kbd>–<kbd>9</kbd> saltar a esa décima · <kbd>Inicio</kbd>/<kbd>Fin</kbd> ·
    <kbd>N</kbd>/<kbd>P</kbd> siguiente/anterior · <kbd>&lt;</kbd>/<kbd>&gt;</kbd> velocidad · <kbd>I</kbd> ventana flotante ·
    <kbd>F</kbd> pantalla completa · <kbd>/</kbd> buscar</p>
  </details>
  <div class="size-control">
    <label for="player-size">Tamaño</label>
    <span class="lim">Pequeño</span>
    <input type="range" id="player-size" min="0" max="100" step="1" value="100">
    <span class="lim">Grande</span>
    <output id="player-size-label" for="player-size"></output>
    <small id="player-size-note" class="size-note"></small>
  </div>
  <div id="player-frame">
    <div id="yt-box"></div>
    <video id="local-video" playsinline style="display:none"></video>
    <div id="local-art" style="display:none" aria-hidden="true">♪</div>
  </div>
  <small>Las canciones descargadas suenan desde tu carpeta, sin usar YouTube; las demás se reproducen con el reproductor oficial de YouTube, que se carga desde sus servidores. Algunos videos bloquean su reproducción fuera de YouTube (lo decide su autor o el dueño de los derechos): se salta a la siguiente y puedes usar «Abrir en YouTube». Cambiar de sección de esta página no interrumpe la música, pero si cambias de pestaña del navegador o bloqueas el móvil, YouTube puede pausar sus videos (no así los archivos locales).</small>
</section>
<audio id="local-audio" preload="metadata"></audio>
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
    <strong>Mi biblioteca</strong>
    <span>
      <button type="button" id="lib-scan" title="Reconocer en la carpeta elegida las canciones ya descargadas">↻ Buscar descargas</button>
      <button type="button" id="lib-link-btn" hidden title="Este navegador no permite elegir una carpeta de forma permanente: se vincula en solo lectura hasta cerrar la página">Vincular carpeta</button>
      <input type="file" id="lib-link" webkitdirectory multiple hidden>
      <button type="button" id="list-new">＋ Nueva lista</button>
    </span>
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
        <button type="button" id="list-share" hidden>👥 Compartir</button>
        <button type="button" id="list-copy" hidden>＋ Guardar una copia en mis listas</button>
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
      <button type="button" id="list-play-video" class="primary">▶ Reproducir</button>
      <button type="button" id="list-play-shuffle" class="primary">🔀 Aleatorio</button>
      <button type="button" id="list-download" class="needs-idle">Descargar</button>
    </div>
    <small id="list-note">La lista suena seguida, sin detenerse, hasta el final: desde el archivo descargado si lo tienes y, si no, desde YouTube. Se guarda en este navegador.</small>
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
  <button type="button" id="view-url">▶ Reproducir</button>
</form>
<section class="card" id="current">
  <h2>Descarga actual</h2>
  <p class="empty" id="current-empty">No hay ninguna descarga en curso. Pega un enlace arriba o usa «Descargar» en el buscador o en tus listas.</p>
  <div id="status" role="status" aria-live="polite"></div>
  <p id="saved-where" class="saved-where" role="status" aria-live="polite" hidden></p>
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
  <p id="save-where" class="where-now" aria-live="polite"></p>
  <div id="folder-box">
    <label class="check" id="opt-app"><input type="radio" name="dest" value="app" id="dest-app">
      <strong>Biblioteca de la app</strong> (en este navegador): las canciones se reproducen desde su archivo, sin internet</label>
    <div id="app-options" style="display:none">
      <label class="check"><input type="checkbox" id="app-copy"> También descargar una copia a mi equipo</label>
      <small id="app-usage"></small>
      <small>Los archivos se guardan dentro del navegador (no aparecen como archivos sueltos) y se borran si limpias los
      datos del sitio. Con «⤓» en la biblioteca sacas una copia a tu equipo.</small>
    </div>
    <label class="check" id="opt-folder"><input type="radio" name="dest" value="folder" id="dest-folder"> Una carpeta de mi equipo</label>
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
    <label class="check"><input type="radio" name="dest" value="device" id="dest-device" checked> Descarga normal del navegador</label>
    <div id="dest-hint" class="notice" hidden></div>
    <div id="folder-msg" role="status" aria-live="polite"></div>
  </div>
  <small id="folder-unsupported" style="display:none">Elegir una carpeta solo está disponible en Chrome o
  Edge con HTTPS. En este navegador los archivos van a la carpeta de descargas (puedes cambiarla en sus ajustes).</small>
  <div class="row"><button type="button" id="wipe-open">🧹 Limpiar los datos de este dispositivo…</button></div>
</div>
</section>
</main>
<div id="add-menu" role="dialog" aria-label="Añadir a una lista" style="display:none"></div>
<div id="toast" role="status" aria-live="polite" style="display:none"></div>
<dialog id="account-dialog" aria-labelledby="account-title">
  <h3 id="account-title">Mi cuenta</h3>
  <p id="account-email" class="muted"></p>
  <form id="pw-form" autocomplete="off">
    <strong>Cambiar mi contraseña</strong>
    <input type="password" id="pw-current" placeholder="Contraseña actual" autocomplete="current-password" maxlength="200" required>
    <input type="password" id="pw-new" placeholder="Contraseña nueva (mínimo 8 caracteres)" autocomplete="new-password" maxlength="200" required minlength="8">
    <button type="submit">Cambiar contraseña</button>
    <div id="pw-msg" role="status"></div>
  </form>
  <p id="master-note" class="muted" hidden>Tu contraseña de master se define en la variable de entorno <code>SILENT_DOWNLOAD_MASTER_PASSWORD</code>.</p>
  <section id="admin-section" hidden>
    <strong>Usuarios</strong>
    <ul id="admin-users"></ul>
    <form id="admin-reset" hidden autocomplete="off">
      <label>Nueva contraseña para <b id="admin-reset-who"></b>
        <input type="password" id="admin-reset-pw" autocomplete="new-password" maxlength="200" required minlength="8"></label>
      <button type="submit">Aplicar</button> <button type="button" id="admin-reset-cancel">Cancelar</button>
    </form>
    <form id="admin-create" autocomplete="off">
      <strong>Crear usuario</strong>
      <input type="email" id="admin-email" placeholder="email@ejemplo.com" maxlength="254" autocomplete="off" required>
      <input type="password" id="admin-pw" placeholder="Contraseña inicial (mínimo 8)" maxlength="200" autocomplete="new-password" required minlength="8">
      <button type="submit">Crear usuario</button>
    </form>
    <div id="admin-msg" role="status"></div>
  </section>
  <div class="row"><button type="button" id="logout-btn">Cerrar sesión</button> <button type="button" id="account-wipe">🧹 Limpiar datos…</button> <button type="button" id="account-close">Cerrar</button></div>
</dialog>
<dialog id="wipe-dialog" aria-labelledby="wipe-title">
  <h3 id="wipe-title">Limpiar los datos de este dispositivo</h3>
  <p class="muted">Elige qué borrar. <b>No se puede deshacer.</b> Los archivos que guardaste en una carpeta tuya o en la carpeta de Descargas del teléfono no se tocan.</p>
  <form id="wipe-form" autocomplete="off">
    <label class="check"><input type="checkbox" id="wipe-app" checked> <span><strong>Biblioteca de la app</strong>: las canciones y videos guardados dentro del navegador (dejarán de sonar sin internet)</span></label>
    <label class="check"><input type="checkbox" id="wipe-local" checked> <span><strong>Datos guardados aquí</strong>: copia local de listas, biblioteca de descargas, posiciones para retomar, volumen, velocidad y preferencias</span></label>
    <label class="check"><input type="checkbox" id="wipe-folder" checked> <span><strong>Carpeta elegida</strong>: la app la olvida (sus archivos se quedan donde están)</span></label>
    <label class="check"><input type="checkbox" id="wipe-cache" checked> <span><strong>Copia de la aplicación</strong> para abrirla sin conexión (se vuelve a guardar al abrirla con internet)</span></label>
    <label class="check"><input type="checkbox" id="wipe-session" checked> <span><strong>Historial de descargas y archivos pendientes</strong> que el servidor guarda de ti (evita que las descargas anteriores se vuelvan a guardar al recargar)</span></label>
    <label class="check" id="wipe-server-row" hidden><input type="checkbox" id="wipe-server"> <span><strong>Mis listas en la cuenta</strong> (en el servidor): se borran para siempre en todos tus dispositivos y se dejan de compartir. Si no la marcas, tus listas vuelven a bajarse de la cuenta.</span></label>
    <label class="check force"><input type="checkbox" id="wipe-force"> <span><strong>Borrado total forzado</strong>: además, vacía <em>todo</em> lo que este sitio guarda en este navegador (de todos los usuarios que lo usen, el tema incluido), todas sus bases de datos y cachés, y desinstala su service worker. Tu sesión sigue abierta.</span></label>
    <small id="wipe-usage"></small>
    <div id="wipe-msg" role="status"></div>
    <div class="row"><button type="submit" id="wipe-go" class="primary">Borrar lo marcado</button> <button type="button" id="wipe-cancel">Cancelar</button></div>
  </form>
</dialog>
<dialog id="share-dialog" aria-labelledby="share-title">
  <h3 id="share-title">Compartir lista</h3>
  <p class="muted">Quien tenga ese email (con cuenta aquí) verá la lista en «Compartidas conmigo», solo para escucharla. Tus demás listas y descargas siguen siendo solo tuyas.</p>
  <form id="share-form" class="row" autocomplete="off">
    <input type="email" id="share-email" placeholder="email@ejemplo.com" maxlength="254" required aria-label="Email con el que compartir">
    <button type="submit" class="primary">Compartir</button>
  </form>
  <div id="share-msg" role="status"></div>
  <ul id="share-list"></ul>
  <div class="row"><button type="button" id="share-close">Cerrar</button></div>
</dialog>
<aside id="queue-panel" aria-label="Cola de reproducción" hidden>
  <div class="qhead"><strong>Cola</strong> <span id="queue-count"></span><button type="button" id="queue-close" aria-label="Cerrar la cola">✕</button></div>
  <ol id="queue-list"></ol>
</aside>
<div id="pbar" hidden>
  <div class="pbar-inner">
    <div class="pb-track"><strong id="pb-title"></strong><span id="pb-sub"></span></div>
    <div class="pb-ctrl">
      <button type="button" id="pb-shuffle" aria-pressed="false" title="Aleatorio">🔀</button>
      <button type="button" id="pb-prev" title="Anterior" aria-label="Anterior">⏮</button>
      <button type="button" id="pb-play" class="primary" title="Reproducir" aria-label="Reproducir">▶</button>
      <button type="button" id="pb-next" title="Siguiente" aria-label="Siguiente">⏭</button>
      <button type="button" id="pb-repeat" aria-pressed="false" title="Repetir">🔁</button>
    </div>
    <div class="pb-seek">
      <span id="pb-cur">0:00</span>
      <input type="range" id="pb-seek" min="0" max="1000" value="0" step="1" aria-label="Progreso" disabled>
      <span id="pb-dur">–:––</span>
    </div>
    <div class="pb-right">
      <span aria-hidden="true">🔊</span>
      <input type="range" id="pb-vol" min="0" max="100" value="80" aria-label="Volumen">
      <button type="button" id="pb-speed" title="Velocidad de reproducción (teclas &lt; y &gt;)" aria-label="Velocidad">1×</button>
      <button type="button" id="pb-pip" title="Ventana flotante (tecla I)" aria-label="Ventana flotante" hidden>⧉</button>
      <button type="button" id="pb-queue" aria-expanded="false" aria-controls="queue-panel">☰ Cola</button>
    </div>
  </div>
</div>
<p class="legal">Usa la herramienta solo con contenido propio o que tengas derecho a descargar,
y respeta los términos de servicio de YouTube. Los archivos se guardan en tu equipo (en la carpeta de descargas o en la que elijas).</p>
<script>
// Usuario con sesión iniciada (lo pone el servidor). Con login, todo lo que se guarda en el navegador lleva su id:
// dos personas que usan el mismo navegador no ven lo de la otra.
const ME = @@ME@@;
const UP = ME.auth ? "u" + ME.id + "." : "";
const ustore = {
  getItem(k) { return localStorage.getItem(UP + k); },
  setItem(k, v) { localStorage.setItem(UP + k, v); },
};
const APP_DIR = "biblioteca" + (ME.auth ? "-u" + ME.id : "");
const FOLDER_KEY = "folder" + (ME.auth ? ":u" + ME.id : "");
// Si la sesión caduca o se cierra en otro lado, cualquier llamada a la API devuelve 401: se vuelve al login.
const realFetch = window.fetch.bind(window);
window.fetch = async (input, init) => {
  const resp = await realFetch(input, init);
  const url = typeof input === "string" ? input : (input && input.url) || "";
  if (resp.status === 401 && ME.auth && url.indexOf("/api/") !== -1 && url.indexOf("/api/auth/login") === -1) { location.reload(); }
  return resp;
};

const form = document.getElementById("form");
const box = document.getElementById("status");
const submit = document.getElementById("submit");
const LABELS = { pending: "En espera", running: "Descargando…", done: "Listo", error: "Error" };
// Qué archivos de la descarga actual ya se guardaron: sobrevive a recargar la página
// (sessionStorage) para no volver a disparar descargas automáticas.
let savedState = { job: 0, keys: [] };
try { savedState = JSON.parse(sessionStorage.getItem("saved")) || savedState; } catch (e) { /* vacío */ }
let currentJob = "";
// Identificador de la descarga actual: arranque del servidor + número (el número solo se repite tras reiniciar)
function jobKey(s) { return (s.epoch || "") + "-" + (s.job || 0); }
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

// Biblioteca de la app: almacenamiento privado del navegador (OPFS). Funciona en cualquier navegador moderno con HTTPS,
// sin elegir carpetas ni dar permisos, y la página siempre puede leer lo que guardó ahí.
const appSupported = window.isSecureContext && !!(navigator.storage && navigator.storage.getDirectory);
// No se guarda el puntero a la carpeta: si desaparece (p. ej. se limpian los datos del sitio con la página abierta),
// un puntero viejo seguiría escribiendo en una carpeta muerta. Pedirla cada vez es barato y se repara sola.
async function getAppDir() {
  return (await navigator.storage.getDirectory()).getDirectoryHandle(APP_DIR, { create: true });
}

function appMode() { return appSupported && document.getElementById("dest-app").checked; }
function selectedDest() { return appMode() ? "app" : folderMode() ? "folder" : "device"; }

function openDb() {
  return new Promise((resolve, reject) => {
    const req = indexedDB.open("silent-download", 1);
    req.onupgradeneeded = () => req.result.createObjectStore("kv");
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error);
  });
}

async function dbGet(key) {
  let db = null;
  try {
    db = await openDb();
    return await new Promise((resolve, reject) => {
      const r = db.transaction("kv").objectStore("kv").get(key);
      r.onsuccess = () => resolve(r.result);
      r.onerror = () => reject(r.error);
    });
  } catch (e) { return undefined; }
  finally { if (db) { db.close(); } }  // una conexión abierta impediría borrar la base al limpiar
}

async function dbSet(key, value) {
  let db = null;
  try {
    db = await openDb();
    await new Promise((resolve, reject) => {
      const store = db.transaction("kv", "readwrite").objectStore("kv");
      const r = value === undefined ? store.delete(key) : store.put(value, key);
      r.onsuccess = () => resolve();
      r.onerror = () => reject(r.error);
    });
  } catch (e) { /* sin almacenamiento: la carpeta solo vale en esta visita */ }
  finally { if (db) { db.close(); } }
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

function fmtBytes(n) {
  if (!Number.isFinite(n)) { return ""; }
  const units = ["B", "KB", "MB", "GB", "TB"];
  let v = n, i = 0;
  while (v >= 1024 && i < units.length - 1) { v /= 1024; i++; }
  return (i > 1 ? v.toFixed(1) : String(Math.round(v))) + " " + units[i];
}

async function refreshAppUsage() {
  const el = document.getElementById("app-usage");
  try {
    const est = await navigator.storage.estimate();
    el.textContent = "Espacio usado por este sitio: " + fmtBytes(est.usage) + " de unos " + fmtBytes(est.quota) + " disponibles.";
  } catch (e) { el.textContent = ""; }
}

let persistAsked = false;
function requestPersistentStorage() {  // pide que el navegador no borre la biblioteca si falta espacio
  if (persistAsked || !navigator.storage || !navigator.storage.persist) { return; }
  persistAsked = true;
  navigator.storage.persist().catch(() => { /* el navegador decide */ });
}

function destHint() {
  if (!appSupported && !folderSupported) {
    return "Para reproducir desde los archivos descargados hay que abrir la página con HTTPS (o en localhost): ahora las descargas suenan desde YouTube.";
  }
  if (!appMode() && !folderMode()) {
    return "Con la descarga normal el archivo va a la carpeta de descargas del navegador y la página no puede abrirlo: esas canciones "
      + "se reproducirán desde YouTube. Elige «Biblioteca de la app» o una carpeta para reproducirlas desde el archivo.";
  }
  return "";
}

async function updateFolderUi() {
  document.getElementById("opt-app").hidden = !appSupported;
  document.getElementById("opt-folder").hidden = !folderSupported;
  document.getElementById("folder-unsupported").style.display = folderSupported ? "none" : "block";
  document.getElementById("app-options").style.display = appMode() ? "block" : "none";
  document.getElementById("folder-options").style.display = folderMode() ? "block" : "none";
  document.getElementById("folder-name").textContent = folder ? "📁 " + folder.name : "Ninguna carpeta elegida";
  showSaveWhere();
  const hint = destHint();
  const hintEl = document.getElementById("dest-hint");
  hintEl.textContent = hint;
  hintEl.hidden = !hint;
  if (appMode()) { refreshAppUsage(); }
  const granted = await folderReady();
  document.getElementById("folder-grant").style.display = folder && !granted ? "inline-block" : "none";
  document.getElementById("folder-forget").style.display = folder ? "inline-block" : "none";
  document.getElementById("folder-pick").textContent = folder ? "Cambiar carpeta" : "Elegir carpeta";
}

async function pickFolder() {
  try {
    folder = await window.showDirectoryPicker({ id: "silent-download", mode: "readwrite" });
    await dbSet(FOLDER_KEY, folder);
    folderNotice("");
    scanLibrary(false, false);  // reconoce lo que ya hubiera descargado en esa carpeta
  } catch (e) {
    if (e.name !== "AbortError") { folderNotice("No se pudo elegir la carpeta: " + e.message, true); }
  }
  await updateFolderUi();
}

async function grantFolder() {
  try { await folder.requestPermission({ mode: "readwrite" }); } catch (e) { /* se verá en la interfaz */ }
  await updateFolderUi();
  scanLibrary(false, true);
}

async function forgetFolder() {
  folder = null;
  await dbSet(FOLDER_KEY, undefined);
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

async function uniqueName(raw, dir) {
  const bad = '/:*?"<>|' + String.fromCharCode(92);
  let clean = Array.from(raw || "").map((ch) => (ch.charCodeAt(0) < 32 || bad.includes(ch) ? "_" : ch)).join("");
  while (clean.startsWith(".")) { clean = clean.slice(1); }
  clean = clean.trim().slice(0, 200) || "descarga";
  const dot = clean.lastIndexOf(".");
  const stem = dot > 0 ? clean.slice(0, dot) : clean;
  const ext = dot > 0 ? clean.slice(dot) : "";
  for (let n = 0; n < 100; n++) {
    const candidate = n ? stem + " (" + n + ")" + ext : clean;  // nunca pisa un archivo existente
    try { await dir.getFileHandle(candidate); }
    catch (e) { if (e.name === "NotFoundError") { return candidate; } throw e; }
  }
  throw new Error("hay demasiados archivos con el mismo nombre");
}

async function saveToDir(dir, href) {
  const url = new URL(href, location.href);
  if (url.pathname === "/api/file") { url.searchParams.set("keep", "1"); }  // conservarlo por si falla
  const resp = await fetch(url);
  if (!resp.ok) { throw new Error("el servidor ya no tiene el archivo"); }
  const name = await uniqueName(headerFilename(resp.headers.get("content-disposition")), dir);
  const handle = await dir.getFileHandle(name, { create: true });
  try { await resp.body.pipeTo(await handle.createWritable()); }  // se confirma al cerrar: sin archivos a medias
  catch (e) { try { await dir.removeEntry(name); } catch (_) { /* ya no existe */ } throw e; }
  return name;
}

// Saca una copia de un archivo guardado a la carpeta de descargas del navegador (sin volver a pedirlo al servidor).
function exportFile(file) {
  const url = URL.createObjectURL(file);
  const a = document.createElement("a");
  a.href = url;
  a.download = file.name;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 60000);
}

async function saveToApp(href, fileName) {  // devuelve dónde quedó: "app" o, si falló, "browser"
  try {
    const dir = await getAppDir();
    const name = await saveToDir(dir, href);
    recordDownload(name);
    folderNotice("Guardado en la biblioteca de la app: " + name, false);
    requestPersistentStorage();
    refreshAppUsage();
    if (document.getElementById("app-copy").checked) { exportFile(await (await dir.getFileHandle(name)).getFile()); }
    return "app";
  } catch (e) {
    folderNotice("No se pudo guardar en la biblioteca de la app (" + (e.message || e) + "): se usó la descarga normal del navegador.", true);
    browserSave(href);
    if (fileName) { recordDownload(fileName); }
    return "browser";
  }
}

// Dónde se guardarán (o quedaron) los archivos, a la vista en la tarjeta de la descarga y en «Dónde se guardan».
function currentKind() { return appMode() ? "app" : folderMode() ? "folder" : "browser"; }
function showSaveWhere() {
  const el = document.getElementById("save-where");
  if (el) { el.textContent = "Ahora se guarda en: " + whereLabel(currentKind(), folder && folder.name, document.getElementById("app-copy").checked) + "."; }
}

let savedWhere = { job: "", count: 0, kind: "" };
function noteSaved(kind) {
  if (!kind) { return; }
  const same = savedWhere.job === currentJob && savedWhere.kind === kind;
  savedWhere = { job: currentJob, kind, count: (same ? savedWhere.count : 0) + 1 };
  const el = document.getElementById("saved-where");
  el.textContent = "📁 " + savedSummary(savedWhere.count, kind, folder && folder.name, document.getElementById("app-copy").checked);
  el.hidden = false;
}

let activeSaves = 0;  // guardados en curso: no se recarga la página a mitad de uno
async function save(href, fileName) {
  activeSaves++;
  try { noteSaved(await saveNow(href, fileName)); } finally { activeSaves--; applyUpdateIfIdle(); }
}

async function saveNow(href, fileName) {  // devuelve dónde quedó el archivo ("app" | "folder" | "browser"), o null si no se guardó
  if (appMode()) { return saveToApp(href, fileName); }
  if (!folderMode()) { browserSave(href); if (fileName) { recordDownload(fileName); } return "browser"; }
  if (!(await folderReady())) {
    folderNotice("Sin acceso a la carpeta elegida: se usó la descarga normal del navegador.", true);
    browserSave(href);
    if (fileName) { recordDownload(fileName); }
    return "browser";
  }
  try {
    const name = await saveToDir(folder, href);
    folderNotice("Guardado en «" + folder.name + "»: " + name, false);
    recordDownload(name);
    return "folder";
  } catch (e) {
    folderNotice("No se pudo guardar en la carpeta (" + (e.message || e) + "). Usa «Guardar» o el ZIP.", true);
    return null;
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
      if (!bundle && !wasSaved("item" + i)) { markSaved("item" + i); save(a.href, it.file); }
    }
    ul.append(li);
  });
}

// Insignia de la pestaña «Descargas»: progreso, cola o resultado sin tener que abrirla.
let currentTab = "buscar";
let lastSnap = null;
let badgeSeen = "";

function snapKey(s) { return jobKey(s) + ":" + s.state; }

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
  if ((s.state === "done" || s.state === "error") && jobKey(s) !== historyJob) { historyJob = jobKey(s); loadHistory(); }
  currentJob = jobKey(s);
  setCancel(false);
  const doneCount = items.filter((i) => i.state === "done").length;
  const zipReady = s.state === "done" && s.playlist && doneCount > 0;
  document.getElementById("zip-btn").style.display = zipReady ? "inline-block" : "none";
  if (zipReady && s.bundle && !wasSaved("zip")) { markSaved("zip"); save("/api/zip"); }
  busy = s.state === "queued" || s.state === "running";
  updateSelection();
  renderItems(items, s.state === "running", s.bundle);
  if (s.state === "running") {
    setCancel(true, "run", s.cancelling);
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
    setCancel(!items.length, "queue", s.cancelling);  // los reintentos de un video de la lista no se cancelan al esperar turno
  } else if (s.state === "done") {
    show("done", s.playlist ? s.message : "Descarga completada: " + s.file);
    if (!s.playlist && s.file && folderMode()) {  // en modo carpeta el archivo se conserva: se puede repetir
      const again = document.createElement("a");
      again.href = "/api/file?keep=1"; again.download = ""; again.textContent = "Descargar de nuevo";
      box.append(" ", again);
    }
    submit.disabled = false; stop(); bar(null); setRetry(false);
    if (!s.playlist && s.file && !wasSaved("single")) { markSaved("single"); save("/api/file", s.file); }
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

let cancelMode = "";  // "queue" (esperando turno) | "run" (en curso): cambia el texto y si hay que confirmar
function setCancel(visible, mode, cancelling) {
  const b = document.getElementById("cancel-queued");
  cancelMode = visible ? mode : "";
  b.style.display = visible ? "inline-block" : "none";
  b.disabled = !!cancelling;
  b.textContent = cancelling ? (mode === "run" ? "Cancelando…" : "Saliendo de la cola…")
    : mode === "run" ? "Cancelar descarga" : "Salir de la cola";
}

async function cancelQueued() {
  if (cancelMode === "run" && !window.confirm("¿Cancelar la descarga en curso? Lo que falte no se descargará (lo ya terminado se conserva).")) { return; }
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
    setConnection(true);
  } catch (e) {
    setConnection(false);
    // sin conexión solo se avisa con el banner; si había una descarga en curso se le dice a quien la esperaba
    if (timer || submit.disabled) { show("error", "Se perdió la conexión con el servidor. Se reanudará al volver."); }
    stop();
  }
}

// Estado de la conexión: sin ella se puede seguir escuchando lo descargado (archivos locales); buscar y descargar no.
function setConnection(ok) {
  const banner = document.getElementById("offline-banner");
  const offline = !ok || navigator.onLine === false;
  banner.hidden = !offline;
  if (offline) {
    banner.textContent = (navigator.onLine === false ? "Sin conexión a internet. " : "Sin conexión con el servidor. ")
      + "Puedes seguir escuchando tus canciones descargadas; buscar y descargar necesitan conexión.";
  }
}

window.addEventListener("offline", () => setConnection(false));
window.addEventListener("online", () => { poll().then(() => { if (submit.disabled) { start(); } }); loadHistory(); });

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
document.getElementById("app-copy").addEventListener("change", showSaveWhere);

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
  let resp;
  try { resp = await fetch(url); }
  catch (e) { throw new Error("Sin conexión con el servidor: ahora no se puede buscar ni consultar YouTube."); }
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
    watch.type = "button"; watch.textContent = "▶ Reproducir"; watch.className = "view";
    watch.addEventListener("click", () => playTracks(view.map(trackOf), i));  // y sigue con los siguientes resultados
    const add = document.createElement("button");
    add.type = "button"; add.textContent = "＋ Lista"; add.className = "view";
    add.title = "Guardar en una lista de reproducción";
    add.setAttribute("aria-label", "Añadir a una lista de reproducción: " + v.title);
    add.addEventListener("click", () => openAddMenu(add, () => [trackOf(v)]));
    if (libraryEntry(library, v.id)) { t.append(sourceTag(v.id)); }  // ya descargada: suena desde su archivo
    li.append(cb, t, watch, add);
    ul.append(groupActions(li));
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
      ["▶ Reproducir", () => playYoutubeList(p.url)],
      ["Ver videos", () => openPlaylist(p)],
      ["Descargar", () => sendList(p.url, false)],
      ["ZIP", () => sendList(p.url, true)],
    ].forEach(([label, fn]) => {
      const b = document.createElement("button");
      b.type = "button"; b.textContent = label; b.className = label.startsWith("▶") ? "view" : "needs-idle";
      b.addEventListener("click", fn);
      li.append(b);
    });
    ul.append(groupActions(li));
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

// <save-where>
// Dónde quedan los archivos descargados, en palabras. kind: "app" | "folder" | "browser".
function whereLabel(kind, folderName, appCopy) {
  if (kind === "app") {
    return "la biblioteca de la app (dentro de este navegador; no aparece como archivos sueltos)"
      + (appCopy ? " y una copia en la carpeta de descargas del navegador" : "");
  }
  if (kind === "folder") {
    return folderName ? "la carpeta «" + folderName + "» de tu equipo" : "la carpeta que elijas (todavía no has elegido ninguna)";
  }
  return "la carpeta de descargas de tu navegador (normalmente «Descargas»; en Android, la carpeta Descargas del teléfono)";
}

function savedSummary(count, kind, folderName, appCopy) {
  return (count === 1 ? "1 archivo guardado" : count + " archivos guardados") + " en " + whereLabel(kind, folderName, appCopy) + ".";
}
// </save-where>

// <wipe-data>
// Qué claves del almacenamiento local pertenecen al usuario (y se borran al limpiar). Con login llevan su prefijo; sin login son
// las «sd.*» y «dest». Nunca el tema (es del dispositivo) ni lo de otros usuarios que usen el mismo navegador.
function wipeKeys(keys, prefix, auth) {
  return keys.filter((k) => (auth ? prefix !== "" && k.startsWith(prefix) : k.startsWith("sd.") || k === "dest"));
}
// </wipe-data>

// <lists-sync>
// Qué enviar al servidor (solo lo que cambió) y cómo leer las listas que me compartieron. Lógica pura, probada con Node.
function listState(l) { return JSON.stringify({ name: l.name, tracks: l.tracks }); }

function listsSnapshot(all) {
  const m = {};
  for (const l of all) { m[l.id] = listState(l); }
  return m;
}

function diffLists(all, snap) {
  const puts = [];
  const deletes = [];
  for (const l of all) { if (snap[l.id] !== listState(l)) { puts.push(l); } }
  const ids = new Set(all.map((l) => l.id));
  for (const id of Object.keys(snap)) { if (!ids.has(id)) { deletes.push(id); } }
  return { puts, deletes };
}

function sharedView(raw) {  // ids propios («shared:dueño:id») para que no choquen con los de mis listas
  const out = [];
  for (const l of Array.isArray(raw) ? raw : []) {
    const name = cleanName(l && l.name);
    if (!name || typeof l.id !== "string" || typeof l.owner !== "string") { continue; }
    const seen = new Set();
    const tracks = [];
    for (const t of Array.isArray(l.tracks) ? l.tracks : []) {
      const c = cleanTrack(t);
      if (c && !seen.has(c.id) && tracks.length < MAX_TRACKS) { seen.add(c.id); tracks.push(c); }
    }
    out.push({ id: "shared:" + l.owner + ":" + l.id, name, tracks, owner: l.owner, shared: true });
  }
  return out;
}
// </lists-sync>

// ---- Biblioteca de descargas y cola de reproducción: datos (sin DOM) ----
// Las descargas se reconocen por el nombre que pone yt-dlp: «Título [id].ext». Así se puede
// reconstruir la biblioteca escaneando una carpeta, incluso con archivos bajados fuera de la app.
// <library-data>
const LIB_KEY = "sd.library.v1";
const MAX_LIBRARY = 3000;
const MEDIA_KINDS = new Map(Object.entries({
  mp3: "audio", m4a: "audio", aac: "audio", opus: "audio", ogg: "audio", wav: "audio", flac: "audio",
  mp4: "video", webm: "video", mkv: "video", mov: "video",
}));

// «Canción [dQw4w9WgXcQ].mp3» -> { id, title, name, ext, kind }; null si no es una descarga reconocible.
// Los intermedios de yt-dlp («… [id].f137.mp4», «….part») no terminan en «]» y se ignoran.
function parseDownloadName(name) {
  const s = String(name || "");
  const dot = s.lastIndexOf(".");
  if (dot <= 0) { return null; }
  const ext = s.slice(dot + 1).toLowerCase();
  const kind = MEDIA_KINDS.get(ext);
  const stem = s.slice(0, dot);
  if (!kind || !stem.endsWith("]")) { return null; }
  const open = stem.lastIndexOf("[");
  if (open < 0) { return null; }
  const id = stem.slice(open + 1, -1);
  if (!TRACK_ID.test(id)) { return null; }
  return { id, title: stem.slice(0, open).trim().slice(0, 200) || id, name: s.slice(0, 255), ext, kind };
}

function cleanFile(f) {
  const p = f && typeof f.name === "string" ? parseDownloadName(f.name) : null;
  return p ? { name: p.name, ext: p.ext, kind: p.kind } : null;
}

function uniqueFiles(files) {
  const seen = new Set();
  return files.filter((f) => !seen.has(f.name) && seen.add(f.name));
}

// Lo guardado puede estar corrupto o manipulado: se valida todo al leerlo.
function loadLibrary(store) {
  let raw = null;
  try { raw = JSON.parse(store.getItem(LIB_KEY)); } catch (e) { return []; }
  if (!Array.isArray(raw)) { return []; }
  const out = [];
  const seen = new Set();
  for (const e of raw.slice(0, MAX_LIBRARY)) {
    if (!e || typeof e.id !== "string" || !TRACK_ID.test(e.id) || seen.has(e.id)) { continue; }
    const files = uniqueFiles((Array.isArray(e.files) ? e.files : []).map(cleanFile).filter(Boolean));
    if (!files.length) { continue; }
    seen.add(e.id);
    out.push({ id: e.id, title: String(e.title || e.id).slice(0, 200), at: Number.isFinite(e.at) ? e.at : 0, files });
  }
  return out;
}

function saveLibrary(store, lib) {
  try { store.setItem(LIB_KEY, JSON.stringify(lib)); return true; } catch (e) { return false; }
}

function libraryEntry(lib, id) { return lib.find((e) => e.id === id) || null; }

// Registra archivos ya reconocidos (salida de parseDownloadName, con `at` opcional en ms).
function upsertFiles(lib, parsed, now) {
  let added = 0;
  let updated = 0;
  for (const p of parsed) {
    if (!p) { continue; }
    const at = Number.isFinite(p.at) ? p.at : now;
    const file = { name: p.name, ext: p.ext, kind: p.kind };
    const entry = libraryEntry(lib, p.id);
    if (!entry) { lib.push({ id: p.id, title: p.title, at, files: [file] }); added++; continue; }
    if (!entry.files.some((f) => f.name === p.name)) { entry.files.push(file); updated++; }
    if (at > entry.at) { entry.at = at; }
  }
  if (lib.length > MAX_LIBRARY) { lib.sort((a, b) => b.at - a.at); lib.length = MAX_LIBRARY; }
  return { added, updated };
}

function forgetTrack(lib, id) {
  const at = lib.findIndex((e) => e.id === id);
  if (at >= 0) { lib.splice(at, 1); }
  return at >= 0;
}

// Lista automática «Descargas»: lo descargado que no está en ninguna lista propia, lo más nuevo primero.
// Al añadir una canción a una lista sale de aquí y queda solo en esa lista.
function downloadsList(lib, lists) {
  const inLists = new Set();
  for (const l of lists) { for (const t of l.tracks) { inLists.add(t.id); } }
  return lib.filter((e) => !inLists.has(e.id)).sort((a, b) => b.at - a.at);
}

// Archivos de una canción en orden de preferencia (primero el tipo pedido).
function pickFiles(entry, prefer) {
  const other = prefer === "video" ? "audio" : "video";
  return [...entry.files.filter((f) => f.kind === prefer), ...entry.files.filter((f) => f.kind === other)];
}
// </library-data>

// <queue-data>
function shuffledOrder(n, first, rng) {
  const order = Array.from({ length: n }, (_, i) => i);
  for (let i = n - 1; i > 0; i--) {
    const j = Math.floor(rng() * (i + 1));
    [order[i], order[j]] = [order[j], order[i]];
  }
  const at = order.indexOf(first);
  if (at > 0) { order.splice(at, 1); order.unshift(first); }  // la canción elegida suena primero
  return order;
}

// repeat: "off" | "all" | "one". `start` es un índice de `tracks`.
function makeQueue(tracks, start, shuffle, repeat, rng) {
  const n = tracks.length;
  const first = Math.min(Math.max(Number(start) || 0, 0), Math.max(n - 1, 0));
  const order = shuffle ? shuffledOrder(n, first, rng || Math.random) : Array.from({ length: n }, (_, i) => i);
  return { tracks, order, pos: shuffle ? 0 : first, shuffle: !!shuffle, repeat: repeat || "off" };
}

function queueCurrent(q) { return q && q.order.length ? q.tracks[q.order[q.pos]] : null; }

// Siguiente posición, o -1 si se acabó. `auto`: terminó sola (con «repetir una» se repite la misma).
function queueNext(q, auto) {
  if (auto && q.repeat === "one") { return q.pos; }
  if (q.pos + 1 < q.order.length) { return q.pos + 1; }
  return q.repeat === "all" ? 0 : -1;
}

// Anterior: pasados 3 s se vuelve al inicio de la misma canción, como en los reproductores de música.
function queuePrev(q, seconds) {
  if (seconds > 3) { return { pos: q.pos, restart: true }; }
  if (q.pos > 0) { return { pos: q.pos - 1, restart: false }; }
  if (q.repeat === "all" && q.order.length > 1) { return { pos: q.order.length - 1, restart: false }; }
  return { pos: 0, restart: true };
}

// Activa o desactiva el aleatorio sin cambiar la canción que suena.
function queueSetShuffle(q, on, rng) {
  const current = q.order[q.pos];
  q.shuffle = !!on;
  if (on) {
    q.order = shuffledOrder(q.tracks.length, current, rng || Math.random);
    q.pos = 0;
  } else {
    q.order = Array.from({ length: q.tracks.length }, (_, i) => i);
    q.pos = current;
  }
  return q;
}

function nextRepeat(mode) { return mode === "off" ? "all" : mode === "all" ? "one" : "off"; }
// </queue-data>

// ---- Reproductor de música: cola continua con archivos locales o YouTube ----
// Cada canción suena desde el archivo descargado si está disponible (carpeta elegida) y, si no, desde
// YouTube con su reproductor oficial. La cola pasa sola de una a otra hasta terminar.
const VIDEO_ID = /^[A-Za-z0-9_-]{11}$/;
const LIST_ID = /^[A-Za-z0-9_-]{10,64}$/;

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

function embedUrl(id) {
  return "https://www.youtube-nocookie.com/embed/" + id + "?" + new URLSearchParams({ rel: "0", autoplay: "1" });
}

function watchUrl(id) { return "https://www.youtube.com/watch?" + new URLSearchParams({ v: id }); }

// ---- Tamaño del video (del mínimo permitido al ancho disponible) ----
// <player-size>
const PLAYER_MIN_W = 356;  // YouTube: 16:9 con 200 px de alto (su reproductor debe verse al menos a 200×200)
const PLAYER_MIN_H = 200;
const PLAYER_ABS_MIN = 200;
const PLAYER_LOCAL_MIN_W = 40;  // archivos locales: no hay regla de YouTube, así que el mínimo es 40 × 50 px
const PLAYER_LOCAL_MIN_H = 50;
const PLAYER_LIMITS = {
  youtube: { minW: PLAYER_MIN_W, minH: PLAYER_MIN_H, absW: PLAYER_ABS_MIN },
  local: { minW: PLAYER_LOCAL_MIN_W, minH: PLAYER_LOCAL_MIN_H, absW: PLAYER_LOCAL_MIN_W },
};

function clampPos(v) {
  const n = Number(v);
  return Number.isFinite(n) ? Math.min(100, Math.max(0, Math.round(n))) : 100;
}

// pos 0 = el más pequeño permitido, 100 = el más grande (todo el ancho disponible).
// Si el ancho no llega al mínimo «cómodo» (móviles), el mínimo baja a `absW` para que el control tenga recorrido.
// Sin `lim` se usan los límites de YouTube, los más estrictos.
function playerWidth(pos, avail, lim) {
  const L = lim || PLAYER_LIMITS.youtube;
  const max = Math.max(Math.floor(avail), L.absW);
  const min = max >= L.minW ? L.minW : L.absW;
  return Math.round(min + (max - min) * clampPos(pos) / 100);
}

function playerHeight(width, lim) {
  const L = lim || PLAYER_LIMITS.youtube;
  return Math.max(L.minH, Math.round(width * 9 / 16));
}
// </player-size>

const SIZE_KEY = "sd.playerSize";
const sizeInput = document.getElementById("player-size");
try { sizeInput.value = String(clampPos(ustore.getItem(SIZE_KEY) === null ? 100 : ustore.getItem(SIZE_KEY))); }
catch (e) { /* sin almacenamiento: tamaño máximo */ }

// El tamaño se aplica a lo que esté a la vista: el reproductor de YouTube, el video local o la carátula.
function playerLimits() { return P.engine === "local" ? PLAYER_LIMITS.local : PLAYER_LIMITS.youtube; }

function applyPlayerSize() {
  const avail = document.getElementById("player-frame").clientWidth;
  const pos = clampPos(sizeInput.value);
  if (avail > 0) {  // oculto (0 px) no se puede medir: se aplicará al mostrarlo
    const local = P.engine === "local";
    const lim = playerLimits();
    const w = playerWidth(pos, avail, lim);
    const h = playerHeight(w, lim);
    document.querySelectorAll("#yt-box iframe, #local-video, #local-art").forEach((el) => {
      el.style.width = w + "px";
      el.style.height = h + "px";
    });
    artEl.style.fontSize = Math.max(10, Math.floor(Math.min(w, h) * 0.5)) + "px";  // la carátula ♪ se encoge con el cuadro
    sizeInput.disabled = avail <= lim.absW;  // solo sin ningún margen entre mínimo y máximo
    const text = w + " × " + h + " px"
      + (sizeInput.disabled ? " (ancho de la pantalla)" : pos === 0 ? " (mínimo)" : pos === 100 ? " (máximo)" : "");
    document.getElementById("player-size-label").textContent = text;
    sizeInput.setAttribute("aria-valuetext", text);
    document.getElementById("player-size-note").textContent = local
      ? "Archivo local: se puede reducir hasta " + PLAYER_LOCAL_MIN_W + " × " + PLAYER_LOCAL_MIN_H + " px."
      : "YouTube exige mostrar su reproductor al menos a 200 × 200 px: por eso no baja de " + PLAYER_MIN_W + " × " + PLAYER_MIN_H + ".";
  }
}

sizeInput.addEventListener("input", () => {
  try { ustore.setItem(SIZE_KEY, String(clampPos(sizeInput.value))); } catch (e) { /* sin almacenamiento */ }
  applyPlayerSize();
});
window.addEventListener("resize", applyPlayerSize);  // el «máximo» sigue al ancho de la ventana

// Preferencias del reproductor (se recuerdan en el navegador).
function pref(key, fallback) {
  try { const v = ustore.getItem("sd." + key); return v === null ? fallback : v; } catch (e) { return fallback; }
}
function setPref(key, value) { try { ustore.setItem("sd." + key, String(value)); } catch (e) { /* sin almacenamiento */ } }
const prefs = {
  shuffle: pref("shuffle", "0") === "1",
  repeat: ["off", "all", "one"].includes(pref("repeat", "off")) ? pref("repeat", "off") : "off",
  volume: Number.isFinite(Number(pref("volume", "80"))) ? Math.min(100, Math.max(0, Number(pref("volume", "80")))) : 80,
  speed: 1,
};

// <player-keys>
// Lógica pura del reproductor: velocidad, posición guardada y atajos de teclado (se prueba con Node).
const SPEEDS = [0.5, 0.75, 1, 1.25, 1.5, 1.75, 2];
const HOLD_SPEED = 2;  // al mantener pulsado Espacio
const RESUME_MAX = 200;  // posiciones recordadas
const RESUME_MIN = 5;  // antes de estos segundos no vale la pena retomar
const RESUME_TAIL = 10;  // ni a menos de estos segundos del final

function parseSpeed(v) {
  const n = Number(v);
  return SPEEDS.includes(n) ? n : 1;
}

function stepSpeed(cur, dir) {  // dir: +1 más rápido, -1 más lento; se queda en los extremos
  const i = SPEEDS.indexOf(parseSpeed(cur));
  return SPEEDS[Math.min(SPEEDS.length - 1, Math.max(0, i + dir))];
}

function cycleSpeed(cur) {  // para el botón: rueda y vuelve a 0.5
  const i = SPEEDS.indexOf(parseSpeed(cur));
  return SPEEDS[(i + 1) % SPEEDS.length];
}

function fmtSpeed(v) { return String(v).replace(".", ",") + "×"; }

function resumeSet(store, id, t, dur, now) {  // devuelve un almacén nuevo (no modifica el recibido)
  const next = Object.assign({}, store);
  const done = !Number.isFinite(dur) || dur <= 0 || t < RESUME_MIN || t > dur - RESUME_TAIL;
  if (done) { delete next[id]; return next; }  // al principio o casi al final: se empieza de cero
  next[id] = { t: Math.floor(t), at: now };
  const ids = Object.keys(next);
  if (ids.length > RESUME_MAX) {
    ids.sort((a, b) => next[a].at - next[b].at);
    for (const old of ids.slice(0, ids.length - RESUME_MAX)) { delete next[old]; }
  }
  return next;
}

function resumeGet(store, id, dur) {
  const e = store && Object.prototype.hasOwnProperty.call(store, id) ? store[id] : null;
  if (!e || !Number.isFinite(e.t) || e.t < RESUME_MIN) { return 0; }
  if (Number.isFinite(dur) && dur > 0 && e.t > dur - RESUME_TAIL) { return 0; }
  return e.t;
}

function resumeParse(text) {  // lo guardado puede estar corrupto: se filtra entrada por entrada
  let raw;
  try { raw = JSON.parse(text); } catch (e) { return {}; }
  const out = {};
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) { return out; }
  for (const id of Object.keys(raw)) {
    const e = raw[id];
    if (/^[A-Za-z0-9_-]{11}$/.test(id) && e && Number.isFinite(e.t) && e.t >= 0 && Number.isFinite(e.at)) { out[id] = { t: e.t, at: e.at }; }
  }
  return out;
}

// Atajo -> acción. `ev`: { key, shift, mod (Ctrl/Alt/Meta), typing (escribiendo en un campo), onButton (foco en botón/enlace), onRange (foco en deslizador) }
function shortcutAction(ev) {
  if (ev.mod || ev.typing) { return null; }
  const k = ev.key.length === 1 ? ev.key.toLowerCase() : ev.key;
  if (k === " ") { return ev.onButton ? null : "space"; }  // Espacio sobre un botón lo activa el propio botón
  if (k === "k") { return "toggle"; }
  if (ev.onRange && k.startsWith("Arrow")) { return null; }  // en un deslizador las flechas ya lo mueven
  if (k === "ArrowLeft") { return "back5"; }
  if (k === "ArrowRight") { return "fwd5"; }
  if (k === "j") { return "back10"; }
  if (k === "l") { return "fwd10"; }
  if (k === "ArrowUp") { return "volup"; }
  if (k === "ArrowDown") { return "voldown"; }
  if (k === "m") { return "mute"; }
  if (k === "Home") { return "start"; }
  if (k === "End") { return "end"; }
  if (k >= "0" && k <= "9" && k.length === 1) { return "jump" + k; }
  if (k === "n") { return "next"; }
  if (k === "p") { return "prev"; }
  if (k === ">" || (k === "." && ev.shift)) { return "faster"; }
  if (k === "<" || (k === "," && ev.shift)) { return "slower"; }
  if (k === "i") { return "pip"; }
  if (k === "f") { return "fullscreen"; }
  if (k === "/") { return "search"; }
  return null;
}

function clampSeek(t, delta, dur) {
  const target = t + delta;
  if (!Number.isFinite(dur) || dur <= 0) { return Math.max(0, target); }
  return Math.min(Math.max(0, target), dur);
}
// </player-keys>
prefs.speed = parseSpeed(pref("speed", "1"));
let resumeStore = {};
try { resumeStore = resumeParse(ustore.getItem("sd.resume")); } catch (e) { /* sin almacenamiento */ }
let lastResumeSave = 0;

function persistResume() { try { ustore.setItem("sd.resume", JSON.stringify(resumeStore)); } catch (e) { /* sin almacenamiento */ } }

function noteProgress(cur, dur) {  // cada pocos segundos recuerda dónde va la canción
  const t = currentTrack();
  if (!t || !P.playing || !(cur > 0) || !(dur > 0) || Date.now() - lastResumeSave < 5000) { return; }
  lastResumeSave = Date.now();
  resumeStore = resumeSet(resumeStore, t.id, cur, dur, Date.now());
  persistResume();
}

function forgetResume(t) {
  if (t && resumeStore[t.id]) { delete resumeStore[t.id]; persistResume(); }
}

const P = { q: null, token: 0, engine: null, el: null, yt: null, objectUrl: null, playing: false, poll: null };
const linkedFiles = new Map();  // nombre -> File (carpeta vinculada en solo lectura, sin acceso a carpetas)
const audioEl = document.getElementById("local-audio");
const videoEl = document.getElementById("local-video");
const artEl = document.getElementById("local-art");
const ytBox = document.getElementById("yt-box");
const seekEl = document.getElementById("pb-seek");
let seeking = false;

function fmtClock(sec) {
  if (!Number.isFinite(sec) || sec < 0) { return "0:00"; }
  const s = Math.floor(sec), h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), r = s % 60;
  return (h ? h + ":" + String(m).padStart(2, "0") : String(m)) + ":" + String(r).padStart(2, "0");
}

function currentTrack() { return queueCurrent(P.q); }

function setPlayerVisible(on) {
  document.getElementById("player-card").style.display = on ? "block" : "none";
  document.getElementById("pbar").hidden = !on;
  document.body.classList.toggle("has-pbar", on);
  if (on) { syncBarHeight(); applyPlayerSize(); }
  if (!on) { document.getElementById("queue-panel").hidden = true; }
}

function syncBarHeight() {
  const bar = document.getElementById("pbar");
  document.documentElement.style.setProperty("--pbar-h", bar.hidden ? "0px" : bar.offsetHeight + "px");
}

function setPlaying(on) {
  P.playing = on;
  if (!on) { applyUpdateIfIdle(); }
  const b = document.getElementById("pb-play");
  b.textContent = on ? "⏸" : "▶";
  b.title = on ? "Pausar" : "Reproducir";
  b.setAttribute("aria-label", b.title);
  if ("mediaSession" in navigator) { try { navigator.mediaSession.playbackState = on ? "playing" : "paused"; } catch (e) { /* sin soporte */ } }
}

function renderProgress(cur, dur) {
  const ok = Number.isFinite(dur) && dur > 0;
  seekEl.disabled = !ok;
  document.getElementById("pb-dur").textContent = ok ? fmtClock(dur) : "–:––";
  if (seeking) { return; }
  noteProgress(cur, dur);
  document.getElementById("pb-cur").textContent = fmtClock(cur);
  seekEl.value = ok ? String(Math.min(1000, Math.round(cur / dur * 1000))) : "0";
}

function mediaTimes() {
  if (P.engine === "local" && P.el) { return [P.el.currentTime, P.el.duration]; }
  if (P.engine === "yt" && P.yt && P.yt.getCurrentTime && P.yt.getDuration) {
    try { return [P.yt.getCurrentTime(), P.yt.getDuration()]; } catch (e) { return [0, 0]; }
  }
  return [0, 0];
}

function startPoll() {
  clearInterval(P.poll);
  P.poll = setInterval(() => { if (P.engine === "yt") { const [c, d] = mediaTimes(); renderProgress(c, d); } }, 500);
}

function revokeObjectUrl() {
  if (P.objectUrl) { URL.revokeObjectURL(P.objectUrl); P.objectUrl = null; }
}

function destroyYt() {
  if (P.yt && P.yt.destroy) { try { P.yt.destroy(); } catch (e) { /* ya no existe */ } }
  P.yt = null;
  ytBox.replaceChildren();
}

function stopEngines() {
  clearInterval(P.poll);
  for (const el of [audioEl, videoEl]) { el.pause(); el.removeAttribute("src"); el.load(); }
  revokeObjectUrl();
  if (P.yt && P.yt.stopVideo) { try { P.yt.stopVideo(); } catch (e) { /* aún no está listo */ } }
  P.engine = null;
  P.el = null;
  setPlaying(false);
}

function showStage(which) {  // "yt" | "video" | "art"
  ytBox.style.display = which === "yt" ? "block" : "none";
  videoEl.style.display = which === "video" ? "block" : "none";
  artEl.style.display = which === "art" ? "flex" : "none";
  applyPlayerSize();
}

// ---- Dónde está cada canción: archivo local (biblioteca) o YouTube ----
async function readLocalFile(name, gesture) {
  if (appSupported) {  // la biblioteca de la app se lee sin permisos
    try { return await (await (await getAppDir()).getFileHandle(name)).getFile(); } catch (e) { /* no está ahí */ }
  }
  const linked = linkedFiles.get(name);
  if (linked) { return linked; }
  if (!folder) { return null; }
  try {
    let perm = await folder.queryPermission({ mode: "readwrite" });
    if (perm !== "granted" && gesture) { perm = await folder.requestPermission({ mode: "readwrite" }); }
    if (perm !== "granted") { return null; }  // sin permiso (y sin gesto del usuario) no se puede preguntar
    return await (await folder.getFileHandle(name)).getFile();
  } catch (e) { return null; }  // el archivo ya no está en la carpeta
}

async function locateLocal(id, gesture) {
  const entry = libraryEntry(library, id);
  if (!entry) { return null; }
  for (const f of pickFiles(entry, "audio")) {  // en un reproductor de música se prefiere el audio
    const file = await readLocalFile(f.name, gesture);
    if (file) { return { file, kind: f.kind, name: f.name }; }
  }
  return null;
}

function setSource(kind, detail) {
  const t = currentTrack();
  const where = kind === "local" ? "⬇ Archivo local" : "YouTube";
  document.getElementById("pb-sub").textContent = [t && t.meta, where].filter(Boolean).join(" · ")
    + (detail ? " (" + detail + ")" : "");
}

function startLocal(t, loc) {
  P.engine = "local";
  const isVideo = loc.kind === "video";
  const el = isVideo ? videoEl : audioEl;
  (isVideo ? audioEl : videoEl).pause();
  revokeObjectUrl();
  P.objectUrl = URL.createObjectURL(loc.file);
  P.el = el;
  el.src = P.objectUrl;
  el.volume = prefs.volume / 100;
  el.defaultPlaybackRate = el.playbackRate = prefs.speed;
  showStage(isVideo ? "video" : "art");
  setSource("local");
  el.play().catch((e) => {  // el navegador pudo bloquear el inicio automático
    if (e && e.name === "NotAllowedError") { setPlaying(false); toast("Pulsa ▶ para empezar a reproducir."); }
  });
}

function localFailed() {
  const t = currentTrack();
  if (!t) { return; }
  toast("No se pudo leer el archivo local; se reproduce desde YouTube.", true);
  stopEngines();  // libera el archivo roto y deja el botón en su estado real
  startYouTube(t, P.token);
}

let ytApi = null;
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
      setTimeout(() => resolve(false), 6000);
    });
  }
  return ytApi;
}

function ytStateChange(e) {
  const S = window.YT.PlayerState;
  if (e.data === S.ENDED) { forgetResume(currentTrack()); setPlaying(false); advance(true); }
  else if (e.data === S.PLAYING) { setPlaying(true); }
  else if (e.data === S.PAUSED) { setPlaying(false); }
}

function ytError(e) {  // 101/150: su dueño bloqueó la reproducción fuera de YouTube; 100/5...: no disponible
  const t = currentTrack();
  const token = P.token;
  toast("«" + (t ? t.title : "Video") + "» no se puede reproducir aquí (YouTube lo bloqueó, código " + e.data
    + "). Se pasa a la siguiente.", true);
  setTimeout(() => { if (token === P.token) { advance(true); } }, 1500);
}

async function startYouTube(t, token) {
  P.engine = "yt";
  showStage("yt");
  setSource("youtube");
  const api = await loadYtApi();
  if (token !== P.token) { return; }
  if (api) {  // con la API oficial se sabe cuándo termina cada video y la cola sigue sola
    const at = resumeGet(resumeStore, t.id, NaN);
    if (at) { toast("Retomando en " + fmtClock(at) + "."); }
    if (P.yt && P.yt.loadVideoById && ytBox.querySelector("iframe")) {
      P.yt.loadVideoById({ videoId: t.id, startSeconds: at });
      P.yt.setVolume(prefs.volume);
      applyYtSpeed(prefs.speed);
      startPoll();
      return;
    }
    destroyYt();
    const holder = document.createElement("div");
    holder.id = "yt-holder";
    ytBox.append(holder);
    P.yt = new window.YT.Player("yt-holder", {
      host: "https://www.youtube-nocookie.com",
      width: "356", height: "200", videoId: t.id,
      playerVars: { autoplay: 1, rel: 0, playsinline: 1, origin: location.origin, start: at },
      events: {
        onReady: (e) => { e.target.setVolume(prefs.volume); applyYtSpeed(prefs.speed); applyPlayerSize(); startPoll(); },
        onStateChange: ytStateChange,
        onError: ytError,
      },
    });
    applyPlayerSize();
    return;
  }
  // Sin la API (bloqueada o sin conexión) basta un iframe simple: no hay progreso ni paso automático.
  destroyYt();
  const frame = document.createElement("iframe");
  frame.src = embedUrl(t.id);
  frame.title = "Reproductor de YouTube";
  frame.allow = "autoplay; encrypted-media; picture-in-picture; fullscreen";
  frame.allowFullscreen = true;
  frame.referrerPolicy = "strict-origin-when-cross-origin";
  frame.setAttribute("sandbox", "allow-scripts allow-same-origin allow-presentation allow-popups");
  ytBox.append(frame);
  applyPlayerSize();
  renderProgress(0, 0);
  toast("No se pudo cargar el control de YouTube: usa «Siguiente» para pasar a la próxima canción.", true);
}

// ---- Cola ----
function updatePlayerUi(t) {
  document.getElementById("player-title").textContent = t.title;
  document.getElementById("pb-title").textContent = t.title;
  document.getElementById("player-open").href = watchUrl(t.id);
  showPlayerHint("");
  setDownloadButton(t, true);
  document.title = "▶ " + t.title + " — Silent Download";
  document.getElementById("pb-prev").disabled = false;
  document.getElementById("pb-next").disabled = false;
  renderQueue();
  renderProgress(0, 0);
  updateMediaSession(t);
}

// Por qué una canción ya descargada suena desde YouTube: se le explica a quien escucha y se le ofrece arreglarlo.
function showPlayerHint(kind, t) {
  const el = document.getElementById("player-hint");
  el.replaceChildren();
  el.hidden = !kind;
  if (!kind) { return; }
  const msg = document.createElement("div");
  msg.textContent = kind === "https"
    ? "Esta canción está descargada, pero para abrir archivos locales la página debe abrirse con HTTPS (o en localhost). Suena desde YouTube."
    : "Esta canción está descargada, pero la página no puede abrir su archivo (se guardó con la descarga normal del navegador o "
      + "falta el permiso de la carpeta). Suena desde YouTube.";
  el.append(msg);
  if (kind === "https") { return; }
  const row = document.createElement("div");
  row.className = "row";
  const add = (label, fn) => {
    const b = document.createElement("button");
    b.type = "button"; b.textContent = label;
    b.addEventListener("click", fn);
    row.append(b);
  };
  if (appSupported) {
    add("Guardarla en la biblioteca de la app", () => {
      document.getElementById("dest-app").checked = true;
      try { ustore.setItem("dest", "app"); } catch (e) { /* sin almacenamiento */ }
      updateFolderUi();
      send({ videos: [{ id: t.id, title: t.title }], mode: document.getElementById("mode").value });
    });
  }
  if (folder) { add("Buscar en mi carpeta", async () => { await scanLibrary(true, false); playCurrent(true); }); }
  el.append(row);
}

function setDownloadButton(t, readable) {
  const done = !!libraryEntry(library, t.id) && readable;  // descargada y se puede abrir: no hay nada que bajar
  const dl = document.getElementById("player-download");
  dl.textContent = done ? "✓ Descargada" : "Descargar";
  dl.dataset.empty = done ? "1" : "0";
  dl.disabled = done || busy;
}

async function playCurrent(gesture) {
  const t = currentTrack();
  if (!t) { return; }
  const token = ++P.token;
  stopEngines();
  updatePlayerUi(t);
  setSource("youtube");  // mientras se busca el archivo local
  let loc = await locateLocal(t.id, gesture);
  if (token !== P.token) { return; }
  if (!loc && gesture && folder && !P.scanned) {
    // Primera vez en la sesión: se pide acceso a la carpeta y se reconoce lo que hubiera descargado antes.
    P.scanned = true;
    await scanLibrary(true, true);
    if (token !== P.token) { return; }
    loc = await locateLocal(t.id, gesture);
    if (token !== P.token) { return; }
  }
  const entry = libraryEntry(library, t.id);
  showPlayerHint(!loc && entry ? (appSupported || folderSupported ? "access" : "https") : "", t);
  setDownloadButton(t, !!loc || !entry);
  if (loc) { startLocal(t, loc); } else { startYouTube(t, token); }
}

function playTracks(tracks, start) {
  const valid = (tracks || []).filter((t) => t && TRACK_ID.test(t.id)).slice(0, 500);
  if (!valid.length) { return; }
  const wanted = tracks[start] ? tracks[start].id : valid[0].id;
  const at = Math.max(0, valid.findIndex((t) => t.id === wanted));
  P.q = makeQueue(valid.map((t) => ({ id: t.id, title: t.title || t.id, meta: t.meta || "" })), at, prefs.shuffle, prefs.repeat);
  setPlayerVisible(true);
  playCurrent(true);  // viene de un clic: se puede pedir permiso para leer la carpeta
}

function finishQueue() {
  setPlaying(false);
  document.title = "Silent Download";
  toast("Se terminó la cola de reproducción.");
  renderQueue();
}

function restartCurrent() {
  if (P.engine === "local" && P.el) { P.el.currentTime = 0; P.el.play().catch(() => {}); }
  else if (P.engine === "yt" && P.yt && P.yt.seekTo) { P.yt.seekTo(0, true); P.yt.playVideo(); }
  else { playCurrent(false); }
}

function advance(auto) {
  if (!P.q) { return; }
  const next = queueNext(P.q, auto);
  if (next === -1) { finishQueue(); return; }
  if (auto && next === P.q.pos) { restartCurrent(); return; }  // «repetir una»
  P.q.pos = next;
  playCurrent(!auto);
}

function previous() {
  if (!P.q) { return; }
  const r = queuePrev(P.q, mediaTimes()[0]);
  if (r.restart) { restartCurrent(); return; }
  P.q.pos = r.pos;
  playCurrent(true);
}

function togglePlay(force) {
  if (!P.q) { return; }
  const want = typeof force === "boolean" ? force : !P.playing;
  if (P.engine === "local" && P.el) { if (want) { P.el.play().catch(() => {}); } else { P.el.pause(); } }
  else if (P.engine === "yt" && P.yt && P.yt.playVideo) { if (want) { P.yt.playVideo(); } else { P.yt.pauseVideo(); } }
  else if (P.engine === "yt") { toast("Usa los controles del video de YouTube para pausar.", true); }
  else if (want) { playCurrent(true); }
}

function applyYtSpeed(rate) {  // YouTube solo admite ciertas velocidades: se usa la más cercana
  if (!(P.yt && P.yt.setPlaybackRate)) { return; }
  try {
    const ok = (P.yt.getAvailablePlaybackRates && P.yt.getAvailablePlaybackRates()) || SPEEDS;
    const best = ok.reduce((a, b) => (Math.abs(b - rate) < Math.abs(a - rate) ? b : a), ok[0]);
    P.yt.setPlaybackRate(best);
  } catch (e) { /* aún no está listo */ }
}

function applySpeed(rate) {  // rate: velocidad efectiva (la preferida o la temporal de «mantener Espacio»)
  audioEl.defaultPlaybackRate = audioEl.playbackRate = rate;
  videoEl.defaultPlaybackRate = videoEl.playbackRate = rate;
  applyYtSpeed(rate);
}

function setSpeed(rate) {
  prefs.speed = parseSpeed(rate);
  setPref("speed", prefs.speed);
  applySpeed(prefs.speed);
  document.getElementById("pb-speed").textContent = fmtSpeed(prefs.speed);
}

function setVolumeTo(v) {
  prefs.volume = Math.min(100, Math.max(0, Math.round(v)));
  setPref("volume", prefs.volume);
  document.getElementById("pb-vol").value = String(prefs.volume);
  audioEl.volume = videoEl.volume = prefs.volume / 100;
  if (P.yt && P.yt.setVolume) { try { P.yt.setVolume(prefs.volume); } catch (e) { /* aún no está listo */ } }
}

function seekSeconds(sec) {
  if (!Number.isFinite(sec) || sec < 0) { return; }
  if (P.engine === "local" && P.el) { P.el.currentTime = sec; }
  else if (P.engine === "yt" && P.yt && P.yt.seekTo) { P.yt.seekTo(sec, true); }
}

function closePlayer() {
  P.token++;
  stopEngines();
  destroyYt();
  P.q = null;
  setPlayerVisible(false);
  document.title = "Silent Download";
  applyUpdateIfIdle();
}

function renderQueue() {
  const ol = document.getElementById("queue-list");
  ol.replaceChildren();
  if (!P.q) { return; }
  P.q.order.forEach((idx, k) => {
    const t = P.q.tracks[idx];
    const li = document.createElement("li");
    if (k === P.q.pos) { li.className = "now"; li.setAttribute("aria-current", "true"); }
    const b = document.createElement("button");
    b.type = "button";
    b.textContent = (k === P.q.pos ? "▶ " : "") + t.title;
    const tag = document.createElement("span");
    tag.className = "tag";
    tag.textContent = libraryEntry(library, t.id) ? "⬇" : "YT";
    b.addEventListener("click", () => { P.q.pos = k; playCurrent(true); });
    li.append(b, tag);
    ol.append(li);
  });
  document.getElementById("queue-count").textContent = P.q.order.length + (P.q.order.length === 1 ? " canción" : " canciones");
  const cur = ol.querySelector(".now");
  if (cur && !document.getElementById("queue-panel").hidden) { cur.scrollIntoView({ block: "nearest" }); }
}

function updateModeButtons() {
  const sh = document.getElementById("pb-shuffle");
  sh.setAttribute("aria-pressed", String(prefs.shuffle));
  sh.title = prefs.shuffle ? "Aleatorio: activado" : "Aleatorio: desactivado";
  const rp = document.getElementById("pb-repeat");
  rp.setAttribute("aria-pressed", String(prefs.repeat !== "off"));
  rp.textContent = prefs.repeat === "one" ? "🔂" : "🔁";
  rp.title = "Repetir: " + (prefs.repeat === "off" ? "no" : prefs.repeat === "all" ? "toda la cola" : "una canción");
}

function updateMediaSession(t) {
  if (!("mediaSession" in navigator)) { return; }
  try { navigator.mediaSession.metadata = new MediaMetadata({ title: t.title, artist: t.meta || "Silent Download" }); }
  catch (e) { /* sin soporte */ }
  const set = (action, fn) => { try { navigator.mediaSession.setActionHandler(action, fn); } catch (e) { /* no soportada */ } };
  set("play", () => togglePlay(true));
  set("pause", () => togglePlay(false));
  set("previoustrack", previous);
  set("nexttrack", () => advance(false));
  set("seekto", (d) => seekSeconds(d.seekTime));
}

for (const el of [audioEl, videoEl]) {
  el.addEventListener("timeupdate", () => { if (el === P.el) { renderProgress(el.currentTime, el.duration); } });
  el.addEventListener("durationchange", () => { if (el === P.el) { renderProgress(el.currentTime, el.duration); } });
  el.addEventListener("play", () => { if (el === P.el) { setPlaying(true); } });
  el.addEventListener("pause", () => { if (el === P.el && !el.ended) { setPlaying(false); } });
  el.addEventListener("loadedmetadata", () => {  // retoma donde se quedó (si no estaba casi al final)
    const t = currentTrack();
    const at = el === P.el && t ? resumeGet(resumeStore, t.id, el.duration) : 0;
    if (at) { el.currentTime = at; toast("Retomando en " + fmtClock(at) + "."); }
  });
  el.addEventListener("ended", () => { if (el === P.el) { forgetResume(currentTrack()); setPlaying(false); advance(true); } });
  el.addEventListener("error", () => { if (el === P.el && el.getAttribute("src")) { localFailed(); } });
}

document.getElementById("pb-play").addEventListener("click", () => togglePlay());
document.getElementById("pb-next").addEventListener("click", () => advance(false));
document.getElementById("pb-prev").addEventListener("click", previous);
document.getElementById("pb-shuffle").addEventListener("click", () => {
  prefs.shuffle = !prefs.shuffle;
  setPref("shuffle", prefs.shuffle ? "1" : "0");
  if (P.q) { queueSetShuffle(P.q, prefs.shuffle); renderQueue(); }
  updateModeButtons();
});
document.getElementById("pb-repeat").addEventListener("click", () => {
  prefs.repeat = nextRepeat(prefs.repeat);
  setPref("repeat", prefs.repeat);
  if (P.q) { P.q.repeat = prefs.repeat; }
  updateModeButtons();
});
document.getElementById("pb-queue").addEventListener("click", () => {
  const panel = document.getElementById("queue-panel");
  panel.hidden = !panel.hidden;
  document.getElementById("pb-queue").setAttribute("aria-expanded", String(!panel.hidden));
  renderQueue();
});
document.getElementById("queue-close").addEventListener("click", () => {
  document.getElementById("queue-panel").hidden = true;
  document.getElementById("pb-queue").setAttribute("aria-expanded", "false");
});
seekEl.addEventListener("input", () => {
  seeking = true;
  document.getElementById("pb-cur").textContent = fmtClock(mediaTimes()[1] * seekEl.value / 1000);
});
seekEl.addEventListener("change", () => {
  seeking = false;
  const dur = mediaTimes()[1];
  if (dur > 0) { seekSeconds(dur * seekEl.value / 1000); }
});
const volEl = document.getElementById("pb-vol");
volEl.value = String(prefs.volume);
volEl.addEventListener("input", () => setVolumeTo(Number(volEl.value)));

// ---- Velocidad, ventana flotante y atajos de teclado ----
document.getElementById("pb-speed").textContent = fmtSpeed(prefs.speed);
document.getElementById("pb-speed").addEventListener("click", () => setSpeed(cycleSpeed(prefs.speed)));

const pipBtn = document.getElementById("pb-pip");
pipBtn.hidden = !document.pictureInPictureEnabled;
async function togglePip() {
  try {
    if (document.pictureInPictureElement) { await document.exitPictureInPicture(); return; }
    if (P.engine === "local" && P.el === videoEl && document.pictureInPictureEnabled) { await videoEl.requestPictureInPicture(); return; }
  } catch (e) { toast("No se pudo abrir la ventana flotante.", true); return; }
  toast("La ventana flotante solo está disponible para videos descargados (los de YouTube usan sus propios controles).", true);
}
pipBtn.addEventListener("click", togglePip);

function toggleFullscreen() {
  if (document.fullscreenElement) { document.exitFullscreen().catch(() => {}); return; }
  const target = P.engine === "local" && P.el === videoEl ? videoEl : P.engine === "yt" ? ytBox : null;
  if (!target || !target.requestFullscreen) { toast("La pantalla completa solo aplica a videos.", true); return; }
  target.requestFullscreen().catch(() => toast("No se pudo pasar a pantalla completa.", true));
}

function skipBy(delta) {
  const [c, d] = mediaTimes();
  seekSeconds(clampSeek(c, delta, d));
}

let mutedFrom = 0;
function runShortcut(action) {
  if (action === "search") { document.getElementById("q").focus(); return true; }
  if (!P.q) { return false; }  // lo demás solo aplica con el reproductor abierto
  if (action.startsWith("jump")) { const d = mediaTimes()[1]; if (d > 0) { seekSeconds(d * Number(action.slice(4)) / 10); } return true; }
  switch (action) {
    case "toggle": togglePlay(); break;
    case "back5": skipBy(-5); break;
    case "fwd5": skipBy(5); break;
    case "back10": skipBy(-10); break;
    case "fwd10": skipBy(10); break;
    case "volup": setVolumeTo(prefs.volume + 5); break;
    case "voldown": setVolumeTo(prefs.volume - 5); break;
    case "mute":
      if (prefs.volume > 0) { mutedFrom = prefs.volume; setVolumeTo(0); } else { setVolumeTo(mutedFrom || 80); }
      break;
    case "start": seekSeconds(0); break;
    case "end": { const d = mediaTimes()[1]; if (d > 0) { seekSeconds(Math.max(0, d - 1)); } break; }
    case "next": advance(false); break;
    case "prev": previous(); break;
    case "faster": setSpeed(stepSpeed(prefs.speed, 1)); break;
    case "slower": setSpeed(stepSpeed(prefs.speed, -1)); break;
    case "pip": togglePip(); break;
    case "fullscreen": toggleFullscreen(); break;
    default: return false;
  }
  return true;
}

let holdTimer = null, holdBoost = false;
function shortcutEvent(e) {
  const t = e.target, tag = t && t.tagName ? t.tagName.toLowerCase() : "";
  return {
    key: e.key, shift: e.shiftKey, mod: e.ctrlKey || e.altKey || e.metaKey,
    typing: tag === "textarea" || tag === "select" || (tag === "input" && !["range", "checkbox", "radio", "button"].includes(t.type)) || !!(t && t.isContentEditable),
    onButton: tag === "button" || tag === "a" || tag === "summary" || (tag === "input" && ["checkbox", "radio", "button"].includes(t.type)),
    onRange: tag === "input" && t.type === "range",
  };
}
document.addEventListener("keydown", (e) => {
  const action = shortcutAction(shortcutEvent(e));
  if (!action) { return; }
  if (action === "space") {  // toque corto = pausa; mantenido = 2× mientras se sostiene
    if (!P.q) { return; }
    e.preventDefault();
    if (e.repeat || holdTimer) { return; }
    holdTimer = setTimeout(() => { holdBoost = true; applySpeed(HOLD_SPEED); }, 400);
    return;
  }
  if (runShortcut(action)) { e.preventDefault(); }
});
document.addEventListener("keyup", (e) => {
  if (e.key !== " " || !holdTimer) { return; }
  clearTimeout(holdTimer);
  holdTimer = null;
  if (holdBoost) { holdBoost = false; applySpeed(prefs.speed); } else { togglePlay(); }
});
window.addEventListener("blur", () => {  // si se pierde el foco con Espacio pulsado, no se queda a 2×
  if (holdTimer) { clearTimeout(holdTimer); holdTimer = null; }
  if (holdBoost) { holdBoost = false; applySpeed(prefs.speed); }
});
window.addEventListener("resize", syncBarHeight);
updateModeButtons();

function downloadPlaying() {
  const t = currentTrack();
  if (t) { send({ videos: [{ id: t.id, title: t.title }], mode: document.getElementById("mode").value }); }
}

document.getElementById("player-close").addEventListener("click", closePlayer);
document.getElementById("player-download").addEventListener("click", downloadPlaying);

// Lista de YouTube (resultado de búsqueda o URL con list=): se lee y se reproduce como cola.
async function playYoutubeList(url, startId) {
  try {
    const entries = await lookup("/api/playlist?" + new URLSearchParams({ url: url }));
    if (!entries.length) { toast("La lista está vacía.", true); return; }
    const tracks = entries.map((e) => ({ id: e.id, title: e.title, meta: "" }));
    playTracks(tracks, startId ? Math.max(0, tracks.findIndex((t) => t.id === startId)) : 0);
  } catch (e) { toast(e.message, true); }
}

document.getElementById("view-url").addEventListener("click", () => {
  const target = parseYoutube(document.getElementById("url").value);
  if (!target) {
    show("error", "Pega una URL de un video o lista de YouTube para poder reproducirla.");
    return;
  }
  if (target.list) {
    playYoutubeList("https://www.youtube.com/playlist?" + new URLSearchParams({ list: target.list }), target.id);
  } else {
    playTracks([{ id: target.id, title: "Video " + target.id, meta: "" }], 0);
  }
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
function listStore() {
  let base;
  try { base = window.localStorage; } catch (e) { base = memoryStore; }
  return ME.auth ? { getItem: (k) => base.getItem(UP + k), setItem: (k, v) => base.setItem(UP + k, v) } : base;
}
let lists = loadLists(listStore());  // con login es una copia local: la fuente de verdad es el servidor
let library = loadLibrary(listStore());
let sharedLists = [];  // listas que otros compartieron conmigo (solo lectura)
let syncedSnap = {};  // lo último que el servidor tiene de mis listas, para enviar solo lo que cambió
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
  if (saveLists(listStore(), lists)) { syncLists(); return true; }
  toast("No se pudieron guardar las listas (almacenamiento lleno o bloqueado).", true);
  return false;
}

function trackOf(v) { return { id: v.id, title: v.title, meta: v.meta || "" }; }

const DOWNLOADS_ID = "__descargas__";  // lista automática: lo descargado que no está en ninguna lista

function downloadsTracks() {
  return downloadsList(library, lists).map((e) => ({ id: e.id, title: e.title, meta: "" }));
}

// Lista abierta en la biblioteca; «Descargas» no se guarda: se calcula en cada momento.
function openList() {
  if (openListId === DOWNLOADS_ID) { return { id: DOWNLOADS_ID, name: "Descargas", tracks: downloadsTracks(), virtual: true }; }
  return lists.find((l) => l.id === openListId) || sharedLists.find((l) => l.id === openListId) || null;
}

function persistLibrary() {
  if (saveLibrary(listStore(), library)) { return true; }
  toast("No se pudo guardar la biblioteca de descargas (almacenamiento lleno o bloqueado).", true);
  return false;
}

// Etiqueta de dónde sonará la canción: su archivo descargado o YouTube.
function sourceTag(id) {
  const local = !!libraryEntry(library, id);
  const tag = document.createElement("span");
  tag.className = "tag" + (local ? " local" : "");
  tag.textContent = local ? "⬇ Descargada" : "YouTube";
  return tag;
}

// Saca una copia del archivo de una canción descargada (de donde esté guardado) a la carpeta de descargas del navegador.
async function exportTrack(id) {
  const loc = await locateLocal(id, true);
  if (!loc) { toast("La página no puede abrir el archivo de esta canción.", true); return; }
  exportFile(loc.file);
}

// Quita una canción de la biblioteca. Si su archivo está en la biblioteca de la app, también se borra (es de la app);
// los archivos de una carpeta del usuario nunca se tocan.
async function removeFromLibrary(id) {
  const entry = libraryEntry(library, id);
  if (!entry) { return; }
  const inApp = [];
  if (appSupported) {
    const dir = await getAppDir();
    for (const f of entry.files) { try { await dir.getFileHandle(f.name); inApp.push(f.name); } catch (e) { /* no está en la app */ } }
  }
  if (inApp.length && !window.confirm("¿Borrar «" + entry.title + "» de la biblioteca de la app? Se eliminará el archivo guardado en este navegador.")) { return; }
  const dir = inApp.length ? await getAppDir() : null;
  for (const name of inApp) { try { await dir.removeEntry(name); } catch (e) { /* ya no existe */ } }
  forgetTrack(library, id);
  if (persistLibrary()) { renderLists(); }
  toast(inApp.length ? "Se borró de la biblioteca de la app." : "Se quitó de la biblioteca (el archivo de tu equipo no se toca).");
  refreshAppUsage();
}

function playShuffled(tracks) {
  if (!tracks.length) { return; }
  prefs.shuffle = true;
  setPref("shuffle", "1");
  updateModeButtons();
  playTracks(tracks, Math.floor(Math.random() * tracks.length));
}

function listButton(label, title, onClick, disabled) {
  const b = document.createElement("button");
  b.type = "button"; b.textContent = label; b.title = title; b.setAttribute("aria-label", title);
  b.disabled = !!disabled;
  b.addEventListener("click", onClick);
  return b;
}

// Reúne los botones y enlaces de una fila en un solo bloque: en pantallas estrechas pasan juntos a la línea de abajo
// (el título ocupa todo el ancho) en lugar de repartirse entre dos líneas.
function groupActions(li) {
  const acts = document.createElement("span");
  acts.className = "acts";
  for (const el of [...li.children]) { if (el.tagName === "BUTTON" || el.tagName === "A") { acts.append(el); } }
  if (acts.children.length) { li.append(acts); }
  return li;
}

function countLabel(n) { return n + (n === 1 ? " canción" : " canciones"); }

function renderLists() {
  document.getElementById("badge-listas").textContent = lists.length ? String(lists.length) : "";
  const open = openList();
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
  const downloads = { id: DOWNLOADS_ID, name: "Descargas", tracks: downloadsTracks(), virtual: true };
  [downloads, ...lists].forEach((l) => {
    const li = document.createElement("li");
    const t = document.createElement("span");
    t.className = "t";
    t.textContent = (l.virtual ? "⬇ " : "") + l.name;
    const meta = document.createElement("div");
    meta.className = "meta";
    meta.textContent = countLabel(l.tracks.length) + (l.virtual ? " · automática: lo descargado que no está en otra lista" : "");
    t.append(meta);
    const empty = l.tracks.length === 0;
    li.append(t,
      listButton("Abrir", "Abrir la lista " + l.name, () => { openListId = l.id; listsMsg(""); renderLists(); }),
      listButton("▶", "Reproducir la lista " + l.name, () => playTracks(l.tracks, 0), empty),
      listButton("🔀", "Reproducir en orden aleatorio la lista " + l.name, () => playShuffled(l.tracks), empty));
    ul.append(groupActions(li));
  });
  if (sharedLists.length) {
    const head = document.createElement("li");
    head.className = "hint";
    head.textContent = "Compartidas conmigo (solo para escuchar)";
    ul.append(head);
    for (const l of sharedLists) {
      const li = document.createElement("li");
      const t = document.createElement("span");
      t.className = "t";
      t.textContent = "👥 " + l.name;
      const meta = document.createElement("div");
      meta.className = "meta";
      meta.textContent = countLabel(l.tracks.length) + " · de " + l.owner;
      t.append(meta);
      const empty = l.tracks.length === 0;
      li.append(t,
        listButton("Abrir", "Abrir la lista " + l.name, () => { openListId = l.id; listsMsg(""); renderLists(); }),
        listButton("▶", "Reproducir la lista " + l.name, () => playTracks(l.tracks, 0), empty),
        listButton("🔀", "Reproducir en orden aleatorio la lista " + l.name, () => playShuffled(l.tracks), empty));
      ul.append(groupActions(li));
    }
  }
  if (!lists.length) {
    const li = document.createElement("li");
    li.className = "hint";
    li.textContent = "Crea tus listas con «＋ Nueva lista» o pulsa «＋ Lista» en cualquier canción. Al añadir una canción "
      + "descargada a una lista, deja de aparecer en «Descargas» y suena desde su archivo.";
    ul.append(li);
  }
}

function renderListDetail(list) {
  const virtual = !!list.virtual;
  const foreign = !!list.shared;  // me la compartieron: solo lectura
  document.getElementById("list-title").textContent = (virtual ? "⬇ " : foreign ? "👥 " : "") + list.name + " · " + countLabel(list.tracks.length);
  document.getElementById("list-rename-form").style.display = "none";
  document.getElementById("list-rename").hidden = virtual || foreign;
  document.getElementById("list-delete").hidden = virtual || foreign;
  document.getElementById("list-share").hidden = virtual || foreign || !ME.auth;
  document.getElementById("list-copy").hidden = !foreign;
  document.getElementById("list-note").textContent = foreign
    ? "Lista de " + list.owner + ": puedes escucharla y guardar una copia en tus listas, pero no cambiarla."
    : "La lista suena seguida, sin detenerse, hasta el final: desde el archivo descargado si lo tienes y, si no, desde YouTube. "
      + (ME.auth ? "Se guarda en tu cuenta." : "Se guarda en este navegador.");
  const empty = list.tracks.length === 0;
  document.getElementById("list-play-video").disabled = empty;
  document.getElementById("list-play-shuffle").disabled = empty;
  const dl = document.getElementById("list-download");
  dl.hidden = virtual;  // lo de «Descargas» ya está descargado
  dl.dataset.empty = empty ? "1" : "0";
  dl.disabled = empty || busy;
  const ul = document.getElementById("list-tracks");
  ul.replaceChildren();
  if (empty) {
    const li = document.createElement("li");
    li.textContent = virtual
      ? "Aún no hay descargas sueltas. Lo que descargues aparecerá aquí hasta que lo añadas a una lista."
      : "Esta lista está vacía. Busca canciones y pulsa «＋ Lista» para añadirlas.";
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
    const meta = document.createElement("div");
    meta.className = "meta";
    if (t.meta) { meta.append(t.meta + " "); }
    meta.append(sourceTag(t.id));
    text.append(meta);
    const play = listButton("▶", "Reproducir desde «" + t.title + "» y seguir con el resto", () => playTracks(list.tracks, i));
    if (foreign) {
      li.append(n, text, play,
        listButton("＋ Lista", "Añadir «" + t.title + "» a una de mis listas", (ev) => openAddMenu(ev.currentTarget, () => [t])));
    } else if (virtual) {
      li.append(n, text, play,
        listButton("＋ Lista", "Añadir «" + t.title + "» a una lista", (ev) => openAddMenu(ev.currentTarget, () => [t])),
        listButton("⤓", "Guardar una copia de «" + t.title + "» en mi equipo", () => exportTrack(t.id)),
        listButton("✕", "Quitar «" + t.title + "» de la biblioteca", () => removeFromLibrary(t.id)));
    } else {
      li.append(n, text, play,
        ...(libraryEntry(library, t.id) ? [listButton("⤓", "Guardar una copia de «" + t.title + "» en mi equipo", () => exportTrack(t.id))] : []),
        listButton("↑", "Subir «" + t.title + "»", () => { if (moveTrack(lists, list.id, i, i - 1) && persistLists()) { renderLists(); } }, i === 0),
        listButton("↓", "Bajar «" + t.title + "»", () => { if (moveTrack(lists, list.id, i, i + 1) && persistLists()) { renderLists(); } }, i === list.tracks.length - 1),
        listButton("✕", "Quitar «" + t.title + "» de la lista", () => { if (removeTrack(lists, list.id, t.id) && persistLists()) { renderLists(); } }));
    }
    ul.append(groupActions(li));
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
  const list = openList();
  if (!list || list.virtual) { return; }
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
  const list = openList();
  if (!list || list.virtual || !window.confirm("¿Eliminar la lista «" + list.name + "» y sus " + countLabel(list.tracks.length) + "?")) { return; }
  deleteList(lists, list.id);
  openListId = null;
  if (persistLists()) { listsMsg("Lista «" + list.name + "» eliminada."); renderLists(); }
});
document.getElementById("list-play-video").addEventListener("click", () => {
  const list = openList();
  if (list) { playTracks(list.tracks, 0); }
});
document.getElementById("list-play-shuffle").addEventListener("click", () => {
  const list = openList();
  if (list) { playShuffled(list.tracks); }
});
document.getElementById("list-download").addEventListener("click", () => {
  const list = openList();
  if (list && !list.virtual && list.tracks.length) {
    send({ videos: list.tracks.map((t) => ({ id: t.id, title: t.title })), mode: document.getElementById("mode").value });
  }
});
document.getElementById("add-selected").addEventListener("click", (ev) => {
  openAddMenu(ev.currentTarget, () => [...selected].sort((a, b) => a - b).map((i) => trackOf(view[i])));
});
document.getElementById("player-add").addEventListener("click", (ev) => {
  const t = currentTrack();
  if (t) { openAddMenu(ev.currentTarget, () => [t]); }
});
window.addEventListener("storage", (ev) => {  // otra pestaña cambió las listas
  if (ev.key === UP + LISTS_KEY) { lists = loadLists(listStore()); renderLists(); }
  if (ev.key === UP + LIB_KEY) { library = loadLibrary(listStore()); renderLists(); }
});
// Una descarga terminada entra en la biblioteca: aparece en «Descargas» (si no está en una lista) y, de ahí
// en adelante, suena desde su archivo en lugar de YouTube.
function recordDownload(name) {
  const parsed = parseDownloadName(name);
  if (!parsed) { return; }
  const r = upsertFiles(library, [parsed], Date.now());
  if ((r.added || r.updated) && persistLibrary()) { renderLists(); }
}

async function folderGranted(ask) {
  if (!folder) { return false; }
  try {
    let perm = await folder.queryPermission({ mode: "readwrite" });
    if (perm !== "granted" && ask) { perm = await folder.requestPermission({ mode: "readwrite" }); }
    return perm === "granted";
  } catch (e) { return false; }
}

async function collectDownloads(dir) {
  const found = [];
  for await (const [name, handle] of dir.entries()) {
    const parsed = handle.kind === "file" ? parseDownloadName(name) : null;
    if (!parsed) { continue; }
    let at = Date.now();
    try { at = (await handle.getFile()).lastModified; } catch (e) { /* se usa la hora actual */ }
    found.push(Object.assign(parsed, { at }));
  }
  return found;
}

// Reconoce las canciones ya descargadas («Título [id].ext») en la biblioteca de la app y en la carpeta elegida,
// también las de antes. Devuelve { found, folderReadable }.
async function scanLibrary(ask, quiet) {
  const found = [];
  if (appSupported) {
    try { found.push(...(await collectDownloads(await getAppDir()))); } catch (e) { /* sin biblioteca de la app */ }
  }
  let folderReadable = false;
  if (folder && (await folderGranted(ask))) {
    try { found.push(...(await collectDownloads(folder))); folderReadable = true; } catch (e) { /* carpeta ilegible */ }
  }
  const r = upsertFiles(library, found, Date.now());
  if ((r.added || r.updated) && persistLibrary()) { renderLists(); }
  if (!quiet) {
    if (found.length) { toast("Biblioteca actualizada: " + found.length + " archivos reconocidos (" + r.added + " canciones nuevas)."); }
    else if (!appSupported && !folder) { toast("Elige una carpeta en «Descargas → Dónde se guardan los archivos».", true); }
    else if (folder && !folderReadable) { toast("Permite el acceso a la carpeta para buscar tus descargas.", true); }
    else { toast("No se encontraron descargas de esta app.", true); }
  }
  return { found: found.length, folderReadable };
}

// Navegadores sin acceso permanente a carpetas: se vincula en solo lectura hasta cerrar la página.
document.getElementById("lib-link-btn").addEventListener("click", () => document.getElementById("lib-link").click());
document.getElementById("lib-link").addEventListener("change", (ev) => {
  const found = [];
  for (const f of ev.target.files) {
    const parsed = parseDownloadName(f.name);
    if (parsed) { linkedFiles.set(f.name, f); found.push(Object.assign(parsed, { at: f.lastModified })); }
  }
  ev.target.value = "";
  const r = upsertFiles(library, found, Date.now());
  if ((r.added || r.updated) && persistLibrary()) { renderLists(); }
  toast(found.length ? found.length + " archivos vinculados (" + r.added + " canciones nuevas)." : "No se encontraron descargas de esta app en esa carpeta.", !found.length);
});
document.getElementById("lib-scan").addEventListener("click", () => scanLibrary(true, false));
document.getElementById("lib-scan").hidden = !folderSupported && !appSupported;
document.getElementById("lib-link-btn").hidden = folderSupported;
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

let historyJob = "";  // última descarga terminada cuyo historial ya se cargó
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
  let saved = null;
  try { saved = ustore.getItem("dest"); } catch (e) { /* sin almacenamiento */ }
  if (folderSupported) { folder = (await dbGet(FOLDER_KEY)) || null; }
  // Sin elección previa, lo mejor es la biblioteca de la app: es lo único que la página siempre puede volver a leer.
  const wanted = saved || "app";
  const dest = wanted === "app" && appSupported ? "app"
    : wanted === "folder" && folderSupported ? "folder"
    : !saved && appSupported ? "app" : "device";
  document.getElementById("dest-" + dest).checked = true;
  await updateFolderUi();
  // al abrir: se actualiza la biblioteca con lo que ya haya guardado (sin avisos; la carpeta solo si ya hay permiso)
  scanLibrary(false, true).then((r) => { if (r.folderReadable) { P.scanned = true; } });
}

document.querySelectorAll("input[name=dest]").forEach((r) => r.addEventListener("change", () => {
  try { ustore.setItem("dest", selectedDest()); } catch (e) { /* sin almacenamiento */ }
  updateFolderUi();
}));
document.getElementById("folder-pick").addEventListener("click", pickFolder);
document.getElementById("folder-grant").addEventListener("click", grantFolder);
document.getElementById("folder-forget").addEventListener("click", forgetFolder);

// ---- PWA: service worker (abrir sin conexión) y botón de instalar ----
const APP_VERSION = "@@APP_VERSION@@";  // la versión con la que se sirvió esta página
let swReg = null;

// <update-logic>
// Qué hacer al conocer la última versión del servidor: running = la de esta página, latest = la del servidor,
// busy = suena música o hay un guardado en curso, reloadedFor = la versión por la que ya se recargó una vez.
function updateDecision(running, latest, busy, reloadedFor) {
  if (!latest || latest === running) { return "none"; }
  if (reloadedFor === latest) { return "stuck"; }  // ya se recargó por esta versión y la página sigue vieja: no hacer bucle
  return busy ? "wait" : "reload";
}
// </update-logic>

function updateBusy() { return !!(P.playing || activeSaves > 0); }

function reloadedFor() { try { return sessionStorage.getItem("updatedTo") || ""; } catch (e) { return ""; } }

function showUpdateBanner(text, withButton) {
  document.getElementById("update-text").textContent = text;
  document.getElementById("update-now").hidden = !withButton;
  document.getElementById("update-banner").hidden = false;
}

let latestSeen = "";
function applyUpdateIfIdle() {
  if (!latestSeen) { return; }
  const what = updateDecision(APP_VERSION, latestSeen, updateBusy(), reloadedFor());
  if (what === "reload") { reloadForUpdate(); }
}

function reloadForUpdate() {
  try { sessionStorage.setItem("updatedTo", latestSeen); } catch (e) { /* sin almacenamiento */ }
  location.reload();
}

async function checkForUpdate() {
  let latest = "";  // (navigator.onLine no es fiable: se intenta y, si falla, se reintenta luego)
  try {
    const resp = await fetch("/api/version", { cache: "no-store" });
    if (!resp.ok) { return; }
    latest = (await resp.json()).version || "";
  } catch (e) { return; }  // sin conexión: se reintenta luego
  if (swReg) { try { await swReg.update(); } catch (e) { /* el servidor no respondió */ } }  // baja el service worker y lo nuevo, saltando cachés
  latestSeen = latest;
  const what = updateDecision(APP_VERSION, latest, updateBusy(), reloadedFor());
  if (what === "stuck") {
    showUpdateBanner("Hay una versión nueva pero el navegador sigue mostrando la anterior. Pulsa Ctrl+F5 (o cierra y abre la app).", false);
  } else if (what === "wait") {
    showUpdateBanner("Hay una versión nueva. Se aplicará al pausar o terminar lo que está en curso.", true);
  } else if (what === "reload") {
    reloadForUpdate();
  }
}

document.getElementById("update-now").addEventListener("click", reloadForUpdate);

if ("serviceWorker" in navigator && window.isSecureContext) {
  const hadController = !!navigator.serviceWorker.controller;
  navigator.serviceWorker.addEventListener("controllerchange", () => {
    if (hadController) { checkForUpdate(); }  // un service worker nuevo tomó el control: hay versión nueva
  });
  window.addEventListener("load", () => {
    navigator.serviceWorker.register("/sw.js", { scope: "/" }).then((reg) => { swReg = reg; }).catch(() => { /* sin PWA */ });
  });
}
if (reloadedFor() && reloadedFor() === APP_VERSION) {
  try { sessionStorage.removeItem("updatedTo"); } catch (e) { /* sin almacenamiento */ }
  toast("Aplicación actualizada a la última versión.");
}
// se busca al abrir, cada 5 minutos, al volver a la pestaña y al recuperar la conexión
setTimeout(checkForUpdate, 3000);
setInterval(checkForUpdate, 5 * 60 * 1000);
document.addEventListener("visibilitychange", () => { if (document.visibilityState === "visible") { checkForUpdate(); } });
window.addEventListener("online", checkForUpdate);
window.addEventListener("focus", checkForUpdate);

let installEvent = null;
const installBtn = document.getElementById("install-btn");
const isStandalone = () => matchMedia("(display-mode: standalone)").matches || navigator.standalone === true;
const isIos = () => /iphone|ipad|ipod/i.test(navigator.userAgent) && !window.MSStream;

function updateInstallButton() { installBtn.hidden = isStandalone() || !(installEvent || isIos()); }

window.addEventListener("beforeinstallprompt", (ev) => {
  ev.preventDefault();  // se ofrece con nuestro botón, no con la mini barra del navegador
  installEvent = ev;
  updateInstallButton();
});
window.addEventListener("appinstalled", () => { installEvent = null; updateInstallButton(); toast("Aplicación instalada."); });
matchMedia("(display-mode: standalone)").addEventListener("change", updateInstallButton);
installBtn.addEventListener("click", async () => {
  if (!installEvent) { toast("En iPhone y iPad: pulsa «Compartir» y luego «Añadir a pantalla de inicio»."); return; }
  installEvent.prompt();
  await installEvent.userChoice;
  installEvent = null;  // el navegador solo permite usarlo una vez
  updateInstallButton();
});
updateInstallButton();

// ---- Cuenta: sesión, sincronización de listas, compartir y administración ----
async function apiJson(method, url, body) {
  const resp = await fetch(url, {
    method,
    headers: body === undefined ? {} : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  let data = null;
  try { data = await resp.json(); } catch (e) { /* sin cuerpo */ }
  if (!resp.ok) {
    const err = new Error((data && data.detail) || "Error " + resp.status);
    err.status = resp.status;
    throw err;
  }
  return data;
}

function saveSnap() { try { ustore.setItem("lists.synced", JSON.stringify(syncedSnap)); } catch (e) { /* sin almacenamiento */ } }
function loadSnap() {
  try {
    const raw = JSON.parse(ustore.getItem("lists.synced"));
    return raw && typeof raw === "object" && !Array.isArray(raw) ? raw : {};
  } catch (e) { return {}; }
}

let syncRun = null, syncDirty = false, syncRetry = null;
// Envía al servidor solo lo que cambió. Devuelve una promesa con true si todo quedó guardado.
function syncLists() {
  if (!ME.auth) { return Promise.resolve(true); }
  if (syncRun) { syncDirty = true; return syncRun; }
  syncRun = (async () => {
    await null;  // imprescindible: si no hay nada que enviar, el bloque terminaría antes de asignarse `syncRun` y quedaría bloqueado
    try {
      do {
        syncDirty = false;
        const { puts, deletes } = diffLists(lists, syncedSnap);
        for (const l of puts) {
          const state = listState(l);
          await apiJson("PUT", "/api/lists/" + encodeURIComponent(l.id), { name: l.name, tracks: l.tracks });
          syncedSnap[l.id] = state;
        }
        for (const id of deletes) {
          await apiJson("DELETE", "/api/lists/" + encodeURIComponent(id));
          delete syncedSnap[id];
        }
        saveSnap();
      } while (syncDirty);
      clearTimeout(syncRetry);
      return true;
    } catch (e) {
      saveSnap();
      toast("No se pudieron guardar tus listas en la cuenta: " + e.message + (e.status ? "" : " Se reintentará."), true);
      if (!e.status) { clearTimeout(syncRetry); syncRetry = setTimeout(syncLists, 15000); }  // sin red: se reintenta sola
      return false;
    } finally { syncRun = null; }
  })();
  return syncRun;
}

// Baja mis listas y las que me compartieron. Antes envía lo pendiente, para no pisar cambios hechos sin conexión.
async function refreshLists() {
  if (!ME.auth) { return; }
  try {
    if (!(await syncLists())) { return; }
    const data = await apiJson("GET", "/api/lists");
    if (syncRun || diffLists(lists, syncedSnap).puts.length || diffLists(lists, syncedSnap).deletes.length) { return; }  // cambió algo mientras tanto
    lists = loadLists({ getItem: () => JSON.stringify(data.owned) });
    syncedSnap = listsSnapshot(lists);
    saveSnap();
    saveLists(listStore(), lists);
    sharedLists = sharedView(data.shared);
    renderLists();
  } catch (e) { /* sin conexión: se siguen usando las copias locales */ }
}

// Datos de antes del login (guardados sin usuario en este navegador): el primero que entra decide si los adopta.
async function importLegacy() {
  if (!ME.auth) { return; }
  try {
    if (localStorage.getItem("sd.legacyHandled")) { return; }
    const oldLists = loadLists({ getItem: () => localStorage.getItem(LISTS_KEY) });
    const oldLib = loadLibrary({ getItem: () => localStorage.getItem(LIB_KEY) });
    if (!oldLists.length && !oldLib.length) { localStorage.setItem("sd.legacyHandled", "1"); return; }
    const ok = window.confirm("Se encontraron " + oldLists.length + " listas y " + oldLib.length + " descargas guardadas en este navegador "
      + "de antes del login. ¿Quieres pasarlas a la cuenta " + ME.email + "? (Si otra persona usa este navegador, di que no.)");
    localStorage.setItem("sd.legacyHandled", "1");
    if (!ok) { return; }
    for (const l of oldLists) { if (!lists.some((x) => x.id === l.id || x.name.toLowerCase() === l.name.toLowerCase()) && lists.length < MAX_LISTS) { lists.push(l); } }
    if (!library.length) { library = oldLib; }
    saveLists(listStore(), lists);
    saveLibrary(listStore(), library);
    localStorage.removeItem(LISTS_KEY);
    localStorage.removeItem(LIB_KEY);
    await copyLegacyAppFiles();
    toast("Listas y descargas de este navegador pasadas a tu cuenta.");
  } catch (e) { /* si algo falla, lo antiguo queda donde estaba */ }
}

async function copyLegacyAppFiles() {
  if (!appSupported) { return; }
  const root = await navigator.storage.getDirectory();
  let oldDir = null;
  try { oldDir = await root.getDirectoryHandle("biblioteca"); } catch (e) { return; }  // no había biblioteca de antes
  const newDir = await getAppDir();
  for await (const [name, handle] of oldDir.entries()) {
    if (handle.kind !== "file") { continue; }
    const file = await handle.getFile();
    const out = await (await newDir.getFileHandle(name, { create: true })).createWritable();
    await out.write(file);
    await out.close();
  }
  await root.removeEntry("biblioteca", { recursive: true });
}

async function boot() {
  if (!ME.auth) { return; }
  syncedSnap = loadSnap();
  await importLegacy();
  renderLists();
  await refreshLists();
  setInterval(refreshLists, 120000);  // para ver pronto lo que comparten conmigo
  document.addEventListener("visibilitychange", () => { if (document.visibilityState === "visible") { refreshLists(); } });
  window.addEventListener("online", refreshLists);
}

// Compartir una lista por email
const shareDialog = document.getElementById("share-dialog");
let sharingId = null;

function shareMsg(text, isError) {
  const el = document.getElementById("share-msg");
  el.textContent = text || "";
  el.className = isError ? "err" : "";
}

function renderShares(emails) {
  const ul = document.getElementById("share-list");
  ul.replaceChildren();
  if (!emails.length) {
    const li = document.createElement("li");
    li.textContent = "Aún no la compartes con nadie.";
    ul.append(li);
    return;
  }
  for (const email of emails) {
    const li = document.createElement("li");
    const span = document.createElement("span");
    span.textContent = email;
    li.append(span, listButton("✕", "Dejar de compartir con " + email, async () => {
      try { renderShares((await apiJson("DELETE", "/api/lists/" + encodeURIComponent(sharingId) + "/share?" + new URLSearchParams({ email }))).shared_with); shareMsg(""); }
      catch (e) { shareMsg(e.message, true); }
    }));
    ul.append(li);
  }
}

async function openShare(list) {
  try {
    if (!(await syncLists())) { toast("Hace falta conexión con el servidor para compartir.", true); return; }  // la lista debe existir allí
    const data = await apiJson("GET", "/api/lists");
    const mine = data.owned.find((l) => l.id === list.id);
    if (!mine) { toast("La lista todavía no está guardada en tu cuenta.", true); return; }
    sharingId = list.id;
    document.getElementById("share-title").textContent = "Compartir «" + list.name + "»";
    document.getElementById("share-email").value = "";
    shareMsg("");
    renderShares(mine.shared_with);
    shareDialog.showModal();
  } catch (e) { toast(e.message, true); }
}

document.getElementById("list-share").addEventListener("click", () => { const l = openList(); if (l && !l.virtual && !l.shared) { openShare(l); } });
document.getElementById("share-close").addEventListener("click", () => shareDialog.close());
document.getElementById("share-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const input = document.getElementById("share-email");
  try {
    const data = await apiJson("POST", "/api/lists/" + encodeURIComponent(sharingId) + "/share", { email: input.value });
    renderShares(data.shared_with);
    shareMsg("Compartida con " + input.value.trim().toLowerCase() + ".");
    input.value = "";
  } catch (e) { shareMsg(e.message, true); }
});
document.getElementById("list-copy").addEventListener("click", () => {
  const src = openList();
  if (!src || !src.shared) { return; }
  let name = src.name, n = 2;
  while (nameTaken(lists, name, null)) { name = cleanName(src.name.slice(0, MAX_NAME - 5) + " (" + n++ + ")"); }
  const made = createList(lists, name);
  if (made.error) { toast(made.error, true); return; }
  addTracks(lists, made.list.id, src.tracks);
  if (persistLists()) { openListId = null; renderLists(); toast("Copia guardada como «" + made.list.name + "»."); }
});

// Mi cuenta: contraseña, cerrar sesión y (master) usuarios
const acct = document.getElementById("account-dialog");
function acctMsg(id, text, isError) { const el = document.getElementById(id); el.textContent = text || ""; el.className = isError ? "err" : ""; }

async function renderAdminUsers() {
  const ul = document.getElementById("admin-users");
  try {
    const data = await apiJson("GET", "/api/admin/users");
    ul.replaceChildren();
    for (const u of data.users) {
      const li = document.createElement("li");
      const who = document.createElement("span");
      who.textContent = u.email + (u.role === "master" ? " (master)" : "");
      li.append(who);
      if (u.role !== "master") {
        li.append(listButton("Nueva contraseña", "Poner una contraseña nueva a " + u.email, () => {
          document.getElementById("admin-reset").hidden = false;
          document.getElementById("admin-reset").dataset.uid = String(u.id);
          document.getElementById("admin-reset-who").textContent = u.email;
          document.getElementById("admin-reset-pw").focus();
        }), listButton("Eliminar", "Eliminar a " + u.email, async () => {
          if (!window.confirm("¿Eliminar a " + u.email + "? Se borran su cuenta y sus listas.")) { return; }
          try { await apiJson("DELETE", "/api/admin/users/" + u.id); acctMsg("admin-msg", "Usuario eliminado."); renderAdminUsers(); }
          catch (e) { acctMsg("admin-msg", e.message, true); }
        }));
      }
      ul.append(li);
    }
  } catch (e) { acctMsg("admin-msg", e.message, true); }
}

if (ME.auth) {
  const btn = document.getElementById("account-btn");
  btn.hidden = false;
  document.getElementById("account-name").textContent = ME.email.split("@")[0];
  btn.title = ME.email;
  document.getElementById("account-email").textContent = ME.email + (ME.role === "master" ? " · usuario master" : "");
  document.getElementById("pw-form").hidden = ME.role === "master";
  document.getElementById("master-note").hidden = ME.role !== "master";
  document.getElementById("admin-section").hidden = ME.role !== "master";
  btn.addEventListener("click", () => {
    acctMsg("pw-msg", ""); acctMsg("admin-msg", "");
    document.getElementById("admin-reset").hidden = true;
    acct.showModal();
    if (ME.role === "master") { renderAdminUsers(); }
  });
  document.getElementById("account-close").addEventListener("click", () => acct.close());
  document.getElementById("logout-btn").addEventListener("click", async () => {
    try { await apiJson("POST", "/api/auth/logout"); } catch (e) { /* si ya caducó, igual se sale */ }
    try { for (const k of await caches.keys()) { if (k.startsWith("sd-shell-")) { await caches.delete(k); } } } catch (e) { /* sin caché */ }
    location.replace("/");
  });
  document.getElementById("pw-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    try {
      await apiJson("POST", "/api/auth/password", { current: document.getElementById("pw-current").value, new: document.getElementById("pw-new").value });
      ev.target.reset();
      acctMsg("pw-msg", "Contraseña cambiada. Se cerró tu sesión en los demás dispositivos.");
    } catch (e) { acctMsg("pw-msg", e.message, true); }
  });
  document.getElementById("admin-create").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    try {
      await apiJson("POST", "/api/admin/users", { email: document.getElementById("admin-email").value, password: document.getElementById("admin-pw").value });
      ev.target.reset();
      acctMsg("admin-msg", "Usuario creado. Dale su email y la contraseña inicial.");
      renderAdminUsers();
    } catch (e) { acctMsg("admin-msg", e.message, true); }
  });
  document.getElementById("admin-reset").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    try {
      await apiJson("POST", "/api/admin/users/" + ev.target.dataset.uid + "/password", { password: document.getElementById("admin-reset-pw").value });
      ev.target.reset();
      ev.target.hidden = true;
      acctMsg("admin-msg", "Contraseña cambiada; se cerraron sus sesiones.");
    } catch (e) { acctMsg("admin-msg", e.message, true); }
  });
  document.getElementById("admin-reset-cancel").addEventListener("click", () => { document.getElementById("admin-reset").hidden = true; });
}
boot();

// ---- Limpiar los datos de este dispositivo ----
const wipeDialog = document.getElementById("wipe-dialog");

async function openWipe() {
  document.getElementById("wipe-msg").textContent = "";
  document.getElementById("wipe-msg").className = "";
  document.getElementById("wipe-server-row").hidden = !ME.auth;
  document.getElementById("wipe-server").checked = false;
  document.getElementById("wipe-force").checked = false;
  document.getElementById("wipe-app").parentElement.hidden = !appSupported;
  document.getElementById("wipe-folder").parentElement.hidden = !folderSupported;
  try {
    const est = await navigator.storage.estimate();
    document.getElementById("wipe-usage").textContent = "Espacio usado por este sitio en este dispositivo: " + fmtBytes(est.usage) + ".";
  } catch (e) { document.getElementById("wipe-usage").textContent = ""; }
  wipeDialog.showModal();
}

async function deleteIndexedDb(name) {
  await new Promise((resolve) => {
    let req;
    try { req = indexedDB.deleteDatabase(name); } catch (e) { resolve(); return; }
    req.onsuccess = req.onerror = req.onblocked = () => resolve();  // si algo la mantiene abierta, se borra al recargar
  });
}

async function wipeEverythingHere() {  // todo lo que el sitio guarda en este navegador
  const failed = [];
  try { localStorage.clear(); sessionStorage.clear(); } catch (e) { failed.push("el almacenamiento local"); }
  try {
    if (navigator.storage && navigator.storage.getDirectory) {
      const root = await navigator.storage.getDirectory();
      const names = [];
      for await (const [name] of root.entries()) { names.push(name); }
      for (const name of names) { await root.removeEntry(name, { recursive: true }); }
    }
  } catch (e) { failed.push("los archivos guardados en el navegador"); }
  try {
    const dbs = indexedDB.databases ? await indexedDB.databases() : [];
    const names = new Set(dbs.map((d) => d.name).filter(Boolean));
    names.add("silent-download");
    for (const name of names) { await deleteIndexedDb(name); }
  } catch (e) { failed.push("las bases de datos"); }
  try { for (const k of await caches.keys()) { await caches.delete(k); } } catch (e) { failed.push("las cachés"); }
  try { for (const reg of await navigator.serviceWorker.getRegistrations()) { await reg.unregister(); } } catch (e) { /* sin service worker */ }
  folder = null;
  return failed;
}

async function wipeData(opts) {
  const failed = [];
  closePlayer();  // suelta los archivos que estén sonando
  // Primero el servidor: si conservara la última descarga terminada, al recargar la página la volvería a guardar.
  if (opts.session || opts.force) {
    try { await apiJson("DELETE", "/api/session-data"); }
    catch (e) {
      if (e.status === 409) { return [e.message]; }  // hay una descarga en curso: no se borra nada a medias
      failed.push("el historial del servidor (" + e.message + ")");
    }
  }
  if (opts.server && ME.auth) {
    try {
      for (const l of lists.slice()) { await apiJson("DELETE", "/api/lists/" + encodeURIComponent(l.id)); }
    } catch (e) { failed.push("las listas de la cuenta (" + e.message + ")"); }
  }
  if (opts.force) { return failed.concat(await wipeEverythingHere()); }
  if (opts.app && appSupported) {
    try { await (await navigator.storage.getDirectory()).removeEntry(APP_DIR, { recursive: true }); }
    catch (e) { if (!e || e.name !== "NotFoundError") { failed.push("la biblioteca de la app"); } }
  }
  try {
    const removeKeys = new Set(opts.local ? wipeKeys(Object.keys(localStorage), UP, ME.auth) : []);
    if (opts.server && ME.auth) { removeKeys.add(UP + LISTS_KEY); removeKeys.add(UP + "lists.synced"); }  // que no se vuelvan a subir
    for (const k of removeKeys) { localStorage.removeItem(k); }
    if (opts.session) { sessionStorage.clear(); }  // solo con el servidor ya vacío: estos marcadores evitan re-guardar descargas
  } catch (e) { failed.push("los datos guardados en el navegador"); }
  if (opts.folder && folderSupported) { try { await dbSet(FOLDER_KEY, undefined); folder = null; } catch (e) { failed.push("la carpeta elegida"); } }
  if (opts.cache) {
    try { for (const k of await caches.keys()) { if (k.startsWith("sd-shell-")) { await caches.delete(k); } } } catch (e) { failed.push("la copia de la aplicación"); }
  }
  return failed;
}

document.getElementById("wipe-open").addEventListener("click", openWipe);
document.getElementById("wipe-cancel").addEventListener("click", () => wipeDialog.close());
if (ME.auth) { document.getElementById("account-wipe").addEventListener("click", () => { acct.close(); openWipe(); }); }
else { document.getElementById("account-wipe").hidden = true; }
document.getElementById("wipe-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const opts = {
    app: document.getElementById("wipe-app").checked, local: document.getElementById("wipe-local").checked,
    folder: document.getElementById("wipe-folder").checked, cache: document.getElementById("wipe-cache").checked,
    session: document.getElementById("wipe-session").checked, force: document.getElementById("wipe-force").checked,
    server: ME.auth && document.getElementById("wipe-server").checked,
  };
  const msg = document.getElementById("wipe-msg");
  if (!Object.values(opts).some(Boolean)) { msg.textContent = "Marca al menos una opción."; msg.className = "err"; return; }
  if (opts.force && !window.confirm("Borrado total: se vaciará TODO lo que este sitio guarda en este navegador, de todos los usuarios que lo usen "
    + "(archivos, listas locales, preferencias, tema y cachés). ¿Continuar?")) { return; }
  if (opts.server && !window.confirm("¿Borrar para siempre todas tus listas de la cuenta? Se dejarán de compartir y no hay copia.")) { return; }
  document.getElementById("wipe-go").disabled = true;
  const failed = await wipeData(opts);
  if (failed.length) {
    msg.textContent = failed[0].startsWith("Hay una descarga")
      ? failed[0] + " No se borró nada."
      : "No se pudo borrar: " + failed.join(", ") + ". Lo demás sí se borró.";
    msg.className = "err";
    document.getElementById("wipe-go").disabled = false;
    return;
  }
  msg.textContent = "Listo: datos borrados. Recargando…";
  setTimeout(() => location.reload(), 900);  // la página vuelve a arrancar limpia (y, si quedan listas en la cuenta, las vuelve a bajar)
});

// la carpeta se restaura antes del primer sondeo: si hay algo por guardar, ya se sabe dónde
initFolder().then(poll).then(() => { if (submit.disabled) start(); });
</script>
</body>
</html>
"""


LOGIN_PAGE = """<!doctype html>
<html lang="es">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>Iniciar sesión — Silent Download</title>
<link rel="manifest" href="/manifest.webmanifest">
<meta name="theme-color" id="theme-color" content="#f7fafa">
<link rel="icon" type="image/png" sizes="64x64" href="/icons/favicon-64.png">
<link rel="apple-touch-icon" href="/icons/apple-touch-icon.png">
<link rel="stylesheet" href="/theme.css">
<script>
(function () {
  let mode = "system";
  try { mode = localStorage.getItem("theme") || "system"; } catch (e) { /* sin almacenamiento */ }
  const dark = mode === "dark" || (mode === "system" && matchMedia("(prefers-color-scheme: dark)").matches);
  document.documentElement.classList.toggle("dark", dark);
  document.getElementById("theme-color").content = dark ? "#0f1415" : "#f7fafa";
})();
</script>
<style>
  body { font-family: system-ui, sans-serif; margin: 0; min-height: 100vh; display: grid; place-items: center;
         background: var(--color-bg); color: var(--color-text); padding: 1rem; box-sizing: border-box; }
  main { width: min(24rem, 100%); }
  h1 { margin: 0 0 .2rem; color: var(--color-primary); font-size: 1.6rem; text-align: center; }
  p.sub { margin: 0 0 1rem; text-align: center; color: var(--color-text-muted); }
  form { display: grid; gap: .7rem; padding: 1.2rem; border: 1px solid var(--color-border); border-radius: .8rem;
         background: var(--color-surface, var(--color-bg)); }
  label { display: grid; gap: .25rem; font-size: .9rem; }
  input { padding: .6rem .7rem; border-radius: .4rem; border: 1px solid var(--color-border); font: inherit;
          background: var(--color-bg); color: var(--color-text); }
  button { padding: .65rem 1rem; border: 0; border-radius: .4rem; font: inherit; font-weight: 600; cursor: pointer;
           background: var(--color-primary); color: var(--color-on-primary, #fff); }
  button:disabled { opacity: .6; cursor: wait; }
  #login-error { min-height: 1.2rem; margin: 0; color: #b3261e; font-size: .9rem; }
  .note { margin-top: 1rem; font-size: .8rem; text-align: center; color: var(--color-text-muted); }
</style>
</head>
<body>
<main>
  <h1>Silent Download</h1>
  <p class="sub">Inicia sesión para continuar</p>
  <form id="login-form" autocomplete="on">
    <label>Email <input type="email" id="login-email" name="email" autocomplete="username" required maxlength="254" autofocus></label>
    <label>Contraseña <input type="password" id="login-password" name="password" autocomplete="current-password" required maxlength="200"></label>
    <p id="login-error" role="alert"></p>
    <button type="submit" id="login-submit">Entrar</button>
  </form>
  <p class="note">¿No tienes cuenta? Pídesela a quien administra esta aplicación.</p>
</main>
<script>
const APP_VERSION = "@@APP_VERSION@@";
const form = document.getElementById("login-form");
const errorEl = document.getElementById("login-error");
const button = document.getElementById("login-submit");
form.addEventListener("submit", async (ev) => {
  ev.preventDefault();
  errorEl.textContent = "";
  button.disabled = true;
  try {
    const resp = await fetch("/api/auth/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ email: document.getElementById("login-email").value, password: document.getElementById("login-password").value }),
    });
    if (resp.ok) { location.replace("/"); return; }
    let detail = "No se pudo iniciar sesión.";
    try { detail = (await resp.json()).detail || detail; } catch (e) { /* respuesta sin JSON */ }
    errorEl.textContent = detail;
  } catch (e) {
    errorEl.textContent = "Sin conexión con el servidor. Inténtalo de nuevo cuando vuelva la red.";
  }
  button.disabled = false;
});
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
        # Identifica esta sesión en este arranque del servidor: el contador `job` vuelve a 1 al reiniciarlo, y sin esto
        # la página creería que la descarga nueva es una que ya guardó antes.
        self.epoch = secrets.token_hex(4)
        self.history: list[dict] = []
        self.cancel = threading.Event()  # la persona pidió cancelar la descarga en curso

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
                "epoch": self.epoch,
                "cancelling": self.cancel.is_set() and self.state in ("queued", "running"),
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

    def request_cancel(self) -> bool:
        """Pide cancelar la descarga que está en curso. False si no hay ninguna."""
        with self.lock:
            if self.state != "running":
                return False
            self.cancel.set()
            return True

    def abort_queued(self) -> Path | None:
        """Deja la sesión en reposo tras cancelar. Devuelve el directorio a borrar."""
        with self.lock:
            root = self.root
            self.state, self.message, self.progress = "idle", None, None
            self.items, self.ticket, self.root, self.path = [], None, None, None
            return root

    def clear_all(self) -> tuple[bool, Path | None]:
        """Olvida el historial y la descarga terminada (y sus archivos sin recoger). Devuelve (había_algo_en_curso, carpeta a borrar).

        Con una descarga en cola o en curso no se toca nada. El contador `job` y el `epoch` se conservan: así la página
        no confunde la próxima descarga con una ya guardada.
        """
        with self.lock:
            if self.state in ("queued", "running"):
                return True, None
            root = self.root
            self.state, self.message, self.file, self.progress = "idle", None, None, None
            self.playlist = self.bundle = False
            self.items, self.ticket, self.root, self.path = [], None, None, None
            self.item_paths, self.item_urls, self.history = {}, [], []
            self.new_job = False
            return False, root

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
            self.cancel.clear()
            self.job += 1
            self.path, self.item_paths, self.item_urls, self.root = None, {}, [], None
            return True, stale

    def set_progress(self, pct: float, i: int | None = None) -> None:
        """Avance de un video (i) o del video suelto (None). Nunca retrocede.

        Si se pidió cancelar, lanza DownloadCancelledError: yt-dlp llama aquí en cada trozo que baja, así que la descarga
        se interrumpe a los pocos instantes (el tramo final de ffmpeg no se puede cortar a la mitad).
        """
        if self.cancel.is_set():
            raise DownloadCancelledError(CANCELLED_MESSAGE)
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
            self.cancel.clear()
            self.ticket, self.new_job = ticket, False
            self.items[i].update(state="pending", message=None, progress=0, file=None)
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
                {"id": e.id, "title": e.title, "state": "pending", "message": None, "progress": 0, "file": None}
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
                item["file"] = path.name  # solo el nombre: la biblioteca del navegador lo usa para reconocerlo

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
        if state.cancel.is_set():  # se pidió cancelar justo al terminar: se respeta y no se entrega el archivo
            raise DownloadCancelledError(CANCELLED_MESSAGE)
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
            if state.cancel.is_set():  # los que faltan no se descargan y quedan para reintentar
                state.update_item(i, "error", message="Cancelada")
                continue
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
    if state.cancel.is_set():
        if ok == 0:
            state.finish("error", message=CANCELLED_MESSAGE)
        else:
            state.finish("done", message=f"Cancelada: {ok} de {total} videos descargados. Puedes reintentar los demás.")
    elif ok == 0:
        state.finish("error", message="No se pudo descargar ningún video de la lista.")
    else:
        state.finish("done", message=f"Lista completada: {ok} de {total} videos descargados.")


def _retry_item(state: DownloadState, i: int, url: str, mode: str, root: Path) -> None:
    try:
        _download_item(state, i, url, mode, root)
    finally:
        _finish_playlist(state)


class Sessions:
    """Una DownloadState por sesión de navegador (cookie), con tope, expulsión LRU y caducidad por inactividad."""

    def __init__(self, clock=time.monotonic, ttl: float = SESSION_TTL) -> None:
        self.lock = threading.Lock()
        self._by_id: OrderedDict[str, DownloadState] = OrderedDict()
        self._seen: dict[str, float] = {}
        self._clock = clock
        self._ttl = ttl
        self._last_sweep = clock()

    def _sweep(self, now: float, keep: str | None) -> list[Path]:
        """Descarta (con el lock tomado) las sesiones sin actividad que no estén descargando."""
        self._last_sweep = now
        roots: list[Path] = []
        for sid in list(self._by_id):
            state = self._by_id[sid]
            if sid != keep and now - self._seen.get(sid, now) >= self._ttl and not state.is_busy():
                del self._by_id[sid]
                self._seen.pop(sid, None)
                if state.root is not None:
                    roots.append(state.root)
        return roots

    def get(self, sid: str | None, adopt: bool = False) -> tuple[str, DownloadState]:
        """`adopt`: la clave la pone el servidor (id de usuario con login) y se usa tal cual; si no, se acuña una nueva."""
        evicted: list[Path] = []
        with self.lock:
            now = self._clock()
            if now - self._last_sweep >= min(SWEEP_EVERY, self._ttl):
                evicted += self._sweep(now, sid)
            if sid is not None and sid in self._by_id:
                self._by_id.move_to_end(sid)
                self._seen[sid] = now
                result = sid, self._by_id[sid]
            else:
                sid = sid if adopt and sid else secrets.token_urlsafe(24)  # nunca se reutiliza un id que mande el cliente
                state = self._by_id[sid] = DownloadState()
                self._seen[sid] = now
                for old in list(self._by_id):
                    if len(self._by_id) <= MAX_SESSIONS:
                        break
                    candidate = self._by_id[old]
                    if old != sid and not candidate.is_busy():
                        del self._by_id[old]
                        self._seen.pop(old, None)
                        if candidate.root is not None:
                            evicted.append(candidate.root)
                result = sid, state
        for root in evicted:
            shutil.rmtree(root, ignore_errors=True)
        return result


def clean_stale_temp(max_age: float = STALE_TEMP_AGE, base: Path | None = None) -> int:
    """Borra los `silent-download-*` que un arranque anterior dejó en el directorio temporal (caída o reinicio)."""
    base = base or Path(tempfile.gettempdir())
    removed = 0
    try:
        candidates = list(base.glob("silent-download-*"))
    except OSError:
        return 0
    for path in candidates:
        try:
            if path.is_dir() and not path.is_symlink() and time.time() - path.stat().st_mtime >= max_age:
                shutil.rmtree(path, ignore_errors=True)
                removed += 1
        except OSError:
            continue
    return removed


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
    clean_stale_temp()
    use_auth = auth_enabled()
    users: accounts.Accounts | None = None
    if use_auth:
        master_email = os.environ.get(ENV_MASTER_EMAIL, "").strip()
        master_password = os.environ.get(ENV_MASTER_PASSWORD, "")
        if not master_email or not master_password:
            raise RuntimeError(
                f"Define {ENV_MASTER_EMAIL} y {ENV_MASTER_PASSWORD} (el usuario master), "
                f"o {ENV_AUTH}=off para desactivar el login (solo para uso local)."
            )
        users = accounts.Accounts(default_db_path())
        try:
            users.ensure_master(master_email, master_password)
        except AccountError as exc:
            raise RuntimeError(f"Usuario master no válido: {exc.message}") from exc
    sessions = Sessions()
    app.state.sessions = sessions  # solo lectura; lo usan las pruebas
    app.state.accounts = users
    scheduler = Scheduler(MAX_CONCURRENT)
    limiter = SlidingWindowLimiter()
    start_lock = threading.Lock()  # hace atómico "comprobar cupos + reservar + encolar"
    search_slots = threading.BoundedSemaphore(MAX_SEARCHES)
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
        if not wait and request.method == "POST" and not path.startswith(NO_POST_LIMIT_PREFIXES):
            wait = limiter.hit("post:" + ip, POST_RATE_MAX, RATE_WINDOW)
        if wait:
            return _too_many("Demasiadas peticiones.", wait)
        if path in NO_SESSION_PATHS or path.startswith(NO_SESSION_PREFIXES):
            return await call_next(request)
        if users is not None:  # con login: cada usuario tiene su propio estado, sin cookie anónima
            if path in AUTH_PUBLIC_PATHS:
                return await call_next(request)
            token = request.cookies.get(AUTH_COOKIE)
            user = users.user_for_token(token)
            if user is None:
                return JSONResponse({"detail": "Inicia sesión para continuar."}, status_code=401)
            request.state.user, request.state.token = user, token
            request.state.dl = sessions.get(f"u{user.id}", adopt=True)[1]
            return await call_next(request)
        sid, request.state.dl = sessions.get(request.cookies.get(SESSION_COOKIE))
        response = await call_next(request)
        response.set_cookie(SESSION_COOKIE, sid, httponly=True, samesite="lax")
        return response

    page_version = pwa.version(PAGE, THEME_CSS, LOGIN_PAGE)  # cambia cuando cambia la app: renueva la caché del service worker
    page_html = PAGE.replace("@@APP_VERSION@@", page_version)
    login_html = LOGIN_PAGE.replace("@@APP_VERSION@@", page_version)

    def me_json(user: User | None) -> dict:
        if user is None:  # sin login (SILENT_DOWNLOAD_AUTH=off): un único usuario local, todo queda en este navegador
            return {"id": "local", "email": "", "role": "master", "auth": False}
        return {"id": user.id, "email": user.email, "role": user.role, "auth": True}

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request) -> HTMLResponse:
        user = None
        if users is not None:
            user = users.user_for_token(request.cookies.get(AUTH_COOKIE))
            if user is None:
                return HTMLResponse(login_html, headers={"Cache-Control": "no-store", "X-SD-Page": "login"})
        me = json.dumps(me_json(user)).replace("<", "\\u003c")
        return HTMLResponse(page_html.replace("@@ME@@", me), headers={"Cache-Control": "no-cache", "Vary": "Cookie"})

    def current_user(request: Request) -> User:
        user = getattr(request.state, "user", None)
        if user is None:
            raise AccountError("El login está desactivado en este servidor.", 404)
        return user

    def master_user(request: Request) -> User:
        user = current_user(request)
        if not user.is_master:
            raise AccountError("Solo el usuario master puede hacer esto.", 403)
        return user

    @app.exception_handler(AccountError)
    async def account_error(request: Request, exc: AccountError) -> JSONResponse:
        return JSONResponse({"detail": exc.message}, status_code=exc.status)

    class LoginRequest(BaseModel):
        email: str = Field("", max_length=254)
        password: str = Field("", max_length=accounts.MAX_PASSWORD + 1)

    class PasswordRequest(BaseModel):
        current: str = Field("", max_length=accounts.MAX_PASSWORD + 1)
        new: str = Field("", max_length=accounts.MAX_PASSWORD + 1)

    class NewUserRequest(BaseModel):
        email: str = Field("", max_length=254)
        password: str = Field("", max_length=accounts.MAX_PASSWORD + 1)

    class ResetPasswordRequest(BaseModel):
        password: str = Field("", max_length=accounts.MAX_PASSWORD + 1)

    class ListRequest(BaseModel):
        name: str = Field("", max_length=300)
        tracks: list[Any] = Field(default_factory=list, max_length=300)  # cada elemento se valida y limpia en accounts

    class ShareRequest(BaseModel):
        email: str = Field("", max_length=254)

    def secure_cookie(request: Request) -> bool:
        return request.url.scheme == "https" or request.headers.get("x-forwarded-proto", "").split(",")[0].strip() == "https"

    @app.get("/api/auth/me")
    def auth_me(request: Request) -> JSONResponse:
        return JSONResponse(me_json(getattr(request.state, "user", None)), headers={"Cache-Control": "no-store"})

    @app.post("/api/auth/login")
    def auth_login(req: LoginRequest, request: Request) -> JSONResponse:
        if users is None:
            raise AccountError("El login está desactivado en este servidor.", 404)
        wait = limiter.hit("login-ip:" + client_ip(request), LOGIN_IP_MAX, LOGIN_WINDOW)
        if not wait:
            wait = limiter.hit("login:" + req.email.strip().lower()[:254], LOGIN_EMAIL_MAX, LOGIN_WINDOW)
        if wait:
            return _too_many("Demasiados intentos de inicio de sesión.", wait)
        user = users.authenticate(req.email, req.password)
        if user is None:
            return JSONResponse({"detail": "Email o contraseña incorrectos."}, status_code=401)
        response = JSONResponse(me_json(user), headers={"Cache-Control": "no-store"})
        response.set_cookie(AUTH_COOKIE, users.new_token(user.id), httponly=True, samesite="strict",
                            secure=secure_cookie(request), max_age=accounts.TOKEN_TTL)
        return response

    @app.post("/api/auth/logout")
    def auth_logout(request: Request) -> JSONResponse:
        current_user(request)
        users.revoke(request.state.token)
        response = JSONResponse({"ok": True})
        response.delete_cookie(AUTH_COOKIE)
        return response

    @app.post("/api/auth/password")
    def auth_password(req: PasswordRequest, request: Request) -> JSONResponse:
        user = current_user(request)
        users.change_own_password(user.id, req.current, req.new, request.state.token)
        return JSONResponse({"ok": True})

    @app.get("/api/lists")
    def lists_get(request: Request) -> JSONResponse:
        user = current_user(request)
        return JSONResponse(users.get_lists(user), headers={"Cache-Control": "no-store"})

    @app.put("/api/lists/{list_id}")
    def lists_put(list_id: str, req: ListRequest, request: Request) -> JSONResponse:
        user = current_user(request)
        return JSONResponse(users.put_list(user, list_id, req.name, req.tracks))

    @app.delete("/api/lists/{list_id}")
    def lists_delete(list_id: str, request: Request) -> JSONResponse:
        user = current_user(request)
        users.delete_list(user, list_id)
        return JSONResponse({"ok": True})

    @app.post("/api/lists/{list_id}/share")
    def lists_share(list_id: str, req: ShareRequest, request: Request) -> JSONResponse:
        user = current_user(request)
        return JSONResponse({"shared_with": users.share(user, list_id, req.email)})

    @app.delete("/api/lists/{list_id}/share")
    def lists_unshare(list_id: str, request: Request, email: str = Query("", max_length=254)) -> JSONResponse:
        user = current_user(request)
        return JSONResponse({"shared_with": users.unshare(user, list_id, email)})

    @app.get("/api/admin/users")
    def admin_users(request: Request) -> JSONResponse:
        master_user(request)
        return JSONResponse({"users": users.list_users()}, headers={"Cache-Control": "no-store"})

    @app.post("/api/admin/users", status_code=201)
    def admin_create(req: NewUserRequest, request: Request) -> JSONResponse:
        master_user(request)
        created = users.create_user(req.email, req.password)
        return JSONResponse({"id": created.id, "email": created.email, "role": created.role}, status_code=201)

    @app.delete("/api/admin/users/{uid}")
    def admin_delete(uid: int, request: Request) -> JSONResponse:
        master_user(request)
        users.delete_user(uid)
        return JSONResponse({"ok": True})

    @app.post("/api/admin/users/{uid}/password")
    def admin_password(uid: int, req: ResetPasswordRequest, request: Request) -> JSONResponse:
        master_user(request)
        users.set_password(uid, req.password)
        return JSONResponse({"ok": True})

    @app.get("/api/version")
    def app_version() -> JSONResponse:
        return JSONResponse({"version": page_version}, headers={"Cache-Control": "no-store"})

    @app.get("/theme.css")
    def theme_css() -> Response:
        return Response(THEME_CSS, media_type="text/css")

    @app.get("/manifest.webmanifest")
    def web_manifest() -> Response:
        return Response(pwa.manifest_json(), media_type="application/manifest+json", headers={"Cache-Control": "no-cache"})

    @app.get("/sw.js")
    def service_worker() -> Response:
        # no-cache: el navegador debe comprobar siempre si hay una versión nueva del service worker
        return Response(
            pwa.sw_source(page_version),
            media_type="application/javascript",
            headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"},
        )

    def icon_response(name: str) -> Response:
        data = pwa.icon_png(name)
        if data is None:
            return JSONResponse({"detail": "Icono no encontrado."}, status_code=404)
        return Response(data, media_type="image/png", headers={"Cache-Control": "public, max-age=86400"})

    @app.get("/icons/{name}")
    def icon(name: str) -> Response:
        return icon_response(name)

    @app.get("/favicon.ico")
    def favicon() -> Response:
        return icon_response("favicon-64.png")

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

    @app.delete("/api/session-data")
    def clear_session_data(request: Request) -> JSONResponse:
        """Vacía el historial y los archivos pendientes de recoger del usuario actual (para limpiar el dispositivo)."""
        busy, root = request.state.dl.clear_all()
        if busy:
            return JSONResponse(
                {"detail": "Hay una descarga en cola o en curso: espera a que termine (o sal de la cola) y vuelve a intentarlo."},
                status_code=409,
            )
        if root is not None:
            shutil.rmtree(root, ignore_errors=True)
        return JSONResponse({"ok": True})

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
        state: DownloadState = request.state.dl
        ticket = state.cancel_queued()
        if ticket is not None:  # esperando turno: se sale de la cola
            scheduler.cancel(ticket)
            return JSONResponse({"state": "cancelling"}, status_code=202)
        if state.request_cancel():  # en curso: se interrumpe a los pocos instantes
            return JSONResponse({"state": "cancelling"}, status_code=202)
        return JSONResponse({"detail": "No hay ninguna descarga en cola ni en curso que cancelar."}, status_code=409)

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


def __getattr__(name: str):
    """`web.app` se crea al pedirlo (no al importar): así el módulo se puede importar sin tener el master configurado."""
    if name == "app":
        global _app
        if _app is None:
            _app = create_app()
        return _app
    raise AttributeError(name)


_app: FastAPI | None = None


def main() -> None:
    import uvicorn

    host = os.environ.get("HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "8000"))
    try:
        application = create_app()
    except RuntimeError as exc:
        raise SystemExit(f"Error de configuración: {exc}") from exc
    uvicorn.run(application, host=host, port=port)
