# keeper — persistent project memory for AI agents
# Copyright (C) 2026 keeper contributors
# SPDX-License-Identifier: GPL-3.0-or-later
#
# keeper desktop build — SPA copy step (the frozen app resolves web/ next to
# the exe).
# Run from anywhere: powershell -File scripts/build-desktop.ps1
#
# PowerShell 5.1 does not stop on a native executable's non-zero exit code
# even with $ErrorActionPreference = "Stop", so every npm / python / iscc
# call below is followed by an explicit $LASTEXITCODE check. Without it the
# script used to keep going after a failed PyInstaller run and ship a stale
# or half-copied dist/.
#
# Override the interpreter with -Python or KEEPER_PYTHON when the `python` on
# PATH is a conda install that does not have PyInstaller:
#   powershell -File scripts/build-desktop.ps1 -Python C:\Python311\python.exe
param(
    [string]$Python = $env:KEEPER_PYTHON
)
if (-not $Python) { $Python = "python" }

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
Set-Location $ProjectRoot

function Assert-NativeSuccess([string]$What) {
    if ($LASTEXITCODE -ne 0) {
        throw "$What failed (exit code $LASTEXITCODE)."
    }
}

$versionMatch = Select-String -Path "keeper/__init__.py" `
    -Pattern '__version__\s*=\s*"([^"]+)"' | Select-Object -First 1
$Version = if ($versionMatch) { $versionMatch.Matches[0].Groups[1].Value } else { "unknown" }

Write-Host "=== keeper Desktop Build (v$Version) ==="

# Fail before the slow frontend build when the interpreter cannot run
# PyInstaller at all (a common Windows PATH problem — see header).
if (-not (Get-Command $Python -ErrorAction SilentlyContinue)) {
    throw "Python not found: '$Python'. Pass -Python <path> or set KEEPER_PYTHON."
}
& $Python -c "import PyInstaller"
if ($LASTEXITCODE -ne 0) {
    Write-Host "PyInstaller is not installed for '$Python'." -ForegroundColor Yellow
    Write-Host 'Install desktop build dependencies with: pip install -e ".[desktop-build]"'
    Assert-NativeSuccess "PyInstaller import check"
}
Write-Host "Using Python: $Python"

# 1. Build the React SPA
if (Get-Command npm -ErrorAction SilentlyContinue) {
    if (-not (Test-Path "web/node_modules") -or -not (Test-Path "web/node_modules/.bin/tsc.cmd")) {
        Write-Host "Installing web dependencies (npm ci)..."
        Push-Location web
        npm ci
        Assert-NativeSuccess "npm ci"
        Pop-Location
    }
    Write-Host "[1/4] Building React SPA..."
    Push-Location web
    npm run build
    Assert-NativeSuccess "npm run build"
    Pop-Location
} else {
    Write-Host "[1/4] npm not found; using existing web/dist"
}
if (-not (Test-Path "web/dist/index.html")) {
    throw "web/dist/index.html is missing. Run 'cd web; npm ci; npm run build' first."
}

# 2. PyInstaller
Write-Host "[2/4] Running PyInstaller..."
& $Python -m PyInstaller keeper/desktop/keeper.spec --distpath dist --noconfirm
Assert-NativeSuccess "PyInstaller"
if (-not (Test-Path "dist/keeper/keeper.exe")) {
    throw "PyInstaller did not produce dist/keeper/keeper.exe."
}

# 3. Copy SPA and icon assets next to the exe (resolve_spa_dir /
#    resolve_icon_path read them from _frozen_base_dir()).
#    Remove the target first: Copy-Item into an existing directory would
#    nest the source, producing dist/keeper/web/dist/... instead of
#    dist/keeper/web/index.html.
Write-Host "[3/4] Copying SPA and assets..."
$spaTarget = "dist/keeper/web"
if (Test-Path $spaTarget) {
    Remove-Item -Recurse -Force $spaTarget
}
Copy-Item -Recurse -Force web/dist $spaTarget
if (-not (Test-Path "$spaTarget/index.html")) {
    throw "SPA copy failed: $spaTarget/index.html is missing."
}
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
        if (-not (Test-Path $wv2)) {
            throw "WebView2 bootstrapper download failed."
        }
    }
    & iscc installer/keeper-setup.iss
    Assert-NativeSuccess "iscc"
    $built = Get-ChildItem installer/Output -Filter "keeper-Setup-*.exe" `
        -ErrorAction SilentlyContinue |
        Sort-Object LastWriteTime -Descending | Select-Object -First 1
    if (-not $built) {
        throw "iscc finished but produced no installer/Output/keeper-Setup-*.exe."
    }
    Write-Host "Installer: $($built.FullName)"
} else {
    Write-Host "[4/4] Skipping installer (iscc not found — install Inno Setup 6)"
}

Write-Host "=== Build complete ==="
Write-Host "Binary: dist/keeper/keeper.exe"
