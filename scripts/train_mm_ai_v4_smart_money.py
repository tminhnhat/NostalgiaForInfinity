# -*- coding: utf-8 -*-
"""
AI Gatekeeper v4 (Dedicated Smart Money 8-Tag Engine)
Trains LightGBM models EXCLUSIVELY on the 8 Smart Money archetypes (811-814 Long, 861-864 Short)
across 500 Binance USDT-M Perpetual Pairs using Binance Vision 5m Klines + Funding + 5m Metrics.

Key Upgrades over v3:
  1. Dedicated to 8 Smart Money tags (no dilution from 801-803/851-853).
  2. Relaxed candidate filters to increase candidate flow 5x-10x.
  3. Adds `mm_setup_type` feature (0=SFP, 1=Squeeze, 2=Absorption/Distribution, 3=Flush/Cascade)
     so LightGBM learns distinct decision boundaries for mean-reversion vs momentum archetypes.
  4. Calibrated Triple-Barrier Labeling: TP +7.0% ROE vs SL -16.0% ROE within 72 bars (6h).
  5. OOS Expectancy Sweep across [0.62..0.82] + per-archetype OOS breakdown.
"""
from __future__ import annotations

import io
import os
import pickle
import subprocess
import sys
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

import numpy as np
import pandas as pd

def log(m: str) -> None:
    print(m, flush=True)

for mod, pkg in [("requests", "requests"), ("lightgbm", "lightgbm"), ("sklearn", "scikit-learn"), ("boto3", "boto3")]:
    try:
        __import__(mod)
    except ImportError:
        log(f"📦 Installing {pkg}...")
        subprocess.run([sys.executable, "-m", "pip", "install", "-q", pkg], check=True)

import boto3
from botocore.config import Config
import lightgbm as lgb
import requests
from requests.adapters import HTTPAdapter
from sklearn.metrics import roc_auc_score
import talib.abstract as ta

WORK_DIR = Path("/content/mm_ai_v4_sm")
WORK_DIR.mkdir(parents=True, exist_ok=True)
MODELS_DIR = Path("/content/NostalgiaForInfinity/user_data/models")
MODELS_DIR.mkdir(parents=True, exist_ok=True)

MONTHS = [
    "2025-11", "2025-12", "2026-01", "2026-02", "2026-03", "2026-04",
    "2026-05", "2026-06", "2026-07", "2026-08", "2026-09", "2026-10",
]
VISION_BASE = "https://data.binance.vision/data/futures/um"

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
                s["symbol"]
                for s in info["symbols"]
                if s.get("contractType") == "PERPETUAL" and s.get("quoteAsset") == "USDT" and s.get("status") == "TRADING"
            }
            tickers = SESSION.get("https://fapi.binance.com/fapi/v1/ticker/24hr", timeout=10).json()
            if isinstance(tickers, list) and len(tickers) > 0 and "quoteVolume" in tickers[0]:
                ranked = sorted(
                    [(t["symbol"], float(t.get("quoteVolume", 0.0))) for t in tickers if t["symbol"] in perps],
                    key=lambda x: x[1],
                    reverse=True,
                )
                syms = [s for s, _ in ranked[:500]]
                if "BTCUSDT" not in syms:
                    syms.insert(0, "BTCUSDT")
                return syms[:500]
    except Exception as e:
        log(f"fapi.binance.com unavailable ({e}), using Vision S3 direct listing...")

    import xml.etree.ElementTree as ET
    v_url = "https://s3-ap-northeast-1.amazonaws.com/data.binance.vision?delimiter=/&prefix=data/futures/um/monthly/klines/"
    r = SESSION.get(v_url, timeout=15)
    root = ET.fromstring(r.content)
    ns = {"s3": "http://s3.amazonaws.com/doc/2006-03-01/"}
    prefixes = [p.find("s3:Prefix", ns).text.split("/")[-2] for p in root.findall("s3:CommonPrefixes", ns)]
    usdt_perps = [p for p in prefixes if p.endswith("USDT") and not any(p.endswith(x) for x in ["UPUSDT", "DOWNUSDT"])]

    top_anchor = [
        "BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "DOGEUSDT", "ADAUSDT", "AVAXUSDT",
        "SUIUSDT", "LINKUSDT", "NEARUSDT", "APTUSDT", "ARBUSDT", "OPUSDT", "1000PEPEUSDT",
        "1000SHIBUSDT", "1000BONKUSDT", "1000FLOKIUSDT", "WIFUSDT", "RENDERUSDT", "FETUSDT",
        "INJUSDT", "TIAUSDT", "SEIUSDT", "TAOUSDT", "AAVEUSDT", "UNIUSDT", "LTCUSDT", "BCHUSDT",
    ]
    seen = set()
    ordered = []
    for s in top_anchor:
        if s in usdt_perps and s not in seen:
            ordered.append(s)
            seen.add(s)
    for s in usdt_perps:
        if s not in seen:
            ordered.append(s)
            seen.add(s)
    return ordered[:500]


