"""Impostazioni: config.yaml del repository piu' config.local.yaml, personale e ignorato da git.

config.local.yaml contiene solo le voci da cambiare, con la stessa struttura di config.yaml
(vedi config.local.example.yaml). Cosi' l'aggiornamento automatico da GitHub (aggiorna.py) non
trova mai modifiche locali a config.yaml e non si blocca.
"""
from pathlib import Path

import yaml


def merge(base, local):
    """base con le voci di local: i gruppi (dizionari) si uniscono voce per voce, il resto si sostituisce."""
    out = dict(base)
    for k, v in (local or {}).items():
        out[k] = merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def load(path="config.yaml"):
    path = Path(path)
    cfg = yaml.safe_load(path.read_text(encoding="utf-8"))
    local = path.with_name("config.local.yaml")
    if local.exists():
        mine = yaml.safe_load(local.read_text(encoding="utf-8"))
        if mine is not None and not isinstance(mine, dict):
            raise ValueError(f"{local.name}: deve contenere voci come config.yaml (nome: valore)")
        cfg = merge(cfg, mine)
    return cfg
