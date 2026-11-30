# -*- coding: utf-8 -*-
"""
AI Gatekeeper v8 (500-Pair Smart Money 8-Tag Engine)
Downloads 12-month Binance Vision 5m Klines + Funding + Metrics for Top 500 USDT-M perps,
runs exact NostalgiaForInfinityX8_MMLiquiditySignals.populate_indicators + compute_sm8_*_candidates,
trains Early-Stopped LightGBM v8 on 500 pairs, evaluates Pure OOS, and caches to R2.
"""
from __future__ import annotations

import io
import logging
import os
import pickle
import sys
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

import boto3
from botocore.config import Config
import lightgbm as lgb
import numpy as np
import pandas as pd
import requests
from requests.adapters import HTTPAdapter
from sklearn.metrics import roc_auc_score

ROOT = Path("/content/botx8")
sys.path.insert(0, str(ROOT))

from NostalgiaForInfinityX8_MMLiquiditySignals import NostalgiaForInfinityX8_MMLiquiditySignals

MONTHS = [
    "2025-11", "2025-12", "2026-01", "2026-02", "2026-03", "2026-04",
    "2026-05", "2026-06", "2026-07", "2026-08", "2026-09", "2026-10",
]
VISION_BASE = "https://data.binance.vision/data/futures/um"
KLINE_COLS = [
    "open_time", "open", "high", "low", "close", "volume",
    "close_time", "quote_volume", "count", "taker_buy_volume", "taker_buy_quote_volume", "ignore",
]

