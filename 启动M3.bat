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
echo Starting the Guangdong cost dispute assistant...
echo The browser will open automatically. Close this window to stop.
echo If port 8765 is busy, the assistant will try 8766, 8767... and show the actual address.
echo.
%PY% -m m3.server --backend auto --open
if errorlevel 1 (
  echo.
  echo Startup failed. Read the message above:
  echo   - If it says the port is already in use, close the other assistant window first.
  echo   - Otherwise send the message above to the maintainer.
  echo.
  pause
)
exit /b 0

:nopython
echo.
echo [M3] Python 3.8 or newer was not found.
echo [M3] The python.exe on PATH may be only a Microsoft Store placeholder.
echo.
echo Current detection:
where py 2>nul
py -3 --version 2>nul
where python 2>nul
python --version 2>nul
echo.
echo Install Python 3.12 from:
echo   https://www.python.org/downloads/windows/
echo Tick "Add python.exe to PATH" during setup.
echo Or write the full path of python.exe into python-path.txt in this folder (one line, no quotes).
echo.
pause
exit /b 1
