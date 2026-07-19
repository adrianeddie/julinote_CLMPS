; Julinote setup wizard
; Bundles the four standalone apps (built by build.ps1 via PyInstaller)
; and lets whoever is installing pick which one(s) belong on this machine.

#define MyAppName "Julinote"
#define MyAppVersion "1.0"
#define MyAppPublisher "UMET Technologies"

[Setup]
AppId={{6C7B7B3E-1B7B-4C6E-9C4E-6B6C6B6C6B6C}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={localappdata}\{#MyAppName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
; Per-user install under %LocalAppData% - no admin rights needed, important
; for restricted school lab accounts.
PrivilegesRequired=lowest
OutputDir=..\installer_output
OutputBaseFilename=JulinoteSetup
SetupIconFile=..\assets\icons\julinote.ico
Compression=lzma2
SolidCompression=yes
WizardStyle=modern

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Components]
Name: "server";  Description: "Server (run on the machine that hosts the shared database)"
Name: "teacher"; Description: "Economics Teacher app"
Name: "ict";     Description: "ICT Department receiver"
Name: "student"; Description: "Student app"

[Tasks]
Name: "startupserver"; Description: "Start Julinote Server automatically when Windows starts"; Components: server; GroupDescription: "Startup options:"
Name: "startupict"; Description: "Start ICT Receiver automatically when Windows starts"; Components: ict; GroupDescription: "Startup options:"

[Files]
Source: "..\dist\server\*";   DestDir: "{app}\Server";  Components: server;  Flags: recursesubdirs ignoreversion
Source: "..\dist\teacher\*";  DestDir: "{app}\Teacher"; Components: teacher; Flags: recursesubdirs ignoreversion
Source: "..\dist\receiver\*"; DestDir: "{app}\ICT";     Components: ict;     Flags: recursesubdirs ignoreversion
Source: "..\dist\student\*";  DestDir: "{app}\Student"; Components: student; Flags: recursesubdirs ignoreversion

[Icons]
Name: "{group}\Julinote Server";  Filename: "{app}\Server\server.exe";   Components: server
Name: "{group}\Julinote Teacher"; Filename: "{app}\Teacher\teacher.exe"; Components: teacher
Name: "{group}\Julinote ICT Receiver"; Filename: "{app}\ICT\receiver.exe"; Components: ict
Name: "{group}\Julinote Student"; Filename: "{app}\Student\student.exe"; Components: student
Name: "{userstartup}\Julinote ICT Receiver"; Filename: "{app}\ICT\receiver.exe"; Tasks: startupict
; server.exe is built --windowed (see build.ps1) - it never creates a
; window at all, so there's nothing left to minimize.
Name: "{userstartup}\Julinote Server"; Filename: "{app}\Server\server.exe"; Tasks: startupserver

[Run]
Filename: "{app}\Server\server.exe";   Description: "Launch Julinote Server";       Flags: nowait postinstall skipifsilent; Components: server
Filename: "{app}\Teacher\teacher.exe"; Description: "Launch Julinote Teacher";      Flags: nowait postinstall skipifsilent; Components: teacher
Filename: "{app}\ICT\receiver.exe";    Description: "Launch Julinote ICT Receiver"; Flags: nowait postinstall skipifsilent; Components: ict
Filename: "{app}\Student\student.exe"; Description: "Launch Julinote Student";      Flags: nowait postinstall skipifsilent; Components: student

[Code]
// The installer itself runs per-user with no admin rights (see
// PrivilegesRequired above - important for restricted school lab
// accounts), but opening inbound firewall ports needs Administrator.
// So instead of elevating the whole install, we shell out to netsh with
// the 'runas' verb just for this one step - one UAC prompt, only when
// the server component is selected, and only for the ports the server
// actually needs (see config.py: SERVER_PORT, UPDATE_HTTP_PORT,
// DISCOVERY_PORT). If the prompt is declined, install still succeeds;
// server.py also retries this itself on every startup (best-effort,
// same reason), and the README documents the manual fallback.
procedure AddFirewallRules;
var
  ResultCode: Integer;
begin
  ShellExec('runas', 'netsh.exe',
    'advfirewall firewall add rule name="Julinote Server" dir=in action=allow protocol=TCP localport=5555,5557',
    '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  ShellExec('runas', 'netsh.exe',
    'advfirewall firewall add rule name="Julinote Server (Discovery)" dir=in action=allow protocol=UDP localport=55556',
    '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if (CurStep = ssPostInstall) and WizardIsComponentSelected('server') then
    AddFirewallRules;
end;

[UninstallRun]
; Best-effort cleanup - same elevation caveat as install; a leftover
; allow rule for a removed app is a minor nuisance, not a security hole,
; so silent failure here is fine.
Filename: "netsh.exe"; Parameters: "advfirewall firewall delete rule name=""Julinote Server"""; Flags: runhidden; Components: server; RunOnceId: "DelFirewallRuleTCP"
Filename: "netsh.exe"; Parameters: "advfirewall firewall delete rule name=""Julinote Server (Discovery)"""; Flags: runhidden; Components: server; RunOnceId: "DelFirewallRuleUDP"
