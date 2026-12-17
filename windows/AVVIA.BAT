@echo off
rem Avvia Tabularium (di solito parte gia' da solo con Windows)
net session >nul 2>&1
if %errorlevel% neq 0 (
  powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
  exit /b
)
schtasks /Run /TN "Tabularium" >nul 2>&1
echo Tabularium avviato. Tra qualche secondo apro il programma...
timeout /t 8 >nul
start "" http://localhost:8080