def download_zip_csv(url: str, cols: Optional[List[str]] = None) -> Optional[pd.DataFrame]:
    try:
        r = SESSION.get(url, timeout=15)
        if r.status_code != 200:
            return None
        with zipfile.ZipFile(io.BytesIO(r.content)) as zf:
            name = zf.namelist()[0]
            raw = zf.read(name)
        first_line = raw[:120].decode("utf-8", errors="ignore").splitlines()[0]
        has_header = any(ch.isalpha() for ch in first_line)
        if has_header:
            return pd.read_csv(io.BytesIO(raw))
        else:
            return pd.read_csv(io.BytesIO(raw), header=None, names=cols)
    except Exception:
        return None


KLINE_COLS = [
    "open_time", "open", "high", "low", "close", "volume",
    "close_time", "quote_volume", "count", "taker_buy_volume", "taker_buy_quote_volume", "ignore",
]


def load_symbol_klines_and_funding(sym: str) -> Tuple[Optional[pd.DataFrame], Optional[pd.DataFrame]]:
    k_dfs, f_dfs = [], []
    for ym in MONTHS:
        k_url = f"{VISION_BASE}/monthly/klines/{sym}/5m/{sym}-5m-{ym}.zip"
        kd = download_zip_csv(k_url, KLINE_COLS)
        if kd is not None and len(kd) > 0:
            k_dfs.append(kd[["open_time", "open", "high", "low", "close", "volume", "quote_volume", "count", "taker_buy_volume", "taker_buy_quote_volume"]])
        f_url = f"{VISION_BASE}/monthly/fundingRate/{sym}/{sym}-fundingRate-{ym}.zip"
        fd = download_zip_csv(f_url, ["calc_time", "funding_interval_hours", "last_funding_rate"])
        if fd is not None and len(fd) > 0:
            f_dfs.append(fd[["calc_time", "funding_interval_hours", "last_funding_rate"]])

    if not k_dfs:
        return None, None
    kdf = pd.concat(k_dfs, ignore_index=True)
    for c in ["open_time", "open", "high", "low", "close", "volume", "quote_volume", "count", "taker_buy_volume", "taker_buy_quote_volume"]:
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


def triple_barrier_label_v4(
    opens: np.ndarray, highs: np.ndarray, lows: np.ndarray, closes: np.ndarray,
    idx: int, is_short: bool, tp_spot: float = 0.01167, sl_spot: float = 0.02667, horizon: int = 72,
) -> Tuple[int, float]:
    """
    Triple Barrier labeling for v4 Smart Money:
    - TP: +7.0% ROE (+1.167% spot at 6x leverage)
    - SL: -16.0% ROE (-2.667% spot at 6x leverage)
    - Horizon: 72 bars (6 hours on 5m)
    - Taker fee: ~0.60% ROE round-trip
    """
    if idx + 1 >= len(opens):
        return -1, 0.0
    entry = opens[idx + 1]
    if entry <= 0 or np.isnan(entry):
        return -1, 0.0
    end = min(len(opens), idx + 1 + horizon)
    fee_roe = 0.60

    if not is_short:
        tp_px = entry * (1.0 + tp_spot)
        sl_px = entry * (1.0 - sl_spot)
        for j in range(idx + 1, end):
            if lows[j] <= sl_px:
                return 0, -sl_spot * 6.0 * 100.0 - fee_roe
            if highs[j] >= tp_px:
                return 1, tp_spot * 6.0 * 100.0 - fee_roe
        ret = (closes[end - 1] - entry) / entry * 6.0 * 100.0 - fee_roe
        return (1 if ret >= 1.0 else 0), ret
    else:
        tp_px = entry * (1.0 - tp_spot)
        sl_px = entry * (1.0 + sl_spot)
        for j in range(idx + 1, end):
            if highs[j] >= sl_px:
                return 0, -sl_spot * 6.0 * 100.0 - fee_roe
            if lows[j] <= tp_px:
                return 1, tp_spot * 6.0 * 100.0 - fee_roe
        ret = (entry - closes[end - 1]) / entry * 6.0 * 100.0 - fee_roe
        return (1 if ret >= 1.0 else 0), ret


