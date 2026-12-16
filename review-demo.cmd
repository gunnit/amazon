@echo off
setlocal
cd /d "%~dp0"
set "REVIEW_PYTHON=%CD%\backend\.venv\Scripts\python.exe"
if not exist "%REVIEW_PYTHON%" (
    for /f "delims=" %%g in ('git rev-parse --path-format^=absolute --git-common-dir') do set "REVIEW_PYTHON=%%g\..\backend\.venv\Scripts\python.exe"
)
if not exist "%REVIEW_PYTHON%" set "REVIEW_PYTHON=python"
if /i "%~1"=="--stop" (
    "%REVIEW_PYTHON%" backend\scripts\review_demo.py --stop
    exit /b
)
echo Demo locale con dati simulati. Aprire il link quando compare "Uvicorn running".
echo http://127.0.0.1:8188/performance?tab=overview^&demo=full
echo http://127.0.0.1:8188/ads-automation?demo=full
echo Premere Ctrl+C per chiudere la demo.
"%REVIEW_PYTHON%" -u backend\scripts\review_demo.py
if errorlevel 1 pause
