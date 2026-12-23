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
    assert classify_tradfi_asset("INTW/USDT:USDT") == "LEVERAGED_ETF"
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
    df_l.at[idx, "tf_is_weekday"] = 1
    df_l.at[idx, "tf_in_metals_session"] = 1
    df_l.at[idx, "tf_hour_utc"] = 10
    df_l.at[idx, "tf_is_us_open_drive"] = 0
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


def test_tradfi_exit_config_override():
    sig = NostalgiaForInfinityX8_TradFiMMSignals({"tradfi_exit_config": {"timestop_roe": -0.05}})
    mon = datetime(2026, 12, 14, 15, 0, tzinfo=timezone.utc)
    trade = SimpleNamespace(
        enter_tag="953_TF_SQZ_S",
        leverage=6.0,
        open_rate=45.0,
        max_rate=45.4,
        min_rate=44.95,
        is_short=True,
        open_date_utc=mon - timedelta(hours=9),
    )
    # Default 15m timestop_roe (-0.035) would close at -4.6%; the -0.05 override lets it breathe.
    assert sig.check_tradfi_exit(
        "CRCL/USDT:USDT", trade, mon, 45.35, -0.046, dp=None, timeframe="15m"
    ) is not None
    assert sig.check_tradfi_exit(
        "CRCL/USDT:USDT", trade, mon, 45.35, -0.046, dp=None, timeframe="15m",
        exit_cfg=sig.exit_cfg,
    ) is None


def test_tradfi_weekend_and_trading_hours_guards():
    sig = NostalgiaForInfinityX8_TradFiMMSignals({"tradfi_use_ai_gatekeeper": False})

    # Weekend candle (Saturday 2026-12-12 01:45 UTC) must be blocked for entries
    df_wk = _make_ohlcv(360, base_price=45.0, start="2026-12-10 20:00:00+00:00")
    df_wk = sig.populate_indicators(df_wk, {"pair": "CRCL/USDT:USDT"}, dp=None, is_live_mode=False)
    idx = df_wk.index[-1]
    assert int(df_wk.at[idx, "tf_is_weekday"]) == 0
    df_wk.at[idx, "mm_rvol"] = 2.5
    df_wk.at[idx, "mm_quote_vol_1h"] = 1_000_000.0
    out_wk = sig.populate_entry_trend(df_wk, {"pair": "CRCL/USDT:USDT"}, is_live_mode=False)
    assert int(out_wk.at[idx, "enter_long"]) == 0
    assert int(out_wk.at[idx, "enter_short"]) == 0

    # Timestop 8h must NOT fire on weekend when market is closed, but MUST fire on active weekday
    sat = datetime(2026, 12, 12, 10, 0, tzinfo=timezone.utc)
    trade_wk = SimpleNamespace(
        enter_tag="953_TF_SQZ_S",
        leverage=6.0,
        open_rate=45.0,
        max_rate=45.4,
        min_rate=44.95,
        is_short=True,
        open_date_utc=sat - timedelta(hours=9),
    )
    assert sig.check_tradfi_exit("CRCL/USDT:USDT", trade_wk, sat, 45.35, -0.046, dp=None) is None

    mon = datetime(2026, 12, 14, 15, 0, tzinfo=timezone.utc)
    trade_wd = SimpleNamespace(
        enter_tag="953_TF_SQZ_S",
        leverage=6.0,
        open_rate=45.0,
        max_rate=45.4,
        min_rate=44.95,
        is_short=True,
        open_date_utc=mon - timedelta(hours=9),
    )
    ts_reason = sig.check_tradfi_exit("CRCL/USDT:USDT", trade_wd, mon, 45.35, -0.046, dp=None)
    assert ts_reason is not None and "exit_tf_timestop_8h" in ts_reason


