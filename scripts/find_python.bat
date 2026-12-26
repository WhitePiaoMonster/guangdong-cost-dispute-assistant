@echo off
rem Locate a Python 3.8+ interpreter.
rem Called by the M3 start script and the PDF support installer.
rem Success: return 0, set PY (command or quoted path) and PYVER.
rem Failure: return 1, PY undefined.
setlocal EnableExtensions
set "PY="
set "PYVER="

if exist "%~dp0..\runtime\python.exe" (
  call :try_exe "%~dp0..\runtime\python.exe"
  if defined PY goto :done
)
if exist "%~dp0..\python-path.txt" (
  call :try_path_file "%~dp0..\python-path.txt"
  if defined PY goto :done
)

call :try_cmd "py -3.13"
if defined PY goto :done
call :try_cmd "py -3.12"
if defined PY goto :done
call :try_cmd "py -3.11"
if defined PY goto :done
call :try_cmd "py -3.10"
if defined PY goto :done
call :try_cmd "py -3.9"
if defined PY goto :done
call :try_cmd "py -3.8"
if defined PY goto :done
call :try_cmd "py -3"
if defined PY goto :done
call :try_cmd "python"
if defined PY goto :done
call :try_cmd "python3"
if defined PY goto :done

:done
if not defined PY (
  endlocal
  exit /b 1
)
endlocal & set "PY=%PY%" & set "PYVER=%PYVER%" & exit /b 0

:try_cmd
set "CAND=%~1"
%CAND% -c "import sys;print('M3PYVER',sys.version_info[0]*100+sys.version_info[1])" >"%TEMP%\m3_pyver.txt" 2>nul
if errorlevel 1 exit /b 1
set "VER="
for /f "tokens=2" %%A in ('findstr /b /c:"M3PYVER " "%TEMP%\m3_pyver.txt"') do set "VER=%%A"
if not defined VER exit /b 1
if %VER% GEQ 308 (
  set "PY=%CAND%"
  %CAND% -c "import sys;print('M3PYSTR',sys.version.split()[0])" >"%TEMP%\m3_pystr.txt" 2>nul
  set "PYVER="
  for /f "tokens=2" %%A in ('findstr /b /c:"M3PYSTR " "%TEMP%\m3_pystr.txt"') do set "PYVER=%%A"
  exit /b 0
)
exit /b 1

:try_exe
set "CAND=%~1"
if not exist "%CAND%" exit /b 1
"%CAND%" -c "import sys;print('M3PYVER',sys.version_info[0]*100+sys.version_info[1])" >"%TEMP%\m3_pyver.txt" 2>nul
if errorlevel 1 exit /b 1
set "VER="
for /f "tokens=2" %%A in ('findstr /b /c:"M3PYVER " "%TEMP%\m3_pyver.txt"') do set "VER=%%A"
if not defined VER exit /b 1
if %VER% GEQ 308 (
  set PY="%CAND%"
  "%CAND%" -c "import sys;print('M3PYSTR',sys.version.split()[0])" >"%TEMP%\m3_pystr.txt" 2>nul
  set "PYVER="
  for /f "tokens=2" %%A in ('findstr /b /c:"M3PYSTR " "%TEMP%\m3_pystr.txt"') do set "PYVER=%%A"
  exit /b 0
)
exit /b 1

:try_path_file
set "CAND="
set /p CAND=<"%~1"
if not defined CAND exit /b 1
call :try_exe "%CAND%"
exit /b 0
