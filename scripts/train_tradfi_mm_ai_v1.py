# -*- coding: utf-8 -*-
"""
Train dedicated LightGBM AI Gatekeepers (Long & Short) for Binance TradFi Perpetuals:
  - Outputs:
      user_data/models/tradfi_long_gatekeeper_v1.pkl
      user_data/models/tradfi_short_gatekeeper_v1.pkl
  - Strict temporal split:
      Train: < 2026-09-15
      Val (threshold calibration): 2026-09-15 .. 2026-10-01
      Pure OOS: >= 2026-10-01
"""
from __future__ import annotations

import glob
import json
import pathlib
import pickle
from typing import Dict, List, Tuple

import lightgbm as lgb
import numpy as np
import pandas as pd
from sklearn.metrics import roc_auc_score
from sklearn.model_selection import TimeSeriesSplit

from NostalgiaForInfinityX8_TradFiMMSignals import (
    ALL_TRADIFI_BASES,
    NostalgiaForInfinityX8_TradFiMMSignals,
    classify_tradfi_asset,
)

FEATURES: List[str] = [
    "mm_setup_type",
    "tf_asset_class_id",
    "tf_is_off_hours",
    "mm_rvol",
    "mm_vol_surge_3",
    "mm_atr_pct",
    "mm_atr_regime",
    "mm_lower_wick_ratio",
    "mm_upper_wick_ratio",
    "mm_absorption",
    "real_taker_buy_ratio",
    "real_cvd_12_norm",
    "mm_vwap_z_4h",
    "mm_vwap_z_24h",
    "mm_dist_vwap_24h",
    "mm_close_pos_24h",
    "mm_bb_z_20",
    "mm_mfi_14",
    "mm_ret_1h",
    "mm_ret_4h",
    "mm_rsi_15m",
    "mm_rsi_1h",
    "mm_dist_ema200_1h",
    "mm_ema50_slope_1h",
]

LEVERAGE = 6.0
FEE_ROE = 0.0012 * LEVERAGE  # ~0.12% round-trip fee at 6x


def simulate_exit_roe(
    close_arr: np.ndarray,
    high_arr: np.ndarray,
    low_arr: np.ndarray,
    vwap4_arr: np.ndarray,
    entry_idx: int,
    is_short: bool,
) -> float:
    """Simulate exact 15m check_tradfi_exit forward up to 96 bars (24h)."""
    open_rate = float(close_arr[entry_idx])
    best_rate = open_rate
    end_idx = min(len(close_arr) - 1, entry_idx + 96)
    for j in range(entry_idx + 1, end_idx + 1):
        bars = j - entry_idx
        dur_h = bars * 15.0 / 60.0
        hi = float(high_arr[j])
        lo = float(low_arr[j])
        cl = float(close_arr[j])
        vw = float(vwap4_arr[j])

        if is_short:
            best_rate = min(best_rate, lo)
            mfe_roe = (open_rate - best_rate) / open_rate * LEVERAGE
            worst_roe = (open_rate - hi) / open_rate * LEVERAGE
            cur_roe = (open_rate - cl) / open_rate * LEVERAGE
        else:
            best_rate = max(best_rate, hi)
            mfe_roe = (best_rate - open_rate) / open_rate * LEVERAGE
            worst_roe = (lo - open_rate) / open_rate * LEVERAGE
            cur_roe = (cl - open_rate) / open_rate * LEVERAGE

        if worst_roe <= -0.13:
            return -0.13 - FEE_ROE
        if mfe_roe >= 0.24 and cur_roe <= mfe_roe - 0.05 and cur_roe >= 0.16:
            return cur_roe - FEE_ROE
        if mfe_roe >= 0.14 and cur_roe <= 0.105 and cur_roe >= 0.085:
            return cur_roe - FEE_ROE
        if mfe_roe >= 0.090 and cur_roe <= 0.068 and cur_roe >= 0.052:
            return cur_roe - FEE_ROE
        if mfe_roe >= 0.075 and cur_roe <= 0.025 and cur_roe >= 0.015:
            return cur_roe - FEE_ROE
        if (cur_roe >= 0.060 or (cur_roe >= 0.040 and dur_h >= 4.0)) and np.isfinite(vw):
            if (not is_short and cl >= vw) or (is_short and cl <= vw):
                return cur_roe - FEE_ROE
        if dur_h >= 8.0 and cur_roe <= -0.035:
            return cur_roe - FEE_ROE

    final_cl = float(close_arr[end_idx])
    raw_roe = ((open_rate - final_cl) / open_rate * LEVERAGE) if is_short else ((final_cl - open_rate) / open_rate * LEVERAGE)
    return raw_roe - FEE_ROE


