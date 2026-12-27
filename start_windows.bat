@echo off
cd /d "%~dp0"
python -m pip show PyMuPDF >nul 2>nul
if errorlevel 1 (
  echo First install dependencies: python -m pip install -r requirements.txt
  pause
  exit /b 1
)
python server.py
pause