def test_tradfi_new_entry_tags():
    sig = NostalgiaForInfinityX8_TradFiMMSignals({"tradfi_use_ai_gatekeeper": False})

    # 905_TF_PBK_L
    df_905 = _make_ohlcv(360, base_price=150.0)
    df_905 = sig.populate_indicators(df_905, {"pair": "AAPL/USDT:USDT"}, dp=None, is_live_mode=False)
    idx = df_905.index[-1]
    df_905.at[idx, "tf_is_weekday"] = 1
    df_905.at[idx, "tf_in_us_session"] = 1
    df_905.at[idx, "tf_hour_utc"] = 16
    df_905.at[idx, "tf_is_us_open_drive"] = 0
    df_905.at[idx, "tf_is_fri_close"] = 0
    df_905.at[idx, "mm_quote_vol_1h"] = 500_000.0
    df_905.at[idx, "mm_atr_pct"] = 0.0025
    df_905.at[idx, "mm_ema50_slope_1h"] = 0.004
    df_905.at[idx, "mm_dist_ema200_1h"] = 0.020
    df_905.at[idx, "mm_rsi_1h"] = 60.0
    df_905.at[idx, "mm_rsi_15m"] = 38.0
    df_905.at[idx, "mm_vwap_z_4h"] = -0.6
    df_905.at[idx, "mm_bb_z_20"] = -1.1
    df_905.at[idx, "mm_lower_wick_ratio"] = 0.32
    df_905.at[idx, "mm_rvol"] = 1.4
    df_905.at[idx, "real_cvd_12_norm"] = 0.015
    df_905.at[idx, "real_taker_buy_ratio"] = 0.58
    df_905.at[idx, "mm_ret_5m"] = 0.001
    out_905 = sig.populate_entry_trend(df_905, {"pair": "AAPL/USDT:USDT"}, is_live_mode=False)
    assert out_905.at[idx, "enter_long"] == 1
    assert out_905.at[idx, "enter_tag"] == "905_TF_PBK_L"

    # 906_TF_DIV_L
    df_906 = _make_ohlcv(360, base_price=150.0)
    df_906 = sig.populate_indicators(df_906, {"pair": "AAPL/USDT:USDT"}, dp=None, is_live_mode=False)
    idx = df_906.index[-1]
    df_906.at[idx, "mm_quote_vol_1h"] = 500_000.0
    df_906.at[idx, "mm_atr_pct"] = 0.0025
    df_906.at[idx, "mm_dist_ema200_1h"] = 0.0
    df_906.at[idx, "mm_dist_swing_low_24h"] = 0.005
    df_906.at[idx, "real_cvd_div_long"] = 0.12
    df_906.at[idx, "mm_rsi_15m"] = 36.0
    df_906.at[idx, "mm_mfi_14"] = 36.0
    df_906.at[idx, "mm_lower_wick_ratio"] = 0.30
    df_906.at[idx, "real_taker_buy_ratio"] = 0.58
    df_906.at[idx, "mm_ret_5m"] = 0.001
    out_906 = sig.populate_entry_trend(df_906, {"pair": "AAPL/USDT:USDT"}, is_live_mode=False)
    assert out_906.at[idx, "enter_long"] == 1
    assert out_906.at[idx, "enter_tag"] == "906_TF_DIV_L"

    # 955_TF_PBK_S
    df_955 = _make_ohlcv(360, base_price=150.0)
    df_955 = sig.populate_indicators(df_955, {"pair": "NVDA/USDT:USDT"}, dp=None, is_live_mode=False)
    idx = df_955.index[-1]
    df_955.at[idx, "tf_is_weekday"] = 1
    df_955.at[idx, "tf_is_us_open_drive"] = 0
    df_955.at[idx, "tf_is_mon_reopen"] = 0
    df_955.at[idx, "tf_is_fri_close"] = 0
    df_955.at[idx, "mm_quote_vol_1h"] = 500_000.0
    df_955.at[idx, "mm_atr_pct"] = 0.0025
    df_955.at[idx, "mm_ema50_slope_1h"] = -0.004
    df_955.at[idx, "mm_dist_ema200_1h"] = -0.020
    df_955.at[idx, "mm_rsi_1h"] = 42.0
    df_955.at[idx, "mm_vwap_z_4h"] = 0.7
    df_955.at[idx, "mm_bb_z_20"] = 1.1
    df_955.at[idx, "mm_upper_wick_ratio"] = 0.30
    df_955.at[idx, "mm_rvol"] = 1.4
    df_955.at[idx, "real_cvd_12_norm"] = -0.015
    df_955.at[idx, "real_taker_buy_ratio"] = 0.42
    df_955.at[idx, "mm_ret_5m"] = -0.001
    out_955 = sig.populate_entry_trend(df_955, {"pair": "NVDA/USDT:USDT"}, is_live_mode=False)
    assert out_955.at[idx, "enter_short"] == 1
    assert out_955.at[idx, "enter_tag"] == "955_TF_PBK_S"

    # 956_TF_DIV_S
    df_956 = _make_ohlcv(360, base_price=150.0)
    df_956 = sig.populate_indicators(df_956, {"pair": "NVDA/USDT:USDT"}, dp=None, is_live_mode=False)
    idx = df_956.index[-1]
    df_956.at[idx, "mm_quote_vol_1h"] = 500_000.0
    df_956.at[idx, "mm_atr_pct"] = 0.0025
    df_956.at[idx, "mm_dist_ema200_1h"] = 0.0
    df_956.at[idx, "mm_dist_swing_high_24h"] = 0.005
    df_956.at[idx, "real_cvd_div_short"] = 0.12
    df_956.at[idx, "mm_rsi_15m"] = 64.0
    df_956.at[idx, "mm_mfi_14"] = 64.0
    df_956.at[idx, "mm_upper_wick_ratio"] = 0.30
    df_956.at[idx, "real_taker_buy_ratio"] = 0.42
    df_956.at[idx, "mm_ret_5m"] = -0.001
    out_956 = sig.populate_entry_trend(df_956, {"pair": "NVDA/USDT:USDT"}, is_live_mode=False)
    assert out_956.at[idx, "enter_short"] == 1
    assert out_956.at[idx, "enter_tag"] == "956_TF_DIV_S"

    # 907_TF_COM_L
    df_907 = _make_ohlcv(360, base_price=2500.0)
    df_907 = sig.populate_indicators(df_907, {"pair": "XAU/USDT:USDT"}, dp=None, is_live_mode=False)
    idx = df_907.index[-1]
    df_907.at[idx, "tf_is_weekday"] = 1
    df_907.at[idx, "tf_in_metals_session"] = 1
    df_907.at[idx, "tf_hour_utc"] = 10
    df_907.at[idx, "mm_quote_vol_1h"] = 500_000.0
    df_907.at[idx, "mm_atr_pct"] = 0.0025
    df_907.at[idx, "mm_dist_ema200_1h"] = 0.015
    df_907.at[idx, "mm_ema50_slope_1h"] = 0.002
    df_907.at[idx, "mm_vwap_z_24h"] = -1.2
    df_907.at[idx, "mm_rsi_15m"] = 34.0
    df_907.at[idx, "mm_lower_wick_ratio"] = 0.35
    df_907.at[idx, "mm_rvol"] = 1.4
    df_907.at[idx, "real_taker_buy_ratio"] = 0.58
    df_907.at[idx, "mm_ret_5m"] = 0.001
    out_907 = sig.populate_entry_trend(df_907, {"pair": "XAU/USDT:USDT"}, is_live_mode=False)
    assert out_907.at[idx, "enter_long"] == 1
    assert out_907.at[idx, "enter_tag"] == "907_TF_COM_L"

    # 957_TF_SWP24_S
    df_957 = _make_ohlcv(360, base_price=150.0)
    df_957 = sig.populate_indicators(df_957, {"pair": "NVDA/USDT:USDT"}, dp=None, is_live_mode=False)
    idx = df_957.index[-1]
    df_957.at[idx, "tf_is_weekday"] = 1
    df_957.at[idx, "tf_is_us_open_drive"] = 0
    df_957.at[idx, "tf_is_mon_reopen"] = 0
    df_957.at[idx, "tf_is_fri_close"] = 0
    df_957.at[idx, "mm_quote_vol_1h"] = 500_000.0
    df_957.at[idx, "mm_atr_pct"] = 0.0025
    df_957.at[idx, "high"] = float(df_957.at[idx, "mm_prev_sw_high_24h"]) + 0.5
    df_957.at[idx, "close"] = float(df_957.at[idx, "mm_prev_sw_high_24h"]) - 0.2
    df_957.at[idx, "mm_rsi_15m"] = 62.0
    df_957.at[idx, "mm_ema50_slope_1h"] = 0.001
    df_957.at[idx, "mm_upper_wick_ratio"] = 0.40
    df_957.at[idx, "mm_rvol"] = 1.6
    df_957.at[idx, "mm_vwap_z_24h"] = 1.8
    df_957.at[idx, "real_cvd_12_norm"] = -0.015
    df_957.at[idx, "real_taker_buy_ratio"] = 0.42
    df_957.at[idx, "mm_ret_5m"] = -0.001
    out_957 = sig.populate_entry_trend(df_957, {"pair": "NVDA/USDT:USDT"}, is_live_mode=False)
    assert out_957.at[idx, "enter_short"] == 1
    assert out_957.at[idx, "enter_tag"] == "957_TF_SWP24_S"


