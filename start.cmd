@echo off
chcp 65001 >nul
set PYTHONUTF8=1
cd /d "%~dp0"
if exist "C:\software\miniconda3\python.exe" (
  "C:\software\miniconda3\python.exe" "%~dp0app.py" --open-browser
) else (
  python "%~dp0app.py" --open-browser
)
if errorlevel 1 pause
