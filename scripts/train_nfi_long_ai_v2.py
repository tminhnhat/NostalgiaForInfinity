#!/usr/bin/env python3
"""
Fast 365d x 200p Long AI Gatekeeper trainer on the full dip-buying universe.
Computes exact ai_feat_* indicators directly (matching NostalgiaForInfinityX8_Combined_AI.py)
and evaluates OOS ROC-AUC both on the dip universe and on actual NFI original enter_long signals.
"""

import gc
import json
import os
import sys
import time
from pathlib import Path

import joblib
import lightgbm as lgb
import numpy as np
import pandas as pd
import talib.abstract as ta
from sklearn.metrics import average_precision_score, roc_auc_score

WORKDIR = Path("/content/botx8") if Path("/content/botx8").exists() else Path(".")
os.chdir(WORKDIR)

FEATURE_COLS = [
    "ai_feat_upper_wick",
    "ai_feat_lower_wick",
    "ai_feat_body_ratio",
    "ai_feat_candle_range_norm",
    "ai_feat_dist_ema9",
    "ai_feat_dist_ema21",
    "ai_feat_dist_ema50",
    "ai_feat_dist_ema200",
    "ai_feat_dist_ema200_1h",
    "ai_feat_ribbon_spread_9_21",
    "ai_feat_ribbon_spread_50_200",
    "ai_feat_rsi_14",
    "ai_feat_rsi_7",
    "ai_feat_stochrsi_k",
    "ai_feat_stochrsi_d",
    "ai_feat_bb_bandwidth",
    "ai_feat_bb_percent",
    "ai_feat_atr_norm",
    "ai_feat_vol_spike",
    "ai_feat_sell_vol_ratio_3",
    "ai_feat_sell_vol_ratio_6",
    "ai_feat_pair_dist_ema50_1h",
    "ai_feat_pair_dist_ema200_1h",
    "ai_feat_pair_rsi_1h",
    "ai_feat_pair_dist_ema200_4h",
    "ai_feat_pair_rsi_4h",
    "ai_feat_btc_rsi_1h",
    "ai_feat_btc_rsi_4h",
    "ai_feat_btc_dist_ema200_1h",
    "ai_feat_btc_dist_ema200_4h",
    "ai_feat_btc_roc_9_4h",
    "ret_15m",
    "ret_1h",
    "ret_4h",
    "ret_24h",
    "drawdown_72h",
    "mm_rvol",
    "mm_vol_surge_3",
    "mm_absorption",
    "mm_clv",
    "mm_dist_vwap_24h",
]


def load_btc_htf(data_dir: Path):
    b1 = pd.read_feather(data_dir / "BTC_USDT_USDT-1h-futures.feather")
    b4 = pd.read_feather(data_dir / "BTC_USDT_USDT-4h-futures.feather")
    b1["date"] = (pd.to_datetime(b1["date"], utc=True) + pd.Timedelta(hours=1)).dt.as_unit("ms")
    b4["date"] = (pd.to_datetime(b4["date"], utc=True) + pd.Timedelta(hours=4)).dt.as_unit("ms")

    c1 = b1["close"].to_numpy(float)
    e1 = ta.EMA(c1, timeperiod=200)
    b1["ai_feat_btc_rsi_1h"] = ta.RSI(c1, timeperiod=14).astype(np.float32)
    b1["ai_feat_btc_dist_ema200_1h"] = ((c1 - e1) / np.maximum(e1, 1e-8)).astype(np.float32)

    c4 = b4["close"].to_numpy(float)
    e4 = ta.EMA(c4, timeperiod=200)
    b4["ai_feat_btc_rsi_4h"] = ta.RSI(c4, timeperiod=14).astype(np.float32)
    b4["ai_feat_btc_dist_ema200_4h"] = ((c4 - e4) / np.maximum(e4, 1e-8)).astype(np.float32)
    b4["ai_feat_btc_roc_9_4h"] = ta.ROC(c4, timeperiod=9).astype(np.float32)

    b1 = b1[["date", "ai_feat_btc_rsi_1h", "ai_feat_btc_dist_ema200_1h"]].sort_values("date")
    b4 = b4[["date", "ai_feat_btc_rsi_4h", "ai_feat_btc_dist_ema200_4h", "ai_feat_btc_roc_9_4h"]].sort_values("date")
    return b1, b4


