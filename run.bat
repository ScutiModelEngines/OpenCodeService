@echo off
rem OpenCodeService menu. The service runs from docker-compose.yml on the ZimaOS server.
cd /d "%~dp0"
set HOST=lex@scutiserver1.local
set DEST=/media/ZimaOS-HD/Apps/ModelEngines/OpenCodeService
if /i "%~1"=="deploy" goto deploy

:menu
echo.
echo OpenCodeService
echo.
echo   1  Deploy ^(copy files to the server, starts nothing^)
echo   Q  Quit
echo.
choice /c 1Q /n /m "What do you want to do? "
if errorlevel 2 exit /b 0

:deploy
echo Copying OpenCodeService to %HOST%:%DEST% ...
ssh %HOST% "mkdir -p %DEST%" || goto fail
rem Files are listed by name so the server's .env, data and workspace are never overwritten.
scp docker-compose.yml opencode.json Caddyfile login.html .env.example .gitignore README.md AGENTS.md CLAUDE.md run.bat %HOST%:%DEST%/ || goto fail
echo Done.
pause
exit /b 0

:fail
echo Copy failed.
pause
exit /b 1