def _prepare_902_903_fixture(pair: str, rsi_1h: float, in_us_session: int):
    sig = NostalgiaForInfinityX8_TradFiMMSignals({"tradfi_use_ai_gatekeeper": False})
    df = _make_ohlcv(360, base_price=150.0)
    df = sig.populate_indicators(df, {"pair": pair}, dp=None, is_live_mode=False)
    idx = df.index[-1]
    df.at[idx, "volume"] = 1000.0
    df.at[idx, "high"] = float(df.at[idx, "close"]) * 1.002
    df.at[idx, "low"] = float(df.at[idx, "open"]) * 0.998
    df.at[idx, "mm_prev_sw_low_12h"] = 0.0
    df.at[idx, "tf_is_weekday"] = 1
    df.at[idx, "tf_is_fri_close"] = 0
    df.at[idx, "tf_is_us_open_drive"] = 0
    df.at[idx, "tf_in_us_session"] = in_us_session
    df.at[idx, "tf_hour_utc"] = 16
    df.at[idx, "mm_empty_ratio_24h"] = 0.0
    df.at[idx, "mm_quote_vol_24h"] = 1_000_000.0
    df.at[idx, "mm_quote_vol_1h"] = 1_000_000.0
    df.at[idx, "mm_vol_surge_3"] = 1.0
    df.at[idx, "mm_atr_pct"] = 0.0025
    df.at[idx, "mm_atr_regime"] = 1.0
    df.at[idx, "mm_rsi_1h"] = rsi_1h
    df.at[idx, "mm_dist_ema200_1h"] = 0.020
    df.at[idx, "mm_ema50_slope_1h"] = 0.004
    df.at[idx, "mm_vwap_z_4h"] = -1.0 if rsi_1h == 50.0 else -1.5
    df.at[idx, "mm_bb_z_20"] = -2.0
    df.at[idx, "mm_mfi_14"] = 25.0
    df.at[idx, "mm_lower_wick_ratio"] = 0.5
    df.at[idx, "mm_rsi_15m"] = 35.0
    df.at[idx, "mm_rvol"] = 2.0
    df.at[idx, "real_taker_buy_ratio"] = 0.6
    df.at[idx, "mm_ret_5m"] = 0.001
    return sig, df, idx


