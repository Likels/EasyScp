#define MyAppName "Android Mirror"
#ifndef MyAppVersion
#define MyAppVersion "dev"
#endif
#define MyAppPublisher "Open Source"
#define MyAppExeName "AndroidMirror.exe"

[Setup]
AppId={{36E74B5A-28C1-4D91-91B5-3C8E2AC6D4D5}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={autopf}\Android Mirror
DefaultGroupName=Android Mirror
DisableProgramGroupPage=yes
OutputDir=..\release
OutputBaseFilename=AndroidMirror-windows-x86_64-setup-{#MyAppVersion}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
UninstallDisplayIcon={app}\{#MyAppExeName}

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a &desktop shortcut"; GroupDescription: "Additional icons:"; Flags: unchecked

[Files]
Source: "..\dist\AndroidMirror.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\README.md"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\Android Mirror"; Filename: "{app}\{#MyAppExeName}"
Name: "{group}\Uninstall Android Mirror"; Filename: "{uninstallexe}"
Name: "{autodesktop}\Android Mirror"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "Launch Android Mirror"; Flags: nowait postinstall skipifsilent
