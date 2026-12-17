"""Motore decisionale (sezione 7) e risk manager (sezione 8).

analyze() produce per ogni simbolo un report con punteggi e motivi, e un segnale solo se
tutte le condizioni della sezione 7.2 sono rispettate. "Nessuna operazione" e' un risultato valido.
"""
import json
import logging
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd

import data_mt5 as mt
import macro
import ml
import news_ai
import storage
import technical as ta

log = logging.getLogger(__name__)
HTF = ("D1", "H4", "H1")


# ---------------------------------------------------------------- funzioni pure (testate)
def combine(scores, weights):
    """Media pesata dei moduli disponibili (quelli con punteggio None restano fuori)."""
    avail = {k: v for k, v in scores.items() if v is not None}
    w = sum(weights[k] for k in avail)
    return sum(weights[k] * v for k, v in avail.items()) / w if w else 0.0


def plan_levels(direction, bid, ask, atr_v, swing_ref, r):
    """Entrata, SL e TP. BUY entra all'ask, SELL al bid. SL oltre lo swing + margine,
    almeno sl_atr_min x ATR. None se lo SL strutturale e' piu' largo di sl_atr_max x ATR."""
    buy = direction == "BUY"
    entry = ask if buy else bid
    raw = (entry - swing_ref if buy else swing_ref - entry) + r["sl_buffer_atr"] * atr_v
    dist = max(raw, r["sl_atr_min"] * atr_v)
    if dist > r["sl_atr_max"] * atr_v:
        return None
    sign = 1 if buy else -1
    return {"entry": entry, "stop_loss": entry - sign * dist,
            "take_profits": [entry + sign * k * dist for k in r["tp_rr"]], "sl_distance": dist}


def validate(direction, entry, sl, tps, min_rr, min_stop, spread):
    """Controlli obbligatori prima dell'invio (Appendice C). Restituisce l'errore o None."""
    if direction == "BUY" and not (sl < entry < min(tps)):
        return "prezzi incoerenti: serve SL < entrata < TP"
    if direction == "SELL" and not (max(tps) < entry < sl):
        return "prezzi incoerenti: serve TP < entrata < SL"
    risk = abs(entry - sl)
    if abs(tps[0] - entry) / risk < min_rr - 1e-9:
        return f"rischio/rendimento sotto 1:{min_rr}"
    if risk < max(min_stop, 2 * spread):
        return "SL troppo vicino (minimo broker o spread)"
    return None


def lot_size(risk_money, sl_dist, tick_size, tick_value, vol_min, vol_step, vol_max):
    """lotti = rischio / perdita per lotto, arrotondato PER DIFETTO al passo del broker.
    Con tick_value/tick_size funziona anche se il conto non e' in dollari. 0 = rischio troppo piccolo."""
    loss_per_lot = sl_dist / tick_size * tick_value
    lots = math.floor(risk_money / loss_per_lot / vol_step + 1e-9) * vol_step
    lots = min(lots, vol_max)
    return round(lots, 8) if lots >= vol_min else 0.0


def evaluate_path(sig, bars, rr):
    """Segue il segnale sulle candele M1 (prezzi bid) dall'apertura. Con un solo TP (rr di un elemento) tutta
    la posizione si chiude li' o allo SL, come fa da solo l'ordine nel broker. I segnali nati con due TP
    (versioni vecchie): a TP1 meta' posizione e SL a break-even, poi TP2 o break-even. Se in una candela sono
    toccati sia SL sia TP si assume lo SL (prudenza). Restituisce (stato, risultato_in_R, candele_usate)."""
    buy = sig["direction"] == "BUY"
    e, sl, tp1, tp2 = sig["entry"], sig["stop_loss"], sig["tp1"], sig["tp2"]
    state = "active"
    for k, b in enumerate(bars.itertuples(), 1):
        spread = getattr(b, "spread_price", 0.0)
        hi, lo = (b.high, b.low) if buy else (b.high + spread, b.low + spread)  # SELL chiude all'ask
        hit = (lambda p: lo <= p) if buy else (lambda p: hi >= p)          # prezzo contro
        reach = (lambda p: hi >= p) if buy else (lambda p: lo <= p)        # prezzo a favore
        if state == "active":
            if hit(sl):
                return "stopped", -1.0, k
            if reach(tp1):
                if len(rr) == 1:
                    return "tp_hit", float(rr[0]), k
                state = "tp1_hit"
                if reach(tp2):
                    return "tp2_hit", 0.5 * rr[0] + 0.5 * rr[1], k
                continue
        if state == "tp1_hit":
            if hit(e):
                return "stopped", 0.5 * rr[0], k
            if reach(tp2):
                return "tp2_hit", 0.5 * rr[0] + 0.5 * rr[1], k
    return state, (0.5 * rr[0] if state == "tp1_hit" else None), len(bars)


