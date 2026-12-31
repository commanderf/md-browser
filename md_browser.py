#!/usr/bin/env python3
"""Passwortgeschützter Read-only-Browser für die Markdown-Dokumente unter ~/git.

Der Dienst indexiert alle .md-Dateien unterhalb des Wurzelverzeichnisses (Standard ~/git),
rendert sie im Browser und bietet eine Volltextsuche über SQLite FTS5. Meta-Dateien wie
AGENTS.md, TODO.md, ISSUES.md und HANDOFF.md sind standardmäßig ausgeblendet und lassen
sich in der Oberfläche einblenden. Es gibt keinerlei Schreib-, Lösch- oder Upload-Funktionen.

    python3 md_browser.py passwd --username admin         # Konfiguration + Passwort anlegen
    python3 md_browser.py serve --bind 127.0.0.1 --port 8101

Nur Standardbibliothek + Python-Markdown (import markdown).
"""

from __future__ import annotations

import argparse
import base64
import getpass
import hashlib
import hmac
import html
import json
import logging
import mimetypes
import os
import posixpath
import re
import secrets
import sqlite3
import stat
import sys
import threading
import time
import urllib.parse
from collections import defaultdict, deque
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

try:
    import markdown
except ImportError:  # pragma: no cover - klare Meldung beim Start
    markdown = None

DEFAULT_ROOT = Path.home() / "git"
DEFAULT_CONFIG = Path.home() / ".config" / "md-browser" / "config.json"
DEFAULT_CACHE = Path.home() / ".cache" / "md-browser"
DEFAULT_BIND = "127.0.0.1"
DEFAULT_PORT = 8101
SYNC_INTERVAL_SECONDS = 2.0
SEARCH_LIMIT = 100
SESSION_DAYS = 30
SCRYPT_N = 2 ** 14
SCRYPT_R = 8
SCRYPT_P = 1
MAX_JSON_BODY = 32 * 1024
SNIPPET_START = "\x01"
SNIPPET_END = "\x02"

# Standardmäßig ausgeblendete Meta-/Repo-Dateien (Vergleich klein geschrieben).
DEFAULT_META_NAMES = {
    "agents.md",
    "todo.md",
    "issues.md",
    "handoff.md",
    "license.md",
    "changelog.md",
    "contributing.md",
    "security.md",
    "code_of_conduct.md",
}

# Werden beim Einlesen nie betreten.
NOISE_DIRS = {
    "node_modules",
    "vendor",
    "coverage",
    "target",
    "__pycache__",
    "venv",
    ".venv",
    "dist",
    "build",
    "site-packages",
}

# Relative Dateilinks auf diese Typen werden im Viewer als Asset (Bild/PDF) ausgeliefert.
ASSET_EXTS = {
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".webp",
    ".avif",
    ".svg",
    ".bmp",
    ".ico",
    ".pdf",
}

# Text-/Konfigurationsdateien, die im Code-Viewer lesbar sind (Read-only, nie .env o. ä.).
VIEW_TEXT_EXTS = {
    ".yaml",
    ".yml",
    ".toml",
    ".ini",
    ".conf",
    ".cfg",
    ".service",
    ".sh",
    ".bash",
    ".zsh",
    ".py",
    ".js",
    ".mjs",
    ".cjs",
    ".jsx",
    ".ts",
    ".tsx",
    ".css",
    ".html",
    ".htm",
    ".xml",
    ".sql",
    ".lua",
    ".c",
    ".h",
    ".cpp",
    ".hpp",
    ".rs",
    ".go",
    ".java",
    ".php",
    ".rb",
    ".pl",
    ".txt",
    ".json",
    ".csv",
    ".example",
}
# Für den optionalen Schalter „Dateien“ im Baum: Konfig-/Infrastrukturdateien.
TREE_FILE_EXTS = {
    ".yaml",
    ".yml",
    ".toml",
    ".ini",
    ".conf",
    ".cfg",
    ".service",
    ".sh",
    ".bash",
    ".zsh",
    ".json",
    ".example",
}
VIEW_SPECIAL_NAMES = {"dockerfile", "containerfile", "makefile", "justfile", "procfile"}
VIEW_DOTFILES = {".env.example", ".dockerignore", ".gitignore", ".editorconfig"}
MAX_VIEW_FILE_BYTES = 1024 * 1024

LOGIN_CSS = """
:root { color-scheme: light dark; --bg:#f4f5f7; --panel:#ffffff; --text:#1f2328; --muted:#667085; --border:#dde1e6; --accent:#2563eb; --accent-text:#ffffff; --danger:#b42318; }
@media (prefers-color-scheme: dark) { :root { --bg:#14171c; --panel:#1b1f26; --text:#e6e9ef; --muted:#98a2b3; --border:#2c3440; --accent:#7aa2ff; --accent-text:#0c1220; --danger:#ff8a80; } }
* { box-sizing: border-box; }
html, body { margin:0; min-height:100%; }
body { font-family: ui-sans-serif, system-ui, -apple-system, "Segoe UI", Roboto, sans-serif; background:var(--bg); color:var(--text); display:flex; align-items:center; justify-content:center; min-height:100vh; padding:20px; }
.login-card { width:100%; max-width:380px; background:var(--panel); border:1px solid var(--border); border-radius:14px; padding:28px; box-shadow:0 10px 30px rgba(0,0,0,.08); }
.login-card h1 { margin:0 0 6px; font-size:1.45rem; }
.login-card p { margin:0 0 20px; color:var(--muted); font-size:.92rem; }
.login-card label { display:block; font-size:.88rem; color:var(--muted); margin-bottom:14px; }
.login-card input { width:100%; margin-top:6px; padding:10px 12px; border:1px solid var(--border); border-radius:8px; background:var(--bg); color:var(--text); font-size:1rem; }
.login-card input:focus { outline:2px solid var(--accent); outline-offset:1px; border-color:transparent; }
.login-card button { width:100%; padding:10px 12px; border:0; border-radius:8px; background:var(--accent); color:var(--accent-text); font-size:.98rem; font-weight:600; cursor:pointer; }
.login-card button:disabled { opacity:.6; cursor:wait; }
.msg { min-height:1.2em; margin-top:12px; color:var(--danger); font-size:.9rem; }
"""

FAVICON_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">
<rect width="64" height="64" rx="12" fill="#2563eb"/>
<path d="M20 10h18l10 10v30a4 4 0 0 1-4 4H20a4 4 0 0 1-4-4V14a4 4 0 0 1 4-4z" fill="#ffffff"/>
<path d="M38 10v10h10z" fill="#c7d6ea"/>
<rect x="23" y="31" width="18" height="4" rx="2" fill="#2563eb"/>
<rect x="23" y="39" width="14" height="4" rx="2" fill="#2563eb"/>
<rect x="23" y="47" width="10" height="4" rx="2" fill="#2563eb"/>
</svg>
"""

# 32x32-PNG im ICO-Container (gleiches Motiv wie FAVICON_SVG, für /favicon.ico).
FAVICON_ICO_B64 = (
    "AAABAAEAICAAAAEAIACKAAAAFgAAAIlQTkcNChoKAAAADUlIRFIAAAAgAAAAIAgGAAAAc3p69AAAAFFJ"
    "REFUeNpjYBgFBIBq8uv/lOABsZQix9DKcqIcQWvLCTpiZDuAXpbjdMSoA0YdMOqAUQeMOmDUAaMOGHAH"
    "jLaIBoUDBrxZPig6JoOiazaiAAC4ufSLXEbfXgAAAABJRU5ErkJggg=="
)

LOGIN_HTML = """<!doctype html>
<html lang="de">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Anmelden – Wissensbrowser</title>
<link rel="icon" type="image/svg+xml" href="/favicon.svg">
<link rel="icon" type="image/x-icon" href="/favicon.ico">
<style>__CSS__</style>
</head>
<body>
<form id="loginForm" class="login-card" autocomplete="on">
  <h1>Wissensbrowser</h1>
  <p>Passwortgeschützter Zugriff auf die Dokumente unter „__ROOT_LABEL__“.</p>
  <label>Benutzername<input id="username" name="username" autocomplete="username" required autofocus></label>
  <label>Passwort<input id="password" name="password" type="password" autocomplete="current-password" required></label>
  <button id="loginBtn" type="submit">Anmelden</button>
  <div id="loginMsg" class="msg" role="alert"></div>
