@echo off
setlocal
rem Without it, cmd takes a python3.bat of the current directory before the one on PATH.
set "NoDefaultCurrentDirectoryInExePath=1"
set "PY="
set "PYARGS="
call :probe python3
if not defined PY call :probe python
if not defined PY call :probe py -3
if not defined PY goto :nopython
"%PY%" %PYARGS% -I -B -X utf8 "%~dp0resync.py" %* & call exit /b %%errorlevel%%

:probe
%~1 %~2 -c "import sys; sys.exit(sys.version_info < (3, 8))" >nul 2>&1
if not errorlevel 1 set "PY=%~1" & set "PYARGS=%~2"
exit /b 0

:nopython
>&2 echo resync: needs Python 3.8+ (python3, python or py -3) - install it from https://www.python.org/downloads/
exit /b 1