def test_tradfi_902_903_rebound_guards():
    # 902: rvol cap 8.0 and ret_5m cap 0.005
    sig, df_902, idx = _prepare_902_903_fixture("AAPL/USDT:USDT", rsi_1h=50.0, in_us_session=1)
    out_902 = sig.populate_entry_trend(df_902.copy(), {"pair": "AAPL/USDT:USDT"}, is_live_mode=False)
    assert out_902.at[idx, "enter_tag"] == "902_TF_ABS_L"

    df_902_hi_rvol = df_902.copy()
    df_902_hi_rvol.at[idx, "mm_rvol"] = 9.0
    out_hi_rvol = sig.populate_entry_trend(df_902_hi_rvol, {"pair": "AAPL/USDT:USDT"}, is_live_mode=False)
    assert out_hi_rvol.at[idx, "enter_tag"] != "902_TF_ABS_L"
    assert int(out_hi_rvol.at[idx, "enter_long"]) == 0

    df_902_hi_ret = df_902.copy()
    df_902_hi_ret.at[idx, "mm_ret_5m"] = 0.006
    out_hi_ret = sig.populate_entry_trend(df_902_hi_ret, {"pair": "AAPL/USDT:USDT"}, is_live_mode=False)
    assert out_hi_ret.at[idx, "enter_tag"] != "902_TF_ABS_L"
    assert int(out_hi_ret.at[idx, "enter_long"]) == 0

    # 903: ret_5m cap 0.005
    sig903, df_903, idx9 = _prepare_902_903_fixture("AAPL/USDT:USDT", rsi_1h=60.0, in_us_session=0)
    out_903 = sig903.populate_entry_trend(df_903.copy(), {"pair": "AAPL/USDT:USDT"}, is_live_mode=False)
    assert out_903.at[idx9, "enter_tag"] == "903_TF_FLS_L"

    df_903_hi_ret = df_903.copy()
    df_903_hi_ret.at[idx9, "mm_ret_5m"] = 0.006
    out_903_ret = sig903.populate_entry_trend(df_903_hi_ret, {"pair": "AAPL/USDT:USDT"}, is_live_mode=False)
    assert out_903_ret.at[idx9, "enter_tag"] != "903_TF_FLS_L"
    assert int(out_903_ret.at[idx9, "enter_long"]) == 0


