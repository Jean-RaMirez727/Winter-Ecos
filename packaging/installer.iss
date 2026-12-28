; Instalador de Winter Ecos (Inno Setup 7, compatible con 6: https://jrsoftware.org/isinfo.php)
; Lo compila build.ps1 automáticamente si Inno Setup está instalado.
;
; Asistente clásico de Windows: Bienvenida > Licencia > Carpeta > Tareas > Listo > Finalizar.
; Se instala en "Archivos de programa" (pide permiso de administrador una vez, como cualquier
; programa). La configuración y los registros de cada usuario quedan en %LOCALAPPDATA%\WinterEcos:
; Archivos de programa es de solo lectura para el programa, y así debe ser.

#define AppName "Winter Ecos"
#define AppVersion "1.1.0"
#define AppExe "WinterEcos.exe"
#define FirewallRule "Winter Ecos"

[Setup]
AppId={{6F1C2B7E-3D4A-4E8B-9C21-7A5E0D4B9F13}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher=Winter
VersionInfoVersion={#AppVersion}
VersionInfoCompany=Winter
VersionInfoDescription=Instalador de {#AppName}
VersionInfoProductName={#AppName}

; ---- instalación normal en Archivos de programa
PrivilegesRequired=admin
DefaultDirName={autopf}\{#AppName}
DefaultGroupName={#AppName}
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible

; ---- páginas del asistente
DisableWelcomePage=no
LicenseFile=LICENCIA.txt
DisableDirPage=no
DisableProgramGroupPage=yes
DisableReadyPage=no
DisableFinishedPage=no
InfoAfterFile=PRIMER_USO.txt
WizardStyle=modern

; ---- apariencia y salida
SetupIconFile=winter-ecos.ico
UninstallDisplayIcon={app}\{#AppExe}
UninstallDisplayName={#AppName}
OutputDir=..\dist
OutputBaseFilename=WinterEcos-Instalador-{#AppVersion}
Compression=lzma2/max
SolidCompression=yes

; Si Winter Ecos está abierto al instalar o desinstalar, el asistente pide cerrarlo
; (mismo nombre de mutex que usa server.py para evitar dos copias abiertas).
AppMutex=WinterEcos.Instance
CloseApplications=yes

[Languages]
Name: "spanish"; MessagesFile: "compiler:Languages\Spanish.isl"

[Tasks]
; Sin el indicador "unchecked": la casilla aparece marcada por defecto.
Name: "desktopicon"; Description: "Crear un acceso directo en el escritorio"; GroupDescription: "Accesos directos:"

[Files]
Source: "..\dist\WinterEcos\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion
Source: "LEEME.txt"; DestDir: "{app}"; Flags: ignoreversion
Source: "LICENCIA.txt"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExe}"
Name: "{group}\Léeme"; Filename: "{app}\LEEME.txt"
Name: "{group}\Desinstalar {#AppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon

[Run]
; Firewall: permitir conexiones entrantes SOLO en redes privadas (casa, oficina).
; En redes públicas (cafeterías, aeropuertos) Winter Ecos queda bloqueado: es lo seguro.
; Primero se borra la regla por si es una reinstalación, para no duplicarla.
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=""{#FirewallRule}"""; Flags: runhidden waituntilterminated
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall add rule name=""{#FirewallRule}"" dir=in action=allow program=""{app}\{#AppExe}"" enable=yes profile=private"; StatusMsg: "Configurando el acceso desde la red local..."; Flags: runhidden waituntilterminated
; Abrir el programa al terminar, como el usuario normal (no como administrador):
; así su configuración se guarda en su propia carpeta de usuario.
Filename: "{app}\{#AppExe}"; Description: "Abrir {#AppName} ahora"; Flags: nowait postinstall skipifsilent runasoriginaluser

[UninstallRun]
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=""{#FirewallRule}"""; Flags: runhidden waituntilterminated; RunOnceId: "QuitarReglaFirewall"

; La configuración y los registros (%LOCALAPPDATA%\WinterEcos) son datos del usuario:
; se conservan al desinstalar, por si vuelve a instalarlo.