def entry_gate(total, trigger, has_trigger, h4, reversal, cfg):
    """Condizioni tecniche della sezione 7.2. Restituisce (direzione, None) oppure (None, motivo)."""
    if abs(total) < cfg["signal_threshold"]:
        return None, f"punteggio {total:+.0f} sotto la soglia {cfg['signal_threshold']}"
    direction = "BUY" if total > 0 else "SELL"
    dsign = 1 if total > 0 else -1
    if np.sign(trigger) != dsign or not has_trigger:  # serve un BOS/CHOCH o uno sweep, non solo FVG
        return None, "nessun trigger di entrata nella direzione del punteggio"
    if h4 * dsign < -cfg["strong_htf_conflict"] and reversal != dsign:
        return None, "H4 fortemente contrario e nessuna inversione confermata (CHOCH dopo sweep)"
    return direction, None


def build_trade(direction, bid, ask, atr_v, trig_st, r, point, digits):
    """Entrata, SL e TP arrotondati ai decimali del broker. (trade, None) oppure (None, motivo)."""
    buy = direction == "BUY"
    px = ask if buy else bid
    # SL oltre l'ultimo swing dal lato giusto: minimo sotto il prezzo (BUY), massimo sopra (SELL)
    swings = [p for _, p in (trig_st["swing_lows"] if buy else trig_st["swing_highs"])
              if (p < px if buy else p > px)]
    if not swings:
        return None, "nessuno swing per posizionare lo SL"
    plan = plan_levels(direction, bid, ask, atr_v, swings[-1], r)
    if plan is None:
        return None, "SL strutturale troppo largo rispetto alla volatilita'"
    entry, sl = round(plan["entry"], digits), round(plan["stop_loss"], digits)
    # TP dallo SL gia' arrotondato, arrotondati lontano dall'entrata: il R:R non scende sotto il minimo
    risk_ticks = round(abs(entry - sl) / point)
    sign = 1 if buy else -1
    tps = [round(entry + sign * math.ceil(k * risk_ticks) * point, digits) for k in r["tp_rr"]]
    return {"entry": entry, "stop_loss": sl, "take_profits": tps, "ref": swings[-1]}, None


# ---------------------------------------------------------------- dati e analisi
def dxy_series(offset):
    """DXY giornaliero calcolato con la formula ICE dalle 6 coppie del broker (None se ne manca una)."""
    if mt.online():
        return None  # 6 coppie in piu' supererebbero il limite gratuito di Twelve Data; resta il tasso reale
    def build():
        closes = {}
        for pair in macro.DXY_W:
            if not mt.broker_name(pair):
                log.info("DXY: coppia %s non disponibile sul broker", pair)
                return None
            mt.symbol_info(pair)
            d = mt.candles(pair, "D1", 120, offset)
            closes[pair] = d.set_index(d.time.dt.date).close
        return macro.dxy_from_pairs(pd.DataFrame(closes).dropna())
    return macro.cached("dxy", 900, build)


def symbol_cfg(cfg, symbol, folder="parametri"):
    """Parametri tarati sul simbolo dal backtest (parametri/<SIMBOLO>.json), solo se hanno superato
    i criteri fuori campione. Ritorna (cfg da usare, modello ML o None)."""
    p = ml.load(Path(folder) / f"{symbol.upper()}.json")
    if not p or p.get("attivo") is not True:  # solo un vero booleano attiva i parametri
        return cfg, None
    c = {**cfg, "signal_threshold": p["signal_threshold"], "weights": {**cfg["weights"], "trigger": p["trigger_weight"]}}
    return c, p.get("ml")


