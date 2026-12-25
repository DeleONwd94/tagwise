@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Preparando o ambiente pela primeira vez, aguarde...
  py -3.12 -m venv .venv || python -m venv .venv
)
".venv\Scripts\python.exe" -m pip install -q -r requirements.txt
echo.
echo Tagwise rodando em http://127.0.0.1:8765
echo Para fechar, feche esta janela.
start "" http://127.0.0.1:8765
".venv\Scripts\python.exe" -m uvicorn mlo.web:app --host 127.0.0.1 --port 8765
pause
