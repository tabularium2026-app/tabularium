@echo off
rem Tabularium per Windows - installazione e aggiornamento (fare doppio clic)
chcp 65001 >nul
cd /d "%~dp0"
rem chiede i permessi di amministratore se mancano
net session >nul 2>&1
if %errorlevel% neq 0 (
  echo Richiesta dei permessi di amministratore...
  powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
  exit /b
)
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0windows\installa.ps1"
echo.
pause
