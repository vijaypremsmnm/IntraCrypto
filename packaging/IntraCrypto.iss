; Inno Setup script: per-user install (no administrator rights). Your data in %LOCALAPPDATA%\IntraCrypto is kept on uninstall.
[Setup]
AppId={{6E0B5E0A-9C0B-4B5E-9A53-1C2F7C6D8A41}
AppName=IntraCrypto
AppVersion=1.1.0
DefaultDirName={localappdata}\Programs\IntraCrypto
DefaultGroupName=IntraCrypto
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\installer
OutputBaseFilename=IntraCrypto-Setup
SetupIconFile=app.ico
UninstallDisplayIcon={app}\IntraCrypto.exe
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
CloseApplications=force

[Tasks]
Name: "desktopicon"; Description: "Create a desktop icon"

[Files]
Source: "..\dist\IntraCrypto\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\IntraCrypto"; Filename: "{app}\IntraCrypto.exe"
Name: "{userdesktop}\IntraCrypto"; Filename: "{app}\IntraCrypto.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\IntraCrypto.exe"; Description: "Open IntraCrypto"; Flags: nowait postinstall skipifsilent

[UninstallRun]
Filename: "{sys}\taskkill.exe"; Parameters: "/IM IntraCrypto.exe /F"; Flags: runhidden; RunOnceId: "stop"