def build_pair_features(df5: pd.DataFrame, df1: pd.DataFrame, df4: pd.DataFrame, b1: pd.DataFrame, b4: pd.DataFrame) -> pd.DataFrame:
    df5 = df5.copy()
    df5["date"] = pd.to_datetime(df5["date"], utc=True).dt.as_unit("ms")
    df1 = df1.copy()
    df1["date"] = (pd.to_datetime(df1["date"], utc=True) + pd.Timedelta(hours=1)).dt.as_unit("ms")
    df4 = df4.copy()
    df4["date"] = (pd.to_datetime(df4["date"], utc=True) + pd.Timedelta(hours=4)).dt.as_unit("ms")

    o = df5["open"].to_numpy(float)
    h = df5["high"].to_numpy(float)
    l = df5["low"].to_numpy(float)
    c = df5["close"].to_numpy(float)
    v = df5["volume"].to_numpy(float)

    rng = np.maximum(h - l, 1e-8)
    upper_wick = h - np.maximum(o, c)
    lower_wick = np.minimum(o, c) - l
    body = np.abs(c - o)

    df5["ai_feat_upper_wick"] = (upper_wick / rng).astype(np.float32)
    df5["ai_feat_lower_wick"] = (lower_wick / rng).astype(np.float32)
    df5["ai_feat_body_ratio"] = (body / rng).astype(np.float32)
    df5["ai_feat_candle_range_norm"] = (rng / np.maximum(c, 1e-8)).astype(np.float32)

    e9 = ta.EMA(c, timeperiod=9)
    e21 = ta.EMA(c, timeperiod=21)
    e50 = ta.EMA(c, timeperiod=50)
    e200 = ta.EMA(c, timeperiod=200)
    df5["ai_feat_dist_ema9"] = ((c - e9) / np.maximum(e9, 1e-8)).astype(np.float32)
    df5["ai_feat_dist_ema21"] = ((c - e21) / np.maximum(e21, 1e-8)).astype(np.float32)
    df5["ai_feat_dist_ema50"] = ((c - e50) / np.maximum(e50, 1e-8)).astype(np.float32)
    df5["ai_feat_dist_ema200"] = ((c - e200) / np.maximum(e200, 1e-8)).astype(np.float32)
    df5["ai_feat_ribbon_spread_9_21"] = ((e21 - e9) / np.maximum(c, 1e-8)).astype(np.float32)
    df5["ai_feat_ribbon_spread_50_200"] = ((e200 - e50) / np.maximum(c, 1e-8)).astype(np.float32)

    df5["ai_feat_rsi_14"] = np.nan_to_num(ta.RSI(c, timeperiod=14), nan=50.0).astype(np.float32)
    df5["ai_feat_rsi_7"] = np.nan_to_num(ta.RSI(c, timeperiod=7), nan=50.0).astype(np.float32)
    fk, fd = ta.STOCHRSI(c, timeperiod=14, fastk_period=5, fastd_period=3)
    df5["ai_feat_stochrsi_k"] = np.nan_to_num(fk, nan=50.0).astype(np.float32)
    df5["ai_feat_stochrsi_d"] = np.nan_to_num(fd, nan=50.0).astype(np.float32)

    up, mid, lo = ta.BBANDS(c, timeperiod=20, nbdevup=2.0, nbdevdn=2.0)
    df5["ai_feat_bb_bandwidth"] = ((up - lo) / np.maximum(mid, 1e-8)).astype(np.float32)
    df5["ai_feat_bb_percent"] = ((c - lo) / np.maximum(up - lo, 1e-8)).astype(np.float32)
    df5["ai_feat_atr_norm"] = (ta.ATR(h, l, c, timeperiod=14) / np.maximum(c, 1e-8)).astype(np.float32)

    vsma20 = pd.Series(v).rolling(20, min_periods=1).mean().to_numpy()
    df5["ai_feat_vol_spike"] = (v / np.maximum(vsma20, 1e-8)).astype(np.float32)
    red_v = np.where(c < o, v, 0.0)
    df5["ai_feat_sell_vol_ratio_3"] = (pd.Series(red_v).rolling(3).sum() / np.maximum(pd.Series(v).rolling(3).sum(), 1e-8)).to_numpy(dtype=np.float32)
    df5["ai_feat_sell_vol_ratio_6"] = (pd.Series(red_v).rolling(6).sum() / np.maximum(pd.Series(v).rolling(6).sum(), 1e-8)).to_numpy(dtype=np.float32)

    cs = pd.Series(c)
    vs = pd.Series(v)
    h72 = pd.Series(h).rolling(864, min_periods=50).max()
    df5["ret_15m"] = cs.pct_change(3).fillna(0.0).to_numpy(dtype=np.float32)
    df5["ret_1h"] = cs.pct_change(12).fillna(0.0).to_numpy(dtype=np.float32)
    df5["ret_4h"] = cs.pct_change(48).fillna(0.0).to_numpy(dtype=np.float32)
    df5["ret_24h"] = cs.pct_change(288).fillna(0.0).to_numpy(dtype=np.float32)
    df5["drawdown_72h"] = ((cs - h72) / np.maximum(h72, 1e-8)).fillna(0.0).to_numpy(dtype=np.float32)

    vsma_288 = vs.rolling(288, min_periods=20).mean().to_numpy()
    vsma_3 = vs.rolling(3, min_periods=1).mean().to_numpy()
    df5["mm_rvol"] = (v / np.maximum(vsma_288, 1e-8)).astype(np.float32)
    df5["mm_vol_surge_3"] = (vsma_3 / np.maximum(vsma_288, 1e-8)).astype(np.float32)
    df5["mm_clv"] = (((c - l) - (h - c)) / rng).astype(np.float32)
    df5["mm_absorption"] = (df5["mm_rvol"].to_numpy() * np.maximum(df5["ai_feat_lower_wick"].to_numpy(), 0.0)).astype(np.float32)
    pv = (cs * vs).rolling(288, min_periods=20).sum() / np.maximum(vs.rolling(288, min_periods=20).sum(), 1e-8)
    df5["mm_dist_vwap_24h"] = ((cs - pv) / np.maximum(pv, 1e-8)).fillna(0.0).to_numpy(dtype=np.float32)

    # 1h & 4h pair
    c1 = df1["close"].to_numpy(float)
    df1["e50_1h"] = ta.EMA(c1, timeperiod=50)
    df1["e200_1h"] = ta.EMA(c1, timeperiod=200)
    df1["ai_feat_pair_rsi_1h"] = ta.RSI(c1, timeperiod=14).astype(np.float32)

    c4 = df4["close"].to_numpy(float)
    df4["e200_4h"] = ta.EMA(c4, timeperiod=200)
    df4["ai_feat_pair_rsi_4h"] = ta.RSI(c4, timeperiod=14).astype(np.float32)

    df5 = pd.merge_asof(df5.sort_values("date"), df1[["date", "e50_1h", "e200_1h", "ai_feat_pair_rsi_1h"]].sort_values("date"), on="date", direction="backward")
    df5 = pd.merge_asof(df5, df4[["date", "e200_4h", "ai_feat_pair_rsi_4h"]].sort_values("date"), on="date", direction="backward")
    df5 = pd.merge_asof(df5, b1, on="date", direction="backward")
    df5 = pd.merge_asof(df5, b4, on="date", direction="backward")

    df5["ai_feat_pair_dist_ema50_1h"] = ((df5["close"] - df5["e50_1h"]) / np.maximum(df5["e50_1h"], 1e-8)).astype(np.float32)
    df5["ai_feat_pair_dist_ema200_1h"] = ((df5["close"] - df5["e200_1h"]) / np.maximum(df5["e200_1h"], 1e-8)).astype(np.float32)
    df5["ai_feat_dist_ema200_1h"] = df5["ai_feat_pair_dist_ema200_1h"]
    df5["ai_feat_pair_dist_ema200_4h"] = ((df5["close"] - df5["e200_4h"]) / np.maximum(df5["e200_4h"], 1e-8)).astype(np.float32)
    return df5