def confidence(symbol, score, folder="parametri"):
    """Quante operazioni simili (stesso simbolo, stessa fascia di punteggio) hanno chiuso in guadagno nello
    storico: {"pct", "n", "pari"}, o None se il simbolo non e' mai stato provato (backtest.confidence)."""
    p = ml.load(Path(folder) / f"{symbol.upper()[:6]}.json") or {}
    bands = [b for b in p.get("fiducia", []) if b["da"] <= abs(score)]
    return {"pct": bands[-1]["vinte"], "n": bands[-1]["n"], "pari": bands[-1]["pari"]} if bands else None


def technical_total(structure, trigger, cfg):
    """Il punteggio che il backtest conosce (solo struttura + trigger): il modello ML e' allenato su questo."""
    w = cfg["weights"]
    return (w["structure"] * structure + w["trigger"] * trigger) / (w["structure"] + w["trigger"])


def analyze(symbol, cfg, db, now=None):
    now = now or datetime.now(timezone.utc)
    cfg, model = symbol_cfg(cfg, symbol)
    tcfg, r = cfg["technical"], cfg["risk"]
    info = mt.symbol_info(symbol)
    off = mt.server_offset(cfg["broker_utc_offset_hours"], symbol)
    frames = {tf: mt.candles(symbol, tf, tcfg["bars"], off) for tf in (*HTF, tcfg["trigger_tf"])}
    tick = mt.tick(symbol)
    rep = {"symbol": symbol, "time": now, "bid": tick.bid, "ask": tick.ask, "reasons": {}, "signal": None, "soglia": cfg["signal_threshold"], "digits": info.digits,
           "soglia_debole": cfg["weak_signals"]["min_score"]}

    # struttura multi-timeframe
    tf_scores = {}
    for tf in HTF:
        s, why, _ = ta.tf_score(frames[tf], tcfg)
        tf_scores[tf] = s
        rep["reasons"][tf] = why
    w = tcfg["structure_tf_weights"]
    structure = sum(w[tf] * tf_scores[tf] for tf in HTF) / sum(w.values())

    levels = ta.key_levels(frames["H1"])
    trig_df = frames[tcfg["trigger_tf"]]
    trigger, trig_why, reversal, trig_st = ta.trigger_score(trig_df, levels, tcfg)
    rep["reasons"]["trigger"] = trig_why or ["nessun trigger recente"]
    atr_v = float(ta.atr(trig_df, tcfg["atr"]).iloc[-1])

    # macro, dollaro, COT, notizie (positivo = rialzista per il simbolo)
    sign = macro.usd_sign(symbol)
    m, m_why = macro.macro_score() if sign else (None, [])
    dxy = dxy_series(off) if sign else None
    gold_d1 = frames["D1"].set_index(frames["D1"].time.dt.date).close if macro.is_gold(symbol) else None
    d, d_why = macro.dollar_yields_score(dxy, gold_d1) if sign else (None, [])
    c, c_why = macro.cot_score(symbol)
    n, n_why = news_ai.news_score(db, symbol, cfg["news"]["lookback_hours"])
    rep["news"] = news_ai.top(news_ai.relevant(db, symbol, cfg["news"]["lookback_hours"]))
    scores = {"macro": None if m is None else m * sign, "dollar_yields": None if d is None else d * sign,
              "cot": c, "news": n, "structure": structure, "trigger": trigger}
    rep["reasons"].update(macro=m_why, dollar_yields=d_why, cot=c_why, news=n_why)
    total = combine(scores, cfg["weights"])
    rep.update(scores={k: None if v is None else round(v) for k, v in scores.items()},
               tf_scores={k: round(v) for k, v in tf_scores.items()}, total=round(total, 1), levels=levels,
               atr=atr_v, events=macro.upcoming_events(symbol, now))
    rep["bias"] = "rialzista" if total > 10 else "ribassista" if total < -10 else "neutro"

    spread = tick.ask - tick.bid
    digits = info.digits
    calendar = {}  # il calendario si legge una volta sola, serve a entrambi i segnali

    def plan(score, table):
        """Condizioni della sezione 7.2, identiche per il segnale vero (punteggio completo, table=signals)
        e per quello ombra (sola parte tecnica, table=ombra): cosi' il confronto misura solo il punteggio.
        Il segnale debole (table=deboli) cambia solo la soglia e il rischio; conta anche i segnali veri per
        i limiti di perdita e per non ripetersi, mentre un segnale debole non ne blocca mai uno vero."""
        weak = table == "deboli"
        tables = ("signals", "deboli") if weak else (table,)
        gate = {**cfg, "signal_threshold": cfg["weak_signals"]["min_score"]} if weak else cfg
        lost = lambda since: sum(storage.realized_r_since(db, since.isoformat(), t) for t in tables)
        direction, why_not = entry_gate(score, trigger, bool(trig_why), tf_scores["H4"], reversal, gate)
        if not direction:
            return None, why_not
        dsign = 1 if direction == "BUY" else -1
        conf = confidence(symbol, score)
        # con il filtro ML attivo decide lui, piu' sotto, ma solo sui segnali pieni: sui deboli non e' mai stato provato.
        # i segnali ombra non partono, ma si contano lo stesso
        if table != "ombra" and (weak or not model) and conf and conf["pct"] < conf["pari"]:
            return None, f"fiducia {conf['pct']}%, sotto il {conf['pari']}% che serve per andare in pari: nello storico segnali cosi' hanno perso"
        if "ev" not in calendar:
            calendar["ev"] = macro.calendar_block(symbol, now, cfg["calendar"]["block_minutes_before"],
                                                  cfg["calendar"]["block_minutes_after"])
        if calendar["ev"]:
            return None, f"evento ad alto impatto: {calendar['ev']}"
        against = cfg["news"].get("block_against")  # null in config.yaml = nessun blocco
        if table != "ombra" and against and n is not None and n * dsign <= -against:
            return None, f"notizie forti in direzione contraria ({n:+.0f}): {n_why[0]}"
        if spread > r["max_spread_atr"] * atr_v:
            return None, f"spread {spread:.2f} troppo alto rispetto all'ATR {atr_v:.2f}"
        day = now.replace(hour=0, minute=0, second=0, microsecond=0)
        if lost(day) <= -r["max_daily_loss_r"]:
            return None, "limite di perdita giornaliero raggiunto"
        if lost(day - timedelta(days=day.weekday())) <= -r["max_weekly_loss_r"]:
            return None, "limite di perdita settimanale raggiunto"
        cap = r.get("max_signals_per_day")  # null in config.yaml = nessun limite
        if cap and len(storage.signals_since(db, day.isoformat(), table)) >= cap:
            return None, "numero massimo di segnali giornalieri raggiunto"
        gap = (now - timedelta(minutes=r["min_minutes_between_same_direction"])).isoformat()
        prev = [s for t in tables for s in storage.signals_since(db, "", t) if s["symbol"] == symbol]
        is_open = lambda s: s["status"] in ("active", "tp1_hit")
        if any(s["direction"] == direction and (is_open(s) or s["created_utc"] >= gap) for s in prev):
            return None, "segnale gia' aperto o troppo vicino nella stessa direzione"
        if weak and any(map(is_open, prev)):
            return None, "segnale aperto in direzione opposta"

        # entrata, SL, TP
        trade, why_not = build_trade(direction, tick.bid, tick.ask, atr_v, trig_st, r, info.point, digits)
        if not trade:
            return None, why_not
        entry, sl, tps, ref = trade["entry"], trade["stop_loss"], trade["take_profits"], trade["ref"]
        err = validate(direction, entry, sl, tps, r["min_rr"], info.trade_stops_level * info.point, spread)
        if err:
            return None, err
        prob = None
        if model:  # stesse caratteristiche usate in allenamento (backtest.simulate)
            hour = now.hour  # ora di chiusura dell'ultima M15, come nel backtest
            prob = ml.predict(model, ml.features(technical_total(structure, trigger, cfg), structure, trigger,
                                                 tf_scores["H4"], reversal, atr_v, entry, abs(entry - sl), hour, dsign))
            if prob < cfg["backtest"]["ml"]["min_prob"]:
                return None, f"filtro ML: probabilita' stimata di guadagno {prob:.0%}"
        eq = mt.equity()
        risk_pct = cfg["weak_signals"]["risk_pct"] if weak else r["risk_pct"]
        lots = lot_size(eq * risk_pct / 100, abs(entry - sl), info.trade_tick_size, info.trade_tick_value,
                        info.volume_min, info.volume_step, info.volume_max) if eq else None
        drift = r["max_entry_drift_r"] * abs(entry - sl)
        why = [*rep["reasons"]["trigger"], *rep["reasons"]["H4"][:1]]
        why += [x for k in ("macro", "dollar_yields", "cot") for x in rep["reasons"][k][:1]
                if table != "ombra" and scores[k] is not None and np.sign(scores[k]) == dsign]
        return {
            "id": f"{now:%Y-%m-%dT%H:%M:%SZ}-{symbol}-{direction}" + {"ombra": "-tecnico", "deboli": "-debole"}.get(table, ""),
            "created_at_utc": now.isoformat(timespec="seconds"), "symbol": symbol, "direction": direction,
            "order_type": "market", "entry": entry, "stop_loss": sl, "take_profits": tps,
            "risk_reward": r["tp_rr"], "score": round(score, 1),
            "entry_range": [round(entry - drift, digits), round(entry + drift, digits)],
            "account": mt.account(), "risk_pct": risk_pct,
            "confidence": conf,
            "ml_probability": None if prob is None else round(prob, 3),
            "valid_until_utc": (now + timedelta(hours=r["signal_valid_hours"])).isoformat(timespec="seconds"),
            "invalidation": {"timeframe": tcfg["trigger_tf"], "condition": "close_below" if dsign > 0 else "close_above",
                             "price": round(ref, digits)},
            "scores": rep["scores"], "reasons": why, "news": rep["news"] if table != "ombra" else [],
            "news_note": n_why[0] if n is None and n_why else None, "lots": lots, "status": "active", "digits": digits,
            "weak": weak, "threshold": cfg["signal_threshold"],
        }, None

    rep["signal"], rep["no_signal"] = plan(total, "signals")
    low = cfg["weak_signals"]["min_score"]  # null in config.yaml = nessun segnale debole
    rep["weak"] = None
    if low is not None and low <= abs(total) < cfg["signal_threshold"]:
        rep["weak"], why_not = plan(total, "deboli")
        if why_not:
            rep["no_signal"] += f"; nemmeno un segnale debole: {why_not}"
    rep["shadow"], _ = plan(technical_total(structure, trigger, cfg), "ombra")
    return rep


