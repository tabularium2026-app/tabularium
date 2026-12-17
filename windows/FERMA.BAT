@echo off
rem Ferma Tabularium
net session >nul 2>&1
if %errorlevel% neq 0 (
  powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
  exit /b
)
schtasks /End /TN "Tabularium" >nul 2>&1
echo Tabularium fermato. Per riavviarlo: AVVIA.BAT oppure riavvia il computer.
pause