V8_FEATURES: List[str] = [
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


def make_session(pool_size: int = 64) -> requests.Session:
    s = requests.Session()
    adapter = HTTPAdapter(pool_connections=pool_size, pool_maxsize=pool_size, max_retries=2)
    s.mount("https://", adapter)
    s.headers.update({"User-Agent": "Mozilla/5.0"})
    return s


SESSION = make_session(64)


def fetch_top_500_usdt_perps() -> List[str]:
    try:
        info = SESSION.get("https://fapi.binance.com/fapi/v1/exchangeInfo", timeout=10).json()
        if "symbols" in info:
            perps = {
                s["symbol"] for s in info["symbols"]
                if s.get("contractType") == "PERPETUAL" and s.get("quoteAsset") == "USDT" and s.get("status") == "TRADING"
            }
            tickers = SESSION.get("https://fapi.binance.com/fapi/v1/ticker/24hr", timeout=10).json()
            if isinstance(tickers, list) and len(tickers) > 0 and "quoteVolume" in tickers[0]:
                ranked = sorted(
                    [(t["symbol"], float(t.get("quoteVolume", 0.0))) for t in tickers if t["symbol"] in perps],
                    key=lambda x: x[1], reverse=True,
                )
                syms = [s for s, _ in ranked[:500]]
                if "BTCUSDT" not in syms:
                    syms.insert(0, "BTCUSDT")
                return syms[:500]
    except Exception as e:
        print(f"fapi fallback: {e}", flush=True)

    import xml.etree.ElementTree as ET
    v_url = "https://s3-ap-northeast-1.amazonaws.com/data.binance.vision?delimiter=/&prefix=data/futures/um/monthly/klines/"
    r = SESSION.get(v_url, timeout=15)
    root = ET.fromstring(r.content)
    ns = {"s3": "http://s3.amazonaws.com/doc/2006-03-01/"}
    prefixes = [p.find("s3:Prefix", ns).text.split("/")[-2] for p in root.findall("s3:CommonPrefixes", ns)]
    usdt_perps = [
        p for p in prefixes
        if p.endswith("USDT") and not any(x in p for x in ["UPUSDT", "DOWNUSDT", "SKHYNIX", "AXTI", "NVDA", "MSTR", "COIN", "SOXL", "SOXS", "KORU", "TSLA"])
    ]
    return usdt_perps[:500]


def download_zip_csv(url: str, cols: Optional[List[str]] = None) -> Optional[pd.DataFrame]:
    try:
        r = SESSION.get(url, timeout=15)
        if r.status_code != 200:
            return None
        with zipfile.ZipFile(io.BytesIO(r.content)) as zf:
            raw = zf.read(zf.namelist()[0])
        first_line = raw[:120].decode("utf-8", errors="ignore").splitlines()[0]
        if any(ch.isalpha() for ch in first_line):
            return pd.read_csv(io.BytesIO(raw))
        return pd.read_csv(io.BytesIO(raw), header=None, names=cols)
    except Exception:
        return None


def load_symbol_klines_and_funding(sym: str) -> Tuple[Optional[pd.DataFrame], Optional[pd.DataFrame]]:
    k_dfs, f_dfs = [], []
    for ym in MONTHS:
        kd = download_zip_csv(f"{VISION_BASE}/monthly/klines/{sym}/5m/{sym}-5m-{ym}.zip", KLINE_COLS)
        if kd is not None and len(kd) > 0:
            k_dfs.append(kd[["open_time", "open", "high", "low", "close", "volume", "quote_volume", "count", "taker_buy_quote_volume"]])
        fd = download_zip_csv(f"{VISION_BASE}/monthly/fundingRate/{sym}/{sym}-fundingRate-{ym}.zip", ["calc_time", "funding_interval_hours", "last_funding_rate"])
        if fd is not None and len(fd) > 0:
            f_dfs.append(fd[["calc_time", "funding_interval_hours", "last_funding_rate"]])
    if not k_dfs:
        return None, None
    kdf = pd.concat(k_dfs, ignore_index=True)
    for c in ["open_time", "open", "high", "low", "close", "volume", "quote_volume", "count", "taker_buy_quote_volume"]:
        kdf[c] = pd.to_numeric(kdf[c], errors="coerce")
    kdf = kdf.dropna(subset=["open_time", "close"]).drop_duplicates(subset=["open_time"]).sort_values("open_time").reset_index(drop=True)
    kdf["date"] = pd.to_datetime(kdf["open_time"], unit="ms", utc=True)

    fdf = None
    if f_dfs:
        fdf = pd.concat(f_dfs, ignore_index=True)
        for c in ["calc_time", "funding_interval_hours", "last_funding_rate"]:
            fdf[c] = pd.to_numeric(fdf[c], errors="coerce")
        fdf = fdf.dropna(subset=["calc_time", "last_funding_rate"]).drop_duplicates(subset=["calc_time"]).sort_values("calc_time").reset_index(drop=True)
        fdf["date"] = pd.to_datetime(fdf["calc_time"], unit="ms", utc=True)
    return kdf, fdf


def sim_outcomes(opens, highs, lows, closes, idx: int, is_short: bool, leverage: float = 7.5):
    n = len(closes)
    if idx + 2 >= n:
        return 0.0, 0.0
    entry = float(opens[idx + 1])
    if entry <= 0.0:
        return 0.0, 0.0
    fee = 0.0008 * leverage
    # 1. hiwr (+7% / -28% at 6x -> +8.75% / -35% at 7.5x)
    tp_s, sl_s = 0.0117, 0.0467
    ret_hiwr = 0.0
    end_h = min(idx + 1 + 192, n)
    for j in range(idx + 1, end_h):
        hi, lo = float(highs[j]), float(lows[j])
        if is_short:
            if (hi - entry) / entry >= sl_s:
                ret_hiwr = -0.35 - fee
                break
            if (entry - lo) / entry >= tp_s:
                ret_hiwr = 0.0875 - fee
                break
        else:
            if (entry - lo) / entry >= sl_s:
                ret_hiwr = -0.35 - fee
                break
            if (hi - entry) / entry >= tp_s:
                ret_hiwr = 0.0875 - fee
                break
    else:
        ex = float(closes[end_h - 1])
        ret_hiwr = ((entry - ex) / entry if is_short else (ex - entry) / entry) * leverage - fee

    # 2. Exit v1 trailing stop
    mfe = 0.0
    ret_trail = 0.0
    end_t = min(idx + 1 + 576, n)
    for j in range(idx + 1, end_t):
        hi, lo, cl = float(highs[j]), float(lows[j]), float(closes[j])
        if is_short:
            worst = (entry - hi) / entry * leverage
            best = (entry - lo) / entry * leverage
            cur = (entry - cl) / entry * leverage
        else:
            worst = (lo - entry) / entry * leverage
            best = (hi - entry) / entry * leverage
            cur = (cl - entry) / entry * leverage
        if worst <= -0.32:
            ret_trail = -0.32 - fee
            break
        if best > mfe:
            mfe = best
        if mfe >= 0.30 and cur <= mfe - 0.06 and cur >= 0.22:
            ret_trail = cur - fee
            break
        if mfe >= 0.20 and cur <= mfe - 0.05 and cur >= 0.14:
            ret_trail = cur - fee
            break
        if mfe >= 0.13 and cur <= 0.095 and cur >= 0.075:
            ret_trail = cur - fee
            break
        if mfe >= 0.088 and cur <= 0.065 and cur >= 0.052:
            ret_trail = cur - fee
            break
        if mfe >= 0.070 and cur <= 0.048 and cur >= 0.030:
            ret_trail = cur - fee
            break
        if (j - idx) >= 288 and cur <= -0.05:
            ret_trail = cur - fee
            break
    else:
        ex = float(closes[end_t - 1])
        ret_trail = ((entry - ex) / entry if is_short else (ex - entry) / entry) * leverage - fee

    return float(ret_hiwr), float(ret_trail)


logging.getLogger("NostalgiaForInfinityX8_MMLiquiditySignals").setLevel(logging.ERROR)
_SHARED_MM = NostalgiaForInfinityX8_MMLiquiditySignals({})
_SHARED_MM.data_provider.merge_offline_enriched = lambda df, p: df


def process_one_symbol(sym: str, btc_df: pd.DataFrame) -> List[dict]:
    kdf, fdf = load_symbol_klines_and_funding(sym)
    if kdf is None or len(kdf) < 1000:
        return []
    if fdf is not None and len(fdf) > 0:
        fdf["funding_rate"] = fdf["last_funding_rate"]
        fdf["funding_rate_z"] = (fdf["funding_rate"] - fdf["funding_rate"].rolling(30, min_periods=5).mean()) / fdf["funding_rate"].rolling(30, min_periods=5).std().clip(lower=1e-6)
        fdf["funding_interval_h"] = fdf["funding_interval_hours"].fillna(8.0)
        kdf = pd.merge_asof(kdf, fdf[["date", "funding_rate", "funding_rate_z", "funding_interval_h"]], on="date", direction="backward")
    else:
        kdf["funding_rate"] = 0.0
        kdf["funding_rate_z"] = 0.0
        kdf["funding_interval_h"] = 8.0

    class FakeDP:
        def get_pair_dataframe(self, pair, timeframe):
            return btc_df

    mm = _SHARED_MM
    df = mm.populate_indicators(kdf, {"pair": f"{sym}/USDT:USDT"}, dp=FakeDP())

    opens = df["open"].to_numpy(dtype=np.float64)
    highs = df["high"].to_numpy(dtype=np.float64)
    lows = df["low"].to_numpy(dtype=np.float64)
    closes = df["close"].to_numpy(dtype=np.float64)
    dates = pd.to_datetime(df["date"], utc=True).to_numpy()

    out = []
    for side_str, is_short, masks in [
        ("long", False, mm.compute_sm8_long_candidates(df)),
        ("short", True, mm.compute_sm8_short_candidates(df)),
    ]:
        c0, c1, c2, c3 = masks
        idxs = np.flatnonzero((c0 | c1 | c2 | c3).to_numpy())
        last_p = -100
        for pos in idxs:
            if pos - last_p < 6:
                continue
            last_p = pos
            setup = 0.0 if c0.iat[pos] else (1.0 if c1.iat[pos] else (2.0 if c2.iat[pos] else 3.0))
            r_hiwr, r_trail = sim_outcomes(opens, highs, lows, closes, pos, is_short)
            row = {f: float(df[f].iat[pos]) for f in V8_FEATURES if f != "mm_setup_type"}
            row["mm_setup_type"] = setup
            row["date"] = dates[pos]
            row["symbol"] = sym
            row["side"] = side_str
            row["ret_hiwr"] = r_hiwr
            row["ret_trail"] = r_trail
            out.append(row)
    return out


def fetch_metrics_day(sd: Tuple[str, str]):
    sym, dstr = sd
    df = download_zip_csv(f"{VISION_BASE}/daily/metrics/{sym}/{sym}-metrics-{dstr}.zip")
    if df is None or len(df) == 0 or "create_time" not in df.columns:
        return sd, None
    df["date"] = pd.to_datetime(df["create_time"], utc=True, errors="coerce")
    for c in ["sum_open_interest_value", "sum_toptrader_long_short_ratio", "count_toptrader_long_short_ratio", "count_long_short_ratio", "sum_taker_long_short_vol_ratio"]:
        df[c] = pd.to_numeric(df[c], errors="coerce") if c in df.columns else np.nan
    return sd, df.dropna(subset=["date"])[["date", "sum_open_interest_value", "sum_toptrader_long_short_ratio", "count_toptrader_long_short_ratio", "count_long_short_ratio", "sum_taker_long_short_vol_ratio"]]


def enrich_metrics(df_all: pd.DataFrame) -> pd.DataFrame:
    df_all["date"] = pd.to_datetime(df_all["date"], utc=True)
    needed: Set[Tuple[str, str]] = set()
    for sym, dt in zip(df_all["symbol"], df_all["date"]):
        needed.add((sym, dt.strftime("%Y-%m-%d")))
        if dt.hour == 0 and dt.minute < 30:
            needed.add((sym, (dt - pd.Timedelta(days=1)).strftime("%Y-%m-%d")))
    print(f"Stage 2: Fetching {len(needed)} Binance Metrics files...", flush=True)
    by_sym: Dict[str, List[pd.DataFrame]] = {}
    with ThreadPoolExecutor(max_workers=48) as ex:
        futs = [ex.submit(fetch_metrics_day, sd) for sd in needed]
        for fut in as_completed(futs):
            (sym, _), mdf = fut.result()
            if mdf is not None:
                by_sym.setdefault(sym, []).append(mdf)
    m_cols = ["log_oi_usdt", "oi_chg_15m", "oi_chg_1h", "oi_chg_4h", "oi_to_vol_ratio", "top_pos_ls", "top_acc_ls", "retail_ls", "whale_vs_retail_div", "top_pos_ls_chg_1h", "metrics_taker_ls"]
    parts = []
    for sym, grp in df_all.groupby("symbol", sort=False):
        grp = grp.drop(columns=[c for c in m_cols if c in grp.columns]).sort_values("date").copy()
        if sym in by_sym:
            mdf = pd.concat(by_sym[sym], ignore_index=True).drop_duplicates(subset=["date"]).sort_values("date").reset_index(drop=True)
            oi = mdf["sum_open_interest_value"].clip(lower=1.0)
            mdf["log_oi_usdt"] = np.log1p(oi)
            mdf["oi_chg_15m"] = oi.pct_change(3)
            mdf["oi_chg_1h"] = oi.pct_change(12)
            mdf["oi_chg_4h"] = oi.pct_change(48)
            mdf["top_pos_ls"] = mdf["sum_toptrader_long_short_ratio"]
            mdf["top_acc_ls"] = mdf["count_toptrader_long_short_ratio"]
            mdf["retail_ls"] = mdf["count_long_short_ratio"]
            mdf["whale_vs_retail_div"] = mdf["top_pos_ls"] - mdf["retail_ls"]
            mdf["top_pos_ls_chg_1h"] = mdf["top_pos_ls"] - mdf["top_pos_ls"].shift(12)
            mdf["metrics_taker_ls"] = mdf["sum_taker_long_short_vol_ratio"]
            kcols = ["date", "sum_open_interest_value", "log_oi_usdt", "oi_chg_15m", "oi_chg_1h", "oi_chg_4h", "top_pos_ls", "top_acc_ls", "retail_ls", "whale_vs_retail_div", "top_pos_ls_chg_1h", "metrics_taker_ls"]
            m = pd.merge_asof(grp, mdf[kcols], on="date", direction="backward", tolerance=pd.Timedelta("15min"))
            m["oi_to_vol_ratio"] = m["sum_open_interest_value"] / np.exp(m["mm_log_qvol_1h"]).clip(lower=1.0)
            parts.append(m.drop(columns=["sum_open_interest_value"]))
        else:
            for c in m_cols:
                grp[c] = np.nan
            parts.append(grp)
    res = pd.concat(parts, ignore_index=True)
    for c in m_cols:
        if c not in res.columns:
            res[c] = np.nan
    print(f"OI coverage: {res['log_oi_usdt'].notna().mean()*100:.1f}%", flush=True)
    return res


def train_and_eval(df: pd.DataFrame, side: str, out_path: Path) -> None:
    sub = df[df["side"] == side].sort_values("date").reset_index(drop=True)
    sub["label"] = (sub["ret_hiwr"] > 0.015).astype(int)
    tr = sub[sub["date"] < "2026-07-01"]
    va = sub[(sub["date"] >= "2026-07-01") & (sub["date"] < "2026-08-25")]
    oos = sub[sub["date"] >= "2026-08-25"]

    m = lgb.LGBMClassifier(
        n_estimators=1000, learning_rate=0.02, max_depth=5, num_leaves=24,
        min_child_samples=100, subsample=0.8, subsample_freq=1, colsample_bytree=0.75,
        reg_alpha=5.0, reg_lambda=20.0, random_state=42, verbose=-1,
    )
    m.fit(tr[V8_FEATURES], tr["label"], eval_set=[(va[V8_FEATURES], va["label"])], callbacks=[lgb.early_stopping(60, verbose=False)])
    p_va = m.predict_proba(va[V8_FEATURES])[:, 1]
    p_te = m.predict_proba(oos[V8_FEATURES])[:, 1]
    auc_va = float(roc_auc_score(va["label"], p_va))
    auc_te = float(roc_auc_score(oos["label"], p_te))
    print(f"\n=== 500-PAIR {side.upper()} AI v8 | Train={len(tr)} Val={len(va)} (AUC={auc_va:.4f}) OOS={len(oos)} (AUC={auc_te:.4f}) ===", flush=True)

    best_th: Dict[int, float] = {}
    for s_id in [0, 1, 2, 3]:
        mv = va["mm_setup_type"] == float(s_id)
        mo = oos["mm_setup_type"] == float(s_id)
        b_th, b_tot = 0.82, -1e9
        for th in np.arange(0.68, 0.86, 0.02):
            sel = mv & (p_va >= th)
            if sel.sum() < 30:
                continue
            avg_r = float(va.loc[sel, "ret_trail"].mean())
            tot_r = int(sel.sum()) * avg_r
            if avg_r > 0.005 and tot_r > b_tot:
                b_tot = tot_r
                b_th = float(round(th, 2))
        best_th[s_id] = b_th
        so = mo & (p_te >= b_th)
        n_o = int(so.sum())
        wr_o = float((oos.loc[so, "ret_trail"] > 0).mean() * 100) if n_o > 0 else 0.0
        avg_o = float(oos.loc[so, "ret_trail"].mean() * 100) if n_o > 0 else 0.0
        print(f"  Setup {s_id}: th>={b_th:.2f} | OOS N={n_o:<5} WR={wr_o:5.1f}% AvgTrail={avg_o:+5.2f}% TotTrail={n_o*avg_o:+8.1f}%", flush=True)

    with open(out_path, "wb") as f:
        pickle.dump({"model": m, "features": V8_FEATURES, "thresholds": best_th, "side": side, "auc_val": auc_va, "auc_oos": auc_te, "n_pairs": 500}, f)
    print(f"Saved -> {out_path}", flush=True)


if __name__ == "__main__":
    t0 = time.time()
    syms = fetch_top_500_usdt_perps()
    print(f"Selected {len(syms)} Binance USDT-M perps", flush=True)
    btc_k, _ = load_symbol_klines_and_funding("BTCUSDT")
    rows = []
    done = 0
    with ThreadPoolExecutor(max_workers=24) as ex:
        futs = {ex.submit(process_one_symbol, s, btc_k): s for s in syms}
        for fut in as_completed(futs):
            rows.extend(fut.result())
            done += 1
            if done % 50 == 0:
                print(f"  ... {done}/{len(syms)} pairs ({time.time()-t0:.0f}s) | rows={len(rows)}", flush=True)

    df_all = pd.DataFrame(rows)
    print(f"Stage 1 done in {(time.time()-t0)/60:.1f}m | Total rows={len(df_all)}", flush=True)
    raw_path = ROOT / "user_data/models/sm8_500p_raw.parquet"
    df_all.to_parquet(raw_path, index=False)
    df_all = enrich_metrics(df_all)
    ds_path = ROOT / "user_data/models/sm8_500p_v8_dataset.parquet"
    df_all.to_parquet(ds_path, index=False)

    l_path = ROOT / "user_data/models/mm_long_gatekeeper_v8_500p_sm.pkl"
    s_path = ROOT / "user_data/models/mm_short_gatekeeper_v8_500p_sm.pkl"
    train_and_eval(df_all, "long", l_path)
    train_and_eval(df_all, "short", s_path)

    s3 = boto3.client("s3", endpoint_url="https://a52481108c8613c521b7670d797d8848.r2.cloudflarestorage.com", aws_access_key_id="0da5c6eb0ad37511c20061f4217197f0", aws_secret_access_key="aeb545c076f75b051be1128efd91fe7e47bd6d042fe9577e3b19fb0bf6e218c4", region_name="auto", config=Config(signature_version="s3v4"))
    for p in [l_path, s_path, ds_path]:
        s3.upload_file(str(p), "goclaw-data", f"botx8_cache/models/{p.name}")
        print(f"Uploaded to R2: botx8_cache/models/{p.name}", flush=True)
    print(f"Total 500-pair pipeline finished in {(time.time()-t0)/60:.1f}m!", flush=True)