def check_invalidation(db, s, table, off, notify):
    """Avvisa una volta sola se una M15 ha chiuso oltre il livello di invalidazione prima dello stop."""
    d = json.loads(s["data"])
    inv = d.get("invalidation")
    if not inv or d.get("invalidated_at"):
        return
    try:
        bars = mt.candles(s["symbol"], inv["timeframe"], 400, off)
    except Exception as e:
        log.warning("Invalidazione di %s non controllata: %s", s["id"], e)
        return
    close = bars.close[bars.time >= pd.Timestamp(s["created_utc"])]
    below = inv["condition"] == "close_below"
    if not (close < inv["price"] if below else close > inv["price"]).any():
        return
    d["invalidated_at"] = storage.now_iso()
    storage.set_data(db, d, table)
    notify(f"{s['symbol']} {s['direction']}: scenario non piu' valido, una candela {inv['timeframe']} ha chiuso "
           f"{'sotto' if below else 'sopra'} {inv['price']}. Valuta se uscire prima dello stop.")


def check_entry(db, s, table, bars, notify):
    """Chiude l'entrata, e avvisa una volta sola, se il prezzo e' uscito dalla fascia in cui il segnale era valido:
    chi entrasse dopo avrebbe un rischio o un guadagno diversi da quelli del segnale. True se l'ha chiusa adesso."""
    d = json.loads(s["data"])
    rng = d.get("entry_range")
    if not rng or d.get("entry_closed_at") or storage.now_iso() > s["valid_until_utc"]:
        return False
    bars = bars[bars.time >= pd.Timestamp(s["created_utc"])]  # con i prezzi online la prima M15 comincia prima del segnale
    cost = bars.spread_price if s["direction"] == "BUY" and "spread_price" in bars else 0.0  # chi compra entra all'ask
    if not len(bars) or (bars.low + cost).min() >= rng[0] and (bars.high + cost).max() <= rng[1]:
        return False
    d["entry_closed_at"] = storage.now_iso()
    storage.set_data(db, d, table)
    notify(f"{s['symbol']} {s['direction']}: entrata chiusa, il prezzo e' uscito dalla fascia {rng[0]} - {rng[1]}. "
           "Se non sei gia' dentro non entrare piu'. Se sei dentro lascia stop loss e take profit dove sono.")
    return True