BASE_FEATURES = [
    "mm_lower_wick_ratio", "mm_upper_wick_ratio", "mm_body_pct",
    "mm_atr_pct", "mm_range_atr", "mm_rvol", "mm_absorption", "mm_log_qvol_1h",
    "real_taker_buy_ratio", "real_taker_delta_norm", "real_cvd_12_norm", "real_cvd_48_norm",
    "real_cvd_div_long", "real_cvd_div_short", "whale_trade_size_ratio",
    "mm_mfi_14", "mm_cmf_20",
    "mm_vwap_z_4h", "mm_vwap_z_24h", "mm_dist_vwap_24h",
    "mm_dist_swing_low_24h", "mm_dist_swing_high_24h",
    "mm_rsi_5m", "mm_rsi_15m", "mm_rsi_1h",
    "mm_dist_ema200_1h", "mm_ema50_slope_1h",
    "funding_rate", "funding_rate_z", "funding_interval_h",
    "btc_ret_15m", "btc_ret_1h", "btc_rsi_5m",
    "mm_setup_type",
]

METRICS_FEATURES = [
    "log_oi_usdt", "oi_chg_15m", "oi_chg_1h", "oi_chg_4h", "oi_to_vol_ratio",
    "top_pos_ls", "top_acc_ls", "retail_ls", "whale_vs_retail_div",
    "top_pos_ls_chg_1h", "metrics_taker_ls",
]

ALL_FEATURES = BASE_FEATURES + METRICS_FEATURES


