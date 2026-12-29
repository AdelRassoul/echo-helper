; Installs for the current user only, so Windows never asks for an administrator.
#define AppVersion GetEnv("ECHO_VERSION")

[Setup]
AppId={{8C4C2C0B-7E0B-4C1B-9B1E-ECB0A7D51A10}
AppName=Echo
AppVersion={#AppVersion}
AppPublisher=Adel Rassoul
AppPublisherURL=https://echo-mu-beryl.vercel.app
DefaultDirName={localappdata}\Programs\Echo
DisableProgramGroupPage=yes
DisableDirPage=yes
DisableReadyPage=yes
PrivilegesRequired=lowest
OutputDir=..\dist
OutputBaseFilename=EchoSetup
SetupIconFile=echo.ico
UninstallDisplayIcon={app}\EchoHelper.exe
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible

[Languages]
#if FileExists(CompilerPath + "\Languages\Arabic.isl")
Name: "ar"; MessagesFile: "compiler:Languages\Arabic.isl"
#endif
Name: "en"; MessagesFile: "compiler:Default.isl"

[Files]
Source: "..\dist\EchoHelper\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion

[Icons]
Name: "{userprograms}\Echo"; Filename: "{app}\EchoHelper.exe"

[Registry]
; starts quietly with Windows
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "EchoHelper"; ValueData: """{app}\EchoHelper.exe"" --background"; Flags: uninsdeletevalue
; lets the site start it if it was stopped: echo-helper://start
Root: HKCU; Subkey: "Software\Classes\echo-helper"; ValueType: string; ValueData: "URL:Echo helper"; Flags: uninsdeletekey
Root: HKCU; Subkey: "Software\Classes\echo-helper"; ValueType: string; ValueName: "URL Protocol"; ValueData: ""
Root: HKCU; Subkey: "Software\Classes\echo-helper\shell\open\command"; ValueType: string; ValueData: """{app}\EchoHelper.exe"" --background"

[Run]
Filename: "{app}\EchoHelper.exe"; Parameters: "--background"; Flags: nowait

[UninstallRun]
Filename: "{sys}\taskkill.exe"; Parameters: "/F /IM EchoHelper.exe"; Flags: runhidden; RunOnceId: "StopEcho"

[Code]
// The writer's work is in the Echo folder of the user profile, which neither installing nor removing touches.
function PrepareToInstall(var NeedsRestart: Boolean): String;
var Code: Integer;
begin
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /IM EchoHelper.exe', '', SW_HIDE, ewWaitUntilTerminated, Code);
  Result := '';
end;
