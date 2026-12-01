# -*- coding: utf-8 -*-
"""
Download complete 5m OHLCV (.feather) + mm_enriched (.parquet) + offline markets cache
for all 200 pairs in configs/botlive_200_pairs.json (2026-03-17 -> 2026-11-12).
"""
from __future__ import annotations

import gzip
import io
import json
import pickle
import threading
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
from pathlib import Path
from typing import List, Optional

import ccxt
import numpy as np
import pandas as pd
import requests
from requests.adapters import HTTPAdapter

ROOT = Path("/freqtrade")
PAIRS_PATH = ROOT / "configs" / "botlive_200_pairs.json"
FEATHER_DIR = ROOT / "user_data" / "data" / "binance" / "futures"
ENRICHED_DIR = ROOT / "user_data" / "data" / "binance" / "mm_enriched"
MARKETS_PATH = ROOT / "user_data" / "markets_binance_futures.pkl.gz"

VISION_BASE = "https://data.binance.vision/data/futures/um"
MONTHS = ["2026-03", "2026-04", "2026-05", "2026-06", "2026-07", "2026-08", "2026-09", "2026-10"]
START_DATE = "2026-03-17"
END_DATE = "2026-11-12"

KLINE_COLS = [
    "open_time", "open", "high", "low", "close", "volume",
    "close_time", "quote_volume", "count", "taker_buy_volume", "taker_buy_quote_volume", "ignore",
]

_TLS = threading.local()


def get_session() -> requests.Session:
    s = getattr(_TLS, "session", None)
    if s is None:
        s = requests.Session()
        adapter = HTTPAdapter(pool_connections=4, pool_maxsize=4, max_retries=1)
        s.mount("https://", adapter)
        s.headers.update({"User-Agent": "Freqtrade200pDownloader/1.0"})
        _TLS.session = s
    return s


def download_zip_csv(url: str, cols: Optional[List[str]] = None) -> Optional[pd.DataFrame]:
    try:
        r = get_session().get(url, timeout=(5, 12))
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


def date_range(start_str: str, end_str: str) -> List[str]:
    d0 = datetime.strptime(start_str, "%Y-%m-%d").date()
    d1 = datetime.strptime(end_str, "%Y-%m-%d").date()
    out, cur = [], d0
    while cur <= d1:
        out.append(cur.strftime("%Y-%m-%d"))
        cur += timedelta(days=1)
    return out


def refresh_markets_cache() -> None:
    try:
        ex = ccxt.binance({"options": {"defaultType": "swap"}})
        markets = ex.load_markets()
        with gzip.open(MARKETS_PATH, "wb") as f:
            pickle.dump(markets, f)
        print(f"Refreshed {MARKETS_PATH} with {len(markets)} markets.", flush=True)
    except Exception as e:
        print(f"Warning: could not refresh markets cache: {e}", flush=True)