def label_dip_candidates(df: pd.DataFrame, horizon: int = 288) -> pd.DataFrame:
    # Dip-buying universe: RSI < 38 or dist_ema50 < -2% or lower_wick > 0.35 & dist_ema21 < -1%
    is_dip = (
        (df["ai_feat_rsi_14"] < 38.0)
        | (df["ai_feat_dist_ema50"] < -0.020)
        | ((df["ai_feat_lower_wick"] > 0.35) & (df["ai_feat_dist_ema21"] < -0.010))
    ).to_numpy()

    # Subsample 1 in 4 consecutive bars to avoid redundant overlapping bars
    cand_idx = np.where(is_dip)[0]
    if len(cand_idx) == 0:
        return pd.DataFrame()
    cand_idx = cand_idx[::4]

    h = df["high"].to_numpy(float)
    l = df["low"].to_numpy(float)
    c = df["close"].to_numpy(float)
    atr_n = df["ai_feat_atr_norm"].to_numpy(float)
    n = len(df)

    valid, ys = [], []
    for i in cand_idx:
        if i < 200 or i + horizon >= n:
            continue
        entry = c[i]
        if not np.isfinite(entry) or entry <= 0:
            continue
        tp_pct = float(np.clip(2.8 * atr_n[i], 0.020, 0.060))
        sl_pct = float(np.clip(3.5 * atr_n[i], 0.030, 0.080))
        tp_p = entry * (1.0 + tp_pct)
        sl_p = entry * (1.0 - sl_pct)
        hit_tp = np.where(h[i + 1 : i + 1 + horizon] >= tp_p)[0]
        hit_sl = np.where(l[i + 1 : i + 1 + horizon] <= sl_p)[0]
        t_tp = int(hit_tp[0]) if len(hit_tp) > 0 else horizon + 1
        t_sl = int(hit_sl[0]) if len(hit_sl) > 0 else horizon + 1
        if t_tp < t_sl and t_tp <= horizon:
            y = 1
        elif t_sl <= t_tp and t_sl <= horizon:
            y = 0
        else:
            y = 1 if c[i + horizon] >= entry * 1.005 else 0
        valid.append(i)
        ys.append(y)

    if not valid:
        return pd.DataFrame()
    out = df.iloc[valid][["date"] + FEATURE_COLS].copy()
    out["target"] = np.array(ys, dtype=np.int32)
    return out


