@echo off
REM ============================================================
REM  Douyin Console Launcher
REM  1) double click this file  -> opens the desktop GUI window
REM  2) run "run_web.cmd"       -> starts the WebUI server only
REM
REM  NOTE: this file must stay pure ASCII with CRLF line endings.
REM  cmd.exe on a Chinese Windows parses .cmd files with the OEM
REM  code page (936/GBK); any non-ASCII byte can corrupt the parser
REM  and break unrelated lines. English only, on purpose.
REM ============================================================
setlocal
cd /d "%~dp0"

set "PY=venv\Scripts\python.exe"

if not exist "%PY%" (
  echo [ERROR] venv not found: %PY%
  echo.
  echo   Create it first:
  echo     python -m venv venv
  echo     venv\Scripts\python -m pip install -r requirements.txt
  echo.
  pause
  exit /b 1
)

if "%1"=="web" goto web
if "%1"=="webui" goto web
if "%1"=="build" goto build
if "%1"=="install" goto install
if "%1"=="login" goto login
if "%1"=="qr" goto login

REM ---- default: desktop GUI ----
echo Starting desktop GUI...
"%PY%" -m console.desktop %2 %3 %4 %5 %6
goto done

:web
echo Starting WebUI server at http://127.0.0.1:8848
echo Press Ctrl+C to stop.
"%PY%" -m console.run
goto done

:login
REM Interactive login. Handles risk-control error 2046 by driving
REM the real login page (SMS code / slider handled by official UI).
echo Opening interactive login in a browser window...
echo Scan the QR, or switch to SMS login on the right side.
echo Profile is kept at %TEMP%\dy-live-login
"%PY%" -m console.auth_live %2 %3 %4
goto done

:build
echo Rebuilding web frontend...
pushd web
call npm install
call npm run build
popd
echo Build done. Output: console\static
goto done

:install
echo Installing dependencies...
"%PY%" -m pip install -r requirements.txt
echo Done.
goto done

:done
endlocal
