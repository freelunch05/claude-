@echo off
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
  py -3.11-32 -m venv .venv || goto :fail
)
.venv\Scripts\python -m pip install -q -r requirements.txt || goto :fail
.venv\Scripts\python app.py
if errorlevel 1 goto :fail
exit /b 0
:fail
echo.
echo Failed. Check that 32-bit Python 3.11 is installed.
pause