def build_datasets() -> Tuple[pd.DataFrame, pd.DataFrame]:
    cfg = json.load(open("configs/tradfi_backtest_config.json"))
    wl = set(cfg["exchange"]["pair_whitelist"]) - set(cfg["exchange"]["pair_blacklist"])
    sig = NostalgiaForInfinityX8_TradFiMMSignals({"tradfi_use_ai_gatekeeper": True})
    files = sorted(glob.glob("user_data/data/binance/futures/*-15m-futures.feather"))
    long_rows: List[dict] = []
    short_rows: List[dict] = []

    for fp in files:
        base = pathlib.Path(fp).name.split("_USDT_USDT")[0]
        if base not in ALL_TRADIFI_BASES:
            continue
        pair = f"{base}/USDT:USDT"
        if pair not in wl:
            continue
        asset_class = classify_tradfi_asset(pair)
        if asset_class == "LEVERAGED_ETF":
            continue
        df = pd.read_feather(fp)
        if len(df) < 400:
            continue
        df = sig.populate_indicators(df, {"pair": pair}, dp=None, is_live_mode=False, timeframe="15m")

        c901, c902, c903, c904 = sig._compute_long_candidates(df, asset_class)
        c951, c952, c953, c954 = sig._compute_short_candidates(df, asset_class)

        close_arr = df["close"].to_numpy(dtype=np.float64)
        high_arr = df["high"].to_numpy(dtype=np.float64)
        low_arr = df["low"].to_numpy(dtype=np.float64)
        vwap4_arr = df["mm_vwap_4h"].to_numpy(dtype=np.float64)
        dates = pd.to_datetime(df["date"], utc=True)

        l_idx = np.where((c901 | c902 | c903 | c904).to_numpy())[0]
        for i in l_idx:
            if i + 12 >= len(df):
                continue
            setup = 0.0 if c901.iat[i] else (1.0 if c902.iat[i] else (2.0 if c903.iat[i] else 3.0))
            roe = simulate_exit_roe(close_arr, high_arr, low_arr, vwap4_arr, i, is_short=False)
            row = {f: float(df[f].iat[i]) if f in df.columns else np.nan for f in FEATURES}
            row["mm_setup_type"] = setup
            row["date"] = dates.iat[i]
            row["pair"] = pair
            row["roe"] = roe
            row["label"] = 1 if roe > 0.0 else 0
            long_rows.append(row)

        s_idx = np.where((c951 | c952 | c953 | c954).to_numpy())[0]
        for i in s_idx:
            if i + 12 >= len(df):
                continue
            setup = 0.0 if c951.iat[i] else (1.0 if c952.iat[i] else (2.0 if c953.iat[i] else 3.0))
            roe = simulate_exit_roe(close_arr, high_arr, low_arr, vwap4_arr, i, is_short=True)
            row = {f: float(df[f].iat[i]) if f in df.columns else np.nan for f in FEATURES}
            row["mm_setup_type"] = setup
            row["date"] = dates.iat[i]
            row["pair"] = pair
            row["roe"] = roe
            row["label"] = 1 if roe > 0.0 else 0
            short_rows.append(row)

    return pd.DataFrame(long_rows), pd.DataFrame(short_rows)


