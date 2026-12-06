@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\pythonw.exe" goto missing
start "" ".venv\Scripts\pythonw.exe" "runner\demo_desktop.py"
exit /b 0
:missing
echo Python environment missing: .venv\Scripts\pythonw.exe
pause
exit /b 1
