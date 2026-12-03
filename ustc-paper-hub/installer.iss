[Setup]
AppName=USTC Paper Hub
AppVersion=0.6.0
AppPublisher=USTC Paper Hub
DefaultDirName={autopf}\USTC Paper Hub
DefaultGroupName=USTC Paper Hub
OutputDir=dist\installer
OutputBaseFilename=USTC-Paper-Hub-Setup
Compression=lzma2
SolidCompression=yes
ArchitecturesInstallIn64BitMode=x64compatible
WizardStyle=modern
PrivilegesRequired=lowest

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "附加任务:"

[Files]
Source: "dist\USTC-Paper-Hub\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\USTC Paper Hub"; Filename: "{app}\USTC-Paper-Hub.exe"
Name: "{autodesktop}\USTC Paper Hub"; Filename: "{app}\USTC-Paper-Hub.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\USTC-Paper-Hub.exe"; Description: "立即启动 USTC Paper Hub"; Flags: nowait postinstall skipifsilent
