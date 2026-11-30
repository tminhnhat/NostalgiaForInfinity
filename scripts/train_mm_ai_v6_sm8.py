# -*- coding: utf-8 -*-
"""
AI Gatekeeper v6 (Multi-Exit Simulation + EV-Calibrated Smart Money 8-Tag Engine)
Caches the 76-pair candidate dataset with exact train-serve parity and evaluates
multiple exit engines + AI models (LightGBM / HistGB) to maximize OOS Total ROE.
"""
from __future__ import annotations

import json
import pickle
import sys
import time
from pathlib import Path
from typing import Dict, List, Tuple

import lightgbm as lgb
import numpy as np
import pandas as pd
from sklearn.metrics import roc_auc_score

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from NostalgiaForInfinityX8_MMLiquiditySignals import NostalgiaForInfinityX8_MMLiquiditySignals

V6_FEATURES: List[str] = [
    "mm_lower_wick_ratio", "mm_upper_wick_ratio", "mm_body_pct",
    "mm_atr_pct", "mm_range_atr", "mm_atr_regime",
    "mm_rvol", "mm_vol_surge_3", "mm_absorption", "mm_log_qvol_1h",
    "real_taker_buy_ratio", "real_taker_delta_norm",
    "real_cvd_12_norm", "real_cvd_48_norm", "real_cvd_div_long", "real_cvd_div_short",
    "mm_mfi_14", "mm_cmf_20",
    "mm_vwap_z_4h", "mm_vwap_z_24h", "mm_dist_vwap_24h",
    "mm_dist_swing_low_24h", "mm_dist_swing_high_24h", "mm_close_pos_24h",
    "mm_bb_z_20", "mm_bb_width_20",
    "mm_ret_5m", "mm_ret_15m", "mm_ret_1h", "mm_ret_4h", "mm_ret_24h",
    "mm_rsi_5m", "mm_rsi_15m", "mm_rsi_1h",
    "mm_dist_ema200_1h", "mm_ema50_slope_1h",
    "btc_ret_15m", "btc_ret_1h", "btc_rsi_5m",
    "mm_rel_btc_15m", "mm_rel_btc_1h",
    "mm_setup_type",
]


def sim_fixed_rr(
    opens: np.ndarray, highs: np.ndarray, lows: np.ndarray, closes: np.ndarray,
    idx: int, is_short: bool, leverage: float = 6.0,
    tp_roe: float = 0.18, sl_roe: float = -0.12, horizon: int = 192,
) -> float:
    n = len(closes)
    if idx + 2 >= n:
        return 0.0
    entry = float(opens[idx + 1])
    if entry <= 0.0:
        return 0.0
    tp_spot = tp_roe / leverage
    sl_spot = abs(sl_roe) / leverage
    end = min(idx + 1 + horizon, n)
    fee_roe = 0.0008 * leverage
    for j in range(idx + 1, end):
        hi, lo = float(highs[j]), float(lows[j])
        if is_short:
            if (hi - entry) / entry >= sl_spot:
                return sl_roe - fee_roe
            if (entry - lo) / entry >= tp_spot:
                return tp_roe - fee_roe
        else:
            if (entry - lo) / entry >= sl_spot:
                return sl_roe - fee_roe
            if (hi - entry) / entry >= tp_spot:
                return tp_roe - fee_roe
    exit_p = float(closes[end - 1])
    ret = ((entry - exit_p) / entry if is_short else (exit_p - entry) / entry) * leverage - fee_roe
    return float(ret)


