@echo off
rem ======================================================================
rem  EDGE screener for the whole team, from this PC.
rem  Opens 2 windows: "EDGE screener" and "EDGE tunnel" - keep both open.
rem  The team link is shown here, copied to the clipboard and saved in TEAM_LINK.txt
rem  First time: open http://127.0.0.1:8020 on THIS PC and make the admin account.
rem ======================================================================
cd /d %~dp0
title EDGE team server - start
if not exist .venv (
  echo Creating virtual environment...
  python -m venv .venv
)
call .venv\Scripts\activate
pip install -q -r requirements.txt
if not exist .env copy .env.example .env

set NO_BROWSER=1
set PORT=
for /f "tokens=1,* delims==" %%a in ('findstr /b /i "PORT=" .env') do set PORT=%%~b
if "%PORT%"=="" set PORT=8020
set TUNNEL_TOKEN=
for /f "tokens=1,* delims==" %%a in ('findstr /b /i "TUNNEL_TOKEN=" .env') do set TUNNEL_TOKEN=%%~b

rem ---- find cloudflared (also right after installing, before Windows refreshes PATH)
set CF=
if exist "%ProgramFiles(x86)%\cloudflared\cloudflared.exe" set CF="%ProgramFiles(x86)%\cloudflared\cloudflared.exe"
if exist "%ProgramFiles%\cloudflared\cloudflared.exe" set CF="%ProgramFiles%\cloudflared\cloudflared.exe"
if exist tools\cloudflared.exe set CF="%~dp0tools\cloudflared.exe"
if not defined CF (
  where cloudflared >nul 2>nul && set CF=cloudflared
)

rem ---- 1) the screener
start "EDGE screener" cmd /k python run.py
echo Starting the screener on port %PORT% ...
timeout /t 8 /nobreak >nul

if not defined CF (
  echo.
  echo  cloudflared is not installed, so only this PC can open the screener:
  echo     http://127.0.0.1:%PORT%
  echo  Install it once with:   winget install --id Cloudflare.cloudflared
  pause
  exit /b
)

rem ---- 2) the tunnel, in its own window
if not "%TUNNEL_TOKEN%"=="" (
  start "EDGE tunnel - keep open" %CF% tunnel --no-autoupdate run --token %TUNNEL_TOKEN%
  echo.
  echo  Your fixed team link is the hostname you set up in Cloudflare.
  pause
  exit /b
)
start "EDGE tunnel - keep open" %CF% tunnel --no-autoupdate --metrics 127.0.0.1:20241 --url http://127.0.0.1:%PORT%

rem ---- 3) ask the tunnel for its link and show it big
echo Getting the team link ...
powershell -NoProfile -Command "$u=$null; for($i=0;$i -lt 30 -and -not $u;$i++){ Start-Sleep 2; try { $h=(Invoke-RestMethod http://127.0.0.1:20241/quicktunnel -TimeoutSec 3).hostname; if($h){$u='https://'+$h} } catch {} }; if($u){ Set-Content -Path TEAM_LINK.txt -Value $u; Set-Clipboard -Value $u; Write-Host ''; Write-Host '  ==================================================================' -ForegroundColor Green; Write-Host '   TEAM LINK (already copied - just paste it to your teammates):' -ForegroundColor Green; Write-Host ''; Write-Host ('     ' + $u) -ForegroundColor Yellow; Write-Host ''; Write-Host '   Also saved in TEAM_LINK.txt. It changes every time you restart this.' -ForegroundColor Green; Write-Host '  ==================================================================' -ForegroundColor Green } else { Write-Host 'Could not read the link - look in the EDGE tunnel window for https://....trycloudflare.com' -ForegroundColor Red }"
echo.
echo  Keep the "EDGE screener" and "EDGE tunnel" windows open while the team uses it.
echo  You can close THIS window.
pause