def test_tradfi_live_snapshot_lightweight_and_extra():
    from BinanceMMDataProvider import BinanceMMDataProvider

    rows = [[0, 0, 0, 0, 0, 100000.0, 0, 100000.0, 100.0, 0, 60000.0, 0] for _ in range(64)]
    calls = []

    def fake_get_json(path, params, timeout=4.0):
        calls.append(path)
        if path == "/fapi/v1/klines":
            return rows
        return None

    provider = BinanceMMDataProvider(ttl_sec=0)
    provider._get_json = fake_get_json
    snap = provider.fetch_live_snapshot("AAPL/USDT:USDT", include_extra=False)
    assert calls == ["/fapi/v1/klines"]
    assert abs(snap["real_taker_buy_ratio"] - 0.6) < 1e-6
    assert np.isnan(snap["funding_rate"])

    calls.clear()
    provider_extra = BinanceMMDataProvider(ttl_sec=0)
    provider_extra._get_json = fake_get_json
    provider_extra.fetch_live_snapshot("AAPL/USDT:USDT", include_extra=True)
    assert len(calls) == 7
    assert "/fapi/v1/fundingRate" in calls
    assert "/futures/data/topLongShortPositionRatio" in calls


def test_tradfi_configs_enable_protections():
    import json
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    for rel in (
        "configs/tradfi_live_config.json",
        "configs/tradfi_dryrun_config.json",
        "configs/tradfi_backtest_config.json",
        "configs/tradfi_backtest_fixed_stake_config.json",
    ):
        cfg = json.loads((root / rel).read_text(encoding="utf-8"))
        assert cfg.get("enable_protections") is True
        assert cfg.get("tradfi_commodity_max_hour") == 13
        assert cfg.get("tradfi_953_max_ret24") == 0.001
        assert cfg.get("tradfi_max_same_side_trades") == 2


def test_tradfi_15m_indicator_path():
    sig = NostalgiaForInfinityX8_TradFiMMSignals({"tradfi_use_ai_gatekeeper": False})
    df = _make_ohlcv(360, base_price=150.0)
    out = sig.populate_indicators(
        df, {"pair": "AAPL/USDT:USDT"}, dp=None, is_live_mode=False, timeframe="15m"
    )
    assert "mm_rsi_15m" in out.columns
    assert out["mm_rsi_15m"].notna().all()


