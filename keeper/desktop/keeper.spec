# -*- mode: python ; coding: utf-8 -*-
# keeper — persistent project memory for AI agents
# Copyright (C) 2026 Orbital Contributors
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later

import os

from PyInstaller.utils.hooks import collect_all

block_cipher = None
project_root = os.path.abspath(os.path.join(SPECPATH, '..', '..'))

# httptools is a C-extension package (uvicorn's default HTTP parser). PyInstaller
# 6.x ships no hook for it, so plain analysis bundles only the compiled .pyd leaves
# and drops the pure-Python package glue (httptools/__init__.py,
# httptools/parser/__init__.py). At runtime `import httptools` then resolves to a
# PEP 420 namespace package and `httptools.HttpRequestParser` is undefined, so
# uvicorn crashes on startup ("module 'httptools' has no attribute
# 'HttpRequestParser'"). collect_all() pulls in the package modules + binaries.
_httptools_datas, _httptools_binaries, _httptools_hiddenimports = collect_all('httptools')
# google-genai ships namespace packages and lazily imported modules; collect_all
# keeps them in the frozen build (the Gemini protocol client depends on it).
_genai_datas, _genai_binaries, _genai_hiddenimports = collect_all('google.genai')
# MCP transports are imported lazily inside keeper/mcp_connectors.py, so the
# frozen build needs them named explicitly (Settings → Connectors).
_mcp_datas, _mcp_binaries, _mcp_hiddenimports = collect_all('mcp')
# File version history watches workspaces through watchdog, whose platform
# observer modules are selected at import time.
_watchdog_datas, _watchdog_binaries, _watchdog_hiddenimports = collect_all('watchdog')
# collect_all also drags in google.genai.tests, whose tokenizer tests import
# HuggingFace `transformers` (and fail the build when its optional `filelock`
# dependency is absent). keeper never runs these tests from the frozen app.
_genai_datas = [
    (src, dest) for src, dest in _genai_datas
    if 'google/genai/tests' not in dest.replace('\\', '/')
]
_genai_binaries = [
    (src, dest) for src, dest in _genai_binaries
    if 'google/genai/tests' not in dest.replace('\\', '/')
]
_genai_hiddenimports = [
    name for name in _genai_hiddenimports
    if not name.startswith('google.genai.tests')
]

a = Analysis(
    [os.path.join(project_root, 'keeper', 'desktop', 'main.py')],
    pathex=[project_root],
    binaries=_httptools_binaries + _genai_binaries + _mcp_binaries + _watchdog_binaries,
    datas=_httptools_datas + _genai_datas + _mcp_datas + _watchdog_datas,
    hiddenimports=[
        'uvicorn.logging',
        'uvicorn.loops',
        'uvicorn.loops.auto',
        'uvicorn.protocols',
        'uvicorn.protocols.http',
        'uvicorn.protocols.http.auto',
        'uvicorn.protocols.websockets',
        'uvicorn.protocols.websockets.auto',
        'uvicorn.lifespan',
        'uvicorn.lifespan.on',
        'keeper.web.app',
        'keeper.desktop.tray',
        'pystray',
        'pystray._win32',
        'PIL',
        'claude_agent_sdk',
        'claude_agent_sdk.types',
    ] + _httptools_hiddenimports + _genai_hiddenimports + _mcp_hiddenimports + _watchdog_hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        'tkinter', 'matplotlib', 'scipy', 'IPython',
        # Never used by keeper; present here only through google-genai's test
        # tree or an unrelated site-packages install. Excluding them keeps the
        # PyInstaller transformers hook (and its optional filelock dep) out.
        'transformers', 'sentence_transformers',
    ],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='keeper',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    icon=os.path.join(project_root, 'assets', 'icon.ico'),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    name='keeper',
)