@echo off
setlocal
if not "%~2"=="" exit /b 2
if "%~1"=="" goto live
if /i not "%~1"=="--dry-run" exit /b 2
powershell.exe -NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File "%~dp0hosting.ps1" -Mode Uninstall -DryRun
exit /b %errorlevel%
:live
powershell.exe -NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File "%~dp0hosting.ps1" -Mode Uninstall
exit /b %errorlevel%
