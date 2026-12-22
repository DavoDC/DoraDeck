@echo off
rem DoraDeck web page launcher. Human: double-click (window stays open after the server stops).
rem Claude/CI: run.bat --no-pause (no held-open console; exit code is the server's exit code).
rem Optional args pass through, e.g. run.bat --fixture tests\fixtures\ha_state_sample.json --port 8478
echo [start] %DATE% %TIME%  DoraDeck editor
cd /d "%~dp0.."
python "%~dp0..\src\doradeck_edit.py" %*
set "RC=%ERRORLEVEL%"
echo [end] %DATE% %TIME%  exit code %RC%
if not "%1"=="--no-pause" cmd /k
exit /b %RC%