def process_one_symbol(sym: str, btc_df: pd.DataFrame) -> Tuple[List[dict], List[dict]]:
    kdf, fdf = load_symbol_klines_and_funding(sym)
    if kdf is None or len(kdf) < 1000:
        return [], []

    eps = 1e-10
    df = kdf
    candle_range = (df["high"] - df["low"]).clip(lower=eps)
    body = (df["close"] - df["open"]).abs()
    lower_wick = np.minimum(df["open"], df["close"]) - df["low"]
    upper_wick = df["high"] - np.maximum(df["open"], df["close"])

    df["mm_lower_wick_ratio"] = (lower_wick / candle_range).clip(0.0, 1.0)
    df["mm_upper_wick_ratio"] = (upper_wick / candle_range).clip(0.0, 1.0)
    df["mm_body_pct"] = body / df["close"].clip(lower=eps)

    df["mm_atr_14"] = ta.ATR(df, timeperiod=14)
    df["mm_atr_pct"] = (df["mm_atr_14"] / df["close"].clip(lower=eps)).clip(lower=1e-5)
    df["mm_range_atr"] = candle_range / df["mm_atr_14"].clip(lower=eps)
    df["mm_rsi_5m"] = ta.RSI(df, timeperiod=14)

    qvol = df["quote_volume"].clip(lower=eps)
    tb_qvol = df["taker_buy_quote_volume"].clip(lower=0.0)
    df["real_taker_buy_ratio"] = (tb_qvol / qvol).clip(0.0, 1.0)
    real_delta = 2.0 * tb_qvol - qvol
    qvol_ma_48 = qvol.rolling(48, min_periods=10).mean().clip(lower=eps)
    df["mm_rvol"] = qvol / qvol_ma_48
    df["real_taker_delta_norm"] = real_delta / qvol_ma_48
    real_cvd_12 = real_delta.rolling(12, min_periods=1).sum()
    real_cvd_48 = real_delta.rolling(48, min_periods=1).sum()
    df["real_cvd_12_norm"] = real_cvd_12 / (qvol_ma_48 * 12.0)
    df["real_cvd_48_norm"] = real_cvd_48 / (qvol_ma_48 * 48.0)
    prev_cvd_low = real_cvd_48.rolling(48, min_periods=12).min().shift(3)
    prev_cvd_high = real_cvd_48.rolling(48, min_periods=12).max().shift(3)
    df["real_cvd_div_long"] = (real_cvd_48 - prev_cvd_low) / (qvol_ma_48 * 48.0)
    df["real_cvd_div_short"] = (prev_cvd_high - real_cvd_48) / (qvol_ma_48 * 48.0)

    avg_trade_sz = qvol / df["count"].clip(lower=1.0)
    df["whale_trade_size_ratio"] = avg_trade_sz / avg_trade_sz.rolling(48, min_periods=10).mean().clip(lower=eps)

    qvol_1h = qvol.rolling(12, min_periods=1).sum()
    df["mm_quote_vol_1h"] = qvol_1h
    df["mm_log_qvol_1h"] = np.log1p(qvol_1h.clip(lower=0.0))
    df["mm_absorption"] = df["mm_rvol"] / np.maximum(df["mm_body_pct"] / df["mm_atr_pct"], 0.25)

    df["mm_mfi_14"] = ta.MFI(df, timeperiod=14)
    mfm = ((df["close"] - df["low"]) - (df["high"] - df["close"])) / candle_range
    df["mm_cmf_20"] = (mfm * df["volume"]).rolling(20, min_periods=5).sum() / df["volume"].rolling(20, min_periods=5).sum().clip(lower=eps)

    typical = (df["high"] + df["low"] + df["close"]) / 3.0
    pv = typical * df["volume"]
    vwap_4h = pv.rolling(48, min_periods=12).sum() / df["volume"].rolling(48, min_periods=12).sum().clip(lower=eps)
    vwap_24h = pv.rolling(288, min_periods=24).sum() / df["volume"].rolling(288, min_periods=24).sum().clip(lower=eps)
    std_4h = (df["close"] - vwap_4h).rolling(48, min_periods=12).std().clip(lower=eps)
    std_24h = (df["close"] - vwap_24h).rolling(288, min_periods=24).std().clip(lower=eps)
    df["mm_vwap_z_4h"] = (df["close"] - vwap_4h) / std_4h
    df["mm_vwap_z_24h"] = (df["close"] - vwap_24h) / std_24h
    df["mm_dist_vwap_24h"] = (df["close"] - vwap_24h) / vwap_24h.clip(lower=eps)

    sw_low_24h = df["low"].rolling(288, min_periods=48).min().shift(1)
    sw_high_24h = df["high"].rolling(288, min_periods=48).max().shift(1)
    df["mm_dist_swing_low_24h"] = (df["close"] - sw_low_24h) / df["close"].clip(lower=eps)
    df["mm_dist_swing_high_24h"] = (sw_high_24h - df["close"]) / df["close"].clip(lower=eps)

    d_idx = df.set_index("date")
    df15 = d_idx["close"].resample("15min").last().dropna().to_frame("close")
    df15["mm_rsi_15m"] = ta.RSI(df15, timeperiod=14).shift(1)
    df15 = df15[["mm_rsi_15m"]].reset_index()

    df1h = d_idx["close"].resample("1h").last().dropna().to_frame("close")
    df1h["mm_rsi_1h"] = ta.RSI(df1h, timeperiod=14).shift(1)
    e50 = ta.EMA(df1h, timeperiod=50)
    e200 = ta.EMA(df1h, timeperiod=200)
    df1h["mm_ema200_1h"] = e200.shift(1)
    df1h["mm_ema50_slope_1h"] = ((e50 - e50.shift(4)) / e50.shift(4).clip(lower=eps)).shift(1)
    df1h = df1h[["mm_rsi_1h", "mm_ema200_1h", "mm_ema50_slope_1h"]].reset_index()

    df = pd.merge_asof(df, df15, on="date", direction="backward")
    df = pd.merge_asof(df, df1h, on="date", direction="backward")
    df["mm_dist_ema200_1h"] = (df["close"] - df["mm_ema200_1h"]) / df["mm_ema200_1h"].clip(lower=eps)

    if fdf is not None and len(fdf) > 0:
        fdf_m = fdf[["date", "last_funding_rate", "funding_interval_hours"]].copy()
        f_mean = fdf_m["last_funding_rate"].rolling(90, min_periods=5).mean()
        f_std = fdf_m["last_funding_rate"].rolling(90, min_periods=5).std().clip(lower=1e-6)
        fdf_m["funding_rate_z"] = (fdf_m["last_funding_rate"] - f_mean) / f_std
        fdf_m = fdf_m.rename(columns={"last_funding_rate": "funding_rate", "funding_interval_hours": "funding_interval_h"})
        df = pd.merge_asof(df, fdf_m, on="date", direction="backward")
    else:
        df["funding_rate"] = 0.0
        df["funding_rate_z"] = 0.0
        df["funding_interval_h"] = 8.0

    df = pd.merge_asof(df, btc_df, on="date", direction="backward")

    # =========================================================================
    # Relaxed Candidate Generation v4 (Dedicated to 8 Smart Money Tags)
    # =========================================================================
    has_liq = (df["volume"] > 0) & (df["mm_quote_vol_1h"] >= 400_000.0)

    # Long Archetypes: 811 (SFP=0), 812 (SQZ=1), 813 (ABS=2), 814 (FLS=3)
    c811 = (
        has_liq
        & (df["mm_dist_swing_low_24h"] >= -0.008)
        & (df["mm_dist_swing_low_24h"] <= 0.020)
        & (df["mm_lower_wick_ratio"] >= 0.32)
        & (df["mm_rvol"] >= 1.7)
        & (df["mm_vwap_z_24h"] <= -1.4)
    )
    c812 = (
        has_liq
        & ((df["funding_rate_z"] <= -1.0) | (df["funding_rate"] <= -0.00015))
        & (df["real_taker_buy_ratio"] >= 0.56)
        & (df["mm_rvol"] >= 1.6)
        & (df["mm_vwap_z_4h"] >= -0.3)
        & (df["mm_vwap_z_4h"] <= 2.0)
    )
    c813 = (
        has_liq
        & (df["mm_vwap_z_24h"] <= -1.5)
        & (df["mm_rvol"] >= 1.7)
        & (df["mm_absorption"] >= 1.8)
        & (df["whale_trade_size_ratio"] >= 1.10)
        & (df["real_cvd_div_long"] > 0.02)
    )
    c814 = (
        has_liq
        & (df["mm_vwap_z_24h"] <= -1.8)
        & (df["mm_rsi_15m"] <= 36.0)
        & (df["real_taker_buy_ratio"] >= 0.50)
        & (df["mm_lower_wick_ratio"] >= 0.28)
        & (df["mm_rvol"] >= 1.8)
    )

    # Short Archetypes: 861 (SFP=0), 862 (SQZ=1), 863 (DST=2), 864 (CAS=3)
    c861 = (
        has_liq
        & (df["mm_dist_swing_high_24h"] >= -0.008)
        & (df["mm_dist_swing_high_24h"] <= 0.020)
        & (df["mm_upper_wick_ratio"] >= 0.32)
        & (df["mm_rvol"] >= 1.7)
        & (df["mm_vwap_z_24h"] >= 1.4)
    )
    c862 = (
        has_liq
        & ((df["funding_rate_z"] >= 1.0) | (df["funding_rate"] >= 0.00020))
        & (df["mm_vwap_z_24h"] >= 1.4)
        & (df["mm_rsi_15m"] >= 60.0)
        & (df["real_taker_buy_ratio"] <= 0.44)
        & (df["mm_rvol"] >= 1.6)
    )
    c863 = (
        has_liq
        & (df["mm_vwap_z_24h"] >= 1.5)
        & (df["mm_rvol"] >= 1.7)
        & (df["mm_absorption"] >= 1.8)
        & (df["whale_trade_size_ratio"] >= 1.10)
        & (df["real_cvd_div_short"] > 0.02)
    )
    c864 = (
        has_liq
        & (df["mm_vwap_z_4h"] >= -2.2)
        & (df["mm_vwap_z_4h"] <= 0.2)
        & (df["real_taker_buy_ratio"] <= 0.42)
        & (df["real_taker_delta_norm"] <= -0.30)
        & (df["mm_rvol"] >= 1.7)
        & (df["btc_ret_15m"] <= 0.0)
    )

    cand_long = c811 | c812 | c813 | c814
    cand_short = c861 | c862 | c863 | c864

    opens = df["open"].to_numpy()
    highs = df["high"].to_numpy()
    lows = df["low"].to_numpy()
    closes = df["close"].to_numpy()
    dates = df["date"].to_numpy()

    l_rows, s_rows = [], []
    last_l = -100
    for idx in np.flatnonzero(cand_long.to_numpy()):
        if idx - last_l < 48:  # 4h cooldown per symbol/side
            continue
        lbl, ret = triple_barrier_label_v4(opens, highs, lows, closes, int(idx), is_short=False)
        if lbl < 0:
            continue
        last_l = int(idx)
        setup_type = 0 if c811.iat[idx] else (1 if c812.iat[idx] else (2 if c813.iat[idx] else 3))
        row = {f: float(df.at[idx, f]) if f != "mm_setup_type" and pd.notna(df.at[idx, f]) else np.nan for f in BASE_FEATURES}
        row["mm_setup_type"] = float(setup_type)
        row["date"] = dates[idx]
        row["symbol"] = sym
        row["qvol_1h"] = float(df.at[idx, "mm_quote_vol_1h"])
        row["label"] = lbl
        row["ret_roe"] = ret
        l_rows.append(row)

    last_s = -100
    for idx in np.flatnonzero(cand_short.to_numpy()):
        if idx - last_s < 48:
            continue
        lbl, ret = triple_barrier_label_v4(opens, highs, lows, closes, int(idx), is_short=True)
        if lbl < 0:
            continue
        last_s = int(idx)
        setup_type = 0 if c861.iat[idx] else (1 if c862.iat[idx] else (2 if c863.iat[idx] else 3))
        row = {f: float(df.at[idx, f]) if f != "mm_setup_type" and pd.notna(df.at[idx, f]) else np.nan for f in BASE_FEATURES}
        row["mm_setup_type"] = float(setup_type)
        row["date"] = dates[idx]
        row["symbol"] = sym
        row["qvol_1h"] = float(df.at[idx, "mm_quote_vol_1h"])
        row["label"] = lbl
        row["ret_roe"] = ret
        s_rows.append(row)

    return l_rows, s_rows


