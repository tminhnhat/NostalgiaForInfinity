# -*- coding: utf-8 -*-
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import numpy as np
import pandas as pd

from NostalgiaForInfinityX8_TradFiMMSignals import (
    ALL_TRADIFI_BASES,
    NostalgiaForInfinityX8_TradFiMMSignals,
    classify_tradfi_asset,
    get_correlation_cluster,
)


def _make_ohlcv(n: int = 360, base_price: float = 100.0, start: str = "2026-11-01 00:00:00+00:00") -> pd.DataFrame:
    dates = pd.date_range(start=start, periods=n, freq="5min", tz="UTC")
    rng = np.random.default_rng(42)
    rets = rng.normal(0.0, 0.0008, size=n)
    close = base_price * np.cumprod(1.0 + rets)
    open_ = np.roll(close, 1)
    open_[0] = base_price
    high = np.maximum(open_, close) * 1.0006
    low = np.minimum(open_, close) * 0.9994
    vol = rng.uniform(800.0, 1500.0, size=n)
    return pd.DataFrame({
        "date": dates,
        "open": open_,
        "high": high,
        "low": low,
        "close": close,
        "volume": vol,
    })


def test_tradfi_classification_and_clusters():
    assert len(ALL_TRADIFI_BASES) >= 250
    assert classify_tradfi_asset("XAU/USDT:USDT") == "COMMODITY"
    assert classify_tradfi_asset("PAXG/USDT:USDT") == "COMMODITY"
    assert classify_tradfi_asset("MSTR/USDT:USDT") == "CRYPTO_PROXY"
    assert classify_tradfi_asset("COIN/USDT:USDT") == "CRYPTO_PROXY"
    assert classify_tradfi_asset("NVDA/USDT:USDT") == "US_EQUITY"
    assert classify_tradfi_asset("SAMSUNG/USDT:USDT") == "ASIA_EQUITY"
    assert classify_tradfi_asset("SOXL/USDT:USDT") == "LEVERAGED_ETF"
    assert classify_tradfi_asset("USDBRL/USDT:USDT") == "FX"
    assert classify_tradfi_asset("OPENAI/USDT:USDT") == "PREMARKET"

    assert get_correlation_cluster("XAU/USDT:USDT") == "GOLD"
    assert get_correlation_cluster("XAUT/USDT:USDT") == "GOLD"
    assert get_correlation_cluster("NVDA/USDT:USDT") == "US_SEMI"
    assert get_correlation_cluster("SOXL/USDT:USDT") == "US_SEMI"
    assert get_correlation_cluster("MSFT/USDT:USDT") is None


def test_tradfi_sfp_long_and_short_triggers():
    sig = NostalgiaForInfinityX8_TradFiMMSignals({"tradfi_use_ai_gatekeeper": False})

    # Long SFP (901_TF_SFP_L) on XAU
    df_l = _make_ohlcv(360, base_price=2650.0)
    df_l = sig.populate_indicators(df_l, {"pair": "XAU/USDT:USDT"}, dp=None, is_live_mode=False)
    idx = df_l.index[-1]
    prev_low = float(df_l.at[idx, "mm_prev_sw_low_12h"])
    df_l.at[idx, "low"] = prev_low * 0.996
    df_l.at[idx, "open"] = prev_low * 1.0015
    df_l.at[idx, "close"] = prev_low * 1.0020
    df_l.at[idx, "high"] = prev_low * 1.0025
    df_l.at[idx, "mm_lower_wick_ratio"] = 0.65
    df_l.at[idx, "mm_rvol"] = 2.5
    df_l.at[idx, "mm_vwap_z_24h"] = -2.0
    df_l.at[idx, "real_taker_buy_ratio"] = 0.62
    df_l.at[idx, "mm_atr_pct"] = 0.0020
    df_l.at[idx, "mm_quote_vol_1h"] = 500_000.0
    df_l.at[idx, "mm_rsi_15m"] = 28.0
    df_l.at[idx, "mm_bb_z_20"] = -2.0
    df_l.at[idx, "mm_mfi_14"] = 30.0
    df_l.at[idx, "mm_ema50_slope_1h"] = 0.002
    df_l.at[idx, "mm_dist_ema200_1h"] = 0.01
    df_l.at[idx, "mm_ret_5m"] = 0.001
    out_l = sig.populate_entry_trend(df_l, {"pair": "XAU/USDT:USDT"}, is_live_mode=False)
    assert out_l.at[idx, "enter_long"] == 1
    assert out_l.at[idx, "enter_tag"] == "901_TF_SFP_L"

    # Short SFP (951_TF_SFP_S) on NVDA
    df_s = _make_ohlcv(360, base_price=140.0)
    df_s = sig.populate_indicators(df_s, {"pair": "NVDA/USDT:USDT"}, dp=None, is_live_mode=False)
    idx_s = df_s.index[-1]
    prev_high = float(df_s.at[idx_s, "mm_prev_sw_high_12h"])
    df_s.at[idx_s, "high"] = prev_high * 1.004
    df_s.at[idx_s, "open"] = prev_high * 0.9985
    df_s.at[idx_s, "close"] = prev_high * 0.9980
    df_s.at[idx_s, "low"] = prev_high * 0.9975
    df_s.at[idx_s, "mm_upper_wick_ratio"] = 0.65
    df_s.at[idx_s, "mm_rvol"] = 2.5
    df_s.at[idx_s, "mm_vwap_z_24h"] = 2.0
    df_s.at[idx_s, "real_taker_buy_ratio"] = 0.38
    df_s.at[idx_s, "mm_atr_pct"] = 0.0025
    df_s.at[idx_s, "mm_quote_vol_1h"] = 500_000.0
    df_s.at[idx_s, "mm_rsi_15m"] = 68.0
    df_s.at[idx_s, "mm_ema50_slope_1h"] = 0.0
    df_s.at[idx_s, "mm_ret_5m"] = -0.001
    out_s = sig.populate_entry_trend(df_s, {"pair": "NVDA/USDT:USDT"}, is_live_mode=False)
    assert out_s.at[idx_s, "enter_short"] == 1
    assert out_s.at[idx_s, "enter_tag"] == "951_TF_SFP_S"


def test_leveraged_etf_toggle_and_exit_engine():
    sig = NostalgiaForInfinityX8_TradFiMMSignals({"tradfi_include_leveraged_etfs": False})
    df = _make_ohlcv(360, base_price=30.0)
    df = sig.populate_indicators(df, {"pair": "SOXL/USDT:USDT"}, dp=None, is_live_mode=False)
    out = sig.populate_entry_trend(df, {"pair": "SOXL/USDT:USDT"}, is_live_mode=False)
    assert int(out["enter_long"].sum()) == 0
    assert int(out["enter_short"].sum()) == 0

    now = datetime(2026, 11, 2, 15, 0, tzinfo=timezone.utc)
    trade = SimpleNamespace(
        enter_tag="901_TF_SFP_L",
        leverage=6.0,
        open_rate=100.0,
        max_rate=102.5,  # MFE ROE = 0.025 * 6 = 0.15
        min_rate=99.8,
        is_short=False,
        open_date_utc=now - timedelta(hours=2),
    )
    reason = sig.check_tradfi_exit("XAU/USDT:USDT", trade, now, 101.6, 0.096, dp=None)
    assert reason is not None and "exit_tf_trail_t2" in reason

    sl_reason = sig.check_tradfi_exit("XAU/USDT:USDT", trade, now, 97.0, -0.16, dp=None)
    assert sl_reason is not None and "exit_tf_hard_sl" in sl_reason
