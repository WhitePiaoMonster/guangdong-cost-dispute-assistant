@echo off
chcp 65001 >nul
setlocal EnableExtensions
cd /d "%~dp0"
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"

call "%~dp0scripts\find_python.bat"
if errorlevel 1 goto :nopython

echo.
echo Using Python %PYVER%
echo Running the Windows self-check (replay mode, no API key needed)...
echo It checks startup, health, Q02/Q07 replay, source, Word export, sessions,
echo favorites, feedback, restart persistence, archive/restore and port switching.
echo.
%PY% -B scripts\windows_selfcheck.py
set "RC=%ERRORLEVEL%"
echo.
if not "%RC%"=="0" echo Self-check finished with FAILURES. Read the report file printed above and send it back.
if "%RC%"=="0" echo Self-check finished: ALL PASS. Read the manual-items list printed above and send it back.
echo.
pause
exit /b %RC%

:nopython
echo.
echo [M3] Python 3.8 or newer was not found, so the self-check cannot run.
echo Install Python 3.12 from: https://www.python.org/downloads/windows/
echo Tick "Add python.exe to PATH" during setup, then run this file again.
echo Or write the full path of python.exe into python-path.txt in this folder (one line, no quotes).
echo.
pause
exit /b 1