def fetch_metrics_day(sym_date: Tuple[str, str]) -> Tuple[Tuple[str, str], Optional[pd.DataFrame]]:
    sym, dstr = sym_date
    url = f"{VISION_BASE}/daily/metrics/{sym}/{sym}-metrics-{dstr}.zip"
    df = download_zip_csv(url)
    if df is None or len(df) == 0 or "create_time" not in df.columns:
        return sym_date, None
    df["date"] = pd.to_datetime(df["create_time"], utc=True, errors="coerce")
    cols = [
        "sum_open_interest_value", "count_toptrader_long_short_ratio",
        "sum_toptrader_long_short_ratio", "count_long_short_ratio", "sum_taker_long_short_vol_ratio",
    ]
    for c in cols:
        if c in df.columns:
            df[c] = pd.to_numeric(df[c], errors="coerce")
        else:
            df[c] = np.nan
    return sym_date, df[["date"] + cols].dropna(subset=["date"])


def enrich_with_metrics(df_all: pd.DataFrame) -> pd.DataFrame:
    if len(df_all) == 0:
        return df_all
    df_all = df_all.copy()
    df_all["date"] = pd.to_datetime(df_all["date"], utc=True)

    needed: Set[Tuple[str, str]] = set()
    for sym, dt in zip(df_all["symbol"], df_all["date"]):
        d0 = dt.strftime("%Y-%m-%d")
        needed.add((sym, d0))
        if dt.hour < 5:
            d_prev = (dt - pd.Timedelta(days=1)).strftime("%Y-%m-%d")
            needed.add((sym, d_prev))

    log(f"🔄 Stage 2: Fetching {len(needed)} unique (symbol, date) 5m Binance Metrics files...")
    t0 = time.time()
    by_sym: Dict[str, List[pd.DataFrame]] = {}
    done = 0
    with ThreadPoolExecutor(max_workers=48) as ex:
        futs = [ex.submit(fetch_metrics_day, sd) for sd in needed]
        for fut in as_completed(futs):
            (sym, _), mdf = fut.result()
            if mdf is not None:
                by_sym.setdefault(sym, []).append(mdf)
            done += 1
            if done % 3000 == 0:
                log(f"   ... fetched {done}/{len(needed)} metrics files ({time.time()-t0:.0f}s)")

    log(f"✅ Metrics fetched for {len(by_sym)} symbols in {time.time()-t0:.1f}s")

    out_parts = []
    for sym, grp in df_all.groupby("symbol", sort=False):
        grp = grp.sort_values("date").copy()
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
            keep_cols = [
                "date", "sum_open_interest_value", "log_oi_usdt", "oi_chg_15m", "oi_chg_1h", "oi_chg_4h",
                "top_pos_ls", "top_acc_ls", "retail_ls", "whale_vs_retail_div", "top_pos_ls_chg_1h", "metrics_taker_ls",
            ]
            merged = pd.merge_asof(grp, mdf[keep_cols], on="date", direction="backward", tolerance=pd.Timedelta("15min"))
            merged["oi_to_vol_ratio"] = merged["sum_open_interest_value"] / merged["qvol_1h"].clip(lower=1.0)
            merged = merged.drop(columns=["sum_open_interest_value"])
            out_parts.append(merged)
        else:
            for c in METRICS_FEATURES:
                grp[c] = np.nan
            out_parts.append(grp)

    res = pd.concat(out_parts, ignore_index=True)
    cov = res["log_oi_usdt"].notna().mean() * 100
    log(f"📊 Real Open Interest / TopTrader L/S coverage across events: {cov:.1f}%")
    return res


