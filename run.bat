@echo off
rem OpenCodeService menu: CLI install, tier benchmark, and the admin page on the server.
cd /d "%~dp0"
if /i "%~1"=="install" goto install
if /i "%~1"=="config" goto config
if /i "%~1"=="bench" goto bench
if /i "%~1"=="server" goto server
if /i "%~1"=="test" goto test
if /i "%~1"=="local" goto local

:menu
echo.
echo OpenCodeService
echo.
echo   1  Install or update the OpenCode CLI
echo   2  Copy tier config to %%USERPROFILE%%\.config\opencode
echo   3  Benchmark the free models and group them into tiers
echo   4  Update the admin page on the server ^(git pull, rebuild, restart^)
echo   5  Run the tests
echo   6  Run the admin page on this PC ^(no Docker, http://localhost:29655^)
echo   Q  Quit
echo.
choice /c 123456Q /n /m "What do you want to do? "
if errorlevel 7 exit /b 0
if errorlevel 6 goto local
if errorlevel 5 goto test
if errorlevel 4 goto server
if errorlevel 3 goto bench
if errorlevel 2 goto config
goto install

:install
rem npm and pnpm only ship the 1.x line; the page needs 2.x, so use the official script (same pinned version as the Dockerfile).
where bash >nul 2>&1 || (echo bash not found. Install Git for Windows first. & pause & exit /b 1)
bash -c "curl -fsSL https://opencode.ai/install | bash -s -- --version 2.6.5" || goto fail
"%USERPROFILE%\.opencode\bin\opencode.exe" --version
pause
exit /b 0

:config
set CFG=%USERPROFILE%\.config\opencode
if not exist "%CFG%" mkdir "%CFG%"
if exist "%CFG%\opencode.json" (
  echo %CFG%\opencode.json exists. Not overwritten. Merge opencode.json by hand.
) else (
  copy opencode.json "%CFG%\opencode.json" >nul && echo Copied.
)
pause
exit /b 0

:bench
uv run --no-project python -m opencode_admin.bench
pause
exit /b %errorlevel%

:server
rem The server folder is a git clone. Needs a pushed commit. Asks for the server password.
ssh -t lex@scutiserver1.local "cd /media/ZimaOS-HD/Apps/ModelEngines/OpenCodeService && git pull && docker compose up -d --build" || goto fail
pause
exit /b 0

:test
uv run --no-project --with pytest --with httpx --with starlette --with aiosqlite --with uvicorn pytest tests -q
pause
exit /b %errorlevel%

:local
rem No Docker: configure a local WARP client or a reachable VPN proxy on the VPN page.
set PORT=29655
uv run --no-project --with starlette --with aiosqlite --with uvicorn python -m opencode_admin --port 29655
pause
exit /b %errorlevel%

:fail
echo Install failed.
pause
exit /b 1
