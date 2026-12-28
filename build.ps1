# Construye Winter Ecos para Windows:
#   dist\WinterEcos\WinterEcos.exe            (carpeta lista para usar)
#   dist\WinterEcos-portable-1.1.0.zip        (versión portátil, sin instalar)
#   dist\SHA256SUMS.txt                        (huellas para verificar las descargas)
#   dist\WinterEcos-Instalador-1.1.0.exe      (instalador, si Inno Setup 7 o 6 está instalado)
#
# Uso: doble clic en build.bat (o:  powershell -ExecutionPolicy Bypass -File packaging\build.ps1)

$ErrorActionPreference = "Stop"
$Version = "1.1.0"
$Root = Split-Path $PSScriptRoot -Parent
Set-Location $Root

function Paso($texto) { Write-Host ""; Write-Host "==> $texto" -ForegroundColor Cyan }
function Falla($texto) { Write-Host ""; Write-Host "ERROR: $texto" -ForegroundColor Red; exit 1 }

Write-Host "Winter Ecos $Version" -ForegroundColor Cyan

Paso "Comprobando Python"
$python = Get-Command python -ErrorAction SilentlyContinue
if (-not $python) { Falla "No se encontró Python. Instálalo desde python.org y marca 'Add python.exe to PATH'." }
& python -c "import sys; assert sys.version_info >= (3, 11), sys.version" 2>$null
if ($LASTEXITCODE -ne 0) { Falla "Se necesita Python 3.11 o superior." }
& python --version

Paso "Preparando el entorno virtual (.venv-build)"
if (-not (Test-Path ".venv-build")) { & python -m venv .venv-build }
$py = Join-Path $Root ".venv-build\Scripts\python.exe"
& $py -m pip install --upgrade pip --quiet
& $py -m pip install -r requirements.txt "pyinstaller>=6.15" --quiet
if ($LASTEXITCODE -ne 0) { Falla "No se pudieron instalar las dependencias." }

Paso "Comprobando que el programa importa sin errores"
& $py -c "import server; print('Winter Ecos', server.APP_VERSION)"
if ($LASTEXITCODE -ne 0) { Falla "server.py no se pudo importar. Revisa el mensaje anterior." }

Paso "Construyendo con PyInstaller"
Remove-Item -Recurse -Force build, "dist\WinterEcos" -ErrorAction SilentlyContinue
& $py -m PyInstaller packaging\winter_ecos.spec --noconfirm --clean
if ($LASTEXITCODE -ne 0) { Falla "PyInstaller falló. Revisa el mensaje anterior." }
$exe = Join-Path $Root "dist\WinterEcos\WinterEcos.exe"
if (-not (Test-Path $exe)) { Falla "No se generó $exe" }

Paso "Comprobando el paquete"
foreach ($f in @("static\listen.html", "static\admin.html", "static\assets\theme.css", "static\assets\favicon.ico")) {
    if (-not (Get-ChildItem -Recurse "dist\WinterEcos" -Filter (Split-Path $f -Leaf) | Where-Object { $_.FullName -like "*$f" })) {
        Falla "Falta $f dentro del paquete."
    }
}
if (-not (Get-ChildItem -Recurse "dist\WinterEcos" -Filter "*.py.h")) { Falla "Faltan los archivos de soundcard (*.py.h)." }
Write-Host "Archivos de la web, ícono y soundcard: OK"

Paso "Creando la versión portátil (.zip)"
$zip = Join-Path $Root "dist\WinterEcos-portable-$Version.zip"
Remove-Item $zip -ErrorAction SilentlyContinue
Copy-Item packaging\LEEME.txt "dist\WinterEcos\LEEME.txt" -Force
Copy-Item packaging\LICENCIA.txt "dist\WinterEcos\LICENCIA.txt" -Force
Compress-Archive -Path "dist\WinterEcos" -DestinationPath $zip

Paso "Creando el instalador (Inno Setup)"
# Se busca Inno Setup 7 (recomendado) y luego 6, en este orden:
#   1) carpetas de instalación habituales (64 bits, 32 bits y por usuario),
#   2) el PATH,
#   3) el registro de programas instalados de Windows (por si se instaló en otra carpeta).
$candidatos = foreach ($v in 7, 6) {
    "$env:ProgramFiles\Inno Setup $v\ISCC.exe"
    "${env:ProgramFiles(x86)}\Inno Setup $v\ISCC.exe"
    "$env:LOCALAPPDATA\Programs\Inno Setup $v\ISCC.exe"
}
$iscc = $candidatos | Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1
if (-not $iscc) {
    $enPath = Get-Command ISCC.exe -ErrorAction SilentlyContinue
    if ($enPath) { $iscc = $enPath.Source }
}
if (-not $iscc) {
    $claves = "HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*",
              "HKLM:\Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*",
              "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*"
    $iscc = Get-ItemProperty $claves -ErrorAction SilentlyContinue |
        Where-Object { $_.DisplayName -like "Inno Setup*" -and $_.InstallLocation } |
        Sort-Object DisplayName -Descending |
        ForEach-Object { Join-Path $_.InstallLocation "ISCC.exe" } |
        Where-Object { Test-Path $_ } | Select-Object -First 1
}
if ($iscc) {
    Write-Host "Usando: $iscc"
    & $iscc /Q packaging\installer.iss
    if ($LASTEXITCODE -ne 0) { Falla "Inno Setup no pudo crear el instalador." }
    $installer = Join-Path $Root "dist\WinterEcos-Instalador-$Version.exe"
} else {
    Write-Host "No se encontró Inno Setup (7 o 6): se omite el instalador." -ForegroundColor Yellow
    Write-Host "Descárgalo en https://jrsoftware.org/isdl.php y vuelve a ejecutar build.bat."
    $installer = $null
}

Paso "Calculando huellas SHA-256 (para publicarlas en el release)"
$sums = Join-Path $Root "dist\SHA256SUMS.txt"
$paraHash = @($zip) + @($installer | Where-Object { $_ })
$paraHash | ForEach-Object {
    $h = (Get-FileHash $_ -Algorithm SHA256).Hash.ToLower()
    "$h  $(Split-Path $_ -Leaf)"
} | Set-Content -Path $sums -Encoding ascii
Get-Content $sums | ForEach-Object { Write-Host $_ }

Paso "Listo"
Write-Host "Ejecutable:  $exe" -ForegroundColor Green
Write-Host "Portátil:    $zip" -ForegroundColor Green
if ($installer) { Write-Host "Instalador:  $installer" -ForegroundColor Green }
Write-Host "Huellas:     $sums" -ForegroundColor Green
