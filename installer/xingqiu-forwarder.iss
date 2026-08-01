#ifndef MyAppName
#define MyAppName "星球转发助手"
#endif
#ifndef MyAppPublisher
#define MyAppPublisher "星球转发助手封闭测试"
#endif
#define MyAppExeName "星球转发助手.exe"
#ifndef MyAppVersion
#define MyAppVersion "2.0.9"
#endif
#ifndef MyAppId
#define MyAppId "{{8F72E68A-6A0C-49E7-860F-D105263134A2}"
#endif
#ifndef MyOutputBaseFilename
#define MyOutputBaseFilename "xingqiu-forwarder-2.0.9-setup"
#endif
#ifndef MyAppMutex
#define MyAppMutex "Local\XingqiuForwarderDesktop"
#endif
#ifndef MyShutdownEvent
#define MyShutdownEvent "Local\XingqiuForwarderShutdown"
#endif
#ifndef MyDataDirName
#define MyDataDirName "XingqiuForwarder"
#endif
#ifndef MyConfigDirName
#define MyConfigDirName "星球转发助手群配置"
#endif
#ifndef MyCompression
#define MyCompression "lzma2/max"
#endif
#ifndef MySolidCompression
#define MySolidCompression "yes"
#endif

[Setup]
AppId={#MyAppId}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={localappdata}\Programs\XingqiuForwarder
DefaultGroupName={#MyAppName}
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
OutputDir=..\release
OutputBaseFilename={#MyOutputBaseFilename}
Compression={#MyCompression}
SolidCompression={#MySolidCompression}
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
UninstallDisplayIcon={app}\{#MyAppExeName}
LicenseFile=..\THIRD-PARTY-NOTICES.md
CloseApplications=force
RestartApplications=no
AppMutex={#MyAppMutex}

[Languages]
Name: "chinesesimp"; MessagesFile: "ChineseSimplified.isl"

[Tasks]
Name: "startup"; Description: "登录 Windows 后自动启动"; GroupDescription: "其他选项："; Flags: checkedonce
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "其他选项："; Flags: unchecked

[Files]
Source: "..\dist\星球转发助手\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon
Name: "{userstartup}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: startup

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "启动 {#MyAppName}"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
Type: filesandordirs; Name: "{app}"

[Code]
var
  DeleteUserData: Boolean;

function HasUninstallParameter(const Name: String): Boolean;
var
  Index: Integer;
begin
  Result := False;
  for Index := 1 to ParamCount do
    if CompareText(ParamStr(Index), Name) = 0 then
    begin
      Result := True;
      Exit;
    end;
end;

procedure StopRunningApplicationForUninstall;
var
  Attempt: Integer;
  ResultCode: Integer;
begin
  if not CheckForMutexes('{#MyAppMutex}') then
    Exit;

  if not UninstallSilent then
    MsgBox('检测到星球转发助手仍在运行。卸载程序将先安全退出软件，再继续卸载。',
      mbInformation, MB_OK);

  if FileExists(ExpandConstant('{app}\{#MyAppExeName}')) then
    Exec(ExpandConstant('{app}\{#MyAppExeName}'),
      'shutdown --event-name "{#MyShutdownEvent}"', ExpandConstant('{app}'),
      SW_HIDE, ewWaitUntilTerminated, ResultCode);

  for Attempt := 1 to 40 do
  begin
    if not CheckForMutexes('{#MyAppMutex}') then
      Exit;
    Sleep(250);
  end;
  { If cooperative shutdown did not finish, AppMutex shows the standard
    close-the-application prompt and blocks unsafe uninstall. }
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  CleanupParameters: String;
  CleanupResult: Integer;
begin
  if CurUninstallStep = usAppMutexCheck then
  begin
    StopRunningApplicationForUninstall;
    Exit;
  end;

  if CurUninstallStep = usUninstall then
  begin
    DeleteUserData := HasUninstallParameter('/CLEARDATA');
    if not UninstallSilent then
      DeleteUserData := MsgBox(
        '是否同时清除本机当前用户的全部星球转发助手配置、知识星球系统凭据、网页登录状态、记录和图片？',
        mbConfirmation, MB_YESNO) = IDYES;

    CleanupParameters := 'uninstall-cleanup';
    if DeleteUserData then
      CleanupParameters := CleanupParameters + ' --clear-credentials';
    CleanupResult := 0;
    if (not Exec(ExpandConstant('{app}\{#MyAppExeName}'), CleanupParameters,
      ExpandConstant('{app}'), SW_HIDE, ewWaitUntilTerminated, CleanupResult)) or
      (CleanupResult <> 0) then
    begin
      Log('卸载前后台任务或系统凭据清理失败，退出码：' + IntToStr(CleanupResult));
      if not UninstallSilent then
        MsgBox('部分后台任务或知识星球系统凭据未能自动清除。卸载将继续，但不会把本次清理标记为完全成功。',
          mbError, MB_OK);
    end;
  end;

  if (CurUninstallStep = usPostUninstall) and DeleteUserData then
  begin
    DelTree(ExpandConstant('{localappdata}\{#MyDataDirName}'), True, True, True);
    DelTree(ExpandConstant('{userdocs}\{#MyConfigDirName}'), True, True, True);
  end;
end;