def sim_adaptive_trail(
    opens: np.ndarray, highs: np.ndarray, lows: np.ndarray, closes: np.ndarray,
    idx: int, is_short: bool, leverage: float = 6.0,
    sl_roe: float = -0.18, horizon: int = 288,
) -> float:
    """Simulate trailing stop with breakeven lock at +6% ROE and wide runner trail."""
    n = len(closes)
    if idx + 2 >= n:
        return 0.0
    entry = float(opens[idx + 1])
    if entry <= 0.0:
        return 0.0
    end = min(idx + 1 + horizon, n)
    fee_roe = 0.0008 * leverage
    mfe = 0.0
    for j in range(idx + 1, end):
        hi, lo, cl = float(highs[j]), float(lows[j]), float(closes[j])
        if is_short:
            worst = (entry - hi) / entry * leverage
            best = (entry - lo) / entry * leverage
            cur = (entry - cl) / entry * leverage
        else:
            worst = (lo - entry) / entry * leverage
            best = (hi - entry) / entry * leverage
            cur = (cl - entry) / entry * leverage
        if worst <= sl_roe:
            return sl_roe - fee_roe
        if best > mfe:
            mfe = best
        # Trailing tiers
        if mfe >= 0.35 and cur <= mfe - 0.08:
            return float(cur - fee_roe)
        if mfe >= 0.20 and cur <= mfe - 0.06:
            return float(cur - fee_roe)
        if mfe >= 0.10 and cur <= 0.04:
            return float(0.04 - fee_roe)
        if mfe >= 0.065 and cur <= 0.005:
            return float(0.005 - fee_roe)
    exit_p = float(closes[end - 1])
    ret = ((entry - exit_p) / entry if is_short else (exit_p - entry) / entry) * leverage - fee_roe
    return float(ret)


def build_or_load_dataset(cache_path: Path) -> pd.DataFrame:
    if cache_path.exists():
        print(f"Loading cached dataset from {cache_path}...", flush=True)
        return pd.read_parquet(cache_path)

    cfg = json.load(open(ROOT / "configs/backtest_fixed_stake_config.json"))
    pairs = cfg["exchange"]["pair_whitelist"]
    data_dir = ROOT / "user_data/data/binance/futures"
    btc_df = pd.read_feather(data_dir / "BTC_USDT_USDT-5m-futures.feather")

    class LocalDP:
        def get_pair_dataframe(self, pair: str, timeframe: str) -> pd.DataFrame:
            return btc_df

    mm = NostalgiaForInfinityX8_MMLiquiditySignals({})
    dp = LocalDP()
    rows = []

    for i, p in enumerate(pairs):
        fn = data_dir / (p.replace("/", "_").replace(":", "_") + "-5m-futures.feather")
        if not fn.exists():
            continue
        df = pd.read_feather(fn)
        df = mm.populate_indicators(df, {"pair": p}, dp=dp)

        opens = df["open"].to_numpy(dtype=np.float64)
        highs = df["high"].to_numpy(dtype=np.float64)
        lows = df["low"].to_numpy(dtype=np.float64)
        closes = df["close"].to_numpy(dtype=np.float64)
        dates = pd.to_datetime(df["date"], utc=True).to_numpy()

        for side_str, is_short, masks in [
            ("long", False, mm.compute_sm8_long_candidates(df)),
            ("short", True, mm.compute_sm8_short_candidates(df)),
        ]:
            c0, c1, c2, c3 = masks
            mask = c0 | c1 | c2 | c3
            idxs = np.flatnonzero(mask.to_numpy())
            last_pos = -100
            for pos in idxs:
                if pos - last_pos < 6:
                    continue
                last_pos = pos
                setup = 0.0 if c0.iat[pos] else (1.0 if c1.iat[pos] else (2.0 if c2.iat[pos] else 3.0))
                row = {f: float(df[f].iat[pos]) for f in V6_FEATURES if f != "mm_setup_type"}
                row["mm_setup_type"] = setup
                row["date"] = dates[pos]
                row["pair"] = p
                row["side"] = side_str
                row["ret_rr"] = sim_fixed_rr(opens, highs, lows, closes, pos, is_short, tp_roe=0.18, sl_roe=-0.12)
                row["ret_hiwr"] = sim_fixed_rr(opens, highs, lows, closes, pos, is_short, tp_roe=0.07, sl_roe=-0.28)
                row["ret_trail"] = sim_adaptive_trail(opens, highs, lows, closes, pos, is_short, sl_roe=-0.18)
                rows.append(row)

        if (i + 1) % 20 == 0:
            print(f"Processed {i+1}/{len(pairs)} pairs | Total rows={len(rows)}", flush=True)

    out_df = pd.DataFrame(rows)
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    out_df.to_parquet(cache_path, index=False)
    print(f"Cached dataset -> {cache_path} ({len(out_df)} rows)", flush=True)
    return out_df