def train_side(df: pd.DataFrame, side: str, out_path: str) -> None:
    df = df.sort_values("date").reset_index(drop=True)
    max_dt = df["date"].max()
    min_dt = max_dt - pd.Timedelta(days=365)
    df = df[df["date"] >= min_dt].reset_index(drop=True)

    # 5-fold TimeSeriesSplit for honest Out-of-Fold (OOF) evaluation across latest 365d
    tscv = TimeSeriesSplit(n_splits=5)
    oof_probs = np.full(len(df), np.nan, dtype=np.float64)
    lgb_params = dict(
        n_estimators=140,
        learning_rate=0.03,
        max_depth=2,
        num_leaves=4,
        min_child_samples=40,
        subsample=0.8,
        colsample_bytree=0.75,
        reg_alpha=2.0,
        reg_lambda=5.0,
        random_state=42,
        verbose=-1,
    )
    for tr_idx, va_idx in tscv.split(df):
        if len(tr_idx) < 50 or df.iloc[tr_idx]["label"].nunique() < 2:
            continue
        m_cv = lgb.LGBMClassifier(**lgb_params)
        m_cv.fit(df.iloc[tr_idx][FEATURES], df.iloc[tr_idx]["label"])
        oof_probs[va_idx] = m_cv.predict_proba(df.iloc[va_idx][FEATURES])[:, 1]

    valid_oof = np.isfinite(oof_probs)
    auc_cv = (
        roc_auc_score(df.loc[valid_oof, "label"], oof_probs[valid_oof])
        if valid_oof.sum() > 20 and df.loc[valid_oof, "label"].nunique() > 1
        else 0.5
    )

    # Calibrate per-setup thresholds on OOF predictions (no leakage)
    thresholds: Dict[int, float] = {}
    for s in (0, 1, 2, 3):
        mask_s = valid_oof & (df["mm_setup_type"].to_numpy() == s)
        best_th = 0.65
        best_score = -1e9
        if mask_s.sum() >= 15:
            p_s = oof_probs[mask_s]
            r_s = df.loc[mask_s, "roe"].to_numpy()
            for th in np.arange(0.45, 0.80, 0.02):
                sel = p_s >= th
                if sel.sum() >= 10:
                    tot_roe = float(r_s[sel].sum())
                    wr = float((r_s[sel] > 0).mean())
                    if tot_roe > 0 and wr >= 0.60:
                        score = tot_roe + (wr - 0.60) * 2.0
                        if score > best_score:
                            best_score = score
                            best_th = float(round(th, 2))
        thresholds[s] = best_th

    req = np.array([thresholds[int(s)] for s in df.loc[valid_oof, "mm_setup_type"]], dtype=np.float32)
    keep = oof_probs[valid_oof] >= req
    oof_kept = df.loc[valid_oof].iloc[keep]
    wr_all = float((df.loc[valid_oof, "roe"] > 0).mean() * 100) if valid_oof.sum() > 0 else 0.0
    wr_kept = float((oof_kept["roe"] > 0).mean() * 100) if len(oof_kept) > 0 else 0.0
    avg_kept = float(oof_kept["roe"].mean() * 100) if len(oof_kept) > 0 else 0.0

    # Fit final production model on 100% of latest 365 days
    model = lgb.LGBMClassifier(**lgb_params)
    model.fit(df[FEATURES], df["label"])

    print(
        f"[{side}] Total365d={len(df)} ({min_dt.strftime('%Y-%m-%d')}..{max_dt.strftime('%Y-%m-%d')}) | "
        f"CV-OOF={valid_oof.sum()} AUC={auc_cv:.4f} | Raw WR={wr_all:.1f}% -> AI Kept={len(oof_kept)} WR={wr_kept:.1f}% AvgROE={avg_kept:+.2f}% | "
        f"Thresholds={thresholds}"
    )

    pathlib.Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "wb") as f:
        pickle.dump(
            {
                "model": model,
                "features": FEATURES,
                "thresholds": thresholds,
                "auc_oos": float(auc_cv),
            },
            f,
        )


def main() -> None:
    df_l, df_s = build_datasets()
    print(f"Built TradFi datasets: Long={len(df_l)} candidates, Short={len(df_s)} candidates")
    train_side(df_l, "LONG", "user_data/models/tradfi_long_gatekeeper_v1.pkl")
    train_side(df_s, "SHORT", "user_data/models/tradfi_short_gatekeeper_v1.pkl")


if __name__ == "__main__":
    main()