def process_pair(pair: str, all_days: List[str], nov_days: List[str]) -> str:
    base = pair.split("/")[0].strip().upper()
    sym = f"{base}USDT"
    feather_fp = FEATHER_DIR / f"{base}_USDT_USDT-5m-futures.feather"
    enriched_fp = ENRICHED_DIR / f"{sym}.parquet"

    need_feather = not (feather_fp.exists() and feather_fp.stat().st_size > 10_000)
    need_enriched = not (enriched_fp.exists() and enriched_fp.stat().st_size > 10_000)
    if not need_feather and not need_enriched:
        return f"SKIP {sym}"

    k_urls = [f"{VISION_BASE}/monthly/klines/{sym}/5m/{sym}-5m-{ym}.zip" for ym in MONTHS]
    k_urls += [f"{VISION_BASE}/daily/klines/{sym}/5m/{sym}-5m-{d}.zip" for d in nov_days]

    f_urls = []
    m_urls = []
    if need_enriched:
        f_urls = [f"{VISION_BASE}/monthly/fundingRate/{sym}/{sym}-fundingRate-{ym}.zip" for ym in MONTHS]
        f_urls += [f"{VISION_BASE}/daily/fundingRate/{sym}/{sym}-fundingRate-{d}.zip" for d in nov_days]
        m_urls = [f"{VISION_BASE}/daily/metrics/{sym}/{sym}-metrics-{d}.zip" for d in all_days]

    k_dfs, f_dfs, m_dfs = [], [], []
    with ThreadPoolExecutor(max_workers=20) as ex:
        k_futs = [ex.submit(download_zip_csv, u, KLINE_COLS) for u in k_urls]
        f_futs = [ex.submit(download_zip_csv, u, ["calc_time", "funding_interval_hours", "last_funding_rate"]) for u in f_urls]
        m_futs = [ex.submit(download_zip_csv, u, None) for u in m_urls]

        for fut in as_completed(k_futs):
            df = fut.result()
            if df is not None and len(df) > 0:
                k_dfs.append(df[["open_time", "open", "high", "low", "close", "volume", "quote_volume", "count", "taker_buy_quote_volume"]])
        for fut in as_completed(f_futs):
            df = fut.result()
            if df is not None and len(df) > 0:
                f_dfs.append(df[["calc_time", "funding_interval_hours", "last_funding_rate"]])
        for fut in as_completed(m_futs):
            df = fut.result()
            if df is not None and len(df) > 0 and "create_time" in df.columns:
                m_dfs.append(df)

    if not k_dfs:
        return f"EMPTY_K {sym}"

    kdf = pd.concat(k_dfs, ignore_index=True)
    for c in ["open_time", "open", "high", "low", "close", "volume", "quote_volume", "count", "taker_buy_quote_volume"]:
        kdf[c] = pd.to_numeric(kdf[c], errors="coerce")
    kdf = kdf.dropna(subset=["open_time", "close"]).drop_duplicates(subset=["open_time"]).sort_values("open_time").reset_index(drop=True)
    kdf["date"] = pd.to_datetime(kdf["open_time"], unit="ms", utc=True).astype("datetime64[ns, UTC]")

    if need_feather:
        fdf_out = kdf[["date", "open", "high", "low", "close", "volume"]].copy()
        for c in ["open", "high", "low", "close", "volume"]:
            fdf_out[c] = fdf_out[c].astype(np.float64)
        fdf_out.to_feather(feather_fp)

    if need_enriched:
        kdf["qvol_1h"] = kdf["quote_volume"].rolling(12, min_periods=1).sum().clip(lower=1.0)
        if f_dfs:
            fdf = pd.concat(f_dfs, ignore_index=True)
            for c in ["calc_time", "funding_interval_hours", "last_funding_rate"]:
                fdf[c] = pd.to_numeric(fdf[c], errors="coerce")
            fdf = fdf.dropna(subset=["calc_time", "last_funding_rate"]).drop_duplicates(subset=["calc_time"]).sort_values("calc_time").reset_index(drop=True)
            fdf["date"] = pd.to_datetime(fdf["calc_time"], unit="ms", utc=True).astype("datetime64[ns, UTC]")
            fdf["funding_rate"] = fdf["last_funding_rate"]
            fdf["funding_rate_z"] = (
                (fdf["funding_rate"] - fdf["funding_rate"].rolling(30, min_periods=5).mean())
                / fdf["funding_rate"].rolling(30, min_periods=5).std().clip(lower=1e-6)
            ).fillna(0.0)
            fdf["funding_interval_h"] = fdf["funding_interval_hours"].fillna(8.0)
            kdf = pd.merge_asof(kdf, fdf[["date", "funding_rate", "funding_rate_z", "funding_interval_h"]], on="date", direction="backward")
        else:
            kdf["funding_rate"] = 0.0
            kdf["funding_rate_z"] = 0.0
            kdf["funding_interval_h"] = 8.0

        metrics_cols = [
            "log_oi_usdt", "oi_chg_15m", "oi_chg_1h", "oi_chg_4h", "oi_to_vol_ratio",
            "top_pos_ls", "top_acc_ls", "retail_ls", "whale_vs_retail_div", "top_pos_ls_chg_1h", "metrics_taker_ls",
        ]
        if m_dfs:
            mdf = pd.concat(m_dfs, ignore_index=True)
            mdf["date"] = pd.to_datetime(mdf["create_time"], utc=True, errors="coerce").astype("datetime64[ns, UTC]")
            raw_cols = [
                "sum_open_interest_value", "count_toptrader_long_short_ratio",
                "sum_toptrader_long_short_ratio", "count_long_short_ratio", "sum_taker_long_short_vol_ratio",
            ]
            for c in raw_cols:
                mdf[c] = pd.to_numeric(mdf[c], errors="coerce") if c in mdf.columns else np.nan
            mdf = mdf.dropna(subset=["date"]).drop_duplicates(subset=["date"]).sort_values("date").reset_index(drop=True)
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
            keep_m = [
                "date", "sum_open_interest_value", "log_oi_usdt", "oi_chg_15m", "oi_chg_1h", "oi_chg_4h",
                "top_pos_ls", "top_acc_ls", "retail_ls", "whale_vs_retail_div", "top_pos_ls_chg_1h", "metrics_taker_ls",
            ]
            kdf = pd.merge_asof(kdf, mdf[keep_m], on="date", direction="backward", tolerance=pd.Timedelta("15min"))
            kdf["oi_to_vol_ratio"] = kdf["sum_open_interest_value"] / kdf["qvol_1h"]
        else:
            for c in metrics_cols:
                kdf[c] = np.nan

        out_cols = [
            "date", "quote_volume", "count", "taker_buy_quote_volume",
            "funding_rate", "funding_rate_z", "funding_interval_h",
        ] + metrics_cols
        out_df = kdf[out_cols].copy()
        for c in out_cols:
            if c != "date":
                out_df[c] = out_df[c].astype(np.float32)
        out_df.to_parquet(enriched_fp, index=False, compression="snappy")

    return f"OK {sym} (rows={len(kdf)}, f={need_feather}, e={need_enriched}, m_days={len(m_dfs)})"


def main() -> None:
    FEATHER_DIR.mkdir(parents=True, exist_ok=True)
    ENRICHED_DIR.mkdir(parents=True, exist_ok=True)
    refresh_markets_cache()
    pairs = json.loads(PAIRS_PATH.read_text(encoding="utf-8"))
    all_days = date_range(START_DATE, END_DATE)
    nov_days = [d for d in all_days if d.startswith("2026-11")]
    print(f"Downloading 5m OHLCV + mm_enriched for {len(pairs)} pairs...", flush=True)
    t0 = time.time()
    for done, pair in enumerate(pairs, 1):
        res = process_pair(pair, all_days, nov_days)
        print(f"[{done}/{len(pairs)}] {res} ({time.time()-t0:.1f}s)", flush=True)
    print(f"Finished all {len(pairs)} pairs in {time.time()-t0:.1f}s", flush=True)


if __name__ == "__main__":
    main()
