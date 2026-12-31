@echo off
rem Build dist\FrankLunettes.exe  (needs Python 3.12 from python.org, developer machine only)
setlocal
cd /d "%~dp0"
if not defined PY set PY=py -3.12
if not defined DIST set DIST=dist
if not defined WORK set WORK=%TEMP%\frank_build
if not exist "%WORK%\venv" %PY% -m venv "%WORK%\venv" || exit /b 1
"%WORK%\venv\Scripts\python" -m pip install -q --disable-pip-version-check -r requirements.txt pyinstaller pillow || exit /b 1
"%WORK%\venv\Scripts\python" make_icon.py "%WORK%\icon.ico" || exit /b 1
"%WORK%\venv\Scripts\python" -m PyInstaller --noconfirm --clean --onefile --windowed --name FrankLunettes --icon "%WORK%\icon.ico" --distpath "%DIST%" --workpath "%WORK%\work" --specpath "%WORK%" --paths "%CD%" --add-data "%CD%\app\templates;app\templates" --add-data "%CD%\app\static;app\static" --add-data "%CD%\app\schema.sql;app" --collect-submodules uvicorn launcher.py || exit /b 1
echo OK: %DIST%\FrankLunettes.exe
