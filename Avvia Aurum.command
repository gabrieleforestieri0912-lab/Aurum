#!/bin/bash
# Avvio di Aurum su Mac: doppio clic nel Finder (la prima volta: clic destro, Apri).
# Scarica da GitHub l'ultima versione, poi apre Aurum.
# Tutto sta tra graffe: bash legge il blocco intero prima di eseguirlo, quindi un aggiornamento
# che cambia questo stesso file mentre Aurum gira non lo confonde.
{
  cd "$(dirname "$0")" || exit 1
  # usa l'ambiente virtuale .venv se esiste, altrimenti il Python 3 di sistema
  if [ -x .venv/bin/python ]; then
    .venv/bin/python aggiorna.py
  else
    python3 aggiorna.py
  fi
  exit
}
