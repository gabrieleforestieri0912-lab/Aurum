@echo off
rem Avvio di Aurum su Windows: doppio clic. Scarica da GitHub l'ultima versione, poi apre Aurum.
rem Tutto sta tra parentesi: cmd legge il blocco intero prima di eseguirlo, quindi un aggiornamento
rem che cambia questo stesso file mentre Aurum gira non lo confonde.
(
  cd /d "%~dp0"
  rem usa l'ambiente virtuale .venv se esiste, altrimenti il Python di sistema
  if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" aggiorna.py
  ) else (
    python aggiorna.py
  )
  pause
  exit /b
)
