@echo off
rem Construye Winter Ecos para Windows (ejecutable, version portatil e instalador).
rem Doble clic en este archivo. Ver packaging\build.ps1 para el detalle.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0packaging\build.ps1"
echo.
pause
