; keeper — persistent project memory for AI agents
; Copyright (C) 2026 keeper contributors
; SPDX-License-Identifier: GPL-3.0-or-later
;
; installer/keeper-setup.iss
; Inno Setup script for keeper

[Setup]
AppId=keeper
AppName=keeper
AppVersion=0.4.0
AppPublisher=keeper
DefaultDirName=C:\keeper
DisableDirPage=no
DefaultGroupName=keeper
OutputBaseFilename=keeper-Setup-0.4.0
Compression=lzma2
SolidCompression=yes
SetupIconFile=..\assets\icon.ico
UninstallDisplayIcon={app}\bin\keeper.exe
PrivilegesRequired=admin
; Must match SINGLE_INSTANCE_MUTEX_NAME in keeper/desktop/main.py. Makes
; Setup/Uninstall ask the user to close a running keeper instead of writing
; files under a live process and then launching a second copy (line 53).
AppMutex=KeeperDesktopShell

[Files]
; Application binaries (PyInstaller output)
Source: "..\dist\keeper\*"; DestDir: "{app}\bin"; Flags: recursesubdirs ignoreversion

; React SPA
Source: "..\web\dist\*"; DestDir: "{app}\web"; Flags: recursesubdirs ignoreversion

; Icon assets
Source: "..\assets\icon.png"; DestDir: "{app}\assets"
Source: "..\assets\icon.ico"; DestDir: "{app}\assets"

; WebView2 Evergreen bootstrapper (~2 MB) — downloaded into installer/ before
; iscc runs. Without the runtime, pywebview silently degrades to the IE11
; engine and keeper shows a blank window.
Source: "MicrosoftEdgeWebView2Setup.exe"; DestDir: "{tmp}"; Flags: deleteafterinstall

[Icons]
; Desktop shortcut
Name: "{autodesktop}\keeper"; Filename: "{app}\bin\keeper.exe"; IconFilename: "{app}\assets\icon.ico"
; Start Menu
Name: "{group}\keeper"; Filename: "{app}\bin\keeper.exe"; IconFilename: "{app}\assets\icon.ico"
Name: "{group}\Uninstall keeper"; Filename: "{uninstallexe}"

[Run]
; Install the WebView2 runtime FIRST when it's missing — must precede any
; keeper launch (the app cannot render without it).
Filename: "{tmp}\MicrosoftEdgeWebView2Setup.exe"; Parameters: "/silent /install"; \
    StatusMsg: "Installing Microsoft Edge WebView2 Runtime..."; \
    Check: NeedsWebView2; Flags: waituntilterminated
; Launch after install. A silent run skips this.
Filename: "{app}\bin\keeper.exe"; Description: "Launch keeper"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
; Clean up logs on uninstall (but NOT %APPDATA%\keeper — preserve user data)
Type: filesandordirs; Name: "{app}\logs"

[Code]
// Probes the real Evergreen Runtime client GUID — the previous probe used
// a GUID that does not exist in any WebView2 install, so it always
// reported "missing". Per-user installs register under HKCU, machine
// installs under HKLM (+WOW6432Node).
function NeedsWebView2(): Boolean;
begin
  Result := not (
    RegKeyExists(HKCU, 'SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}') or
    RegKeyExists(HKLM, 'SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}') or
    RegKeyExists(HKLM, 'SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}'));
end;