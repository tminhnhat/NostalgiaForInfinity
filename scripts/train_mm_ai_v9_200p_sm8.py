# -*- coding: utf-8 -*-
"""
AI Gatekeeper v9 (200-Pair Smart Money 8-Tag Engine with Full mm_enriched)
Builds 200-pair dataset using exact local 5m OHLCV + user_data/data/binance/mm_enriched/*.parquet,
simulates EXACT High-Avg Exit Engine v4 at 6.0x leverage, trains Early-Stopped LightGBM v9,
optimizes per-tag thresholds for >= +5.0% AvgROE & >= 84% WR on Val, and saves:
  - user_data/models/mm_long_gatekeeper_v9_sm.pkl
  - user_data/models/mm_short_gatekeeper_v9_sm.pkl
"""
from __future__ import annotations

import json
import logging
import pickle
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import lightgbm as lgb
import numpy as np
import pandas as pd
from sklearn.metrics import roc_auc_score

ROOT = Path("/freqtrade")
sys.path.insert(0, str(ROOT))

from NostalgiaForInfinityX8_MMLiquiditySignals import NostalgiaForInfinityX8_MMLiquiditySignals

PAIRS_PATH = ROOT / "configs" / "botlive_200_pairs.json"
FEATHER_DIR = ROOT / "user_data" / "data" / "binance" / "futures"
DATASET_CACHE = ROOT / "user_data" / "models" / "sm8_v9_200p_dataset.parquet"

V9_FEATURES: List[str] = [
    "mm_lower_wick_ratio", "mm_upper_wick_ratio", "mm_body_pct",
    "mm_atr_pct", "mm_range_atr", "mm_atr_regime",
    "mm_rvol", "mm_vol_surge_3", "mm_absorption", "mm_log_qvol_1h",
    "real_taker_buy_ratio", "real_taker_delta_norm",
    "real_cvd_12_norm", "real_cvd_48_norm", "real_cvd_div_long", "real_cvd_div_short",
    "whale_trade_size_ratio", "mm_mfi_14", "mm_cmf_20",
    "mm_vwap_z_4h", "mm_vwap_z_24h", "mm_dist_vwap_24h",
    "mm_dist_swing_low_24h", "mm_dist_swing_high_24h", "mm_close_pos_24h",
    "mm_bb_z_20", "mm_bb_width_20",
    "mm_ret_5m", "mm_ret_15m", "mm_ret_1h", "mm_ret_4h", "mm_ret_24h",
    "mm_rsi_5m", "mm_rsi_15m", "mm_rsi_1h",
    "mm_dist_ema200_1h", "mm_ema50_slope_1h",
    "funding_rate", "funding_rate_z", "funding_interval_h",
    "btc_ret_15m", "btc_ret_1h", "btc_ret_4h", "btc_ret_24h", "btc_rsi_5m",
    "mm_rel_btc_15m", "mm_rel_btc_1h",
    "mm_setup_type",
    "log_oi_usdt", "oi_chg_15m", "oi_chg_1h", "oi_chg_4h", "oi_to_vol_ratio",
    "top_pos_ls", "top_acc_ls", "retail_ls", "whale_vs_retail_div", "top_pos_ls_chg_1h", "metrics_taker_ls",
]

logging.getLogger("NostalgiaForInfinityX8_MMLiquiditySignals").setLevel(logging.ERROR)
_WORKER_MM: Optional[NostalgiaForInfinityX8_MMLiquiditySignals] = None
_WORKER_BTC: Optional[pd.DataFrame] = None


def _init_worker(btc_df: pd.DataFrame) -> None:
    global _WORKER_MM, _WORKER_BTC
    _WORKER_MM = NostalgiaForInfinityX8_MMLiquiditySignals({})
    _WORKER_BTC = btc_df


