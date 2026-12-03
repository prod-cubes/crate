; The Windows installer for crate (Inno Setup 6). The GitHub build makes it from the PyInstaller folder build:
;   ISCC.exe /DAppVersion=1.3 crate.iss      ->  dist\crate-windows-setup.exe
; It installs for the current user only (no administrator prompt), adds a Start menu entry (and a desktop shortcut if
; ticked) and an uninstaller in Settings > Apps. Your library and settings live in %APPDATA%\crate and are never touched.

#ifndef AppVersion
  #define AppVersion "0.0"
#endif

[Setup]
AppId={{6131AEFA-A0D8-4FA8-9AF2-912BB974D61C}
AppName=crate
AppVersion={#AppVersion}
AppVerName=crate {#AppVersion}
AppPublisher=CUBES
AppPublisherURL=https://cubes.ltd
AppSupportURL=https://github.com/prod-cubes/crate
DefaultDirName={autopf}\crate
DefaultGroupName=crate
DisableProgramGroupPage=yes
DisableDirPage=auto
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=dist
OutputBaseFilename=crate-windows-setup
SetupIconFile=app.ico
UninstallDisplayIcon={app}\crate.exe
UninstallDisplayName=crate
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[InstallDelete]
; an update replaces the program files completely, so nothing from an older version is left behind
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "dist\crate\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\crate"; Filename: "{app}\crate.exe"
Name: "{autodesktop}\crate"; Filename: "{app}\crate.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\crate.exe"; Description: "{cm:LaunchProgram,crate}"; Flags: nowait postinstall skipifsilent
