@echo off
setlocal
cd /d "%~dp0" || goto error
set "BASE=python"
where py >nul 2>&1
if not errorlevel 1 set "BASE=py -3"
%BASE% -c "import sys; sys.exit(not (3,10) <= sys.version_info[:2] <= (3,13))" || goto error
set "VER="
for /f %%V in ('%BASE% -c "import sys;print(sys.version_info.minor)"') do set "VER=%%V"
if not defined VER goto error
set "ROOT=.venv\studio-3.%VER%"
set "PY=%ROOT%\Scripts\python.exe"
if not exist "%PY%" goto create
"%PY%" -m pip --version >nul 2>&1
if not errorlevel 1 goto deps
:create
%BASE% -m venv "%ROOT%" || goto error
:deps
"%PY%" -c "from PySide6.QtWidgets import QApplication" >nul 2>&1
if not errorlevel 1 goto launch
"%PY%" -m pip install -r requirements-studio.txt || goto error
:launch
"%PY%" -m copilot.ve_studio || goto error
exit /b 0
:error
echo Falha ao abrir. Verifique o Python 3.10 a 3.13 e a internet na primeira instalacao.
pause
exit /b 1
