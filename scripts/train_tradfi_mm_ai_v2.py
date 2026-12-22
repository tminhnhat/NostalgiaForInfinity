# -*- coding: utf-8 -*-
"""Train TradFi AI Gatekeepers v2 on current P1/P2 entry+exit logic.

- Candidate universe: current optimized active tags (901-905, 951-954).
- Labels: simulated P2 exit outcome (hard_sl / trails / mfe_protect per tag profile / VWAP / timestop / 24h).
- Features: live-available OHLCV/klines/session/asset features only (no funding/OI/positioning REST fields).
- Temporal discipline: walk-forward OOF with embargo on <2026-09-15, model trained only on <2026-09-15;
  holdout >=2026-09-15 used only for diagnostics / OOS AUC, never training.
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
    "tf_is_us_open_drive",
    "tf_is_mon_reopen",
    "tf_is_fri_close",
    "tf_in_us_session",
    "tf_in_asia_session",
    "tf_is_weekday",
    "mm_rvol",
    "mm_vol_surge_3",
    "mm_atr_pct",
    "mm_atr_regime",
    "mm_lower_wick_ratio",
    "mm_upper_wick_ratio",
    "mm_absorption",
    "real_taker_buy_ratio",
    "real_cvd_12_norm",
    "real_cvd_48_norm",
    "real_cvd_div_long",
    "real_cvd_div_short",
    "mm_vwap_z_4h",
    "mm_vwap_z_24h",
    "mm_dist_vwap_24h",
    "mm_close_pos_24h",
    "mm_bb_z_20",
    "mm_bb_width_20",
    "mm_mfi_14",
    "mm_ret_5m",
    "mm_ret_15m",
    "mm_ret_1h",
    "mm_ret_4h",
    "mm_ret_24h",
    "mm_rsi_15m",
    "mm_rsi_1h",
    "mm_dist_ema200_1h",
    "mm_ema50_slope_1h",
    "mm_quote_vol_1h",
    "mm_quote_vol_24h",
    "btc_ret_1h",
]

LEVERAGE = 6.0
FEE_ROE = 0.0012 * LEVERAGE  # ~0.12% round-trip at 6x
CUT_DATE = pd.Timestamp("2026-09-15", tz="UTC")


def simulate_exit_roe(
    close_arr: np.ndarray,
    high_arr: np.ndarray,
    low_arr: np.ndarray,
    vwap4_arr: np.ndarray,
    entry_idx: int,
    is_short: bool,
    cfg: dict,
) -> float:
    open_rate = float(close_arr[entry_idx])
    best_rate = open_rate
    hard_sl = float(cfg.get("hard_sl", -0.13))
    ts_hours = float(cfg.get("timestop_hours", 8.0))
    ts_roe = float(cfg.get("timestop_roe", -0.05))
    max_hours = float(cfg.get("max_hours", 24.0))
    early_profit = cfg.get("vwap_early_profit", 0.05)
    early_hours = cfg.get("vwap_early_hours", 2.0)
    vwap_target = float(cfg.get("vwap_target_roe", 0.060))
    vwap_late = float(cfg.get("vwap_late_roe", 0.040))
    vwap_late_hours = float(cfg.get("vwap_late_hours", 4.0))
    mp_enable = float(cfg.get("mfe_protect_enable", 1.0)) != 0.0
    mp_mfe = float(cfg.get("mfe_protect_mfe", 0.075))
    mp_hi = float(cfg.get("mfe_protect_hi", 0.025))
    mp_lo = float(cfg.get("mfe_protect_lo", 0.015))

    end_idx = min(len(close_arr) - 1, entry_idx + int(round(max_hours * 4)))
    for j in range(entry_idx + 1, end_idx + 1):
        dur_h = (j - entry_idx) * 0.25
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

        if worst_roe <= hard_sl or cur_roe <= hard_sl:
            return hard_sl - FEE_ROE
        if mfe_roe >= 0.24 and cur_roe <= mfe_roe - 0.05 and cur_roe >= 0.16:
            return cur_roe - FEE_ROE
        if mfe_roe >= 0.14 and cur_roe <= 0.105 and cur_roe >= 0.085:
            return cur_roe - FEE_ROE
        if mfe_roe >= 0.090 and cur_roe <= 0.068 and cur_roe >= 0.052:
            return cur_roe - FEE_ROE
        if mp_enable and mfe_roe >= mp_mfe and cur_roe <= mp_hi and cur_roe >= mp_lo:
            return cur_roe - FEE_ROE
        if (cur_roe >= vwap_target or (cur_roe >= vwap_late and dur_h >= vwap_late_hours)) and np.isfinite(vw):
            if (not is_short and cl >= vw) or (is_short and cl <= vw):
                return cur_roe - FEE_ROE
        if early_profit is not None and cur_roe >= float(early_profit) and dur_h >= float(early_hours) and np.isfinite(vw):
            if (not is_short and cl >= vw) or (is_short and cl <= vw):
                return cur_roe - FEE_ROE
        if dur_h >= ts_hours and cur_roe <= ts_roe:
            return cur_roe - FEE_ROE
        if dur_h >= max_hours:
            return cur_roe - FEE_ROE

    final_cl = float(close_arr[end_idx])
    raw_roe = ((open_rate - final_cl) / open_rate * LEVERAGE) if is_short else ((final_cl - open_rate) / open_rate * LEVERAGE)
    return raw_roe - FEE_ROE


def build_datasets() -> Tuple[pd.DataFrame, pd.DataFrame]:
    cfg = json.load(open("configs/tradfi_backtest_fixed_stake_config.json"))
    wl = set(cfg["exchange"]["pair_whitelist"]) - set(cfg["exchange"]["pair_blacklist"])
    sig = NostalgiaForInfinityX8_TradFiMMSignals(cfg)
    files = sorted(glob.glob("user_data/data/binance/futures/*-15m-futures.feather"))
    long_rows: List[dict] = []
    short_rows: List[dict] = []

    long_tags = ["901_TF_SFP_L", "902_TF_ABS_L", "903_TF_FLS_L", "904_TF_NYO_L", "905_TF_PBK_L", "906_TF_DIV_L", "907_TF_COM_L"]
    short_tags = ["951_TF_SFP_S", "952_TF_DST_S", "953_TF_SQZ_S", "954_TF_GAP_S", "955_TF_PBK_S", "956_TF_DIV_S", "957_TF_SWP24_S"]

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
        l_cands = sig._compute_long_candidates(df, asset_class)
        s_cands = sig._compute_short_candidates(df, asset_class)
        close_arr = df["close"].to_numpy(dtype=np.float64)
        high_arr = df["high"].to_numpy(dtype=np.float64)
        low_arr = df["low"].to_numpy(dtype=np.float64)
        vwap4_arr = df["mm_vwap_4h"].to_numpy(dtype=np.float64)
        dates = pd.to_datetime(df["date"], utc=True)

        any_l = np.zeros(len(df), dtype=bool)
        for k in range(7):
            if sig.tag_toggles.get(str(901 + k), True):
                any_l |= l_cands[k].to_numpy(dtype=bool)
        for i in np.where(any_l)[0]:
            if i + 12 >= len(df):
                continue
            setup = -1
            for k in range(7):
                if sig.tag_toggles.get(str(901 + k), True) and bool(l_cands[k].iat[i]):
                    setup = k
                    break
            if setup < 0:
                continue
            tag = long_tags[setup]
            roe = simulate_exit_roe(close_arr, high_arr, low_arr, vwap4_arr, int(i), False, sig.get_exit_cfg_for_tag(tag))
            row = {}
            for f in FEATURES:
                if f == "mm_setup_type":
                    row[f] = float(setup)
                elif f in df.columns:
                    val = df[f].iat[i]
                    row[f] = float(val) if pd.notna(val) and np.isfinite(val) else np.nan
                else:
                    row[f] = np.nan
            row["date"] = dates.iat[i]
            row["pair"] = pair
            row["tag"] = tag
            row["roe"] = float(roe)
            row["label"] = 1 if roe > 0.0 else 0
            long_rows.append(row)

        any_s = np.zeros(len(df), dtype=bool)
        for k in range(7):
            if sig.tag_toggles.get(str(951 + k), True):
                any_s |= s_cands[k].to_numpy(dtype=bool)
        for i in np.where(any_s)[0]:
            if i + 12 >= len(df):
                continue
            setup = -1
            for k in range(7):
                if sig.tag_toggles.get(str(951 + k), True) and bool(s_cands[k].iat[i]):
                    setup = k
                    break
            if setup < 0:
                continue
            tag = short_tags[setup]
            roe = simulate_exit_roe(close_arr, high_arr, low_arr, vwap4_arr, int(i), True, sig.get_exit_cfg_for_tag(tag))
            row = {}
            for f in FEATURES:
                if f == "mm_setup_type":
                    row[f] = float(setup)
                elif f in df.columns:
                    val = df[f].iat[i]
                    row[f] = float(val) if pd.notna(val) and np.isfinite(val) else np.nan
                else:
                    row[f] = np.nan
            row["date"] = dates.iat[i]
            row["pair"] = pair
            row["tag"] = tag
            row["roe"] = float(roe)
            row["label"] = 1 if roe > 0.0 else 0
            short_rows.append(row)

    return pd.DataFrame(long_rows), pd.DataFrame(short_rows)


def _fit_model(X: pd.DataFrame, y: pd.Series) -> lgb.LGBMClassifier:
    lgb_params = dict(
        n_estimators=180,
        learning_rate=0.03,
        max_depth=3,
        num_leaves=5,
        min_child_samples=50,
        subsample=0.8,
        colsample_bytree=0.8,
        reg_alpha=2.0,
        reg_lambda=5.0,
        random_state=42,
        verbose=-1,
    )
    m = lgb.LGBMClassifier(**lgb_params)
    m.fit(X, y)
    return m


def train_side(df: pd.DataFrame, side: str, out_path: str) -> dict:
    if df is None or len(df) == 0:
        raise RuntimeError(f"No candidates for {side}")
    df = df.sort_values("date").reset_index(drop=True)
    train = df[df["date"] < CUT_DATE].reset_index(drop=True)
    holdout = df[df["date"] >= CUT_DATE].reset_index(drop=True)
    if len(train) < 100:
        raise RuntimeError(f"Not enough train rows for {side}: {len(train)}")

    # Walk-forward OOF on train with embargo gap
    n_splits = 5
    try:
        tscv = TimeSeriesSplit(n_splits=n_splits, gap=300)
        splits = list(tscv.split(train))
    except TypeError:
        tscv = TimeSeriesSplit(n_splits=n_splits)
        splits = list(tscv.split(train))
    oof_probs = np.full(len(train), np.nan, dtype=np.float64)
    for tr_idx, va_idx in splits:
        if len(tr_idx) < 80 or train.iloc[tr_idx]["label"].nunique() < 2:
            continue
        m_cv = _fit_model(train.iloc[tr_idx][FEATURES], train.iloc[tr_idx]["label"])
        oof_probs[va_idx] = m_cv.predict_proba(train.iloc[va_idx][FEATURES])[:, 1]

    valid = np.isfinite(oof_probs)
    auc_oof = 0.5
    if valid.sum() > 30 and train.loc[valid, "label"].nunique() > 1:
        auc_oof = float(roc_auc_score(train.loc[valid, "label"], oof_probs[valid]))

    thresholds: Dict[int, float] = {}
    for s in sorted(train["mm_setup_type"].dropna().unique()):
        si = int(s)
        mask_s = valid & (train["mm_setup_type"].to_numpy() == si)
        best_th = 0.65
        best_score = -1e9
        if mask_s.sum() >= 30:
            p_s = oof_probs[mask_s]
            r_s = train.loc[mask_s, "roe"].to_numpy()
            for th in np.arange(0.45, 0.86, 0.02):
                sel = p_s >= th
                if sel.sum() >= 15:
                    tot_roe = float(r_s[sel].sum())
                    wr = float((r_s[sel] > 0).mean())
                    if tot_roe > 0 and wr >= 0.62:
                        score = tot_roe + (wr - 0.62) * 3.0
                        if score > best_score:
                            best_score = score
                            best_th = float(round(th, 2))
        thresholds[si] = best_th

    req = np.array([thresholds.get(int(s), 0.65) for s in train.loc[valid, "mm_setup_type"]], dtype=np.float32)
    kept_oof = train.loc[valid].iloc[oof_probs[valid] >= req]
    raw_wr = float((train.loc[valid, "roe"] > 0).mean() * 100) if valid.sum() else 0.0
    kept_wr = float((kept_oof["roe"] > 0).mean() * 100) if len(kept_oof) else 0.0
    raw_roe_sum = float(train.loc[valid, "roe"].sum())
    kept_roe_sum = float(kept_oof["roe"].sum())

    # Train final model on train period only (holdout stays pure OOS)
    model = _fit_model(train[FEATURES], train["label"])

    auc_hold = 0.0
    hold_info = {}
    if len(holdout) > 20 and holdout["label"].nunique() > 1:
        probs_h = model.predict_proba(holdout[FEATURES])[:, 1]
        auc_hold = float(roc_auc_score(holdout["label"], probs_h))
        req_h = np.array([thresholds.get(int(s), 0.65) for s in holdout["mm_setup_type"]], dtype=np.float32)
        kept_h = holdout.loc[probs_h >= req_h]
        hold_info = {
            "raw_n": int(len(holdout)),
            "raw_wr": round(float((holdout["roe"] > 0).mean() * 100), 2),
            "raw_roe_sum": round(float(holdout["roe"].sum()), 3),
            "kept_n": int(len(kept_h)),
            "kept_wr": round(float((kept_h["roe"] > 0).mean() * 100), 2) if len(kept_h) else 0.0,
            "kept_roe_sum": round(float(kept_h["roe"].sum()), 3) if len(kept_h) else 0.0,
        }

    print(
        f"[{side}] train={len(train)} holdout={len(holdout)} | OOF_AUC={auc_oof:.4f} | "
        f"OOF raw={valid.sum()} WR={raw_wr:.1f}% roeSum={raw_roe_sum:+.2f} -> kept={len(kept_oof)} WR={kept_wr:.1f}% roeSum={kept_roe_sum:+.2f} | "
        f"thresholds={thresholds} | OOS_AUC={auc_hold:.4f} holdout={hold_info}",
        flush=True,
    )

    pathlib.Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "wb") as f:
        pickle.dump(
            {
                "model": model,
                "features": FEATURES,
                "thresholds": thresholds,
                "auc_oof": float(auc_oof),
                "auc_oos": float(auc_hold),
                "cut_date": str(CUT_DATE),
                "holdout": hold_info,
            },
            f,
        )
    return {"auc_oof": auc_oof, "auc_oos": auc_hold, "thresholds": thresholds, "holdout": hold_info}


def main() -> None:
    df_l, df_s = build_datasets()
    print(f"Built TradFi v2 datasets: Long={len(df_l)} candidates, Short={len(df_s)} candidates", flush=True)
    train_side(df_l, "LONG", "user_data/models/tradfi_long_gatekeeper_v2.pkl")
    train_side(df_s, "SHORT", "user_data/models/tradfi_short_gatekeeper_v2.pkl")


if __name__ == "__main__":
    main()
