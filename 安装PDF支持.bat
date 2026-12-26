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
echo Installing PDF support (pypdf)...
echo Only needed for text-based PDF upload. txt, md and docx work without it.
echo.
%PY% -m pip install "pypdf>=5"
if errorlevel 1 (
  echo.
  echo Install failed. Check the network and try again.
  echo You can still upload txt, md and docx files.
  echo.
  pause
  exit /b 1
)

echo.
echo Done. Text-based PDF upload is now available.
echo Scanned PDFs still need OCR before upload.
echo.
pause
exit /b 0

:nopython
echo.
echo [M3] Python 3.8 or newer was not found.
echo Install Python 3.12 from https://www.python.org/downloads/windows/
echo (tick "Add python.exe to PATH"), then run this file again.
echo.
pause
exit /b 1
