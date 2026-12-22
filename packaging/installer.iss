#ifndef Version
  #define Version "0.0.0"
#endif
[Setup]
AppId=Utabako.Utabako
AppName=Utabako
AppVersion={#Version}
DefaultDirName={localappdata}\Programs\Utabako
DefaultGroupName=Utabako
PrivilegesRequired=lowest
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\dist
OutputBaseFilename=Utabako-Setup-{#Version}
SetupIconFile=..\app\gui\assets\utabako.ico
UninstallDisplayIcon={app}\utabako.exe
Compression=lzma2
SolidCompression=yes
[Tasks]
Name: desktopicon; Description: "Create a desktop shortcut"
[Files]
Source: "..\dist\Utabako\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion
[Icons]
Name: "{group}\Utabako"; Filename: "{app}\utabako.exe"
Name: "{userdesktop}\Utabako"; Filename: "{app}\utabako.exe"; Tasks: desktopicon
[Run]
Filename: "{app}\utabako.exe"; Description: "Start Utabako"; Flags: nowait postinstall skipifsilent