def test_tradfi_exit_profiles_and_mfe_toggle():
    sig = NostalgiaForInfinityX8_TradFiMMSignals({
        "tradfi_exit_config": {"mfe_protect_enable": 1.0},
        "tradfi_exit_profiles": {
            "954_TF_GAP_S": {"mfe_protect_enable": 0.0},
            "trend": {"vwap_early_profit": 0.07},
        },
    })
    cfg_954 = sig.get_exit_cfg_for_tag("954_TF_GAP_S")
    assert cfg_954["mfe_protect_enable"] == 0.0
    cfg_904 = sig.get_exit_cfg_for_tag("904_TF_NYO_L")
    assert cfg_904["mfe_protect_enable"] == 1.0
    assert cfg_904["vwap_early_profit"] == 0.07
    cfg_951 = sig.get_exit_cfg_for_tag("951_TF_SFP_S")
    assert cfg_951["mfe_protect_enable"] == 1.0
    assert "vwap_early_profit" not in cfg_951

    now = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
    trade = SimpleNamespace(
        enter_tag="954_TF_GAP_S",
        leverage=6.0,
        open_rate=100.0,
        max_rate=102.0,
        min_rate=99.5,
        is_short=False,
        open_date_utc=now - timedelta(hours=1),
    )
    reason_on = sig.check_tradfi_exit(
        "XAU/USDT:USDT", trade, now, 100.5, 0.02, dp=None, exit_cfg=sig.exit_cfg
    )
    assert reason_on is not None and "mfe_protect" in reason_on
    reason_off = sig.check_tradfi_exit(
        "XAU/USDT:USDT", trade, now, 100.5, 0.02, dp=None, exit_cfg=cfg_954
    )
    assert reason_off is None


def test_tradfi_v18_commodity_hour_and_953_ret24():
    sig = NostalgiaForInfinityX8_TradFiMMSignals({"tradfi_commodity_max_hour": 13})
    df_g = pd.DataFrame({
        "tf_is_weekday": [1, 1, 1],
        "tf_is_fri_close": [0, 0, 0],
        "tf_hour_utc": [10, 13, 23],
    })
    guard = sig._compute_session_entry_guard(df_g, "COMMODITY")
    assert guard.tolist() == [True, False, False]
    sig_off = NostalgiaForInfinityX8_TradFiMMSignals({})
    assert sig_off._compute_session_entry_guard(df_g, "COMMODITY").tolist() == [True, True, True]

    s = NostalgiaForInfinityX8_TradFiMMSignals({
        "tradfi_use_ai_gatekeeper": False,
        "tradfi_953_max_ret24": 0.001,
        "mm_tradfi_toggles": {
            "951": False, "952": False, "953": True, "954": False,
            "955": False, "956": False, "957": False,
        },
    })
    d = _make_ohlcv(360, base_price=150.0)
    d = s.populate_indicators(d, {"pair": "NVDA/USDT:USDT"}, dp=None, is_live_mode=False, timeframe="15m")
    idx = d.index[-1]
    d.at[idx, "volume"] = 1000.0
    d.at[idx, "high"] = float(d.at[idx, "close"]) * 1.002
    d.at[idx, "low"] = float(d.at[idx, "open"]) * 0.998
    d.at[idx, "tf_is_weekday"] = 1
    d.at[idx, "tf_is_fri_close"] = 0
    d.at[idx, "tf_is_us_open_drive"] = 0
    d.at[idx, "tf_is_mon_reopen"] = 0
    d.at[idx, "tf_hour_utc"] = 10
    d.at[idx, "mm_empty_ratio_24h"] = 0.0
    d.at[idx, "mm_quote_vol_24h"] = 1_000_000.0
    d.at[idx, "mm_quote_vol_1h"] = 1_000_000.0
    d.at[idx, "mm_vol_surge_3"] = 1.0
    d.at[idx, "mm_atr_pct"] = 0.0025
    d.at[idx, "mm_atr_regime"] = 1.0
    d.at[idx, "mm_ema50_slope_1h"] = -0.002
    d.at[idx, "mm_dist_ema200_1h"] = -0.010
    d.at[idx, "mm_rsi_1h"] = 45.0
    d.at[idx, "mm_vwap_z_4h"] = 1.8
    d.at[idx, "mm_bb_z_20"] = 1.7
    d.at[idx, "mm_mfi_14"] = 50.0
    d.at[idx, "mm_rsi_15m"] = 68.0
    d.at[idx, "mm_upper_wick_ratio"] = 0.45
    d.at[idx, "mm_rvol"] = 2.0
    d.at[idx, "real_cvd_12_norm"] = -0.05
    d.at[idx, "real_taker_buy_ratio"] = 0.40
    d.at[idx, "mm_ret_5m"] = -0.002
    d.at[idx, "mm_ret_24h"] = -0.02
    out = s.populate_entry_trend(d.copy(), {"pair": "NVDA/USDT:USDT"}, is_live_mode=False)
    assert out.at[idx, "enter_tag"] == "953_TF_SQZ_S"
    d2 = d.copy()
    d2.at[idx, "mm_ret_24h"] = 0.01
    out2 = s.populate_entry_trend(d2, {"pair": "NVDA/USDT:USDT"}, is_live_mode=False)
    assert out2.at[idx, "enter_tag"] != "953_TF_SQZ_S"