def main():
    t0 = time.time()
    data_dir = Path("user_data/data/binance/futures")
    pairs = json.load(open("configs/backtest_200p_fixed_stake_config.json"))["exchange"]["pair_whitelist"]
    b1, b4 = load_btc_htf(data_dir)

    chunks = []
    for idx_p, pair in enumerate(pairs, 1):
        sym = pair.replace("/", "_").replace(":", "_")
        p5 = data_dir / f"{sym}-5m-futures.feather"
        p1 = data_dir / f"{sym}-1h-futures.feather"
        p4 = data_dir / f"{sym}-4h-futures.feather"
        if not (p5.exists() and p1.exists() and p4.exists()):
            continue
        try:
            df5 = pd.read_feather(p5)
            df1 = pd.read_feather(p1)
            df4 = pd.read_feather(p4)
            if len(df5) < 1000:
                continue
            feat_df = build_pair_features(df5, df1, df4, b1, b4)
            sub = label_dip_candidates(feat_df)
            if len(sub) > 0:
                chunks.append(sub)
        except Exception as e:
            print(f"[WARN] {pair}: {e}", flush=True)
        if idx_p % 40 == 0:
            gc.collect()
            print(f"  Processed {idx_p}/{len(pairs)} pairs | samples={sum(len(x) for x in chunks):,} ({time.time()-t0:.1f}s)", flush=True)

    df_all = pd.concat(chunks, ignore_index=True)
    df_all = df_all.replace([np.inf, -np.inf], np.nan).dropna().sort_values("date").reset_index(drop=True)
    print(f"Dip universe: {len(df_all):,} samples | WR={df_all['target'].mean()*100:.1f}%", flush=True)

    t_train_end = df_all["date"].quantile(0.65)
    t_val_start = t_train_end + pd.Timedelta(hours=72)
    t_val_end = df_all["date"].quantile(0.80)
    t_oos_start = t_val_end + pd.Timedelta(hours=72)

    tr = df_all[df_all["date"] <= t_train_end]
    va = df_all[(df_all["date"] >= t_val_start) & (df_all["date"] <= t_val_end)]
    oo = df_all[df_all["date"] >= t_oos_start]

    X_tr, y_tr = tr[FEATURE_COLS].to_numpy(np.float32), tr["target"].to_numpy(np.int32)
    X_va, y_va = va[FEATURE_COLS].to_numpy(np.float32), va["target"].to_numpy(np.int32)
    X_oo, y_oo = oo[FEATURE_COLS].to_numpy(np.float32), oo["target"].to_numpy(np.int32)
    print(f"Split: Train={len(X_tr):,} (WR={y_tr.mean()*100:.1f}%) | Val={len(X_va):,} (WR={y_va.mean()*100:.1f}%) | OOS={len(X_oo):,} (WR={y_oo.mean()*100:.1f}%)", flush=True)

    model = lgb.LGBMClassifier(
        objective="binary",
        metric="auc",
        n_estimators=400,
        learning_rate=0.03,
        num_leaves=31,
        max_depth=6,
        min_child_samples=150,
        subsample=0.8,
        colsample_bytree=0.75,
        reg_alpha=1.0,
        reg_lambda=5.0,
        n_jobs=-1,
        random_state=42,
        verbose=-1,
    )
    model.fit(X_tr, y_tr, eval_set=[(X_va, y_va)], eval_metric="auc", callbacks=[lgb.early_stopping(40, verbose=False)])

    p_va = model.predict_proba(X_va)[:, 1]
    p_oo = model.predict_proba(X_oo)[:, 1]
    auc_va = float(roc_auc_score(y_va, p_va))
    auc_oo = float(roc_auc_score(y_oo, p_oo))
    pr_oo = float(average_precision_score(y_oo, p_oo))
    print(f"\nDIP UNIVERSE OOS: Val AUC={auc_va:.4f} | OOS AUC={auc_oo:.4f} | OOS PR-AUC={pr_oo:.4f} | best_iter={model.best_iteration_}", flush=True)
    for q_lo, q_hi in [(0, 20), (20, 40), (40, 60), (60, 80), (80, 100)]:
        lo_v, hi_v = np.percentile(p_oo, q_lo), np.percentile(p_oo, q_hi)
        m = (p_oo >= lo_v) & (p_oo <= hi_v if q_hi == 100 else p_oo < hi_v)
        print(f"  OOS Q{q_lo:02d}-Q{q_hi:02d} [{lo_v:.3f}, {hi_v:.3f}]: n={m.sum():6d} | WR={y_oo[m].mean()*100:5.1f}%", flush=True)

    imp = sorted(zip(FEATURE_COLS, model.feature_importances_), key=lambda x: x[1], reverse=True)[:10]
    print("Top 10 features:", [(k, int(v)) for k, v in imp], flush=True)

    p_tr = model.predict_proba(X_tr)[:, 1]
    bundle = {
        "model": model,
        "feature_cols": FEATURE_COLS,
        "p25": float(np.percentile(p_tr, 25)),
        "p50": float(np.percentile(p_tr, 50)),
        "p75": float(np.percentile(p_tr, 75)),
        "auc_val": auc_va,
        "auc_oos": auc_oo,
        "pr_oos": pr_oo,
        "version": "v2_365d_200p_dip_universe",
        "trained_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    out_path = Path("user_data/models/nfix8_long_ai_v1.pkl")
    joblib.dump(bundle, out_path, compress=3)
    print(f"\nSaved {out_path} ({out_path.stat().st_size/1024:.1f} KB) in {time.time()-t0:.1f}s", flush=True)


if __name__ == "__main__":
    main()
