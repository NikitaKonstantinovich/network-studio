@echo off
setlocal
set "APP_DIR=%~dp0build\Release"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%APP_DIR%\studio_models\install-genn.ps1" -Python "%APP_DIR%\runtime\python.exe"
set "RESULT=%ERRORLEVEL%"
if "%RESULT%"=="0" (echo GPU setup complete. Open Network Studio with launch.cmd.) else (echo GPU setup failed. See the message above and docs\INSTALL_RU.md.)
pause
exit /b %RESULT%
