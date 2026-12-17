@echo off
rem Fa subito una copia di sicurezza di Tabularium
net session >nul 2>&1
if %errorlevel% neq 0 (
  powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
  exit /b
)
powershell -NoProfile -ExecutionPolicy Bypass -File "C:\Tabularium\app\windows\backup.ps1"
echo.
pause
