#!/bin/bash
# Avvio di Aurum su Mac: doppio clic nel Finder (la prima volta: clic destro, Apri).
cd "$(dirname "$0")"
# usa l'ambiente virtuale .venv se esiste, altrimenti il Python 3 di sistema
if [ -x .venv/bin/python ]; then
  .venv/bin/python gui.py
else
  python3 gui.py
fi
