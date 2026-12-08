# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later
#
# keeper desktop build — mirrors keeper's scripts/build-desktop.sh
# (SPA copy step from line 26: the frozen app resolves web/ next to the exe).
# Run from anywhere: powershell -File scripts/build-desktop.ps1

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
Set-Location $ProjectRoot

Write-Host "=== keeper Desktop Build ==="

# 1. Build the React SPA (skip if dist/ is already current)
if (Get-Command npm -ErrorAction SilentlyContinue) {
    Write-Host "[1/4] Building React SPA..."
    Push-Location web
    npm run build
    Pop-Location
} else {
    Write-Host "[1/4] npm not found; using existing web/dist"
}

# 2. PyInstaller
Write-Host "[2/4] Running PyInstaller..."
python -m PyInstaller keeper/desktop/keeper.spec --distpath dist --noconfirm

# 3. Copy SPA and icon assets next to the exe (resolve_spa_dir /
#    resolve_icon_path read them from _frozen_base_dir()).
Write-Host "[3/4] Copying SPA and assets..."
Copy-Item -Recurse -Force web/dist dist/keeper/web
New-Item -ItemType Directory -Force dist/keeper/assets | Out-Null
Copy-Item assets/icon.png, assets/icon.ico dist/keeper/assets

# 4. Installer (only when Inno Setup's iscc is on PATH)
$iscc = Get-Command iscc -ErrorAction SilentlyContinue
if ($iscc) {
    Write-Host "[4/4] Building installer with Inno Setup..."
    $wv2 = Join-Path $ProjectRoot "installer/MicrosoftEdgeWebView2Setup.exe"
    if (-not (Test-Path $wv2)) {
        Write-Host "Downloading WebView2 Evergreen bootstrapper..."
        Invoke-WebRequest -Uri "https://go.microsoft.com/fwlink/p/?LinkId=2124703" -OutFile $wv2
    }
    & iscc installer/keeper-setup.iss
    Write-Host "Installer: installer/Output/keeper-Setup-0.3.0.exe"
} else {
    Write-Host "[4/4] Skipping installer (iscc not found — install Inno Setup 6)"
}

Write-Host "=== Build complete ==="
Write-Host "Binary: dist/keeper/keeper.exe"