@echo off
rem ======================================================================
rem  EDGE screener for the whole team, from this PC.
rem  1) starts the screener (window "EDGE screener")
rem  2) opens a Cloudflare Tunnel so teammates reach it over https
rem  First time: open http://127.0.0.1:8020 on THIS PC and make the admin account.
rem  See TEAM_SETUP.md.
rem ======================================================================
cd /d %~dp0
if not exist .venv (
  echo Creating virtual environment...
  python -m venv .venv
)
call .venv\Scripts\activate
pip install -q -r requirements.txt
if not exist .env copy .env.example .env

set NO_BROWSER=1
for /f "tokens=1,* delims==" %%a in ('findstr /b /i "PORT=" .env') do set PORT=%%b
if "%PORT%"=="" set PORT=8020
for /f "tokens=1,* delims==" %%a in ('findstr /b /i "TUNNEL_TOKEN=" .env') do set TUNNEL_TOKEN=%%b

start "EDGE screener" cmd /k python run.py
echo Waiting for the screener to start on port %PORT% ...
timeout /t 8 /nobreak >nul

set CF=cloudflared
if exist tools\cloudflared.exe set CF=tools\cloudflared.exe
where %CF% >nul 2>nul
if errorlevel 1 if not exist tools\cloudflared.exe (
  echo.
  echo  cloudflared is not installed, so only this PC can open the screener:
  echo     http://127.0.0.1:%PORT%
  echo  Install it once with:   winget install --id Cloudflare.cloudflared
  echo  then run this file again.
  pause
  exit /b
)

echo.
if not "%TUNNEL_TOKEN%"=="" (
  echo  Starting your named Cloudflare tunnel - the team link stays the same every day.
  %CF% tunnel --no-autoupdate run --token %TUNNEL_TOKEN%
) else (
  echo  Starting a quick Cloudflare tunnel. Look below for the line with
  echo     https://....trycloudflare.com
  echo  and send that link to your teammates. It changes each time this window is restarted.
  echo  For a link that never changes, see TEAM_SETUP.md, step 4.
  echo.
  %CF% tunnel --no-autoupdate --url http://127.0.0.1:%PORT%
)
pause