def train_and_evaluate(df: pd.DataFrame, side_name: str, out_path: Path) -> None:
    df = df.sort_values("date").reset_index(drop=True)
    train = df[df["date"] < "2026-07-01"]
    val = df[(df["date"] >= "2026-07-01") & (df["date"] < "2026-08-15")]
    oos = df[df["date"] >= "2026-08-15"]

    feats = ALL_FEATURES
    model = lgb.LGBMClassifier(
        n_estimators=700,
        learning_rate=0.025,
        max_depth=5,
        num_leaves=18,
        min_child_samples=45,
        subsample=0.8,
        subsample_freq=1,
        colsample_bytree=0.75,
        reg_alpha=2.0,
        reg_lambda=10.0,
        random_state=42,
        verbose=-1,
    )
    model.fit(
        train[feats], train["label"],
        eval_set=[(val[feats], val["label"])],
        callbacks=[lgb.early_stopping(50, verbose=False)],
    )
    p_va = model.predict_proba(val[feats])[:, 1]
    p_te = model.predict_proba(oos[feats])[:, 1]
    auc_va = roc_auc_score(val["label"], p_va)
    auc_te = roc_auc_score(oos["label"], p_te)

    log(f"\n================ {side_name.upper()} AI v4 [SMART MONEY DEDICATED] ================")
    log(f"Split: Train={len(train)} | Val={len(val)} (AUC={auc_va:.4f}) | OOS={len(oos)} (AUC={auc_te:.4f}) | Base OOS WR={oos['label'].mean()*100:.2f}%")
    for th in [0.62, 0.65, 0.68, 0.70, 0.72, 0.75, 0.78, 0.80, 0.82]:
        m_va = p_va >= th
        m_te = p_te >= th
        n_te = int(m_te.sum())
        if n_te == 0:
            continue
        wr_va = float(val.loc[m_va, "label"].mean() * 100) if m_va.sum() > 0 else 0.0
        wr_te = float(oos.loc[m_te, "label"].mean() * 100)
        avg_te = float(oos.loc[m_te, "ret_roe"].mean())
        tot_roe = n_te * avg_te
        log(f"  th>={th:.2f} | Val N={int(m_va.sum()):<5} WR={wr_va:5.2f}% | OOS N={n_te:<5} WR={wr_te:5.2f}% | AvgROE={avg_te:+6.2f}% | TotROE={tot_roe:+8.1f}%")

    # Breakdown by setup_type on OOS at th=0.72
    m_72 = p_te >= 0.72
    if m_72.sum() > 0:
        oos_sub = oos.loc[m_72].copy()
        log(f"  OOS Archetype Breakdown @ th>=0.72:")
        for st, g in oos_sub.groupby("mm_setup_type"):
            log(f"    setup_type={int(st)}: N={len(g):<4} WR={g['label'].mean()*100:5.2f}% AvgROE={g['ret_roe'].mean():+6.2f}% TotROE={g['ret_roe'].sum():+7.1f}%")

    imp = pd.Series(model.feature_importances_, index=feats).sort_values(ascending=False)
    log("Top 12 Features: " + ", ".join(f"{k}({v})" for k, v in imp.head(12).items()))
    payload = {
        "model": model,
        "features": feats,
        "side": side_name,
        "auc_val": auc_va,
        "auc_oos": auc_te,
        "n_pairs": 500,
        "train_end": "2026-06-30",
    }
    with open(out_path, "wb") as f:
        pickle.dump(payload, f)
    log(f"💾 Saved model -> {out_path}")


