@echo off
rem DoraDeck editor launcher: double-click. Runs only pythonw (no console); src\launcher.py does the checks,
rem replaces an earlier DoraDeck on the port, starts the editor windowless and opens the page.
rem Claude/CI: python src\doradeck_edit.py --check | --stop | --preflight | --launch --no-browser
start "" /b pythonw "%~dp0..\src\doradeck_edit.py" --launch %*
exit /b 0