def test_tradfi_904_bounds_guard():
    sig = NostalgiaForInfinityX8_TradFiMMSignals({"tradfi_use_ai_gatekeeper": False})
    df = _make_ohlcv(360, base_price=150.0)
    df = sig.populate_indicators(
        df, {"pair": "AAPL/USDT:USDT"}, dp=None, is_live_mode=False, timeframe="15m"
    )
    idx = df.index[-1]
    df.at[idx, "volume"] = 1000.0
    df.at[idx, "high"] = float(df.at[idx, "close"]) * 1.002
    df.at[idx, "low"] = float(df.at[idx, "open"]) * 0.998
    df.at[idx, "tf_is_weekday"] = 1
    df.at[idx, "tf_is_fri_close"] = 0
    df.at[idx, "tf_is_us_open_drive"] = 0
    df.at[idx, "tf_in_us_session"] = 1
    df.at[idx, "tf_hour_utc"] = 16
    df.at[idx, "mm_empty_ratio_24h"] = 0.0
    df.at[idx, "mm_quote_vol_24h"] = 1_000_000.0
    df.at[idx, "mm_quote_vol_1h"] = 1_000_000.0
    df.at[idx, "mm_vol_surge_3"] = 1.0
    df.at[idx, "mm_atr_pct"] = 0.0025
    df.at[idx, "mm_atr_regime"] = 1.0
    df.at[idx, "mm_ema50_slope_1h"] = 0.004
    df.at[idx, "mm_dist_ema200_1h"] = 0.020
    df.at[idx, "mm_rsi_1h"] = 60.0
    df.at[idx, "mm_vwap_z_4h"] = -1.0
    df.at[idx, "mm_bb_z_20"] = -1.5
    df.at[idx, "mm_lower_wick_ratio"] = 0.4
    df.at[idx, "mm_rvol"] = 1.5
    df.at[idx, "real_taker_buy_ratio"] = 0.6
    df.at[idx, "mm_ret_5m"] = 0.002
    out = sig.populate_entry_trend(df.copy(), {"pair": "AAPL/USDT:USDT"}, is_live_mode=False)
    assert out.at[idx, "enter_tag"] == "904_TF_NYO_L"

    for field, value in (("mm_rsi_1h", 75.0), ("mm_vwap_z_4h", -2.0), ("mm_ret_5m", 0.006)):
        bad = df.copy()
        bad.at[idx, field] = value
        out_bad = sig.populate_entry_trend(bad, {"pair": "AAPL/USDT:USDT"}, is_live_mode=False)
        assert out_bad.at[idx, "enter_tag"] != "904_TF_NYO_L"
        assert int(out_bad.at[idx, "enter_long"]) == 0