if __name__ == "__main__":
    t_start = time.time()
    syms = fetch_top_500_usdt_perps()
    log(f"📋 Selected {len(syms)} active Binance USDT-M perpetual pairs")

    log("⬇️ Stage 0: Loading BTCUSDT macro context (12 months)...")
    btc_k, _ = load_symbol_klines_and_funding("BTCUSDT")
    btc_df = btc_k[["date"]].copy()
    btc_df["btc_ret_1h"] = btc_k["close"].pct_change(12).shift(1)
    btc_df["btc_ret_15m"] = btc_k["close"].pct_change(3).shift(1)
    btc_df["btc_rsi_5m"] = ta.RSI(btc_k, timeperiod=14).shift(1)

    log(f"🚀 Stage 1: Downloading 12-month Klines + Funding & scanning relaxed v4 Smart Money candidates for {len(syms)} pairs...")
    all_l, all_s = [], []
    done = 0
    with ThreadPoolExecutor(max_workers=24) as ex:
        futs = {ex.submit(process_one_symbol, s, btc_df): s for s in syms}
        for fut in as_completed(futs):
            lr, sr = fut.result()
            if lr:
                all_l.extend(lr)
            if sr:
                all_s.extend(sr)
            done += 1
            if done % 50 == 0:
                log(f"   ... processed {done}/{len(syms)} pairs ({time.time()-t_start:.0f}s) | Long={len(all_l)} Short={len(all_s)}")

    df_l = pd.DataFrame(all_l)
    df_s = pd.DataFrame(all_s)
    log(f"✅ Stage 1 done in {(time.time()-t_start)/60:.2f} min | Long={len(df_l)} (base WR={df_l['label'].mean()*100:.2f}%) | Short={len(df_s)} (base WR={df_s['label'].mean()*100:.2f}%)")

    df_l["side"] = "long"
    df_s["side"] = "short"
    df_both = pd.concat([df_l, df_s], ignore_index=True)
    df_both = enrich_with_metrics(df_both)
    df_both.to_parquet(WORK_DIR / "mm_500pairs_v4_sm_dataset.parquet", index=False)

    df_l_enr = df_both[df_both["side"] == "long"].reset_index(drop=True)
    df_s_enr = df_both[df_both["side"] == "short"].reset_index(drop=True)

    train_and_evaluate(df_l_enr, "long", MODELS_DIR / "mm_long_gatekeeper_v4_sm.pkl")
    train_and_evaluate(df_s_enr, "short", MODELS_DIR / "mm_short_gatekeeper_v4_sm.pkl")

    R2 = boto3.client(
        "s3",
        endpoint_url="https://a52481108c8613c521b7670d797d8848.r2.cloudflarestorage.com",
        aws_access_key_id="0da5c6eb0ad37511c20061f4217197f0",
        aws_secret_access_key="aeb545c076f75b051be1128efd91fe7e47bd6d042fe9577e3b19fb0bf6e218c4",
        region_name="auto",
        config=Config(signature_version="s3v4"),
    )
    for fn in ["mm_long_gatekeeper_v4_sm.pkl", "mm_short_gatekeeper_v4_sm.pkl"]:
        p = MODELS_DIR / fn
        if p.exists():
            R2.upload_file(str(p), "goclaw-data", f"botx8_cache/models/{fn}")
            log(f"☁️ Uploaded {fn} to R2 botx8_cache/models/{fn}")
    log(f"🏁 Total v4 pipeline finished in {(time.time()-t_start)/60:.2f} min!")
