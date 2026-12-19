@echo off
rem OpenCodeService menu. Installs the OpenCode CLI on this PC with pnpm.
cd /d "%~dp0"
if /i "%~1"=="install" goto install
if /i "%~1"=="config" goto config

:menu
echo.
echo OpenCodeService (CLI only)
echo.
echo   1  Install or update the OpenCode CLI
echo   2  Copy tier config to %%USERPROFILE%%\.config\opencode
echo   Q  Quit
echo.
choice /c 12Q /n /m "What do you want to do? "
if errorlevel 3 exit /b 0
if errorlevel 2 goto config
goto install

:install
where pnpm >nul 2>&1 || (echo pnpm not found. Install pnpm first. & pause & exit /b 1)
call pnpm add -g opencode-ai@latest || goto fail
call opencode --version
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

:fail
echo Install failed.
pause
exit /b 1