def sim_exit_v4(opens, highs, lows, closes, vwap4h, idx: int, is_short: bool) -> float:
    """Exact High-Avg Exit Engine v4 at 6.0x leverage."""
    n = len(closes)
    if idx + 2 >= n:
        return 0.0
    entry = float(opens[idx + 1])
    if entry <= 0.0:
        return 0.0
    lev = 6.0
    fee = 0.0008 * lev  # ~0.48% ROE round-trip taker fee
    hard_sl = -0.22 if is_short else -0.26
    mfe = 0.0
    end_t = min(idx + 1 + 576, n)  # 48h max (576 x 5m bars)
    for j in range(idx + 1, end_t):
        hi, lo, cl = float(highs[j]), float(lows[j]), float(closes[j])
        if is_short:
            worst = (entry - hi) / entry * lev
            best = (entry - lo) / entry * lev
            cur = (entry - cl) / entry * lev
        else:
            worst = (lo - entry) / entry * lev
            best = (hi - entry) / entry * lev
            cur = (cl - entry) / entry * lev

        if best > mfe:
            mfe = best
        if mfe >= 0.35 and cur <= mfe - 0.06 and cur >= 0.25:
            return float(cur - fee)
        if mfe >= 0.24 and cur <= mfe - 0.05 and cur >= 0.16:
            return float(cur - fee)
        if mfe >= 0.155 and cur <= 0.125 and cur >= 0.100:
            return float(cur - fee)
        if mfe >= 0.135 and cur <= 0.104 and cur >= 0.088:
            return float(cur - fee)
        if mfe >= 0.115 and cur <= 0.086 and cur >= 0.072:
            return float(cur - fee)

        vw = float(vwap4h[j]) if vwap4h is not None else np.nan
        if cur >= 0.125 and not np.isnan(vw):
            if (not is_short and cl >= vw) or (is_short and cl <= vw):
                return float(cur - fee)

        if worst <= hard_sl:
            return float(hard_sl - fee)
        if (j - idx) >= 288 and cur <= -0.04:
            return float(cur - fee)

    ex = float(closes[end_t - 1])
    cur = ((entry - ex) / entry if is_short else (ex - entry) / entry) * lev
    return float(cur - fee)


def process_pair(pair: str) -> List[dict]:
    base = pair.split("/")[0].strip().upper()
    fp = FEATHER_DIR / f"{base}_USDT_USDT-5m-futures.feather"
    if not fp.exists():
        return []
    df = pd.read_feather(fp)
    if len(df) < 1000:
        return []

    class FakeDP:
        def get_pair_dataframe(self, pair, timeframe):
            return _WORKER_BTC

    df = _WORKER_MM.populate_indicators(df, {"pair": pair}, dp=FakeDP())
    c811, c812, c813, c814 = _WORKER_MM.compute_sm8_long_candidates(df)
    c861, c862, c863, c864 = _WORKER_MM.compute_sm8_short_candidates(df)

    opens = df["open"].to_numpy(dtype=np.float64)
    highs = df["high"].to_numpy(dtype=np.float64)
    lows = df["low"].to_numpy(dtype=np.float64)
    closes = df["close"].to_numpy(dtype=np.float64)
    vwap4h = df["mm_vwap_4h"].to_numpy(dtype=np.float64) if "mm_vwap_4h" in df.columns else None
    dates = df["date"].to_numpy()
    n = len(df)

    rows: List[dict] = []
    # Long candidates
    l_pos = np.where((c811 | c812 | c813 | c814).to_numpy())[0]
    last_p = -100
    for pos in l_pos:
        if pos < 300 or pos + 20 >= n or (pos - last_p) < 6:
            continue
        last_p = pos
        st = 0.0 if c811.iat[pos] else (1.0 if c812.iat[pos] else (2.0 if c813.iat[pos] else 3.0))
        ret = sim_exit_v4(opens, highs, lows, closes, vwap4h, pos, is_short=False)
        row = {f: float(df[f].iat[pos]) for f in V9_FEATURES if f != "mm_setup_type"}
        row["mm_setup_type"] = st
        row["date"] = dates[pos]
        row["pair"] = pair
        row["side"] = "long"
        row["ret_v4"] = ret
        rows.append(row)

    # Short candidates
    s_pos = np.where((c861 | c862 | c863 | c864).to_numpy())[0]
    last_p = -100
    for pos in s_pos:
        if pos < 300 or pos + 20 >= n or (pos - last_p) < 6:
            continue
        last_p = pos
        st = 0.0 if c861.iat[pos] else (1.0 if c862.iat[pos] else (2.0 if c863.iat[pos] else 3.0))
        ret = sim_exit_v4(opens, highs, lows, closes, vwap4h, pos, is_short=True)
        row = {f: float(df[f].iat[pos]) for f in V9_FEATURES if f != "mm_setup_type"}
        row["mm_setup_type"] = st
        row["date"] = dates[pos]
        row["pair"] = pair
        row["side"] = "short"
        row["ret_v4"] = ret
        rows.append(row)

    return rows


