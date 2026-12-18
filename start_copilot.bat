@echo off
setlocal
cd /d "%~dp0"

echo ====================================================================
echo   M52B28 ITB Virtual Tuner Co-Pilot v6.2 (Windows Launcher)
echo ====================================================================

where py >nul 2>&1
if %errorlevel%==0 (
    set "PY_CMD=py -3"
) else (
    where python >nul 2>&1
    if %errorlevel%==0 (
        set "PY_CMD=python"
    ) else (
        echo [ERRO] Python 3 nao encontrado. Instale Python 3.10+ em https://www.python.org/downloads/
        echo        Marque a opcao "Add Python to PATH" durante a instalacao.
        pause
        exit /b 1
    )
)

if not exist ".venv\Scripts\uvicorn.exe" (
    echo [SETUP] Criando ambiente virtual local .venv na primeira execucao...
    %PY_CMD% -m venv .venv
    if errorlevel 1 (
        echo [ERRO] Falha ao criar .venv.
        pause
        exit /b 1
    )
    echo [SETUP] Instalando dependencias de requirements.txt...
    ".venv\Scripts\python.exe" -m pip install --upgrade pip
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt
    if errorlevel 1 (
        echo [ERRO] Falha ao instalar dependencias. Verifique sua conexao com a internet.
        pause
        exit /b 1
    )
)

".venv\Scripts\python.exe" -c "import socket; s=socket.socket(); s.settimeout(0.3); exit(0 if s.connect_ex(('127.0.0.1', 8080)) == 0 else 1)" >nul 2>&1
if %errorlevel%==0 (
    echo Co-Pilot v6.2 ja esta rodando em http://127.0.0.1:8080 - abrindo navegador...
    start "" "http://127.0.0.1:8080"
    exit /b 0
)

echo Iniciando M52 Virtual Tuner Co-Pilot v6.2 em http://127.0.0.1:8080 ...
start "" cmd /c "timeout /t 2 /nobreak >nul && start \"\" http://127.0.0.1:8080"
".venv\Scripts\uvicorn.exe" copilot.web_app:app --host 127.0.0.1 --port 8080
pause
