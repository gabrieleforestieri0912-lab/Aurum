"""Filtro di machine learning (sezione 10: "da usare come filtro, non come unico decisore").

Una regressione logistica stima, dai dati del setup, la probabilita' che l'operazione chiuda in
guadagno. Non crea segnali: puo' solo scartare quelli con probabilita' bassa. Si allena sulle
operazioni del backtest (dati reali) e si valuta solo fuori campione, nel walk-forward.
Modello volutamente semplice (pochi parametri): con poche centinaia di operazioni un modello
complesso imparerebbe il rumore del passato (overfitting).
"""
import json
import math

import numpy as np

FEATURES = ["forza_totale", "allineamento_struttura", "allineamento_trigger", "allineamento_h4",
            "inversione", "volatilita_pct", "sl_in_atr", "ora_sin", "ora_cos"]


def features(total, structure, trigger, h4, reversal, atr, price, sl_dist, hour, dsign):
    """Tutto espresso 'a favore del trade': positivo = d'accordo con la direzione."""
    return {"forza_totale": abs(total) / 100, "allineamento_struttura": structure * dsign / 100,
            "allineamento_trigger": trigger * dsign / 100, "allineamento_h4": h4 * dsign / 100,
            "inversione": float(reversal == dsign), "volatilita_pct": atr / price * 100,
            "sl_in_atr": sl_dist / atr if atr else 0.0,
            "ora_sin": math.sin(2 * math.pi * hour / 24), "ora_cos": math.cos(2 * math.pi * hour / 24)}


def fit(rows, wins, l2=1.0, iters=2000, lr=0.1):
    """rows: lista di dict di FEATURES; wins: 1 se l'operazione e' finita in guadagno."""
    X = np.array([[r[f] for f in FEATURES] for r in rows], float)
    y = np.asarray(wins, float)
    mean, std = X.mean(0), X.std(0)
    std[std == 0] = 1
    Z = (X - mean) / std
    w, b = np.zeros(Z.shape[1]), math.log((y.mean() + 1e-6) / (1 - y.mean() + 1e-6))
    for _ in range(iters):  # discesa del gradiente con penalita' L2 (riduce l'overfitting)
        p = 1 / (1 + np.exp(-(Z @ w + b)))
        w -= lr * (Z.T @ (p - y) / len(y) + l2 * w / len(y))
        b -= lr * (p - y).mean()
    return {"features": FEATURES, "mean": mean.tolist(), "std": std.tolist(), "w": w.tolist(), "b": float(b),
            "n": len(y), "base_win_rate": float(y.mean())}


def predict(model, row):
    z = sum(wi * (row[f] - m) / s for f, wi, m, s in zip(model["features"], model["w"], model["mean"], model["std"]))
    return 1 / (1 + math.exp(-(z + model["b"])))


def save(path, obj):
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(obj, indent=2, ensure_ascii=False, default=str), encoding="utf-8")


def load(path):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
