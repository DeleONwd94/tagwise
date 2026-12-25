@echo off
rem Gera o instalador: dist\Tagwise-Setup-<versao>.exe
chcp 65001 >nul
cd /d "%~dp0"
".venv\Scripts\python.exe" -m pip install -q -r requirements.txt -r requirements-build.txt || goto :erro
for /f "usebackq" %%v in (`.venv\Scripts\python.exe -c "import mlo;print(mlo.__version__)"`) do set VER=%%v
".venv\Scripts\python.exe" installer\make_version.py %VER% || goto :erro
".venv\Scripts\python.exe" -m PyInstaller --noconfirm --clean --distpath dist --workpath build installer\tagwise.spec || goto :erro
set ISCC=%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe
if not exist "%ISCC%" set ISCC=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe
"%ISCC%" /Qp /DAppVersion=%VER% installer\tagwise.iss || goto :erro
echo.
echo Pronto: dist\Tagwise-Setup-%VER%.exe
exit /b 0
:erro
echo Falhou.
exit /b 1
