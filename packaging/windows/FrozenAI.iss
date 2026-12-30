; Inno Setup script for the Frozen AI Windows installer.
; Built by .github/workflows/apps.yml:  iscc /DAppVersion=0.2.0 packaging\windows\FrozenAI.iss
; Installs for the current user only (no admin prompt). Uninstalling keeps your
; vault and downloaded brain in %USERPROFILE%\.frozen-ai, so nothing you taught it is lost.

#ifndef AppVersion
  #define AppVersion "0.2.0"
#endif

[Setup]
AppId={{6F1C2A7E-5B3D-4E8A-9C1F-0FA2B7E4D911}
AppName=Frozen AI
AppVersion={#AppVersion}
AppPublisher=Finux (FrosTether)
AppPublisherURL=https://github.com/FrosTether/frozen-ai
DefaultDirName={localappdata}\Programs\Frozen AI
DefaultGroupName=Frozen AI
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=..\..\dist
OutputBaseFilename=FrozenAI-Setup-{#AppVersion}
SetupIconFile=..\..\build\icon.ico
UninstallDisplayIcon={app}\FrozenAI.exe
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible

[Tasks]
Name: "desktopicon"; Description: "Put Frozen AI on my desktop"; GroupDescription: "Shortcuts:"

[Files]
Source: "..\..\dist\FrozenAI\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\Frozen AI"; Filename: "{app}\FrozenAI.exe"
Name: "{autodesktop}\Frozen AI"; Filename: "{app}\FrozenAI.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\FrozenAI.exe"; Description: "Open Frozen AI now"; Flags: nowait postinstall skipifsilent
