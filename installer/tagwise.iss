; Inno Setup: gera dist\Tagwise-Setup-<versão>.exe
; Instala na pasta do usuário (sem pedir administrador), o que permite atualizar em silêncio.
#ifndef AppVersion
  #define AppVersion "1.0.0"
#endif

[Setup]
AppId={{6E2B7C1A-4F3D-4B8E-9A51-7C2D9E0F1A33}
AppName=Tagwise
AppVersion={#AppVersion}
AppVerName=Tagwise {#AppVersion}
AppPublisher=Tagwise
DefaultDirName={localappdata}\Programs\Tagwise
DefaultGroupName=Tagwise
DisableProgramGroupPage=yes
; menos telas: a pasta do programa já é a certa (dá para trocar com /DIR=)
DisableDirPage=yes
DisableReadyPage=yes
PrivilegesRequired=lowest
OutputDir=..\dist
OutputBaseFilename=Tagwise-Setup-{#AppVersion}
SetupIconFile=tagwise.ico
UninstallDisplayIcon={app}\Tagwise.exe
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
CloseApplications=force
RestartApplications=no
ShowLanguageDialog=auto

[Languages]
Name: "en"; MessagesFile: "compiler:Default.isl"
Name: "pt"; MessagesFile: "compiler:Languages\BrazilianPortuguese.isl"
Name: "es"; MessagesFile: "compiler:Languages\Spanish.isl"

[CustomMessages]
en.Uninst=Uninstall Tagwise
pt.Uninst=Desinstalar Tagwise
es.Uninst=Desinstalar Tagwise

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "..\dist\Tagwise\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[InstallDelete]
; remove arquivos de versões antigas antes de copiar os novos
Type: filesandordirs; Name: "{app}\_internal"

[Icons]
Name: "{group}\Tagwise"; Filename: "{app}\Tagwise.exe"
Name: "{group}\{cm:Uninst}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\Tagwise"; Filename: "{app}\Tagwise.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\Tagwise.exe"; Description: "{cm:LaunchProgram,Tagwise}"; Flags: nowait postinstall skipifsilent
; na atualização silenciosa (/SILENT) o app reabre sozinho
Filename: "{app}\Tagwise.exe"; Flags: nowait; Check: WizardSilent