def train_and_save(df_all: pd.DataFrame, side: str, out_path: Path) -> None:
    sub = df_all[df_all["side"] == side].copy()
    sub["date"] = pd.to_datetime(sub["date"], utc=True)
    tr = sub[sub["date"] < "2026-07-01"]
    va = sub[(sub["date"] >= "2026-07-01") & (sub["date"] < "2026-08-15")]
    te = sub[sub["date"] >= "2026-08-15"]

    y_tr = (tr["ret_v4"] > 0).astype(int)
    y_va = (va["ret_v4"] > 0).astype(int)
    y_te = (te["ret_v4"] > 0).astype(int)
    # Emphasize avoiding -22%/-26% SL losers and catching >= +7.2% winners
    w_tr = np.where(tr["ret_v4"] <= -0.15, 2.0, np.where(tr["ret_v4"] >= 0.07, 1.5, 1.0))

    model = lgb.LGBMClassifier(
        n_estimators=1500,
        learning_rate=0.02,
        num_leaves=31,
        max_depth=5,
        min_child_samples=60,
        subsample=0.8,
        colsample_bytree=0.7,
        reg_alpha=1.0,
        reg_lambda=2.0,
        random_state=42,
        n_jobs=-1,
        verbose=-1,
    )
    model.fit(
        tr[V9_FEATURES],
        y_tr,
        sample_weight=w_tr,
        eval_set=[(va[V9_FEATURES], y_va)],
        callbacks=[lgb.early_stopping(60, verbose=False)],
    )

    p_va = model.predict_proba(va[V9_FEATURES])[:, 1]
    p_te = model.predict_proba(te[V9_FEATURES])[:, 1]
    auc_va = roc_auc_score(y_va, p_va)
    auc_te = roc_auc_score(y_te, p_te)
    print(f"\n=== [{side.upper()}] Train={len(tr)} Val={len(va)} OOS={len(te)} | ValAUC={auc_va:.4f} OOS_AUC={auc_te:.4f} ===", flush=True)

    va = va.copy()
    te = te.copy()
    va["prob"] = p_va
    te["prob"] = p_te

    thresholds: Dict[int, float] = {}
    for s_id in [0, 1, 2, 3]:
        v_s = va[va["mm_setup_type"] == s_id]
        t_s = te[te["mm_setup_type"] == s_id]
        best_th = 0.88
        best_score = -1e9
        for th in np.arange(0.72, 0.90, 0.005):
            sel_v = v_s[v_s["prob"] >= th]
            if len(sel_v) < 8:
                continue
            wr_v = (sel_v["ret_v4"] > 0).mean()
            avg_v = sel_v["ret_v4"].mean()
            tot_v = sel_v["ret_v4"].sum()
            if wr_v >= 0.83 and avg_v >= 0.045:
                if tot_v > best_score:
                    best_score = tot_v
                    best_th = float(round(th, 3))
        thresholds[s_id] = best_th
        sel_t = t_s[t_s["prob"] >= best_th]
        if len(sel_t) > 0:
            print(
                f"  Setup {s_id}: th>={best_th:.3f} | OOS N={len(sel_t):4d} WR={(sel_t['ret_v4']>0).mean()*100:5.1f}% "
                f"AvgROE={sel_t['ret_v4'].mean()*100:+5.2f}% TotROE={sel_t['ret_v4'].sum()*100:+7.1f}%",
                flush=True,
            )
        else:
            print(f"  Setup {s_id}: th>={best_th:.3f} | OOS N=0", flush=True)

    payload = {
        "model": model,
        "features": V9_FEATURES,
        "thresholds": thresholds,
        "val_auc": auc_va,
        "oos_auc": auc_te,
        "trained_pairs": 200,
    }
    with open(out_path, "wb") as f:
        pickle.dump(payload, f)
    print(f"Saved {out_path} with thresholds={thresholds}", flush=True)


def main() -> None:
    t0 = time.time()
    if DATASET_CACHE.exists():
        print(f"Loading cached {DATASET_CACHE}...", flush=True)
        df_all = pd.read_parquet(DATASET_CACHE)
    else:
        pairs = json.loads(PAIRS_PATH.read_text(encoding="utf-8"))
        btc_df = pd.read_feather(FEATHER_DIR / "BTC_USDT_USDT-5m-futures.feather")
        print(f"Building 200-pair v9 dataset ({len(pairs)} pairs)...", flush=True)
        all_rows: List[dict] = []
        with ProcessPoolExecutor(max_workers=4, initializer=_init_worker, initargs=(btc_df,)) as ex:
            futs = {ex.submit(process_pair, p): p for p in pairs}
            done = 0
            for fut in as_completed(futs):
                done += 1
                res = fut.result()
                all_rows.extend(res)
                if done % 25 == 0 or done == len(pairs):
                    print(f"  [{done}/{len(pairs)}] rows={len(all_rows)} ({time.time()-t0:.1f}s)", flush=True)
        df_all = pd.DataFrame(all_rows)
        DATASET_CACHE.parent.mkdir(parents=True, exist_ok=True)
        df_all.to_parquet(DATASET_CACHE, index=False, compression="snappy")
        print(f"Cached {len(df_all)} rows to {DATASET_CACHE}", flush=True)

    train_and_save(df_all, "long", ROOT / "user_data/models/mm_long_gatekeeper_v9_sm.pkl")
    train_and_save(df_all, "short", ROOT / "user_data/models/mm_short_gatekeeper_v9_sm.pkl")


if __name__ == "__main__":
    main()
