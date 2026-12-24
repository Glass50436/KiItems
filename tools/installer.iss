; KiItems のインストーラー(Inno Setup 7)。tools/make_installer.py から作る(直接コンパイルしない)。
; アプリの本体(KiItems_<版>.zip)は中に入れず、GitHub の Releases からダウンロードして、
; SHA-256 を確かめてから入れる。管理者の権限は要らない。
; 渡されるもの: AppVersion / AppUrl / ZipUrl / ZipName / ZipSha256 / UnpackedSize / IconFile / OutDir

#define AppName "KiItems"
#define AppExe "KiItems.exe"
; アプリ(main.py)が起動中に持つ印。bomapp/core/updater.py の MUTEX_NAME と同じにする
#define Mutex "Lightus.KiItems.Running"
; .kiitems の種類の名前。bomapp/core/file_assoc.py の PROG_ID と同じにする
#define ProgId "KiItems.PartsList"

[Setup]
AppId={{8E5B0C0B-6B0F-4E0B-9C57-2F7C1D3A9E41}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher=Glass50436 (Lightus)
AppPublisherURL={#AppUrl}
AppMutex={#Mutex}
PrivilegesRequired=lowest
DefaultDirName={autopf}\{#AppName}
DisableProgramGroupPage=yes
UninstallDisplayIcon={app}\{#AppExe}
SetupIconFile={#IconFile}
OutputDir={#OutDir}
OutputBaseFilename=KiItems-Setup
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
ArchiveExtraction=full
ChangesAssociations=yes
WizardStyle=modern
VersionInfoVersion={#AppVersion}

[Languages]
Name: "ja"; MessagesFile: "compiler:Languages\Japanese.isl"

[LangOptions]
; 決めないと Segoe UI になり、英語が基本の Windows では日本語が □ になる
ja.DialogFontName=Yu Gothic UI
ja.WelcomeFontName=Yu Gothic UI

[Tasks]
Name: "assoc"; Description: "部品リスト(.kiitems)をダブルクリックで開けるようにする"
Name: "desktopicon"; Description: "デスクトップにショートカットを作る"

[InstallDelete]
; 前の版の部品が残らないように消す(KiItems が入れたフォルダだけ)
Type: filesandordirs; Name: "{app}\_internal"
Type: filesandordirs; Name: "{app}\licenses"

[Files]
Source: "{#ZipUrl}"; DestName: "{#ZipName}"; DestDir: "{app}"; Hash: "{#ZipSha256}"; ExternalSize: {#UnpackedSize}; Flags: external download extractarchive recursesubdirs createallsubdirs ignoreversion

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppExe}"
; アプリの「更新する」では作らない(使う人が消したショートカットを、更新のたびに戻さないため)
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon; Check: not IsUpdate

[Registry]
Root: HKA; Subkey: "Software\Classes\.kiitems"; ValueType: string; ValueData: "{#ProgId}"; Flags: uninsdeletevalue uninsdeletekeyifempty; Tasks: assoc
Root: HKA; Subkey: "Software\Classes\.kiitems\OpenWithProgids"; ValueType: string; ValueName: "{#ProgId}"; ValueData: ""; Flags: uninsdeletevalue uninsdeletekeyifempty; Tasks: assoc
Root: HKA; Subkey: "Software\Classes\{#ProgId}"; ValueType: string; ValueData: "KiItems 部品リスト"; Flags: uninsdeletekey; Tasks: assoc
Root: HKA; Subkey: "Software\Classes\{#ProgId}\DefaultIcon"; ValueType: string; ValueData: "{app}\kiitems_file.ico"; Tasks: assoc
Root: HKA; Subkey: "Software\Classes\{#ProgId}\shell\open\command"; ValueType: string; ValueData: """{app}\{#AppExe}"" ""%1"""; Tasks: assoc

[Run]
Filename: "{app}\{#AppExe}"; Description: "KiItems を起動する"; Flags: nowait postinstall skipifsilent
; アプリの「更新する」から動いたときは、終わったらまた起動する
Filename: "{app}\{#AppExe}"; Flags: nowait; Check: IsUpdate

[UninstallDelete]
; 部品リスト・設定・部品データベースは別の場所にあるので、消えない
Type: filesandordirs; Name: "{app}\_internal"
Type: filesandordirs; Name: "{app}\licenses"
Type: files; Name: "{app}\{#AppExe}"
Type: files; Name: "{app}\kiitems_file.ico"
Type: files; Name: "{app}\LICENSE.md"
Type: files; Name: "{app}\はじめにお読みください.txt"
Type: dirifempty; Name: "{app}"

[Code]
function IsUpdate: Boolean;
var
  I: Integer;
begin
  Result := False;
  for I := 1 to ParamCount do
    if CompareText(ParamStr(I), '/UPDATE') = 0 then
      Result := True;
end;

{ 「更新する」から動いたときは、KiItems が閉じ終わるのを少し待つ(ほかのウィンドウが開いていれば、
  このあと AppMutex の確認で「閉じてください」と出る) }
function InitializeSetup: Boolean;
var
  I: Integer;
begin
  if IsUpdate then
    for I := 1 to 100 do begin
      if not CheckForMutexes('{#Mutex}') then
        Break;
      Sleep(100);
    end;
  Result := True;
end;
