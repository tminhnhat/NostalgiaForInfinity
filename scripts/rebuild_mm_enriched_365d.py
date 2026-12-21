#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Rebuild mm_enriched parquet for 200 pairs over the full 365d backtest window
from Binance Vision (monthly klines/funding + daily metrics + daily tail klines/funding)."""
from __future__ import annotations

import argparse
import io
import json
import threading
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import List, Optional

import numpy as np
import pandas as pd
import requests
from requests.adapters import HTTPAdapter

VISION_BASE = "https://data.binance.vision/data/futures/um"
KLINE_COLS = [
    "open_time", "open", "high", "low", "close", "volume",
    "close_time", "quote_volume", "count", "taker_buy_volume", "taker_buy_quote_volume", "ignore",
]
_TLS = threading.local()


def get_session() -> requests.Session:
    s = getattr(_TLS, "session", None)
    if s is None:
        s = requests.Session()
        adapter = HTTPAdapter(pool_connections=8, pool_maxsize=8, max_retries=2)
        s.mount("https://", adapter)
        s.headers.update({"User-Agent": "FreqtradeMMEnricher365/1.0"})
        _TLS.session = s
    return s


def download_zip_csv(url: str, cols: Optional[List[str]] = None, retries: int = 3) -> Optional[pd.DataFrame]:
    for attempt in range(retries):
        try:
            r = get_session().get(url, timeout=(8, 25))
            if r.status_code == 404:
                return None
            if r.status_code != 200:
                time.sleep(0.4 * (attempt + 1))
                continue
            with zipfile.ZipFile(io.BytesIO(r.content)) as zf:
                raw = zf.read(zf.namelist()[0])
            first_line = raw[:160].decode("utf-8", errors="ignore").splitlines()[0]
            if any(ch.isalpha() for ch in first_line):
                return pd.read_csv(io.BytesIO(raw))
            return pd.read_csv(io.BytesIO(raw), header=None, names=cols)
        except Exception:
            time.sleep(0.4 * (attempt + 1))
    return None


def date_range(start_str: str, end_str: str) -> List[str]:
    d0 = datetime.strptime(start_str, "%Y-%m-%d").date()
    d1 = datetime.strptime(end_str, "%Y-%m-%d").date()
    out, cur = [], d0
    while cur <= d1:
        out.append(cur.strftime("%Y-%m-%d"))
        cur += timedelta(days=1)
    return out


def month_range(start_str: str, end_str: str) -> List[str]:
    d0 = datetime.strptime(start_str, "%Y-%m-%d").date().replace(day=1)
    d1 = datetime.strptime(end_str, "%Y-%m-%d").date().replace(day=1)
    out, cur = [], d0
    while cur < d1:
        out.append(cur.strftime("%Y-%m"))
        if cur.month == 12:
            cur = cur.replace(year=cur.year + 1, month=1)
        else:
            cur = cur.replace(month=cur.month + 1)
    return out


def pair_to_sym(pair: str) -> str:
    base = pair.split("/")[0].strip().upper()
    quote = pair.split("/")[1].split(":")[0].strip().upper() if "/" in pair else "USDT"
    return f"{base}{quote}"


def process_symbol(sym: str, out_dir: Path, months: List[str], tail_days: List[str], all_days: List[str], overwrite: bool) -> dict:
    out_fp = out_dir / f"{sym}.parquet"
    if out_fp.exists() and not overwrite:
        return {"sym": sym, "status": "SKIP", "rows": 0}
    try:
        k_urls = [f"{VISION_BASE}/monthly/klines/{sym}/5m/{sym}-5m-{ym}.zip" for ym in months]
        k_urls += [f"{VISION_BASE}/daily/klines/{sym}/5m/{sym}-5m-{d}.zip" for d in tail_days]
        f_urls = [f"{VISION_BASE}/monthly/fundingRate/{sym}/{sym}-fundingRate-{ym}.zip" for ym in months]
        f_urls += [f"{VISION_BASE}/daily/fundingRate/{sym}/{sym}-fundingRate-{d}.zip" for d in tail_days]
        m_urls = [f"{VISION_BASE}/daily/metrics/{sym}/{sym}-metrics-{d}.zip" for d in all_days]

        k_dfs, f_dfs, m_dfs = [], [], []
        m_fail = 0
        for u in k_urls:
            df = download_zip_csv(u, KLINE_COLS)
            if df is not None and len(df) > 0 and "quote_volume" in df.columns:
                k_dfs.append(df[["open_time", "quote_volume", "count", "taker_buy_quote_volume"]])
        for u in f_urls:
            df = download_zip_csv(u, ["calc_time", "funding_interval_hours", "last_funding_rate"])
            if df is not None and len(df) > 0:
                f_dfs.append(df[["calc_time", "funding_interval_hours", "last_funding_rate"]])
        for u in m_urls:
            df = download_zip_csv(u, None)
            if df is not None and len(df) > 0 and "create_time" in df.columns:
                m_dfs.append(df)
            else:
                m_fail += 1

        if not k_dfs:
            return {"sym": sym, "status": "EMPTY_K", "rows": 0, "m_fail": m_fail}

        kdf = pd.concat(k_dfs, ignore_index=True)
        for c in ["open_time", "quote_volume", "count", "taker_buy_quote_volume"]:
            kdf[c] = pd.to_numeric(kdf[c], errors="coerce")
        kdf = kdf.dropna(subset=["open_time"]).drop_duplicates(subset=["open_time"]).sort_values("open_time").reset_index(drop=True)
        kdf["date"] = pd.to_datetime(kdf["open_time"], unit="ms", utc=True).astype("datetime64[ns, UTC]")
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
        tmp = out_fp.with_suffix(".parquet.tmp")
        out_df.to_parquet(tmp, index=False, compression="snappy")
        tmp.replace(out_fp)
        return {
            "sym": sym,
            "status": "OK",
            "rows": int(len(out_df)),
            "date_min": str(out_df["date"].min()),
            "date_max": str(out_df["date"].max()),
            "m_ok": len(m_dfs),
            "m_fail": m_fail,
        }
    except Exception as e:
        return {"sym": sym, "status": f"ERR:{e}", "rows": 0}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", default=str(Path(__file__).resolve().parents[1]))
    parser.add_argument("--config", default="configs/backtest_botlive_200_latest_config.json")
    parser.add_argument("--start", default="2025-12-09")
    parser.add_argument("--end", default="2026-12-08")
    parser.add_argument("--workers", type=int, default=24)
    parser.add_argument("--overwrite", action="store_true", default=True)
    args = parser.parse_args()

    root = Path(args.root)
    cfg = json.loads((root / args.config).read_text(encoding="utf-8"))
    pairs = list(cfg.get("exchange", {}).get("pair_whitelist", []))
    syms = sorted({pair_to_sym(p) for p in pairs})
    out_dir = root / "user_data/data/binance/mm_enriched"
    out_dir.mkdir(parents=True, exist_ok=True)

    end_dt = datetime.strptime(args.end, "%Y-%m-%d").date()
    months = month_range(args.start, args.end)
    tail_days = [d for d in date_range(args.start, args.end) if d.startswith(end_dt.strftime("%Y-%m"))]
    all_days = date_range(args.start, args.end)
    print(f"Rebuild mm_enriched: {len(syms)} symbols, months={months}, tail_days={len(tail_days)}, metrics_days={len(all_days)}, workers={args.workers}", flush=True)

    t0 = time.time()
    report = []
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        futs = {ex.submit(process_symbol, sym, out_dir, months, tail_days, all_days, args.overwrite): sym for sym in syms}
        done = 0
        for fut in as_completed(futs):
            res = fut.result()
            report.append(res)
            done += 1
            print(f"[{done}/{len(syms)}] {res} ({time.time()-t0:.1f}s)", flush=True)

    ok = [r for r in report if r.get("status") == "OK"]
    bad = [r for r in report if r.get("status") != "OK"]
    print(f"DONE ok={len(ok)} bad={len(bad)} elapsed={time.time()-t0:.1f}s", flush=True)
    if ok:
        print(f"rows min/median/max: {min(r['rows'] for r in ok)} / {sorted(r['rows'] for r in ok)[len(ok)//2]} / {max(r['rows'] for r in ok)}", flush=True)
        print(f"m_fail total={sum(r.get('m_fail', 0) for r in ok)}", flush=True)
    for r in bad[:30]:
        print("BAD", r, flush=True)


if __name__ == "__main__":
    main()