</form>
<script>
(() => {
  'use strict';
  const form = document.getElementById('loginForm');
  const user = document.getElementById('username');
  const pass = document.getElementById('password');
  const msg = document.getElementById('loginMsg');
  const btn = document.getElementById('loginBtn');
  form.addEventListener('submit', async (ev) => {
    ev.preventDefault();
    msg.textContent = '';
    btn.disabled = true;
    try {
      const res = await fetch('/api/login', {
        method: 'POST',
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ username: user.value, password: pass.value })
      });
      let data = {};
      try { data = await res.json(); } catch (_) { /* keine JSON-Antwort */ }
      if (res.ok) { window.location.href = '/'; return; }
      msg.textContent = data.error || 'Anmeldung fehlgeschlagen.';
      pass.value = '';
      pass.focus();
    } catch (_) {
      msg.textContent = 'Verbindung zum Server fehlgeschlagen.';
    } finally {
      btn.disabled = false;
    }
  });
})();
</script>
</body>
</html>
"""

APP_CSS = """
:root {
  --bg:#f5f6f8; --panel:#ffffff; --panel-2:#f0f2f5; --text:#1f2328; --muted:#667085;
  --border:#e1e4e8; --accent:#2563eb; --accent-soft:#e8efff;
  --code-bg:#eef2f7; --code-border:#d3dce8; --code-inline-bg:#e6eef9;
  --code-inline-border:#c7d6ea; --code-accent:#6f9bc7; --code-text:#172033;
  --mark:#fff1a8; --shadow:0 6px 24px rgba(15,23,42,.08);
}
:root[data-theme="dark"] {
  --bg:#12151a; --panel:#1a1e25; --panel-2:#222832; --text:#e6e9ef; --muted:#98a2b3;
  --border:#2c3440; --accent:#7aa2ff; --accent-soft:#1f2b44;
  --code-bg:#0f1620; --code-border:#2b3849; --code-inline-bg:#253245;
  --code-inline-border:#3b4d66; --code-accent:#6f98cc; --code-text:#e8edf5;
  --mark:#5b4a00; --shadow:0 6px 24px rgba(0,0,0,.35);
}
* { box-sizing: border-box; }
html, body { margin:0; height:100%; }
body { font-family: ui-sans-serif, system-ui, -apple-system, "Segoe UI", Roboto, sans-serif; background:var(--bg); color:var(--text); overflow:hidden; }
button { font: inherit; color: inherit; }
.topbar { height:56px; display:flex; align-items:center; gap:12px; padding:0 14px; background:var(--panel); border-bottom:1px solid var(--border); position:relative; z-index:20; }
.brand { font-weight:700; text-decoration:none; color:var(--text); white-space:nowrap; font-size:1.02rem; }
.menu-btn { display:none; border:1px solid var(--border); background:var(--panel); border-radius:8px; padding:6px 9px; cursor:pointer; }
.searchbox { flex:1; display:flex; align-items:center; min-width:100px; max-width:660px; background:var(--bg); border:1px solid var(--border); border-radius:9px; padding:0 8px; }
.searchbox:focus-within { border-color:var(--accent); box-shadow:0 0 0 2px var(--accent-soft); }
.searchbox input { flex:1; border:0; background:transparent; color:var(--text); padding:8px 4px; font-size:.95rem; outline:none; min-width:0; }
.search-clear { border:0; background:transparent; color:var(--muted); cursor:pointer; font-size:1.1rem; padding:2px 5px; display:none; }
.search-clear.visible { display:block; }
.meta-toggle { display:flex; align-items:center; gap:6px; font-size:.86rem; color:var(--muted); white-space:nowrap; cursor:pointer; user-select:none; }
.meta-toggle input { accent-color:var(--accent); }
.icon-btn { border:1px solid var(--border); background:var(--panel); border-radius:8px; padding:6px 10px; cursor:pointer; white-space:nowrap; font-size:.86rem; }
.icon-btn:hover { background:var(--panel-2); }
.icon-btn:disabled { opacity:.6; cursor:wait; }
.actions-btn { display:none; }
.actions-panel { display:flex; align-items:center; gap:10px; }
.updated-info { color:var(--muted); font-size:.76rem; white-space:nowrap; }
.layout { display:flex; height:calc(100% - 56px); }
.sidebar { width:310px; flex:0 0 310px; background:var(--panel); border-right:1px solid var(--border); overflow-y:auto; padding:10px 8px 24px; }
.sidebar-head { display:flex; justify-content:space-between; align-items:center; padding:4px 8px 10px; color:var(--muted); font-size:.78rem; text-transform:uppercase; letter-spacing:.04em; }
.sidebar-head-actions { display:flex; align-items:center; gap:4px; }
.pane-toggle { border:0; background:transparent; color:var(--muted); cursor:pointer; border-radius:5px; padding:2px 5px; font-size:.95rem; line-height:1; }
.pane-toggle:hover { background:var(--panel-2); color:var(--text); }
.pane-reopen { display:none; flex:0 0 28px; width:28px; border:0; padding:12px 0; background:var(--panel); color:var(--muted); cursor:pointer; align-items:center; justify-content:center; font-size:.78rem; letter-spacing:.04em; writing-mode:vertical-rl; text-orientation:mixed; }
.pane-reopen:hover { background:var(--panel-2); color:var(--text); }
.sidebar-reopen { border-right:1px solid var(--border); }
.toc-reopen { border-left:1px solid var(--border); }
.tree { display:flex; flex-direction:column; gap:1px; }
.tnode { display:block; }
.trow { display:flex; align-items:center; gap:5px; width:100%; text-align:left; border:0; background:transparent; padding:5px 8px; border-radius:6px; cursor:pointer; font-size:.88rem; line-height:1.25; color:var(--text); text-decoration:none; }
.trow:hover { background:var(--panel-2); }
.trow.active { background:var(--accent-soft); color:var(--accent); font-weight:600; }
.tname { overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.tdir > .tname { font-weight:600; }
.caret { width:12px; flex:0 0 12px; color:var(--muted); font-size:.72rem; }
.ficon { width:12px; flex:0 0 12px; color:var(--muted); font-size:.72rem; }
.tfile.tcode .ficon { color: var(--accent); font-weight: 700; }
.badge { display:inline-block; font-size:.68rem; padding:1px 6px; border-radius:999px; border:1px solid var(--border); color:var(--muted); margin-left:6px; vertical-align:middle; }
.tchildren { display:block; }
.tchildren[hidden] { display:none; }
.main { flex:1; min-width:0; overflow-y:auto; }
.content { max-width:920px; margin:0 auto; padding:26px 34px 80px; line-height:1.65; font-size:.97rem; }
.content[hidden] { display:none; }
.docpath { font-size:.8rem; color:var(--muted); margin-bottom:14px; overflow-wrap:anywhere; }
.content h1, .content h2, .content h3, .content h4 { line-height:1.28; margin-top:1.5em; margin-bottom:.55em; scroll-margin-top:72px; }
.content h1 { margin-top:.2em; font-size:1.85rem; }
.content h2 { font-size:1.4rem; border-bottom:1px solid var(--border); padding-bottom:.25em; }
.content h3 { font-size:1.15rem; }
.content p { margin:.7em 0; }
.content a { color:var(--accent); text-decoration:none; }
.content a:hover { text-decoration:underline; }
.content ul, .content ol { padding-left:1.5em; }
.content li { margin:.2em 0; }
.content blockquote { margin:.8em 0; padding:.15em .85em; border-left:3px solid var(--border); color:var(--muted); font-size:.9em; }
.content code { background:var(--code-inline-bg); border:1px solid var(--code-inline-border); color:var(--code-text); padding:.1em .4em; border-radius:6px; font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size:.88em; }
.content pre { background:var(--code-bg); border:1px solid var(--code-border); border-left:3px solid var(--code-accent); color:var(--code-text); padding:14px 16px; border-radius:10px; overflow-x:auto; line-height:1.55; margin:1em 0; }
.content pre code { background:transparent; border:0; padding:0; font-size:.85rem; border-radius:0; color:var(--code-text); }
.content.file-mode { max-width:1180px; }
.file-head { display:flex; align-items:center; gap:10px; flex-wrap:wrap; margin:0 0 12px; }
.file-title { font-size:1.12rem; font-weight:650; overflow-wrap:anywhere; }
.file-meta { color:var(--muted); font-size:.82rem; }
.file-copy { margin-left:auto; }
.content .filepre { background:var(--code-bg); border:1px solid var(--code-border); border-left:3px solid var(--code-accent); border-radius:10px; padding:16px 18px; overflow:auto; line-height:1.55; margin:0; tab-size:4; }
.content .filepre code { background:transparent; border:0; padding:0; font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size:.85rem; white-space:pre; color:var(--code-text); }
.content th, .content td code { font-size:.84em; }
.content table { border-collapse:collapse; display:block; overflow-x:auto; max-width:100%; margin:1em 0; font-size:.9rem; }
.content th, .content td { border:1px solid var(--border); padding:7px 10px; vertical-align:top; }
.content th { background:var(--panel-2); text-align:left; }
.content img { max-width:100%; height:auto; border-radius:6px; cursor:zoom-in; }
.content a img { cursor:pointer; }
.content hr { border:0; border-top:1px solid var(--border); margin:1.8em 0; }
.content .toc { display:none; }
.search-view { max-width:920px; margin:0 auto; padding:24px 34px 80px; }
.search-view[hidden] { display:none; }
.search-head { color:var(--muted); font-size:.88rem; margin-bottom:14px; }
.result { display:block; text-decoration:none; color:var(--text); background:var(--panel); border:1px solid var(--border); border-radius:10px; padding:13px 15px; margin-bottom:10px; box-shadow:0 1px 2px rgba(15,23,42,.03); }
.result:hover { border-color:var(--accent); }
.result-title { font-weight:650; font-size:.96rem; }
.result-path { color:var(--muted); font-size:.78rem; margin-top:3px; overflow-wrap:anywhere; }
.result-snippet { color:var(--muted); font-size:.86rem; margin-top:7px; line-height:1.5; }
.result-snippet mark { background:var(--mark); color:var(--text); padding:0 2px; border-radius:3px; }
.empty { color:var(--muted); padding:30px 0; }
.toc-pane { width:240px; flex:0 0 240px; overflow-y:auto; padding:22px 18px 60px 4px; font-size:.84rem; }
.toc-pane[hidden] { display:none; }
.toc-head { display:flex; justify-content:space-between; align-items:center; gap:6px; margin-bottom:8px; }
.toc-title { color:var(--muted); font-size:.76rem; text-transform:uppercase; letter-spacing:.04em; }
.toc-pane ul { list-style:none; padding-left:0; margin:0; }
.toc-pane ul ul { padding-left:12px; border-left:1px solid var(--border); margin:2px 0 2px 2px; }
.toc-pane li { margin:4px 0; }
.toc-pane a { color:var(--muted); text-decoration:none; }
.toc-pane a:hover { color:var(--accent); }
.scrim { display:none; }
.lightbox { position:fixed; inset:0; z-index:100; display:flex; flex-direction:column; align-items:center; justify-content:center; gap:10px; padding:16px; background:rgba(10,12,16,.92); cursor:zoom-out; }
.lightbox[hidden] { display:none; }
.lightbox-img { max-width:calc(100vw - 32px); max-height:calc(100vh - 84px); width:auto; height:auto; object-fit:contain; border-radius:6px; background:var(--panel); box-shadow:0 12px 48px rgba(0,0,0,.55); }
.lightbox-caption { color:#e6e9ef; font-size:.88rem; line-height:1.4; max-width:min(90vw, 900px); text-align:center; overflow-wrap:anywhere; }
.lightbox-caption[hidden] { display:none; }
.lightbox-close { position:fixed; top:10px; right:10px; width:44px; height:44px; border:1px solid rgba(255,255,255,.4); border-radius:999px; background:rgba(20,24,31,.8); color:#fff; font-size:1.5rem; line-height:1; cursor:pointer; display:flex; align-items:center; justify-content:center; }
.lightbox-close:hover { background:rgba(44,52,64,.95); }
@media (min-width: 901px) {
  body.sidebar-collapsed .sidebar { display:none; }
  body.sidebar-collapsed .sidebar-reopen { display:flex; }
}
@media (min-width: 1061px) {
  body.toc-collapsed .toc-pane { display:none; }
  body.toc-available.toc-collapsed .toc-reopen { display:flex; }
}
@media (max-width: 1100px) {
  .actions-btn { display:inline-block; }
  .actions-panel { display:none; position:absolute; top:56px; right:8px; z-index:60; flex-direction:column; align-items:stretch; gap:8px; min-width:235px; max-width:calc(100vw - 16px); padding:12px; background:var(--panel); border:1px solid var(--border); border-radius:12px; box-shadow:var(--shadow); }
  .actions-panel.open { display:flex; }
  .actions-panel .meta-toggle { justify-content:flex-start; font-size:.93rem; color:var(--text); white-space:normal; padding:4px 2px; }
  .actions-panel .updated-info { padding:2px; font-size:.8rem; }
  .actions-panel .icon-btn { width:100%; text-align:left; padding:8px 10px; font-size:.93rem; }
}
@media (max-width: 1060px) { .toc-pane { display:none; } }
@media (max-width: 900px) {
  .menu-btn { display:inline-block; }
  .sidebar-head .pane-toggle { display:none; }
  .sidebar { position:fixed; top:56px; bottom:0; left:0; z-index:30; transform:translateX(-102%); transition:transform .18s ease; box-shadow:var(--shadow); }
  body.sidebar-open .sidebar { transform:translateX(0); }
  .scrim { display:block; position:fixed; inset:56px 0 0 0; background:rgba(0,0,0,.35); z-index:25; opacity:0; pointer-events:none; transition:opacity .18s ease; }
  body.sidebar-open .scrim { opacity:1; pointer-events:auto; }
  .content, .search-view { padding:14px 14px 60px; }
  .content h1 { font-size:1.5rem; margin-top:.15em; }
  .content h2 { font-size:1.25rem; }
  .content blockquote { margin:.55em 0; padding:.1em .7em; font-size:.82rem; }
  .docpath { font-size:.72rem; margin-bottom:8px; }
  .topbar { gap:7px; padding:0 8px; }
  .brand { font-size:.9rem; }
  .searchbox { min-width:70px; }
  .icon-btn { padding:6px 8px; }
}
"""

APP_HTML = """<!doctype html>
<html lang="de">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Wissensbrowser</title>
<link rel="icon" type="image/svg+xml" href="/favicon.svg">
<link rel="icon" type="image/x-icon" href="/favicon.ico">
<style>__CSS__</style>
</head>
<body>
<header class="topbar">
  <button id="menuBtn" class="menu-btn" type="button" aria-label="Navigation ein-/ausblenden">☰</button>
  <a class="brand" href="/" title="Startseite">Wissensbrowser</a>
  <div class="searchbox">
    <input id="searchInput" type="search" placeholder="Volltextsuche  ( / )" autocomplete="off" spellcheck="false" aria-label="Volltextsuche">
    <button id="searchClear" class="search-clear" type="button" title="Suche leeren" aria-label="Suche leeren">×</button>
  </div>
  <button id="actionsBtn" class="icon-btn actions-btn" type="button" aria-haspopup="true" aria-expanded="false" aria-controls="actionsPanel">Ansicht</button>
  <div id="actionsPanel" class="actions-panel">
    <label class="meta-toggle" title="AGENTS.md, TODO.md, ISSUES.md, HANDOFF.md usw. einblenden">
      <input id="metaToggle" type="checkbox"><span>Metadateien anzeigen</span>
    </label>
    <label class="meta-toggle" title="Weitere Dateien (Docker, Compose, YAML, Skripte usw.) im Baum anzeigen">
      <input id="fileToggle" type="checkbox"><span>Weitere Dateien anzeigen</span>
    </label>
    <span id="updatedInfo" class="updated-info" title="Zeitpunkt der letzten Aktualisierung in dieser Ansicht">Stand: –</span>
    <button id="refreshBtn" class="icon-btn" type="button" title="Dokumente und Index jetzt neu einlesen"><span aria-hidden="true">↻</span> Aktualisieren</button>
    <button id="themeBtn" class="icon-btn" type="button" title="Design wechseln" aria-label="Design wechseln">◐</button>
    <button id="logoutBtn" class="icon-btn" type="button" title="Abmelden">Abmelden</button>
  </div>
</header>
<div class="layout">
  <aside id="sidebar" class="sidebar" aria-label="Dokumentbaum">
    <div class="sidebar-head"><span>Dokumente</span><span class="sidebar-head-actions"><span id="docCount"></span><button id="sidebarCollapse" class="pane-toggle" type="button" title="Dokumentbaum einklappen" aria-label="Dokumentbaum einklappen" aria-controls="sidebar" aria-expanded="true">«</button></span></div>
    <nav id="tree" class="tree"></nav>
  </aside>
  <button id="sidebarReopen" class="pane-reopen sidebar-reopen" type="button" title="Dokumentbaum einblenden" aria-label="Dokumentbaum einblenden" aria-controls="sidebar" aria-expanded="false" hidden>Dokumente</button>
  <div id="scrim" class="scrim"></div>
  <main id="main" class="main">
    <article id="content" class="content"></article>
    <section id="searchView" class="search-view" hidden aria-live="polite"></section>
  </main>
  <aside id="tocPane" class="toc-pane" aria-label="Inhaltsverzeichnis" hidden>
    <div class="toc-head"><span class="toc-title">Inhalt</span><button id="tocCollapse" class="pane-toggle" type="button" title="Inhaltsverzeichnis einklappen" aria-label="Inhaltsverzeichnis einklappen" aria-controls="tocPane" aria-expanded="true">»</button></div>
    <nav id="toc" class="toc-list"></nav>
  </aside>
  <button id="tocReopen" class="pane-reopen toc-reopen" type="button" title="Inhaltsverzeichnis einblenden" aria-label="Inhaltsverzeichnis einblenden" aria-controls="tocPane" aria-expanded="false" hidden>Inhalt</button>
</div>
<div id="lightbox" class="lightbox" hidden role="dialog" aria-modal="true" aria-label="Bildansicht">
  <button id="lightboxClose" class="lightbox-close" type="button" title="Schließen (Esc)" aria-label="Bildansicht schließen">×</button>
  <img id="lightboxImg" class="lightbox-img" alt="">
  <div id="lightboxCaption" class="lightbox-caption" hidden></div>
</div>
<script>
(() => {
'use strict';

const $ = (id) => document.getElementById(id);
const els = {
  menuBtn: $('menuBtn'), brand: document.querySelector('.brand'),
  searchInput: $('searchInput'), searchClear: $('searchClear'),
  metaToggle: $('metaToggle'), fileToggle: $('fileToggle'), themeBtn: $('themeBtn'), logoutBtn: $('logoutBtn'),
  actionsBtn: $('actionsBtn'), actionsPanel: $('actionsPanel'),
  refreshBtn: $('refreshBtn'), updatedInfo: $('updatedInfo'),
  docCount: $('docCount'), tree: $('tree'), main: $('main'),
  sidebar: $('sidebar'), content: $('content'), searchView: $('searchView'), toc: $('toc'),
  tocPane: $('tocPane'), sidebarCollapse: $('sidebarCollapse'), sidebarReopen: $('sidebarReopen'),
  tocCollapse: $('tocCollapse'), tocReopen: $('tocReopen'),
  scrim: $('scrim'), lightbox: $('lightbox'), lightboxImg: $('lightboxImg'),
  lightboxCaption: $('lightboxCaption'), lightboxClose: $('lightboxClose')
};

const state = {
  docs: [],
  otherFiles: [],
  expanded: new Set(),
  currentDoc: null,
  currentFile: null,
  hasView: false,
  activeSearch: '',
  searchTimer: null,
  searchSeq: 0,
  docSeq: 0,
  meta: localStorage.getItem('mdb_meta') === '1',
  showFiles: localStorage.getItem('mdb_files') === '1',
  theme: localStorage.getItem('mdb_theme') || ((window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches) ? 'dark' : 'light'),
  defaultDoc: null,
  rootLabel: '',
  sidebarCollapsed: localStorage.getItem('mdb_sidebar_collapsed') === '1',
  tocCollapsed: localStorage.getItem('mdb_toc_collapsed') === '1',
  lastUpdated: Date.now(),
  refreshing: false
};

function applyTheme(theme) {
  state.theme = theme;
  document.documentElement.dataset.theme = theme;
  localStorage.setItem('mdb_theme', theme);
  els.themeBtn.title = theme === 'dark' ? 'Helles Design' : 'Dunkles Design';
}
applyTheme(state.theme);

function applyPaneState() {
  document.body.classList.toggle('sidebar-collapsed', state.sidebarCollapsed);
  document.body.classList.toggle('toc-collapsed', state.tocCollapsed);
  if (els.sidebarCollapse) els.sidebarCollapse.setAttribute('aria-expanded', state.sidebarCollapsed ? 'false' : 'true');
  if (els.sidebarReopen) {
    els.sidebarReopen.hidden = !state.sidebarCollapsed;
    els.sidebarReopen.setAttribute('aria-expanded', state.sidebarCollapsed ? 'false' : 'true');
  }
  if (els.tocCollapse) els.tocCollapse.setAttribute('aria-expanded', state.tocCollapsed ? 'false' : 'true');
  if (els.tocReopen) {
    const showTocReopen = state.tocCollapsed && document.body.classList.contains('toc-available');
    els.tocReopen.hidden = !showTocReopen;
    els.tocReopen.setAttribute('aria-expanded', showTocReopen ? 'false' : 'true');
  }
}

function setToc(html) {
  els.toc.innerHTML = html || '';
  const hasContent = !!(html && html.trim());
  els.tocPane.hidden = !hasContent;
  document.body.classList.toggle('toc-available', hasContent);
  applyPaneState();
}
applyPaneState();

async function api(url, opts) {
  const options = Object.assign({ credentials: 'same-origin' }, opts || {});
  const headers = Object.assign({ 'Accept': 'application/json' }, options.headers || {});
  options.headers = headers;
  const res = await fetch(url, options);
  if (res.status === 401) {
    window.location.href = '/login';
    throw new Error('Nicht angemeldet');
  }
  let data = null;
  const ct = res.headers.get('content-type') || '';
  if (ct.includes('application/json')) data = await res.json();
  if (!res.ok) {
    const err = new Error((data && data.error) || ('Fehler ' + res.status));
    err.status = res.status;
    throw err;
  }
  return data;
}

function sortedChildren(node) {
  const arr = Array.from(node.children.values());
  arr.sort((a, b) => {
    if (a.type !== b.type) return a.type === 'dir' ? -1 : 1;
    return a.name.localeCompare(b.name, 'de', { numeric: true, sensitivity: 'base' });
  });
  return arr;
}

function buildTree(docs, files) {
  const root = { name: '', path: '', type: 'dir', children: new Map() };
  const addLeaf = (item, leafKind) => {
    const parts = item.path.split('/');
    let node = root;
    let acc = '';
    for (let i = 0; i < parts.length; i++) {
      const part = parts[i];
      acc = acc ? acc + '/' + part : part;
      const isFile = i === parts.length - 1;
      if (!node.children.has(part)) {
        if (isFile) {
          node.children.set(part, { name: part, path: acc, type: 'file', leafKind, item });
        } else {
          node.children.set(part, { name: part, path: acc, type: 'dir', children: new Map() });
        }
      }
      node = node.children.get(part);
    }
  };
  for (const doc of docs) addLeaf(doc, 'doc');
  for (const file of files) addLeaf(file, 'file');
  return root;
}

function renderNode(node, depth) {
  if (node.type === 'dir') {
    const wrap = document.createElement('div');
    wrap.className = 'tnode';
    const row = document.createElement('button');
    row.type = 'button';
    row.className = 'trow tdir';
    row.style.paddingLeft = (8 + depth * 14) + 'px';
    const caret = document.createElement('span');
    caret.className = 'caret';
    caret.textContent = state.expanded.has(node.path) ? '▾' : '▸';
    const name = document.createElement('span');
    name.className = 'tname';
    name.textContent = node.name;
    name.title = node.path;
    row.append(caret, name);
    const kids = document.createElement('div');
    kids.className = 'tchildren';
    kids.hidden = !state.expanded.has(node.path);
    for (const child of sortedChildren(node)) kids.appendChild(renderNode(child, depth + 1));
    row.addEventListener('click', () => {
      if (state.expanded.has(node.path)) state.expanded.delete(node.path);
      else state.expanded.add(node.path);
      caret.textContent = state.expanded.has(node.path) ? '▾' : '▸';
      kids.hidden = !state.expanded.has(node.path);
    });
    wrap.append(row, kids);
    return wrap;
  }
  const isDoc = node.leafKind === 'doc';
  const activePath = isDoc ? state.currentDoc : state.currentFile;
  const link = document.createElement('a');
  link.className = 'trow tfile' + (isDoc ? '' : ' tcode') + (activePath === node.path ? ' active' : '');
  link.href = (isDoc ? '/?doc=' : '/?file=') + encodeURIComponent(node.path);
  link.style.paddingLeft = (8 + depth * 14 + 14) + 'px';
  link.dataset.path = node.path;
  link.dataset.kind = node.leafKind;
  link.title = node.path;
  const icon = document.createElement('span');
  icon.className = 'ficon';
  icon.textContent = isDoc ? '▤' : '≡';
  const label = document.createElement('span');
  label.className = 'tname';
  label.textContent = isDoc ? node.name.replace(/\\.md$/i, '') : node.name;
  link.append(icon, label);
  if (isDoc && node.item.is_meta) {
    const badge = document.createElement('span');
    badge.className = 'badge';
    badge.textContent = 'Meta';
    link.appendChild(badge);
  }
  link.addEventListener('click', (ev) => {
    if (ev.button !== 0 || ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey) return;
    ev.preventDefault();
    closeSidebarMobile();
    if (isDoc) loadDoc(node.path);
    else loadFile(node.path);
  });
  return link;
}

function renderTree() {
  els.tree.textContent = '';
  if (!state.docs.length && !state.otherFiles.length) {
    const empty = document.createElement('div');
    empty.className = 'empty';
    empty.textContent = 'Keine Dokumente gefunden.';
    els.tree.appendChild(empty);
    return;
  }
  const root = buildTree(state.docs, state.otherFiles);
  const frag = document.createDocumentFragment();
  for (const child of sortedChildren(root)) frag.appendChild(renderNode(child, 0));
  els.tree.appendChild(frag);
  els.docCount.textContent = state.docs.length + (state.showFiles ? ' + ' + state.otherFiles.length + ' Dateien' : '');
}

function updateActiveTree() {
  for (const btn of els.tree.querySelectorAll('.tfile')) {
    const active = btn.dataset.kind === 'doc' ? state.currentDoc : state.currentFile;
    btn.classList.toggle('active', btn.dataset.path === active);
  }
}

function expandAncestors(path) {
  const parts = path.split('/');
  let acc = '';
  for (let i = 0; i < parts.length - 1; i++) {
    acc = acc ? acc + '/' + parts[i] : parts[i];
    state.expanded.add(acc);
  }
}

async function loadFiles() {
  if (!state.showFiles) {
    state.otherFiles = [];
    return;
  }
  const data = await api('/api/files');
  state.otherFiles = data.files || [];
}

async function loadDocs() {
  const data = await api('/api/docs?meta=' + (state.meta ? '1' : '0'));
  state.docs = data.docs || [];
  if (typeof data.root_label === 'string' && data.root_label) {
    state.rootLabel = data.root_label;
  }
  if (typeof data.default_doc === 'string' && data.default_doc) {
    state.defaultDoc = data.default_doc;
  } else if (state.docs.some((d) => d.path === 'INDEX.md')) {
    state.defaultDoc = 'INDEX.md';
  } else {
    state.defaultDoc = null;
  }
  await loadFiles();
  renderTree();
}

function setUrl(url) {
  try { history.replaceState(null, '', url); } catch (_) { /* egal */ }
}

function setDocUrl(path, replace) {
  const url = '/?doc=' + encodeURIComponent(path);
  try {
    if (replace) history.replaceState({ doc: path }, '', url);
    else history.pushState({ doc: path }, '', url);
  } catch (_) { /* egal */ }
}

function setFileUrl(path, replace) {
  const url = '/?file=' + encodeURIComponent(path);
  try {
    if (replace) history.replaceState({ file: path }, '', url);
    else history.pushState({ file: path }, '', url);
  } catch (_) { /* egal */ }
}

function openLightbox(img) {
  const src = img.currentSrc || img.src;
  if (!src) return;
  els.lightboxImg.src = src;
  els.lightboxImg.alt = img.alt || '';
  const caption = (img.alt || '').trim();
  els.lightboxCaption.textContent = caption;
  els.lightboxCaption.hidden = !caption;
  els.lightbox.hidden = false;
  els.lightboxClose.focus();
}

function closeLightbox() {
  if (!els.lightbox || els.lightbox.hidden) return;
  els.lightbox.hidden = true;
  els.lightboxImg.removeAttribute('src');
  els.lightboxImg.alt = '';
  els.lightboxCaption.textContent = '';
  els.lightboxCaption.hidden = true;
}

function renderDoc(data) {
  closeLightbox();
  state.currentDoc = data.path;
  state.currentFile = null;
  state.hasView = true;
  document.title = (data.title || 'Dokument') + ' – Wissensbrowser';
  els.content.classList.remove('file-mode');
  const pathLine = document.createElement('div');
  pathLine.className = 'docpath';
  pathLine.textContent = data.path + (data.is_meta ? '  ·  Metadatei' : '');
  els.content.innerHTML = '';
  els.content.appendChild(pathLine);
  const body = document.createElement('div');
  body.innerHTML = data.html;
  els.content.appendChild(body);
  els.content.hidden = false;
  els.searchView.hidden = true;
  setToc(data.toc || '');
  els.main.scrollTop = 0;
}

async function loadDoc(path, opts) {
  opts = opts || {};
  const seq = ++state.docSeq;
  try {
    const data = await api('/api/doc?path=' + encodeURIComponent(path));
    if (seq !== state.docSeq) return;
    state.activeSearch = '';
    els.searchInput.value = '';
    updateSearchClear();
    if (opts.expand !== false) expandAncestors(data.path);
    state.currentDoc = data.path;
    state.currentFile = null;
    renderTree();
    updateActiveTree();
    renderDoc(data);
    if (opts.replace) setDocUrl(data.path, true);
    else if (opts.push !== false) setDocUrl(data.path, false);
  } catch (err) {
    if (seq !== state.docSeq) return;
    els.content.classList.remove('file-mode');
    els.content.hidden = false;
    els.searchView.hidden = true;
    setToc('');
    els.content.textContent = 'Fehler: ' + err.message;
  }
}

function formatBytes(n) {
  if (n < 1024) return n + ' B';
  if (n < 1024 * 1024) return (n / 1024).toFixed(1).replace('.', ',') + ' KB';
  return (n / (1024 * 1024)).toFixed(1).replace('.', ',') + ' MB';
}

function renderFile(data) {
  closeLightbox();
  state.currentFile = data.path;
  state.currentDoc = null;
  state.hasView = true;
  document.title = (data.name || data.path.split('/').pop() || 'Datei') + ' – Wissensbrowser';
  els.content.innerHTML = '';
  els.content.classList.add('file-mode');
  const pathLine = document.createElement('div');
  pathLine.className = 'docpath';
  pathLine.textContent = data.path + '  ·  Datei';
  const head = document.createElement('div');
  head.className = 'file-head';
  const title = document.createElement('div');
  title.className = 'file-title';
  title.textContent = data.name || data.path.split('/').pop() || 'Datei';
  const meta = document.createElement('div');
  meta.className = 'file-meta';
  const lines = data.content ? data.content.split('\\n').length : 0;
  meta.textContent = lines + (lines === 1 ? ' Zeile' : ' Zeilen') + ' · ' + formatBytes(data.size || 0);
  const copy = document.createElement('button');
  copy.type = 'button';
  copy.className = 'icon-btn file-copy';
  copy.textContent = 'Kopieren';
  copy.addEventListener('click', async () => {
    try {
      await navigator.clipboard.writeText(data.content || '');
      copy.textContent = 'Kopiert';
    } catch (_) {
      copy.textContent = 'Nicht möglich';
    }
    setTimeout(() => { copy.textContent = 'Kopieren'; }, 1600);
  });
  head.append(title, meta, copy);
  const pre = document.createElement('pre');
  pre.className = 'filepre';
  const code = document.createElement('code');
  code.textContent = data.content || '';
  pre.appendChild(code);
  els.content.append(pathLine, head, pre);
  els.content.hidden = false;
  els.searchView.hidden = true;
  setToc('');
  els.main.scrollTop = 0;
}

async function loadFile(path, opts) {
  opts = opts || {};
  const seq = ++state.docSeq;
  try {
    const data = await api('/api/file?path=' + encodeURIComponent(path));
    if (seq !== state.docSeq) return;
    state.activeSearch = '';
    els.searchInput.value = '';
    updateSearchClear();
    if (opts.expand !== false) expandAncestors(data.path);
    state.currentFile = data.path;
    state.currentDoc = null;
    renderTree();
    updateActiveTree();
    renderFile(data);
    if (opts.replace) setFileUrl(data.path, true);
    else if (opts.push !== false) setFileUrl(data.path, false);
  } catch (err) {
    if (seq !== state.docSeq) return;
    els.content.classList.remove('file-mode');
    els.content.hidden = false;
    els.searchView.hidden = true;
    setToc('');
    els.content.textContent = 'Fehler: ' + err.message;
  }
}

function updateSearchClear() {
  els.searchClear.classList.toggle('visible', els.searchInput.value.length > 0);
}

function formatClock(ts) {
  try {
    return new Date(ts).toLocaleTimeString('de-DE', { hour: '2-digit', minute: '2-digit' });
  } catch (_) {
    return '';
  }
}

function setUpdatedInfo(ts) {
  state.lastUpdated = ts || Date.now();
  if (els.updatedInfo) els.updatedInfo.textContent = 'Stand: ' + formatClock(state.lastUpdated);
}

function closeActions() {
  els.actionsPanel.classList.remove('open');
  els.actionsBtn.setAttribute('aria-expanded', 'false');
}

async function refreshAll(manual) {
  if (state.refreshing) return;
  state.refreshing = true;
  if (manual) {
    els.refreshBtn.disabled = true;
  }
  let viewKey = null;
  let mainScroll = 0;
  let sideScroll = 0;
  try {
    viewKey = (state.activeSearch || '') + '|' + (state.currentDoc || '') + '|' + (state.currentFile || '');
    mainScroll = els.main.scrollTop;
    sideScroll = els.sidebar ? els.sidebar.scrollTop : 0;
    const res = await api('/api/refresh', { method: 'POST' });
    await loadDocs();
    if (els.searchInput.value.trim()) {
      await runSearch(els.searchInput.value);
    } else if (state.currentDoc) {
      await loadDoc(state.currentDoc, { push: false, expand: false });
    } else if (state.currentFile) {
      await loadFile(state.currentFile, { push: false, expand: false });
    } else if (state.defaultDoc) {
      await loadDoc(state.defaultDoc, { push: false, expand: false });
    }
    setUpdatedInfo(res && res.updated_at ? res.updated_at * 1000 : Date.now());
  } catch (err) {
    console.error(err);
    if (manual) els.updatedInfo.textContent = 'Aktualisierung fehlgeschlagen';
  } finally {
    const newViewKey = (state.activeSearch || '') + '|' + (state.currentDoc || '') + '|' + (state.currentFile || '');
    if (viewKey !== null && newViewKey === viewKey) {
      els.main.scrollTop = mainScroll;
      if (els.sidebar) els.sidebar.scrollTop = sideScroll;
    }
    state.refreshing = false;
    if (manual) els.refreshBtn.disabled = false;
  }
}

function renderWelcome() {
  state.currentDoc = null;
  state.currentFile = null;
  state.hasView = false;
  els.content.classList.remove('file-mode');
  setToc('');
  els.searchView.hidden = true;
  els.content.hidden = false;
  els.content.textContent = '';
  const h = document.createElement('h1');
  h.textContent = 'Wissensbrowser';
  const p = document.createElement('p');
  p.textContent = 'Durchsuche die Markdown-Dokumente unter „' + (state.rootLabel || 'diesem Ordner') + '“ über das Suchfeld oben oder wähle links ein Dokument oder eine Datei aus.';
  els.content.append(h, p);
  renderTree();
  updateActiveTree();
}

function renderSearchResults(data) {
  els.searchView.textContent = '';
  const head = document.createElement('div');
  head.className = 'search-head';
  const count = data.results.length;
  head.textContent = count + (count === 1 ? ' Treffer' : ' Treffer') + ' für „' + data.query + '“';
  els.searchView.appendChild(head);
  if (!count) {
    const empty = document.createElement('div');
    empty.className = 'empty';
    empty.textContent = 'Keine passenden Dokumente gefunden.';
    els.searchView.appendChild(empty);
    return;
  }
  for (const r of data.results) {
    const item = document.createElement('a');
    item.className = 'result';
    item.href = '/?doc=' + encodeURIComponent(r.path);
    const title = document.createElement('div');
    title.className = 'result-title';
    title.textContent = r.title || r.path;
    if (r.is_meta) {
      const badge = document.createElement('span');
      badge.className = 'badge';
      badge.textContent = 'Meta';
      title.appendChild(badge);
    }
    const pathLine = document.createElement('div');
    pathLine.className = 'result-path';
    pathLine.textContent = r.path;
    item.append(title, pathLine);
    if (r.snippet_html) {
      const snip = document.createElement('div');
      snip.className = 'result-snippet';
      snip.innerHTML = r.snippet_html;
      item.appendChild(snip);
    }
    item.addEventListener('click', (ev) => {
      ev.preventDefault();
      closeSidebarMobile();
      loadDoc(r.path);
    });
    els.searchView.appendChild(item);
  }
}

async function runSearch(query) {
  closeLightbox();
  const q = query.trim();
  if (!q) { exitSearch(); return; }
  state.activeSearch = q;
  const seq = ++state.searchSeq;
  els.searchView.hidden = false;
  els.content.hidden = true;
  setToc('');
  els.searchView.textContent = 'Suche …';
  document.title = 'Suche: ' + q + ' – Wissensbrowser';
  setUrl('/?q=' + encodeURIComponent(q));
  try {
    const data = await api('/api/search?q=' + encodeURIComponent(q) + '&meta=' + (state.meta ? '1' : '0'));
    if (seq !== state.searchSeq) return;
    renderSearchResults(data);
  } catch (err) {
    if (seq !== state.searchSeq) return;
    els.searchView.textContent = 'Fehler: ' + err.message;
  }
}

function exitSearch() {
  state.searchSeq++;
  state.activeSearch = '';
  els.searchInput.value = '';
  updateSearchClear();
  if (state.hasView && state.currentDoc) {
    els.searchView.hidden = true;
    els.content.hidden = false;
    document.title = (state.currentDoc.split('/').pop() || 'Dokument') + ' – Wissensbrowser';
    api('/api/doc?path=' + encodeURIComponent(state.currentDoc)).then((data) => {
      if (!state.activeSearch && state.currentDoc === data.path) renderDoc(data);
    }).catch(() => {});
    setUrl('/?doc=' + encodeURIComponent(state.currentDoc));
  } else if (state.hasView && state.currentFile) {
    els.searchView.hidden = true;
    els.content.hidden = false;
    document.title = (state.currentFile.split('/').pop() || 'Datei') + ' – Wissensbrowser';
    const current = state.currentFile;
    api('/api/file?path=' + encodeURIComponent(current)).then((data) => {
      if (!state.activeSearch && state.currentFile === data.path) renderFile(data);
    }).catch(() => {});
    setUrl('/?file=' + encodeURIComponent(current));
  } else if (state.defaultDoc) {
    loadDoc(state.defaultDoc, { push: false, expand: false });
  } else {
    els.searchView.hidden = true;
    els.content.hidden = false;
    renderWelcome();
    setUrl('/');
  }
}

function closeSidebarMobile() {
  document.body.classList.remove('sidebar-open');
}

function bindEvents() {
  els.sidebarCollapse.addEventListener('click', () => {
    state.sidebarCollapsed = true;
    localStorage.setItem('mdb_sidebar_collapsed', '1');
    applyPaneState();
  });
  els.sidebarReopen.addEventListener('click', () => {
    state.sidebarCollapsed = false;
    localStorage.setItem('mdb_sidebar_collapsed', '0');
    applyPaneState();
  });
  els.tocCollapse.addEventListener('click', () => {
    state.tocCollapsed = true;
    localStorage.setItem('mdb_toc_collapsed', '1');
    applyPaneState();
  });
  els.tocReopen.addEventListener('click', () => {
    state.tocCollapsed = false;
    localStorage.setItem('mdb_toc_collapsed', '0');
    applyPaneState();
  });
  els.metaToggle.checked = state.meta;
  els.metaToggle.addEventListener('change', async () => {
    state.meta = els.metaToggle.checked;
    localStorage.setItem('mdb_meta', state.meta ? '1' : '0');
    try { await loadDocs(); } catch (err) { console.error(err); }
    if (els.searchInput.value.trim()) runSearch(els.searchInput.value);
  });
  els.fileToggle.checked = state.showFiles;
  els.fileToggle.addEventListener('change', async () => {
    state.showFiles = els.fileToggle.checked;
    localStorage.setItem('mdb_files', state.showFiles ? '1' : '0');
    try { await loadDocs(); } catch (err) { console.error(err); }
    if (els.searchInput.value.trim()) runSearch(els.searchInput.value);
  });

  els.themeBtn.addEventListener('click', () => applyTheme(state.theme === 'dark' ? 'light' : 'dark'));
  els.actionsBtn.addEventListener('click', (ev) => {
    ev.stopPropagation();
    const open = els.actionsPanel.classList.toggle('open');
    els.actionsBtn.setAttribute('aria-expanded', open ? 'true' : 'false');
    if (open) closeSidebarMobile();
  });
  els.refreshBtn.addEventListener('click', () => {
    closeActions();
    refreshAll(true);
  });
  document.addEventListener('click', (ev) => {
    if (!els.actionsPanel.classList.contains('open')) return;
    if (els.actionsPanel.contains(ev.target) || els.actionsBtn.contains(ev.target)) return;
    closeActions();
  });
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible' && Date.now() - state.lastUpdated > 30000) {
      refreshAll(false);
    }
  });

  els.logoutBtn.addEventListener('click', async () => {
    try {
      await fetch('/api/logout', { method: 'POST', credentials: 'same-origin' });
    } catch (_) { /* egal */ }
    window.location.href = '/login';
  });

  els.searchInput.addEventListener('input', () => {
    updateSearchClear();
    clearTimeout(state.searchTimer);
    const value = els.searchInput.value;
    if (!value.trim()) { exitSearch(); return; }
    state.searchTimer = setTimeout(() => runSearch(value), 220);
  });
  els.searchInput.addEventListener('keydown', (ev) => {
    if (ev.key === 'Enter') {
      clearTimeout(state.searchTimer);
      runSearch(els.searchInput.value);
    } else if (ev.key === 'Escape') {
      clearTimeout(state.searchTimer);
      els.searchInput.value = '';
      exitSearch();
      els.searchInput.blur();
    }
  });
  els.searchClear.addEventListener('click', () => {
    els.searchInput.value = '';
    updateSearchClear();
    exitSearch();
    els.searchInput.focus();
  });

  document.addEventListener('keydown', (ev) => {
    if (ev.key === 'Escape') {
      closeActions();
      closeLightbox();
    }
    if (ev.key === '/' && !ev.ctrlKey && !ev.metaKey && !ev.altKey) {
      const el = document.activeElement;
      const tag = el ? el.tagName : '';
      if (tag !== 'INPUT' && tag !== 'TEXTAREA' && tag !== 'SELECT' && !(el && el.isContentEditable)) {
        ev.preventDefault();
        closeActions();
        els.searchInput.focus();
      }
    }
  });

  els.toc.addEventListener('click', (ev) => {
    const a = ev.target && ev.target.closest ? ev.target.closest('a[href^="#"]') : null;
    if (!a) return;
    const href = a.getAttribute('href') || '';
    let id = href.slice(1);
    try { id = decodeURIComponent(id); } catch (_) { /* egal */ }
    const target = document.getElementById(id);
    if (!target) return;
    ev.preventDefault();
    target.scrollIntoView({ behavior: 'smooth', block: 'start' });
    try { history.replaceState(history.state, '', '#' + encodeURIComponent(id)); } catch (_) { /* egal */ }
  });

  els.content.addEventListener('click', (ev) => {
    const target = ev.target;
    const img = target && target.closest ? target.closest('img') : null;
    if (img && els.content.contains(img) && !img.closest('a')) {
      ev.preventDefault();
      openLightbox(img);
      return;
    }
    const a = target && target.closest ? target.closest('a') : null;
    if (!a) return;
    const href = a.getAttribute('href') || '';
    if (href.startsWith('/?doc=') || href.startsWith('/?file=')) {
      ev.preventDefault();
      const url = new URL(href, window.location.origin);
      const doc = url.searchParams.get('doc');
      const file = url.searchParams.get('file');
      const after = () => {
        if (!url.hash) return;
        const id = decodeURIComponent(url.hash.slice(1));
        const el = document.getElementById(id);
        if (el) el.scrollIntoView();
      };
      if (doc) loadDoc(doc).then(after);
      else if (file) loadFile(file).then(after);
    }
  });

  els.menuBtn.addEventListener('click', () => {
    closeActions();
    document.body.classList.toggle('sidebar-open');
  });
  els.scrim.addEventListener('click', closeSidebarMobile);
  els.lightbox.addEventListener('click', closeLightbox);
  els.lightboxClose.addEventListener('click', closeLightbox);

  window.addEventListener('popstate', () => {
    const params = new URLSearchParams(window.location.search);
    const doc = params.get('doc');
    const file = params.get('file');
    const q = params.get('q');
    if (q) {
      els.searchInput.value = q;
      updateSearchClear();
      runSearch(q);
    } else if (doc) {
      if (doc === state.currentDoc && !state.activeSearch && els.searchView.hidden) return;
      els.searchInput.value = '';
      updateSearchClear();
      loadDoc(doc, { push: false });
    } else if (file) {
      if (file === state.currentFile && !state.activeSearch && els.searchView.hidden) return;
      els.searchInput.value = '';
      updateSearchClear();
      loadFile(file, { push: false });
    } else if (state.defaultDoc) {
      if (state.currentDoc === state.defaultDoc && !state.activeSearch && els.searchView.hidden) return;
      loadDoc(state.defaultDoc, { push: false, expand: false });
    }
  });
}

async function init() {
  bindEvents();
  try {
    await loadDocs();
  } catch (err) {
    els.content.textContent = 'Fehler beim Laden: ' + err.message;
    return;
  }
  setUpdatedInfo(Date.now());
  const params = new URLSearchParams(window.location.search);
  const q = params.get('q');
  const doc = params.get('doc');
  const file = params.get('file');
  if (q) {
    els.searchInput.value = q;
    updateSearchClear();
    await runSearch(q);
  } else if (doc) {
    await loadDoc(doc, { push: false });
  } else if (file) {
    await loadFile(file, { push: false });
  } else if (state.defaultDoc) {
    await loadDoc(state.defaultDoc, { push: false, expand: false });
  } else {
    renderWelcome();
  }
}

init();
})();
</script>
</body>
</html>
"""


# ---------------------------------------------------------------------------
# Passwort / Konfiguration
# ---------------------------------------------------------------------------

def hash_password(password: str) -> str:
    if len(password) < 10:
        raise ValueError("Passwort muss mindestens 10 Zeichen lang sein.")
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=SCRYPT_N,
        r=SCRYPT_R,
        p=SCRYPT_P,
        dklen=32,
    )
    return "scrypt${}${}${}${}${}".format(
        SCRYPT_N,
        SCRYPT_R,
        SCRYPT_P,
        base64.b64encode(salt).decode("ascii"),
        base64.b64encode(dk).decode("ascii"),
    )


def verify_password(stored: str, password: str) -> bool:
    try:
        algo, n, r, p, salt_b64, hash_b64 = stored.split("$")
        if algo != "scrypt":
            return False
        salt = base64.b64decode(salt_b64)
        expected = base64.b64decode(hash_b64)
        actual = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=int(n),
            r=int(r),
            p=int(p),
            dklen=len(expected),
        )
        return hmac.compare_digest(actual, expected)
    except (ValueError, TypeError):
        return False


def load_config(path: Path) -> dict:
    if not path.is_file():
        raise SystemExit(
            f"Konfiguration fehlt: {path}\n"
            f"Bitte zuerst anlegen: python3 {Path(__file__).resolve()} passwd --username <name>"
        )
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SystemExit(f"Konfiguration {path} ist nicht lesbar: {exc}")
    for key in ("username", "password_hash", "secret"):
        if not isinstance(data.get(key), str) or not data[key]:
            raise SystemExit(f"Konfiguration {path}: Feld '{key}' fehlt oder ist leer.")
    try:
        if path.stat().st_mode & 0o077:
            logging.warning("Konfiguration %s ist für andere Benutzer lesbar; bitte chmod 600.", path)
    except OSError:
        pass
    return data


def write_config(path: Path, data: dict) -> None:
    path = path.expanduser()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def cmd_passwd(args: argparse.Namespace) -> int:
    config_path = Path(args.config).expanduser()
    existing = {}
    if config_path.is_file():
        try:
            existing = json.loads(config_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            existing = {}
    username = args.username or existing.get("username") or "admin"
    if getattr(args, "password_stdin", False):
        line = sys.stdin.readline()
        pw1 = line.rstrip("\r\n")
        pw2 = pw1
        if not pw1:
            print("Kein Passwort auf der Standardeingabe erhalten.", file=sys.stderr)
            return 1
    else:
        try:
            pw1 = getpass.getpass("Neues Passwort: ")
            pw2 = getpass.getpass("Passwort wiederholen: ")
        except (EOFError, KeyboardInterrupt):
            print("\nAbgebrochen.", file=sys.stderr)
            return 1
    if pw1 != pw2:
        print("Die Passwörter stimmen nicht überein.", file=sys.stderr)
        return 1
    try:
        password_hash = hash_password(pw1)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    data = dict(existing)
    data["username"] = username
    data["password_hash"] = password_hash
    data.setdefault("secret", secrets.token_urlsafe(48))
    write_config(config_path, data)
    print(f"Konfiguration gespeichert: {config_path} (Benutzer: {username})")
    print("Hinweis: Einen laufenden Dienst neu starten, damit die Änderung wirkt.")
    return 0


# ---------------------------------------------------------------------------
# Text-/Markdown-Hilfsfunktionen
# ---------------------------------------------------------------------------

FRONTMATTER_RE = re.compile(r"\A---\s*\n.*?\n---\s*\n", re.DOTALL)


def split_frontmatter(text: str) -> tuple[str, str]:
    if text.startswith("---"):
        match = FRONTMATTER_RE.match(text)
        if match and len(match.group(0)) < 4000:
            return text[match.end():], match.group(0)
    return text, ""


def strip_inline_markdown(value: str) -> str:
    value = re.sub(r"!\[([^\]]*)\]\([^)]*\)", r"\1", value)
    value = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", value)
    value = re.sub(r"<[^>]+>", "", value)
    value = re.sub(r"[`*_~]", "", value)
    return html.unescape(value).strip()


def extract_title(body: str, rel_path: str) -> str:
    for line in body.splitlines():
        if line.startswith("# "):
            title = strip_inline_markdown(line[2:].strip()).rstrip("#").strip()
            if title:
                return title
            break
    stem = Path(rel_path).stem
    if stem.lower() in ("readme", "index"):
        parent = Path(rel_path).parent.name
        if parent and parent != ".":
            return f"{parent} – {stem}"
    return stem


def extract_headings(body: str) -> list[str]:
    headings = []
    in_fence = False
    for line in body.splitlines():
        if line.lstrip().startswith("```") or line.lstrip().startswith("~~~"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        match = re.match(r"^#{1,6}\s+(.+?)\s*#*\s*$", line)
        if match:
            clean = strip_inline_markdown(match.group(1))
            if clean:
                headings.append(clean)
    return headings


def plain_text(body: str) -> str:
    text = body
    text = re.sub(r"```[^\n]*", " ", text)
    text = re.sub(r"~~~[^\n]*", " ", text)
    text = re.sub(r"!\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"(?m)^\s{0,3}(#{1,6}|>|[-*+]\s|\d+\.\s)", " ", text)
    text = re.sub(r"[*_~`|]", " ", text)
    text = html.unescape(text)
    text = re.sub(r"\s+", " ", text)
    return text.strip()


ATTR_RE = re.compile(
    r"(?P<prefix>\b(?:href|src)\s*=\s*)(?P<quote>[\"'])(?P<value>.*?)(?P=quote)",
    re.IGNORECASE | re.DOTALL,
)
TAG_RE = re.compile(r"<[^>]+>")


def is_viewable_filename(name: str) -> bool:
    low = name.lower()
    if low in VIEW_DOTFILES:
        return True
    if low.startswith(".") or low.endswith(".md"):
        return False
    if low in VIEW_SPECIAL_NAMES or low.startswith("dockerfile."):
        return True
    return Path(low).suffix in VIEW_TEXT_EXTS


def is_tree_filename(name: str) -> bool:
    low = name.lower()
    if low in VIEW_DOTFILES:
        return True
    if low.startswith(".") or low.endswith(".md"):
        return False
    if low in VIEW_SPECIAL_NAMES or low.startswith("dockerfile."):
        return True
    return Path(low).suffix in TREE_FILE_EXTS


def resolve_relative_target(current_rel: str, raw_target: str):
    parts = urllib.parse.urlsplit(raw_target)
    if parts.scheme or parts.netloc:
        return None
    path = urllib.parse.unquote(parts.path)
    if not path or path.startswith("/"):
        return None
    resolved = posixpath.normpath(posixpath.join(posixpath.dirname(current_rel), path))
    if resolved in ("", ".", "..") or resolved.startswith("../") or resolved.startswith("/"):
        return None
    return resolved, parts.fragment


def rewrite_html_links(rendered: str, current_rel: str) -> str:
    def replace(match: re.Match) -> str:
        prefix, quote, raw_value = match.group("prefix"), match.group("quote"), match.group("value")
        raw = html.unescape(raw_value).strip()
        if not raw:
            return match.group(0)
        low = raw.lower()
        if low.startswith(("javascript:", "vbscript:")):
            new_value = "#"
        elif low.startswith("data:"):
            if prefix.lower().startswith("src=") and low.startswith("data:image/"):
                return match.group(0)
            new_value = "#"
        elif raw.startswith(("#", "/", "//")) or re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", raw):
            return match.group(0)
        else:
            resolved = resolve_relative_target(current_rel, raw)
            if resolved is None:
                return match.group(0)
            target_path, fragment = resolved
            if target_path.lower().endswith(".md"):
                suffix = urllib.parse.quote(target_path, safe="")
                new_value = "/?doc=" + suffix
                if fragment:
                    new_value += "#" + urllib.parse.quote(fragment, safe="")
            else:
                suffix = urllib.parse.quote(target_path, safe="")
                extension = posixpath.splitext(target_path)[1].lower()
                if extension in ASSET_EXTS:
                    new_value = "/asset?path=" + suffix
                else:
                    new_value = "/?file=" + suffix
                if fragment:
                    new_value += "#" + urllib.parse.quote(fragment, safe="")
        return f"{prefix}{quote}{html.escape(new_value, quote=True)}{quote}"

    return TAG_RE.sub(lambda tag: ATTR_RE.sub(replace, tag.group(0)), rendered)


def sanitize_html(rendered: str) -> str:
    rendered = re.sub(
        r"(?is)<\s*(script|iframe|object|embed)\b[^>]*>.*?<\s*/\s*\1\s*>",
        "",
        rendered,
    )
    rendered = re.sub(r"(?is)<\s*(script|iframe|object|embed)\b[^>]*/?>", "", rendered)
    return rendered


class NoteIndex:
    """SQLite-FTS5-Index über alle Markdown-Dateien unter root."""

    def __init__(self, root: Path, cache_dir: Path, meta_names: set[str]):
        self.root = root.resolve()
        self.cache_dir = cache_dir.expanduser()
        self.cache_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            os.chmod(self.cache_dir, 0o700)
        except OSError:
            pass
        self.db_path = self.cache_dir / "index.sqlite"
        self.meta_names = {name.lower() for name in meta_names}
        self.lock = threading.RLock()
        self.last_sync = 0.0
        self.conn = None
        self._open()

    def _open(self) -> None:
        try:
            self.conn = sqlite3.connect(
                str(self.db_path),
                check_same_thread=False,
                timeout=10,
            )
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.execute("PRAGMA synchronous=NORMAL")
            self._ensure_schema()
        except sqlite3.DatabaseError:
            for suffix in ("", "-wal", "-shm"):
                try:
                    Path(str(self.db_path) + suffix).unlink()
                except OSError:
                    pass
            self.conn = sqlite3.connect(
                str(self.db_path),
                check_same_thread=False,
                timeout=10,
            )
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.execute("PRAGMA synchronous=NORMAL")
            self._ensure_schema()

    def _ensure_schema(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS index_meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS docs (
                id INTEGER PRIMARY KEY,
                path TEXT NOT NULL UNIQUE,
                repo TEXT NOT NULL,
                title TEXT NOT NULL,
                mtime_ns INTEGER NOT NULL,
                size INTEGER NOT NULL,
                is_meta INTEGER NOT NULL,
                headings TEXT NOT NULL
            );
            CREATE VIRTUAL TABLE IF NOT EXISTS docs_fts USING fts5(
                title,
                headings,
                body,
                path,
                tokenize='unicode61 remove_diacritics 2'
            );
            """
        )
        row = self.conn.execute(
            "SELECT value FROM index_meta WHERE key='schema_version'"
        ).fetchone()
        if row is None:
            with self.conn:
                self.conn.execute(
                    "INSERT INTO index_meta(key, value) VALUES('schema_version', '1')"
                )
        elif row[0] != "1":
            with self.conn:
                self.conn.execute("DROP TABLE IF EXISTS docs_fts")
                self.conn.execute("DROP TABLE IF EXISTS docs")
                self.conn.execute(
                    "UPDATE index_meta SET value='1' WHERE key='schema_version'"
                )
            self._ensure_schema()

    def close(self) -> None:
        with self.lock:
            if self.conn is not None:
                self.conn.close()
                self.conn = None

    def is_meta(self, rel_path: str) -> bool:
        return posixpath.basename(rel_path).lower() in self.meta_names

    def _scan_files(self) -> dict[str, tuple[int, int]]:
        current: dict[str, tuple[int, int]] = {}
        root = self.root
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = sorted(
                d for d in dirnames
                if not d.startswith(".")
                and d not in NOISE_DIRS
                and not os.path.islink(os.path.join(dirpath, d))
            )
            for filename in filenames:
                if not filename.lower().endswith(".md") or filename.startswith("."):
                    continue
                full = Path(dirpath) / filename
                try:
                    if full.is_symlink():
                        real = Path(os.path.realpath(full))
                        if not (real == root or root in real.parents):
                            continue
                    st = full.stat()
                except OSError:
                    continue
                if not stat.S_ISREG(st.st_mode):
                    continue
                try:
                    rel = full.relative_to(root).as_posix()
                except ValueError:
                    continue
                current[rel] = (st.st_mtime_ns, st.st_size)
        return current

    def sync(self, force: bool = False) -> None:
        with self.lock:
            now = time.monotonic()
            if not force and self.last_sync and now - self.last_sync < SYNC_INTERVAL_SECONDS:
                return
            current = self._scan_files()
            rows = self.conn.execute(
                "SELECT id, path, mtime_ns, size FROM docs"
            ).fetchall()
            existing = {path: (doc_id, mtime_ns, size) for doc_id, path, mtime_ns, size in rows}
            changed = [
                rel for rel, (mtime_ns, size) in current.items()
                if rel not in existing
                or existing[rel][1] != mtime_ns
                or existing[rel][2] != size
            ]
            removed = [
                (doc_id, rel) for rel, (doc_id, _mtime, _size) in existing.items()
                if rel not in current
            ]
            if changed or removed:
                with self.conn:
                    for doc_id, _rel in removed:
                        self.conn.execute("DELETE FROM docs_fts WHERE rowid=?", (doc_id,))
                        self.conn.execute("DELETE FROM docs WHERE id=?", (doc_id,))
                    for rel in changed:
                        full = self.root / rel
                        try:
                            text = full.read_text(encoding="utf-8", errors="replace")
                        except OSError:
                            continue
                        body, _frontmatter = split_frontmatter(text)
                        title = extract_title(body, rel)
                        headings = "\n".join(extract_headings(body))
                        body_text = plain_text(body)
                        is_meta = 1 if self.is_meta(rel) else 0
                        repo = rel.split("/", 1)[0] if "/" in rel else "(root)"
                        mtime_ns, size = current[rel]
                        old = existing.get(rel)
                        if old is not None:
                            doc_id = old[0]
                            self.conn.execute(
                                "UPDATE docs SET repo=?, title=?, mtime_ns=?, size=?, "
                                "is_meta=?, headings=? WHERE id=?",
                                (repo, title, mtime_ns, size, is_meta, headings, doc_id),
                            )
                            self.conn.execute(
                                "DELETE FROM docs_fts WHERE rowid=?", (doc_id,)
                            )
                        else:
                            cursor = self.conn.execute(
                                "INSERT INTO docs(path, repo, title, mtime_ns, size, "
                                "is_meta, headings) VALUES(?,?,?,?,?,?,?)",
                                (rel, repo, title, mtime_ns, size, is_meta, headings),
                            )
                            doc_id = cursor.lastrowid
                        self.conn.execute(
                            "INSERT INTO docs_fts(rowid, title, headings, body, path) "
                            "VALUES(?,?,?,?,?)",
                            (doc_id, title, headings, body_text, rel),
                        )
            self.last_sync = time.monotonic()

    def list_docs(self, include_meta: bool) -> list[dict]:
        with self.lock:
            self.sync()
            where = "" if include_meta else "WHERE is_meta = 0"
            rows = self.conn.execute(
                f"SELECT path, repo, title, mtime_ns, is_meta FROM docs {where} ORDER BY path"
            ).fetchall()
            return [
                {
                    "path": path,
                    "repo": repo,
                    "title": title,
                    "mtime": mtime_ns / 1e9,
                    "is_meta": bool(is_meta),
                }
                for path, repo, title, mtime_ns, is_meta in rows
            ]

    def _escape_snippet(self, snippet: str) -> str:
        escaped = html.escape(snippet or "", quote=False)
        escaped = escaped.replace(SNIPPET_START, "<mark>").replace(SNIPPET_END, "</mark>")
        return escaped

    def search(self, query: str, include_meta: bool, repo: str | None = None) -> list[dict]:
        tokens = re.findall(r"[^\W_]+", query.lower(), flags=re.UNICODE)[:8]
        tokens = [token[:48] for token in tokens if token]
        if not tokens:
            return []
        match_expr = " ".join(f'"{token}"*' for token in tokens)
        with self.lock:
            self.sync()
            sql = (
                "SELECT d.path, d.repo, d.title, d.is_meta, "
                "snippet(docs_fts, 2, ?, ?, '…', 18) AS snip "
                "FROM docs_fts JOIN docs d ON d.id = docs_fts.rowid "
                "WHERE docs_fts MATCH ? AND d.is_meta <= ?"
            )
            params: list = [SNIPPET_START, SNIPPET_END, match_expr, 1 if include_meta else 0]
            if repo:
                sql += " AND d.repo = ?"
                params.append(repo)
            sql += " ORDER BY bm25(docs_fts, 8.0, 3.0, 1.0, 0.5), d.path LIMIT ?"
            params.append(SEARCH_LIMIT)
            try:
                rows = self.conn.execute(sql, params).fetchall()
            except sqlite3.OperationalError as exc:
                logging.warning("Suchanfrage fehlgeschlagen: %s", exc)
                return []
            return [
                {
                    "path": path,
                    "repo": repo_name,
                    "title": title,
                    "is_meta": bool(is_meta),
                    "snippet_html": self._escape_snippet(snip),
                }
                for path, repo_name, title, is_meta, snip in rows
            ]