def open_state(db):
    """I segnali aperti come li vede chi usa Aurum: contenuto completo piu' prezzo e risultato di adesso."""
    out = []
    for table in ("signals", "deboli"):
        for s in storage.open_signals(db, table):
            d = json.loads(s["data"])
            buy, risk = s["direction"] == "BUY", abs(s["entry"] - s["stop_loss"])
            try:
                t = mt.tick(s["symbol"])
                price = t.bid if buy else t.ask  # il prezzo a cui si chiuderebbe
                move = (price - s["entry"]) / risk * (1 if buy else -1)
                now_r = move if s["status"] == "active" else 0.5 * d["risk_reward"][0] + 0.5 * move
            except Exception as e:
                log.info("Prezzo di %s non disponibile: %s", s["symbol"], e)
                price = now_r = None
            out.append({**d, "status": s["status"], "price": price, "now_r": now_r, "updated": storage.now_iso(),
                        "expired": bool(d.get("entry_closed_at")) or storage.now_iso() > s["valid_until_utc"]})
    return out


def track(db, cfg, notify):
    """Aggiorna i segnali aperti con le candele M1 (sezione 11.2: TP raggiunto, SL colpito).
    Segue anche i segnali ombra, con le stesse regole, ma senza notifiche."""
    for table in storage.TABLES:
        for s in storage.open_signals(db, table):
            try:
                off = mt.server_offset(cfg["broker_utc_offset_hours"], s["symbol"])
                bars = mt.candles_since(s["symbol"], "M1", datetime.fromisoformat(s["created_utc"]), off)
                point = mt.symbol_info(s["symbol"]).point
            except Exception as e:
                log.warning("Tracking %s non riuscito: %s", s["id"], e)
                continue
            if "spread" in bars:
                bars["spread_price"] = bars.spread * point
            # i TP del segnale, non quelli di config.yaml: possono essere cambiati dopo l'invio
            status, res, _ = evaluate_path(dict(s), bars, json.loads(s["data"])["risk_reward"])
            if status == s["status"]:
                # uno solo per giro: entrambi riscrivono il contenuto del segnale
                if table != "ombra" and status == "active" and not check_entry(db, s, table, bars, notify):
                    check_invalidation(db, s, table, off, notify)
                continue
            final = status in ("stopped", "tp_hit", "tp2_hit")
            storage.set_status(db, s["id"], status, result_r=res if final else None, final=final, table=table)
            if table != "ombra":
                label = {"tp_hit": "take profit raggiunto, posizione chiusa", "tp2_hit": "TP2 raggiunto",
                         "tp1_hit": f"TP1 raggiunto. Chiudi meta' posizione e sposta lo stop loss a {s['entry']}",
                         "stopped": "chiuso dallo stop loss" if res and res < 0 else "tornato all'entrata dopo TP1"}
                notify(("Segnale debole " if table == "deboli" else "") + f"{s['symbol']} {s['direction']}: {label[status]}" + (f" — risultato {res:+.1f}R" if final else ""))
