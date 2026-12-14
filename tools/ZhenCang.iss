#define MyAppName "帧藏"
#define MyAppVersion "1.0.53"
#define MyAppExeName "ZhenCang.exe"
#define MySourceDir "E:\视觉参考资产库"

[Setup]
AppId={{B76FF4A1-6E0C-4D12-9D8E-3A361D0C8847}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyAppName}
VersionInfoDescription={#MyAppName} Windows 客户端安装程序
VersionInfoProductName={#MyAppName}
VersionInfoVersion={#MyAppVersion}
DefaultDirName={localappdata}\Programs\帧藏
DefaultGroupName=帧藏
DisableDirPage=no
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=commandline dialog
; 升级必须装回原来的目录：以前设成 no，每次默认落到 %LOCALAPPDATA%\Programs\帧藏，
; 已经装在别的盘的用户一升级就变成两份程序，新旧抢 8948 端口。
; 这里改成沿用上次登记路径；万一历史记录是 %TEMP% 这种不靠谱的位置，
; 在 InitializeWizard 里会改回默认目录。
UsePreviousAppDir=yes
OutputDir=D:\智能\帧藏
OutputBaseFilename=帧藏_Setup_1.0.53
SetupIconFile={#MySourceDir}\web\ZhenCang.ico
UninstallDisplayIcon={app}\ZhenCang.exe
Compression=lzma2/max
; 上千个小文件逐个解压最慢：开成单流压缩，安装时一口气铺开，明显快一截
SolidCompression=yes
; 单文件安装包：用户明确不要旁边那个 -1.bin。载荷全部压进一个 exe，
; 代价是首次双击时杀软要先扫整个包，比拆卷慢一点，但只有「一个文件」要拷要传。
DiskSpanning=no
WizardStyle=modern
; CloseApplications 会用 Restart Manager 全机扫一遍占用（几十秒），
; 我们自己在 CurStepChanged 里 taskkill 自己的进程就够了，这里关掉
CloseApplications=no
RestartApplications=no
MinVersion=10.0
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible

; 安装向导改成简体中文（第一条即默认语言，不再弹语言选择框）
[Languages]
Name: "chs"; MessagesFile: "ChineseSimplified.isl"

[InstallDelete]
; 音源目录按本次安装包整份覆盖：旧版本里多余的 .js（比如已下架的源）不删掉会一直挂在宿主里
Type: filesandordirs; Name: "{app}\lx-sources"

[Files]
Source: "{#MySourceDir}\dist\ZhenCang\*"; DestDir: "{app}"; Flags: ignoreversion overwritereadonly recursesubdirs createallsubdirs
Source: "{#MySourceDir}\tools\client-host\ZhenCang.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#MySourceDir}\tools\bili-host\Microsoft.Web.WebView2.Core.dll"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#MySourceDir}\tools\bili-host\Microsoft.Web.WebView2.WinForms.dll"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#MySourceDir}\tools\bili-host\WebView2Loader.dll"; DestDir: "{app}"; Flags: ignoreversion
Source: "C:\Program Files\nodejs\node.exe"; DestDir: "{app}\runtime\node"; Flags: ignoreversion
Source: "{#MySourceDir}\tools\bili-host\BiliHost.exe"; DestDir: "{app}\tools\bili-host"; Flags: ignoreversion
Source: "{#MySourceDir}\tools\bili-host\Microsoft.Web.WebView2.Core.dll"; DestDir: "{app}\tools\bili-host"; Flags: ignoreversion
Source: "{#MySourceDir}\tools\bili-host\Microsoft.Web.WebView2.WinForms.dll"; DestDir: "{app}\tools\bili-host"; Flags: ignoreversion
Source: "{#MySourceDir}\tools\bili-host\WebView2Loader.dll"; DestDir: "{app}\tools\bili-host"; Flags: ignoreversion
Source: "{#MySourceDir}\tools\zed-dock\ZedDock.exe"; DestDir: "{app}\tools\zed-dock"; Flags: ignoreversion
Source: "{#MySourceDir}\tools\douyin\*.js"; DestDir: "{app}\tools\douyin"; Flags: ignoreversion
Source: "{#MySourceDir}\tools\zcsync\zcsync.js"; DestDir: "{app}\tools\zcsync"; Flags: ignoreversion
Source: "{#MySourceDir}\tools\zcsync\zcsync.vbs"; DestDir: "{app}\tools\zcsync"; Flags: ignoreversion
Source: "{#MySourceDir}\tools\anime-republic\*"; DestDir: "{app}\tools\anime-republic"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#MySourceDir}\lx-sources\*.js"; DestDir: "{app}\lx-sources"; Flags: ignoreversion
Source: "{#MySourceDir}\lx-sources\*.bat"; DestDir: "{app}\lx-sources"; Flags: ignoreversion
Source: "{#MySourceDir}\web\ZhenCang.ico"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#MySourceDir}\tools\warmup.ps1"; DestDir: "{app}\tools"; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\帧藏"; Filename: "{app}\{#MyAppExeName}"; WorkingDir: "{app}"; IconFilename: "{app}\ZhenCang.ico"; AppUserModelID: "ZhenCang.Client"
Name: "{autodesktop}\帧藏"; Filename: "{app}\{#MyAppExeName}"; WorkingDir: "{app}"; IconFilename: "{app}\ZhenCang.ico"; AppUserModelID: "ZhenCang.Client"
Name: "{userstartup}\帧藏-标签文件夹同步"; Filename: "{sys}\wscript.exe"; Parameters: "//B ""{app}\tools\zcsync\zcsync.vbs"""; WorkingDir: "{app}"; Flags: createonlyiffileexists

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "启动帧藏"; WorkingDir: "{app}"; Flags: nowait postinstall unchecked
Filename: "{sys}\wscript.exe"; Parameters: "//B ""{app}\tools\zcsync\zcsync.vbs"""; Description: "启动标签文件夹同步"; Flags: nowait postinstall runhidden skipifsilent unchecked

[Code]
var
  StoragePage: TInputDirWizardPage;
  UninstallCanClean: Boolean;
  PreservedPath: String;
  ExistingRoot: String;      // 升级时读到的旧素材目录，读到就不再让人重选

function ReadLibraryRoot(const Dir: String): String;
var
  Lines: TArrayOfString;
  File: String;
begin
  Result := '';
  if Trim(Dir) = '' then Exit;
  File := RemoveBackslashUnlessRoot(Dir) + '\data_home\library_root.txt';
  if not FileExists(File) then Exit;
  if LoadStringsFromFile(File, Lines) and (GetArrayLength(Lines) > 0) then
    Result := Trim(Lines[0]);
end;

function NormalDir(const Value: String): String;
begin
  Result := Lowercase(RemoveBackslashUnlessRoot(Trim(Value)));
end;

function DirInside(const PathValue, RootValue: String): Boolean;
var
  P, R: String;
begin
  P := NormalDir(PathValue);
  R := NormalDir(RootValue);
  Result := (P = R) or ((Length(P) > Length(R)) and
    (Copy(P, 1, Length(R) + 1) = R + '\'));
end;

procedure InitializeWizard();
var
  DefaultDir: String;
begin
  // 历史遗留：早期测试把程序装进过 %TEMP%，那目录会被系统清掉。
  // 上次路径落在临时目录里就不认了，回到默认位置。
  if Pos('\temp\', NormalDir(WizardForm.DirEdit.Text)) > 0 then
  begin
    DefaultDir := ExpandConstant('{localappdata}\Programs\帧藏');
    WizardForm.DirEdit.Text := DefaultDir;
  end;

  ExistingRoot := ReadLibraryRoot(WizardForm.DirEdit.Text);

  StoragePage := CreateInputDirPage(wpSelectDir,
    '选择素材储存目录', '上传的图片、视频、音乐和文档保存在哪里？',
    '请选择程序外的可写目录。以后也可以在软件「设置」中修改，旧文件不会自动搬动。', False,
    SetupMessage(msgNewFolderName));
  StoragePage.Add('素材目录：');
  if ExistingRoot <> '' then
    StoragePage.Values[0] := ExistingRoot       // 升级：沿用上次的素材目录，页面直接跳过
  else
  begin
    StoragePage.Values[0] := ExpandConstant('{param:STORAGE|}');
    if Trim(StoragePage.Values[0]) = '' then
      StoragePage.Values[0] := ExpandConstant('{userdocs}\帧藏素材');
  end;
end;

function ShouldSkipPage(PageID: Integer): Boolean;
begin
  // 升级场景（旧素材目录读到了）就不必再问一遍，直接下一步装完
  Result := (PageID = StoragePage.ID) and (Trim(ExistingRoot) <> '');
end;

function NextButtonClick(CurPageID: Integer): Boolean;
begin
  Result := True;
  if CurPageID = StoragePage.ID then
  begin
    if Trim(StoragePage.Values[0]) = '' then
    begin
      MsgBox('请选择素材储存目录。', mbError, MB_OK);
      Result := False;
    end
    else if DirInside(StoragePage.Values[0], ExpandConstant('{app}')) then
    begin
      MsgBox('素材库不能放在程序安装目录内，请另选目录，避免升级或卸载时误删。', mbError, MB_OK);
      Result := False;
    end;
  end;
end;

procedure KillOwnNode(const Root: String);
var
  ps, f: String;
  rc: Integer;
begin
  // lx 的 node 宿主（runtime\node\node.exe 跑 lx-sources\_host.js）在客户端被强杀时
  // 会变成孤儿，一直占着 node.exe，覆盖安装时改名失败（错误 183）→ 静默模式直接回滚。
  // 不能按路径匹配（安装目录可能含中文，脚本文件写不进 UTF-8），
  // 也不能 '/IM node.exe' 全杀（会误伤机器上别的 node 程序）。
  // 改用命令行特征 '_host.js' —— 只有帧藏这个宿主带这个参数，且是纯 ASCII。
  f := ExpandConstant('{tmp}\zc_kill_node.ps1');
  ps := '$ErrorActionPreference="SilentlyContinue"' + #13#10
    + 'Get-CimInstance Win32_Process -Filter "Name=''node.exe''" | '
    + 'Where-Object { $_.CommandLine -and $_.CommandLine -like ''*_host.js*'' } | '
    + 'ForEach-Object { Stop-Process -Id $_.ProcessId -Force }';
  if SaveStringToFile(f, ps, False) then
    Exec('powershell.exe',
      '-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "' + f + '"',
      '', SW_HIDE, ewWaitUntilTerminated, rc);
end;

procedure StopProcessesUnder(const Root: String);
var
  ResultCode: Integer;
  I: Integer;
begin
  // 以前用 WMI 把全机进程逐个查 ExecutablePath，进程一多就要卡二三十秒，
  // 安装/升级时进度条迟迟不动。这里只结束我们自己的几个进程，秒级完成。
  for I := 1 to 2 do
  begin
    try
      Exec('taskkill.exe',
        '/F /T /IM ZhenCang.exe /IM ZhenCangServer.exe /IM BiliHost.exe /IM ZedDock.exe',
        '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
    except
    end;
    Sleep(450);
  end;
  KillOwnNode(Root);
  Sleep(300);
end;

function PreserveStorageUnder(const Root: String): Boolean;
var
  StorageDir, PreserveDir: String;
begin
  Result := True;
  StorageDir := '';
  if DirExists(Root + '\data_home\素材库') then
    StorageDir := Root + '\data_home\素材库';
  if (StorageDir = '') or (not DirExists(StorageDir)) or (not DirInside(StorageDir, Root)) then Exit;
  if NormalDir(StorageDir) = NormalDir(Root) then
  begin
    Result := False;
    Exit;
  end;
  PreserveDir := Root + '_素材保留';
  if DirExists(PreserveDir) or FileExists(PreserveDir) then
    PreserveDir := Root + '_素材保留_' + GetDateTimeString('yyyymmddhhnnss', ':', ':');
  if RenameFile(StorageDir, PreserveDir) then
  begin
    PreservedPath := PreserveDir;
    Result := True;
  end
  else Result := False;
end;

procedure WarmUp; forward;

procedure CurStepChanged(CurStep: TSetupStep);
var
  Root, OldRoot: String;
begin
  if CurStep = ssInstall then StopProcessesUnder(ExpandConstant('{app}'));
  if CurStep = ssPostInstall then
  begin
    Root := Trim(StoragePage.Values[0]);
    if Trim(ExistingRoot) <> '' then Root := ExistingRoot;   // 页面被跳过时以旧配置为准
    ForceDirectories(Root);
    ForceDirectories(ExpandConstant('{app}\data_home'));
    if not SaveStringToFile(ExpandConstant('{app}\data_home\library_root.txt'), Root + #13#10, False) then
      RaiseException('无法保存素材目录配置，请检查目录写入权限。');
    OldRoot := ExpandConstant('{localappdata}\Programs\帧藏');
    if DirExists(OldRoot) and (NormalDir(OldRoot) <> NormalDir(ExpandConstant('{app}'))) then
    begin
      StopProcessesUnder(OldRoot);
      if PreserveStorageUnder(OldRoot) then DelTree(OldRoot, True, True, True);
    end;
    WarmUp;
  end;
end;

// 安装收尾时把客户端跑一遍（跑完自动退出）：杀软对新程序的一次性全量扫描、
// 系统文件缓存都在这一步处理掉。用户第一次真正启动就是 1~2 秒，
// 而不是盯着「正在启动」等半分钟。
procedure WarmUp;
var
  ProgressPage: TOutputProgressWizardPage;
  ResultCode: Integer;
  Script: String;
begin
  Script := ExpandConstant('{app}\tools\warmup.ps1');
  if not FileExists(Script) then exit;
  ProgressPage := CreateOutputProgressPage('正在优化启动速度',
    '首次安装需要让系统把两千多个新文件扫一遍、预读一次，大约 30~60 秒。完成后启动只要几秒。');
  ProgressPage.SetText('正在预热组件…', '安装已完成，请稍候');
  ProgressPage.SetProgress(0, 100);
  ProgressPage.Show;
  try
    Exec('powershell.exe',
      '-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "' + Script + '"',
      ExpandConstant('{app}'), SW_HIDE, ewWaitUntilTerminated, ResultCode);
    ProgressPage.SetProgress(100, 100);
  finally
    ProgressPage.Hide;
  end;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Root: String;
begin
  Root := ExpandConstant('{app}');
  if CurUninstallStep = usUninstall then
  begin
    StopProcessesUnder(Root);
    UninstallCanClean := PreserveStorageUnder(Root);
  end;
  if CurUninstallStep = usPostUninstall then
  begin
    if UninstallCanClean then
    begin
      DelTree(Root, True, True, True);
      if PreservedPath <> '' then
        MsgBox('程序已卸载。原安装目录内的素材已保留到：'#13#10 + PreservedPath, mbInformation, MB_OK);
    end
    else MsgBox('检测到素材目录无法安全移动，因此未强制删除程序目录。请备份素材后手动清理。', mbInformation, MB_OK);
  end;
end;