def evaluate_regime(df: pd.DataFrame, side: str, ret_col: str, out_path: Path, save: bool = False) -> None:
    sub = df[df["side"] == side].sort_values("date").reset_index(drop=True)
    sub["date"] = pd.to_datetime(sub["date"], utc=True)
    sub["label"] = (sub[ret_col] > 0.015).astype(int)

    train = sub[sub["date"] < "2026-07-01"]
    val = sub[(sub["date"] >= "2026-07-01") & (sub["date"] < "2026-08-25")]
    oos = sub[sub["date"] >= "2026-08-25"]

    model = lgb.LGBMClassifier(
        n_estimators=1000,
        learning_rate=0.02,
        max_depth=5,
        num_leaves=24,
        min_child_samples=60,
        subsample=0.8,
        subsample_freq=1,
        colsample_bytree=0.75,
        reg_alpha=3.0,
        reg_lambda=15.0,
        random_state=42,
        verbose=-1,
    )
    model.fit(
        train[V6_FEATURES], train["label"],
        eval_set=[(val[V6_FEATURES], val["label"])],
        callbacks=[lgb.early_stopping(60, verbose=False)],
    )
    p_va = model.predict_proba(val[V6_FEATURES])[:, 1]
    p_te = model.predict_proba(oos[V6_FEATURES])[:, 1]
    auc_va = float(roc_auc_score(val["label"], p_va))
    auc_te = float(roc_auc_score(oos["label"], p_te))

    print(f"\n[{side.upper()} | {ret_col}] ValAUC={auc_va:.4f} OOS_AUC={auc_te:.4f} | Base OOS AvgROE={oos[ret_col].mean()*100:+.2f}%")
    best_thresholds: Dict[int, float] = {}
    for s_id in [0, 1, 2, 3]:
        m_va = val["mm_setup_type"] == float(s_id)
        m_te = oos["mm_setup_type"] == float(s_id)
        best_th, best_tot = 0.75, -1e9
        for th in np.arange(0.35, 0.85, 0.02):
            sel = m_va & (p_va >= th)
            n_sel = int(sel.sum())
            if n_sel < 20:
                continue
            avg_r = float(val.loc[sel, ret_col].mean())
            tot_r = n_sel * avg_r
            if avg_r > 0.005 and tot_r > best_tot:
                best_tot = tot_r
                best_th = float(round(th, 2))
        best_thresholds[s_id] = best_th
        sel_te = m_te & (p_te >= best_th)
        n_te = int(sel_te.sum())
        avg_te = float(oos.loc[sel_te, ret_col].mean() * 100) if n_te > 0 else 0.0
        wr_te = float((oos.loc[sel_te, ret_col] > 0).mean() * 100) if n_te > 0 else 0.0
        print(f"  Setup {s_id}: th>={best_th:.2f} | OOS N={n_te:<5} WR={wr_te:5.1f}% AvgROE={avg_te:+5.2f}% TotROE={n_te*avg_te:+8.1f}%")

    if save:
        payload = {
            "model": model,
            "features": V6_FEATURES,
            "thresholds": best_thresholds,
            "side": side,
            "auc_val": auc_va,
            "auc_oos": auc_te,
            "n_pairs": 76,
        }
        with open(out_path, "wb") as f:
            pickle.dump(payload, f)
        print(f"  Saved -> {out_path}")


if __name__ == "__main__":
    t0 = time.time()
    cache = ROOT / "user_data/models/sm8_v6_dataset.parquet"
    df_all = build_or_load_dataset(cache)
    for col in ["ret_rr", "ret_hiwr", "ret_trail"]:
        evaluate_regime(df_all, "long", col, ROOT / "user_data/models/mm_long_gatekeeper_v6_sm.pkl", save=(col == "ret_trail"))
        evaluate_regime(df_all, "short", col, ROOT / "user_data/models/mm_short_gatekeeper_v6_sm.pkl", save=(col == "ret_trail"))
    print(f"Done in {time.time()-t0:.1f}s")
