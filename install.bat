@echo off
setlocal
cd /d "%~dp0"

if exist ".venv\Scripts\python.exe" goto install

where py >nul 2>nul
if %errorlevel%==0 (
    py -3 -m venv .venv
) else (
    where python >nul 2>nul
    if errorlevel 1 (
        echo Python 3.10 or newer is required. Install it from https://www.python.org/downloads/ and enable "Add python.exe to PATH".
        pause
        exit /b 1
    )
    python -m venv .venv
)
if errorlevel 1 goto error

:install
".venv\Scripts\python.exe" -m pip install --upgrade pip
if errorlevel 1 goto error
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto error
".venv\Scripts\python.exe" -m pip check
if errorlevel 1 goto error
".venv\Scripts\python.exe" -c "from PySide6 import QtWidgets; import cv2, av, PIL, faster_whisper, onnxruntime, rapidocr_onnxruntime, zhconv"
if errorlevel 1 goto error
".venv\Scripts\python.exe" tools\setup_assets.py
if errorlevel 1 goto error

echo.
echo Editroom Windows Core is ready. Run start.bat to launch it.
pause
exit /b 0

:error
echo.
echo Installation failed. Check Python, network access, and available disk space.
pause
exit /b 1
