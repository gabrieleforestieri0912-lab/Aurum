@echo off
cd /d "%~dp0"
rem usa l'ambiente virtuale .venv se esiste, altrimenti il Python di sistema
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" gui.py
) else (
  python gui.py
)
pause
