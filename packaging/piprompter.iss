; Inno Setup's recipe for the installer. Run by packaging/build_windows.py: ISCC /DAppVersion=0.15.0 packaging\piprompter.iss
; For one person, so no administrator is asked for. Settings, scripts and recordings are in %USERPROFILE%\PiPrompter: nothing
; here ever touches them, the uninstaller included. An open PiPrompter is never ended by force: it may be in the middle of a read.

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#define AppName "PiPrompter"
#define AppExe "PiPrompter.exe"

[Setup]
AppId={{C2C6B0E4-5E0B-4C0B-8E52-7B1F6C3A9D15}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher=GORILLAGEAR
AppPublisherURL=https://github.com/sleeypyshoes/PiPrompter
DefaultDirName={localappdata}\Programs\{#AppName}
DisableDirPage=yes
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=..\dist
OutputBaseFilename=PiPrompter-Setup-{#AppVersion}
SetupIconFile=piprompter.ico
UninstallDisplayIcon={app}\{#AppExe}
UninstallDisplayName={#AppName}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=no
VersionInfoVersion={#AppVersion}
VersionInfoProductName={#AppName}

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "..\dist\PiPrompter\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppExe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExe}"; Description: "{cm:LaunchProgram,{#AppName}}"; Flags: nowait postinstall skipifsilent

[UninstallRun]
; Takes this copy out of the list the suite's other apps look in (suite.py)
Filename: "{app}\{#AppExe}"; Parameters: "--uninstalled"; Flags: runhidden; RunOnceId: "Uninstalled"

[Code]
const
  AppMutex = 'PiPrompterRunning';
  StillOpen = 'PiPrompter is still open. Close its window, then try again. Nothing was changed.';

var
  { the previous version's files, moved aside until the new ones are in }
  OldFiles: String;
  Installed: Boolean;

{ Wait for an open PiPrompter to be closed. False if it isn't. }
function Closed(Silent: Boolean): Boolean;
var
  I: Integer;
begin
  I := 0;
  while CheckForMutexes(AppMutex) and (I < 20) do
  begin
    Sleep(500);
    I := I + 1;
  end;
  while CheckForMutexes(AppMutex) and not Silent do
    if MsgBox('PiPrompter is still open. Close its window, then press OK.', mbInformation, MB_OKCANCEL) = IDCANCEL then
      Break;
  Result := not CheckForMutexes(AppMutex);
end;

function InitializeSetup(): Boolean;
begin
  Result := Closed(WizardSilent);
end;

{ The previous version's files are moved aside, not written over. Windows refuses while any of them is in use, so this is also
  the test that the app has really gone, and nothing has been changed if it hasn't. }
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Internal: String;
  I: Integer;
begin
  Result := '';
  Internal := ExpandConstant('{app}\_internal');
  if not DirExists(Internal) then
    Exit;
  OldFiles := Internal + '.old';
  DelTree(OldFiles, True, True, True);
  for I := 0 to 39 do
  begin
    if RenameFile(Internal, OldFiles) then
      Exit;
    Sleep(500);
  end;
  OldFiles := '';
  Result := StillOpen;
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if (CurStep = ssPostInstall) and FileExists(ExpandConstant('{app}\_internal\autocue\static\index.html')) then
  begin
    Installed := True;
    if OldFiles <> '' then
      DelTree(OldFiles, True, True, True);
  end;
end;

{ Stopped partway: the previous version is put back }
procedure DeinitializeSetup();
var
  Internal: String;
begin
  if Installed or (OldFiles = '') or not DirExists(OldFiles) then
    Exit;
  Internal := ExpandConstant('{app}\_internal');
  DelTree(Internal, True, True, True);
  RenameFile(OldFiles, Internal);
end;

function InitializeUninstall(): Boolean;
begin
  Result := Closed(UninstallSilent);
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if (CurUninstallStep = usPostUninstall) and not UninstallSilent then
    MsgBox('Your scripts, recordings and settings are kept, in ' + ExpandConstant('{%USERPROFILE}') + '\PiPrompter. Delete that folder yourself if you want them gone too.', mbInformation, MB_OK);
end;
