@echo off
REM Start the WebUI server only (no desktop window).
REM Open http://127.0.0.1:8848 in your browser after it prints READY.
REM Pure ASCII + CRLF on purpose -- see start_gui.cmd for why.
setlocal
cd /d "%~dp0"
if not exist "venv\Scripts\python.exe" (
  echo [ERROR] venv not found. Run start_gui.cmd install first.
  pause
  exit /b 1
)
echo WebUI: http://127.0.0.1:8848
echo Token: console\data\console.token
echo Press Ctrl+C to stop.
"venv\Scripts\python.exe" -m console.run
endlocal