# ---------------------------------------------------------------------------
# Anwendung, Auth und HTTP-Handler
# ---------------------------------------------------------------------------

class FileViewError(Exception):
    def __init__(self, status: HTTPStatus, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


class RateLimiter:
    WINDOW_SECONDS = 600
    MAX_FAILURES = 8

    def __init__(self):
        self.lock = threading.Lock()
        self.failures: dict[str, deque] = defaultdict(deque)

    def _prune(self, ip: str, now: float) -> None:
        dq = self.failures.get(ip)
        if dq is None:
            return
        while dq and now - dq[0] > self.WINDOW_SECONDS:
            dq.popleft()
        if not dq:
            self.failures.pop(ip, None)

    def allowed(self, ip: str) -> bool:
        with self.lock:
            now = time.monotonic()
            self._prune(ip, now)
            return len(self.failures.get(ip, ())) < self.MAX_FAILURES

    def fail(self, ip: str) -> None:
        with self.lock:
            now = time.monotonic()
            self._prune(ip, now)
            self.failures[ip].append(now)

    def success(self, ip: str) -> None:
        with self.lock:
            self.failures.pop(ip, None)


class App:
    def __init__(self, root: Path, config: dict, cache_dir: Path):
        self.root = root.resolve()
        root_label = config.get("root_label")
        self.root_label = (
            root_label if isinstance(root_label, str) and root_label.strip()
            else (self.root.name or str(self.root))
        )
        self.config = config
        self.username = config["username"]
        self.password_hash = config["password_hash"]
        self.secret = config["secret"].encode("utf-8")
        meta_names = config.get("hidden_names") or DEFAULT_META_NAMES
        self.index = NoteIndex(self.root, cache_dir, set(meta_names))
        self.rate_limiter = RateLimiter()

    def make_session(self, username: str) -> str:
        exp = int(time.time()) + SESSION_DAYS * 86400
        payload = base64.urlsafe_b64encode(
            json.dumps({"u": username, "e": exp}, separators=(",", ":")).encode("utf-8")
        ).decode("ascii").rstrip("=")
        signature = hmac.new(self.secret, payload.encode("ascii"), hashlib.sha256).hexdigest()
        return f"v1.{payload}.{signature}"

    def check_session(self, token: str) -> str | None:
        try:
            version, payload, signature = token.split(".", 2)
            if version != "v1":
                return None
            expected = hmac.new(self.secret, payload.encode("ascii"), hashlib.sha256).hexdigest()
            if not hmac.compare_digest(signature, expected):
                return None
            padded = payload + "=" * (-len(payload) % 4)
            data = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
            if int(data.get("e", 0)) < int(time.time()):
                return None
            user = data.get("u")
            if not isinstance(user, str) or not hmac.compare_digest(
                user.encode("utf-8"), self.username.encode("utf-8")
            ):
                return None
            return user
        except (ValueError, json.JSONDecodeError, UnicodeDecodeError):
            return None

    def safe_doc_rel(self, raw: str) -> str | None:
        rel = self._clean_rel(raw)
        if rel is None or not rel.lower().endswith(".md"):
            return None
        full = self.root / rel
        try:
            real = full.resolve(strict=True)
        except (OSError, RuntimeError):
            return None
        if real != self.root and self.root not in real.parents:
            return None
        if not real.is_file():
            return None
        return rel

    def safe_asset_path(self, raw: str) -> Path | None:
        rel = self._clean_rel(raw)
        if rel is None or Path(rel).suffix.lower() not in ASSET_EXTS:
            return None
        full = self.root / rel
        try:
            real = full.resolve(strict=True)
        except (OSError, RuntimeError):
            return None
        if real != self.root and self.root not in real.parents:
            return None
        if not real.is_file():
            return None
        return full

    def safe_file_rel(self, raw: str) -> str | None:
        rel = self._clean_rel(raw, dotfiles=VIEW_DOTFILES)
        if rel is None or not is_viewable_filename(posixpath.basename(rel)):
            return None
        full = self.root / rel
        try:
            real = full.resolve(strict=True)
        except (OSError, RuntimeError):
            return None
        if real != self.root and self.root not in real.parents:
            return None
        if not real.is_file():
            return None
        return rel

    def list_other_files(self) -> list[dict]:
        files: list[dict] = []
        root = self.root
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = sorted(
                d for d in dirnames
                if not d.startswith(".")
                and d not in NOISE_DIRS
                and not os.path.islink(os.path.join(dirpath, d))
            )
            for filename in sorted(filenames):
                if not is_tree_filename(filename):
                    continue
                full = Path(dirpath) / filename
                try:
                    if full.is_symlink():
                        real = Path(os.path.realpath(full))
                        if not (real == root or root in real.parents):
                            continue
                    st = full.stat()
                except OSError:
                    continue
                if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_VIEW_FILE_BYTES:
                    continue
                try:
                    rel = full.relative_to(root).as_posix()
                except ValueError:
                    continue
                files.append(
                    {
                        "path": rel,
                        "repo": rel.split("/", 1)[0] if "/" in rel else "(root)",
                        "name": posixpath.basename(rel),
                        "size": st.st_size,
                        "mtime": st.st_mtime,
                    }
                )
        files.sort(key=lambda item: item["path"])
        return files

    def read_view_file(self, rel: str) -> dict:
        full = self.root / rel
        try:
            st = full.stat()
            if st.st_size > MAX_VIEW_FILE_BYTES:
                raise FileViewError(
                    HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                    f"Datei ist zu groß für die Anzeige (maximal {MAX_VIEW_FILE_BYTES // 1024} KB).",
                )
            data = full.read_bytes()
        except FileViewError:
            raise
        except OSError as exc:
            raise FileViewError(HTTPStatus.NOT_FOUND, "Datei nicht lesbar.") from exc
        if b"\x00" in data[:4096]:
            raise FileViewError(
                HTTPStatus.UNSUPPORTED_MEDIA_TYPE,
                "Binärdatei kann nicht als Text angezeigt werden.",
            )
        return {
            "path": rel,
            "repo": rel.split("/", 1)[0] if "/" in rel else "(root)",
            "name": posixpath.basename(rel),
            "size": len(data),
            "mtime": st.st_mtime,
            "content": data.decode("utf-8", errors="replace"),
        }

    def _clean_rel(self, raw: str, dotfiles: frozenset[str] | set[str] = frozenset()) -> str | None:
        if not raw or "\x00" in raw:
            return None
        rel = raw.replace("\\", "/")
        if rel.startswith("/"):
            return None
        if any(part == ".." for part in rel.split("/")):
            return None
        rel = posixpath.normpath(rel)
        if rel in ("", ".", "..") or rel.startswith("../"):
            return None
        parts = rel.split("/")
        for index, part in enumerate(parts):
            if not part or part in (".", ".."):
                return None
            if part.startswith("."):
                if index == len(parts) - 1 and part.lower() in dotfiles:
                    continue
                return None
            if part in NOISE_DIRS:
                return None
        return rel


def render_markdown_doc(app: App, rel_path: str) -> dict:
    if markdown is None:
        raise RuntimeError("Python-Modul 'markdown' fehlt.")
    full = app.root / rel_path
    text = full.read_text(encoding="utf-8", errors="replace")
    body, _frontmatter = split_frontmatter(text)
    md = markdown.Markdown(
        extensions=["extra", "toc", "sane_lists"],
        extension_configs={"toc": {"toc_depth": "1-4"}},
    )
    rendered = md.convert(body)
    toc = md.toc or ""
    rendered = sanitize_html(rendered)
    rendered = rewrite_html_links(rendered, rel_path)
    stat_result = full.stat()
    return {
        "path": rel_path,
        "repo": rel_path.split("/", 1)[0] if "/" in rel_path else "(root)",
        "title": extract_title(body, rel_path),
        "mtime": stat_result.st_mtime,
        "is_meta": app.index.is_meta(rel_path),
        "html": rendered,
        "toc": toc,
    }


class MDBHandler(BaseHTTPRequestHandler):
    server_version = "md-browser/1.0"
    protocol_version = "HTTP/1.1"

    @property
    def app(self) -> App:
        return self.server.app  # type: ignore[attr-defined]

    def log_message(self, fmt: str, *args) -> None:
        logging.info("%s - %s", self.address_string(), fmt % args)

    def _common_headers(self, csp: bool = True) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        if csp:
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
                "script-src 'self' 'unsafe-inline'; connect-src 'self'; object-src 'none'; "
                "base-uri 'none'; frame-ancestors 'none'",
            )

    def _send_bytes(
        self,
        status: int,
        body: bytes,
        content_type: str,
        extra_headers: dict | None = None,
        no_store: bool = False,
        csp: bool = True,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        if no_store:
            self.send_header("Cache-Control", "no-store")
        if extra_headers:
            for key, value in extra_headers.items():
                self.send_header(key, value)
        self._common_headers(csp=csp)
        self.end_headers()
        if self.command != "HEAD":
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def _send_json(self, status: int, data: dict, extra_headers: dict | None = None) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self._send_bytes(
            status,
            body,
            "application/json; charset=utf-8",
            extra_headers=extra_headers,
            no_store=True,
        )

    def _send_html(self, status: int, body: str, extra_headers: dict | None = None) -> None:
        self._send_bytes(
            status,
            body.encode("utf-8"),
            "text/html; charset=utf-8",
            extra_headers=extra_headers,
            no_store=True,
        )

    def _send_error_json(self, status: int, message: str) -> None:
        self._send_json(status, {"error": message})

    def _redirect(self, location: str) -> None:
        body = b""
        self._send_bytes(
            HTTPStatus.FOUND,
            body,
            "text/plain; charset=utf-8",
            extra_headers={"Location": location},
            no_store=True,
        )

    def _cookie_value(self, name: str) -> str | None:
        raw = self.headers.get("Cookie", "")
        for chunk in raw.split(";"):
            key, sep, value = chunk.strip().partition("=")
            if sep and key == name:
                return value
        return None

    def _current_user(self) -> str | None:
        token = self._cookie_value("mdb_session")
        if not token:
            return None
        return self.app.check_session(token)

    def _require_auth(self) -> str | None:
        user = self._current_user()
        if user is None:
            self._send_error_json(HTTPStatus.UNAUTHORIZED, "Nicht angemeldet.")
            return None
        return user

    def _read_json_body(self) -> dict | None:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if length <= 0 or length > MAX_JSON_BODY:
            return None
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
            return data if isinstance(data, dict) else None
        except (UnicodeDecodeError, json.JSONDecodeError):
            return None

    def _session_cookie_header(self, token: str, max_age: int) -> str:
        parts = [f"mdb_session={token}", "Path=/", "HttpOnly", "SameSite=Lax"]
        parts.append(f"Max-Age={max_age}")
        forwarded = (self.headers.get("X-Forwarded-Proto") or "").lower()
        if forwarded == "https" or bool(self.app.config.get("secure_cookie")):
            parts.append("Secure")
        return "; ".join(parts)

    def do_GET(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)

        if path == "/healthz":
            self._send_bytes(
                HTTPStatus.OK, b"ok\n", "text/plain; charset=utf-8", no_store=True
            )
            return
        if path == "/favicon.ico":
            self._send_bytes(
                HTTPStatus.OK,
                base64.b64decode(FAVICON_ICO_B64),
                "image/x-icon",
                extra_headers={"Cache-Control": "public, max-age=86400"},
            )
            return
        if path == "/favicon.svg":
            self._send_bytes(
                HTTPStatus.OK,
                FAVICON_SVG.encode("utf-8"),
                "image/svg+xml; charset=utf-8",
                extra_headers={"Cache-Control": "public, max-age=86400"},
            )
            return
        if path == "/login":
            if self._current_user():
                self._redirect("/")
            else:
                login_page = LOGIN_HTML.replace("__CSS__", LOGIN_CSS).replace(
                    "__ROOT_LABEL__", html.escape(self.app.root_label)
                )
                self._send_html(HTTPStatus.OK, login_page)
            return
        if path == "/":
            if not self._current_user():
                self._redirect("/login")
                return
            self._send_html(HTTPStatus.OK, APP_HTML.replace("__CSS__", APP_CSS))
            return
        if path == "/api/docs":
            if not self._require_auth():
                return
            include_meta = query.get("meta", ["0"])[0] == "1"
            try:
                docs = self.app.index.list_docs(include_meta)
            except Exception as exc:  # noqa: BLE001
                logging.exception("Docs-Liste fehlgeschlagen")
                self._send_error_json(HTTPStatus.INTERNAL_SERVER_ERROR, str(exc))
                return
            default_doc = self.app.config.get("default_doc")
            self._send_json(
                HTTPStatus.OK,
                {
                    "docs": docs,
                    "default_doc": default_doc if isinstance(default_doc, str) else None,
                    "root_label": self.app.root_label,
                },
            )
            return
        if path == "/api/doc":
            if not self._require_auth():
                return
            raw_path = query.get("path", [""])[0]
            rel_path = self.app.safe_doc_rel(raw_path)
            if rel_path is None:
                self._send_error_json(HTTPStatus.NOT_FOUND, "Dokument nicht gefunden.")
                return
            try:
                data = render_markdown_doc(self.app, rel_path)
            except Exception as exc:  # noqa: BLE001
                logging.exception("Dokument konnte nicht gerendert werden: %s", rel_path)
                self._send_error_json(HTTPStatus.INTERNAL_SERVER_ERROR, str(exc))
                return
            self._send_json(HTTPStatus.OK, data)
            return
        if path == "/api/files":
            if not self._require_auth():
                return
            try:
                files = self.app.list_other_files()
            except Exception:  # noqa: BLE001
                logging.exception("Dateiliste fehlgeschlagen")
                self._send_error_json(HTTPStatus.INTERNAL_SERVER_ERROR, "Dateiliste fehlgeschlagen.")
                return
            self._send_json(HTTPStatus.OK, {"files": files})
            return
        if path == "/api/file":
            if not self._require_auth():
                return
            raw_path = query.get("path", [""])[0]
            rel_path = self.app.safe_file_rel(raw_path)
            if rel_path is None:
                self._send_error_json(
                    HTTPStatus.NOT_FOUND, "Datei nicht gefunden oder Dateityp nicht freigegeben."
                )
                return
            try:
                data = self.app.read_view_file(rel_path)
            except FileViewError as exc:
                self._send_error_json(exc.status, exc.message)
                return
            self._send_json(HTTPStatus.OK, data)
            return
        if path == "/api/search":
            if not self._require_auth():
                return
            q = query.get("q", [""])[0][:200]
            include_meta = query.get("meta", ["0"])[0] == "1"
            repo = query.get("repo", [""])[0] or None
            try:
                results = self.app.index.search(q, include_meta, repo)
            except Exception as exc:  # noqa: BLE001
                logging.exception("Suche fehlgeschlagen")
                self._send_error_json(HTTPStatus.INTERNAL_SERVER_ERROR, str(exc))
                return
            self._send_json(
                HTTPStatus.OK,
                {"query": q.strip(), "results": results, "limit": SEARCH_LIMIT},
            )
            return
        if path == "/asset":
            if not self._require_auth():
                return
            raw_path = query.get("path", [""])[0]
            asset_path = self.app.safe_asset_path(raw_path)
            if asset_path is None:
                self._send_bytes(
                    HTTPStatus.NOT_FOUND,
                    b"Datei nicht gefunden oder Dateityp nicht freigegeben.\n",
                    "text/plain; charset=utf-8",
                    no_store=True,
                )
                return
            content_type, _encoding = mimetypes.guess_type(asset_path.name)
            content_type = content_type or "application/octet-stream"
            try:
                size = asset_path.stat().st_size
                if size > 100 * 1024 * 1024:
                    self._send_bytes(
                        HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                        "Datei zu groß.\n".encode("utf-8"),
                        "text/plain; charset=utf-8",
                        no_store=True,
                    )
                    return
                with asset_path.open("rb") as handle:
                    body = handle.read()
            except OSError:
                self._send_bytes(
                    HTTPStatus.NOT_FOUND,
                    b"Datei nicht lesbar.\n",
                    "text/plain; charset=utf-8",
                    no_store=True,
                )
                return
            extra = {"Cache-Control": "private, max-age=300"}
            self._send_bytes(
                HTTPStatus.OK,
                body,
                content_type,
                extra_headers=extra,
                csp=False,
            )
            return
        self._send_bytes(
            HTTPStatus.NOT_FOUND,
            b"Nicht gefunden.\n",
            "text/plain; charset=utf-8",
            no_store=True,
        )

    def do_HEAD(self) -> None:  # noqa: N802
        self.do_GET()

    def do_POST(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        client_ip = self.client_address[0] if self.client_address else "unknown"

        if path == "/api/refresh":
            if self._current_user() is None:
                self._send_error_json(HTTPStatus.UNAUTHORIZED, "Nicht angemeldet.")
                return
            try:
                self.app.index.sync(force=True)
                total = len(self.app.index.list_docs(True))
            except Exception:  # noqa: BLE001
                logging.exception("Aktualisierung fehlgeschlagen")
                self._send_error_json(
                    HTTPStatus.INTERNAL_SERVER_ERROR, "Aktualisierung fehlgeschlagen."
                )
                return
            self._send_json(
                HTTPStatus.OK, {"ok": True, "docs": total, "updated_at": time.time()}
            )
            return
        if path == "/api/login":
            if not self.app.rate_limiter.allowed(client_ip):
                self._send_error_json(
                    HTTPStatus.TOO_MANY_REQUESTS,
                    "Zu viele Fehlversuche. Bitte später erneut versuchen.",
                )
                return
            data = self._read_json_body()
            if not data:
                self._send_error_json(HTTPStatus.BAD_REQUEST, "Ungültige Anfrage.")
                return
            username = str(data.get("username", ""))
            password = str(data.get("password", ""))
            user_ok = hmac.compare_digest(username.encode("utf-8"), self.app.username.encode("utf-8"))
            pass_ok = verify_password(self.app.password_hash, password)
            if not (user_ok and pass_ok):
                self.app.rate_limiter.fail(client_ip)
                logging.warning("Fehlgeschlagener Login von %s", client_ip)
                self._send_error_json(
                    HTTPStatus.UNAUTHORIZED, "Benutzername oder Passwort falsch."
                )
                return
            self.app.rate_limiter.success(client_ip)
            token = self.app.make_session(self.app.username)
            cookie = self._session_cookie_header(token, SESSION_DAYS * 86400)
            self._send_json(
                HTTPStatus.OK,
                {"user": self.app.username},
                extra_headers={"Set-Cookie": cookie},
            )
            return
        if path == "/api/logout":
            cookie = self._session_cookie_header("", 0)
            self._send_json(HTTPStatus.OK, {"ok": True}, extra_headers={"Set-Cookie": cookie})
            return
        self._send_error_json(HTTPStatus.NOT_FOUND, "Nicht gefunden.")


class MDBServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, handler, app: App):
        super().__init__(address, handler)
        self.app = app


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def cmd_serve(args: argparse.Namespace) -> int:
    if markdown is None:
        print(
            "Python-Modul 'markdown' fehlt. Installation z. B.: pip install markdown",
            file=sys.stderr,
        )
        return 1
    config_path = Path(args.config).expanduser()
    config = load_config(config_path)
    root = Path(args.root).expanduser().resolve()
    if not root.is_dir():
        print(f"Wurzelverzeichnis existiert nicht: {root}", file=sys.stderr)
        return 1
    cache_dir = Path(args.cache_dir).expanduser()
    app = App(root, config, cache_dir)
    app.index.sync(force=True)
    docs_count = len(app.index.list_docs(True))
    server = MDBServer((args.bind, args.port), MDBHandler, app)
    logging.info(
        "md-browser läuft auf http://%s:%s/ – Wurzel %s, %s Markdown-Dateien indexiert",
        args.bind,
        server.server_address[1],
        root,
        docs_count,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        app.index.close()
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="md_browser.py",
        description="Passwortgeschützter Read-only-Browser für Markdown-Dokumente.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_serve = sub.add_parser("serve", help="Webserver starten")
    p_serve.add_argument("--config", default=os.environ.get("MDB_CONFIG", str(DEFAULT_CONFIG)))
    p_serve.add_argument("--root", default=os.environ.get("MDB_ROOT", str(DEFAULT_ROOT)))
    p_serve.add_argument(
        "--cache-dir", default=os.environ.get("MDB_CACHE_DIR", str(DEFAULT_CACHE))
    )
    p_serve.add_argument("--bind", default=os.environ.get("MDB_BIND", DEFAULT_BIND))
    p_serve.add_argument(
        "--port", type=int, default=int(os.environ.get("MDB_PORT", str(DEFAULT_PORT)))
    )
    p_serve.set_defaults(func=cmd_serve)

    p_pass = sub.add_parser("passwd", help="Benutzer und Passwort in der Konfiguration setzen")
    p_pass.add_argument("--config", default=os.environ.get("MDB_CONFIG", str(DEFAULT_CONFIG)))
    p_pass.add_argument("--username", default=None)
    p_pass.add_argument(
        "--password-stdin",
        action="store_true",
        help="Passwort aus der ersten Zeile der Standardeingabe lesen (für Container/Erststart)",
    )
    p_pass.set_defaults(func=cmd_passwd)
    return parser


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
