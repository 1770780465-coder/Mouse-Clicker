@echo off
rem Mouse Clicker - launch without a console window.
cd /d "%~dp0"
where pyw >nul 2>nul
if %errorlevel%==0 (
    start "" pyw -3 "%~dp0mouse_clicker.py"
) else (
    start "" pythonw "%~dp0mouse_clicker.py"
)
