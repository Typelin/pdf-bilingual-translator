@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0" || exit /b 1
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0app\setup.ps1" %*
set "rc=%errorlevel%"
if not "%rc%"=="0" if "%~1"=="" pause
exit /b %rc%
