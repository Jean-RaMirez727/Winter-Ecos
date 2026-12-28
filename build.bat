@echo off
title Winter Ecos 1.1.0 - construccion
rem Construye Winter Ecos 1.1.0 para Windows (ejecutable, version portatil e instalador).
rem Doble clic en este archivo. La version real la define $Version en packaging\build.ps1.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0packaging\build.ps1"
echo.
pause
