; ─────────────────────────────────────────────────────────────
; KeanOmniscient — Inno Setup Installer Script
; ─────────────────────────────────────────────────────────────

#define MyAppName       "KeanOmniscient"
#define VersionFile     FileOpen(SourcePath + "VERSION")
#define MyAppVersion    FileRead(VersionFile)
#call FileClose(VersionFile)
#define MyAppPublisher  "Limitime"
#define MyAppURL        "https://github.com/Daozhu1007/KeanOmniscient"
#define MyAppExeName    "KeanOmniscient.exe"

[Setup]
AppId={{8F1C2D4A-6B7E-4C9A-9D21-4F0A7C3B5E10}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} v{#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}
AppUpdatesURL={#MyAppURL}
VersionInfoVersion={#MyAppVersion}
VersionInfoTextVersion={#MyAppVersion}
VersionInfoCompany={#MyAppPublisher}
VersionInfoDescription={#MyAppName} Setup
VersionInfoProductName={#MyAppName}
VersionInfoProductTextVersion={#MyAppVersion}

DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
OutputDir=.\dist
OutputBaseFilename=KeanOmniscient_v{#MyAppVersion}_Setup

SetupIconFile=.\assets\logo.ico
WizardStyle=modern
WizardSizePercent=120,120

Compression=lzma2
SolidCompression=yes
LZMAUseSeparateProcess=yes

SetupArchitecture=x64
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763

PrivilegesRequired=admin
PrivilegesRequiredOverridesAllowed=commandline
DirExistsWarning=auto
DisableProgramGroupPage=no
LicenseFile=.\DISCLAIMER.txt

UninstallDisplayName={#MyAppName} v{#MyAppVersion}
UninstallDisplayIcon={app}\{#MyAppExeName}

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "dist\{#MyAppExeName}"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\{#MyAppName}";              Filename: "{app}\{#MyAppExeName}"
Name: "{group}\{cm:UninstallProgram,{#MyAppName}}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}";        Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; \
    Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; \
    Flags: nowait postinstall skipifsilent
