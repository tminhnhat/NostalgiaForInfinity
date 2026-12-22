# -*- coding: utf-8 -*-
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import numpy as np
import pandas as pd

from NostalgiaForInfinityX8_MMLiquiditySignals import NostalgiaForInfinityX8_MMLiquiditySignals


def _df(overrides=None):
    data = {
        "volume": 1000.0,
        "mm_quote_vol_1h": 1_000_000.0,
        "mm_atr_pct": 0.005,
        "mm_atr_regime": 1.0,
        "mm_rvol": 2.0,
        "top_pos_ls": 2.0,
        "retail_ls": 1.2,
        "top_pos_ls_chg_1h": 0.1,
        "metrics_taker_ls": 1.2,
        "whale_vs_retail_div": 0.8,
        "mm_cmf_20": 0.2,
        "real_cvd_12_norm": 0.0,
        "mm_absorption": 2.0,
        "mm_rsi_1h": 50.0,
        "btc_ret_15m": 0.0,
        "btc_ret_1h": 0.0,
        "btc_rsi_5m": 50.0,
        "mm_dist_ema200_1h": 0.02,
        "mm_ema50_slope_1h": 0.003,
        "mm_vwap_z_4h": -1.2,
        "mm_bb_z_20": -1.0,
        "mm_rsi_15m": 40.0,
        "mm_close_pos_24h": 0.5,
        "mm_lower_wick_ratio": 0.4,
        "mm_upper_wick_ratio": 0.4,
        "real_taker_buy_ratio": 0.6,
        "mm_ret_5m": 0.001,
        "mm_ret_1h": 0.0,
        "funding_rate_z": 0.0,
        "mm_rel_btc_15m": 0.0,
        "mm_rel_btc_1h": 0.0,
        "mm_ret_24h": 0.0,
    }
    if overrides:
        data.update(overrides)
    return pd.DataFrame({k: [v] for k, v in data.items()})


def test_pos_reclaim_long_short_and_default_off():
    df_l = _df()
    c881, c891 = NostalgiaForInfinityX8_MMLiquiditySignals.compute_pos_reclaim_candidates(df_l, {})
    assert not bool(c881.iloc[0])
    assert not bool(c891.iloc[0])

    c881, _ = NostalgiaForInfinityX8_MMLiquiditySignals.compute_pos_reclaim_candidates(df_l, {"881": True})
    assert bool(c881.iloc[0])

    df_l_vwap_fail = _df({"mm_vwap_z_4h": -1.8})
    c881_vfail, _ = NostalgiaForInfinityX8_MMLiquiditySignals.compute_pos_reclaim_candidates(df_l_vwap_fail, {"881": True})
    assert not bool(c881_vfail.iloc[0])

    df_l_fail = _df({"whale_vs_retail_div": -0.1})
    c881_fail, _ = NostalgiaForInfinityX8_MMLiquiditySignals.compute_pos_reclaim_candidates(df_l_fail, {"881": True})
    assert not bool(c881_fail.iloc[0])

    df_l_cpos_fail = _df({"mm_close_pos_24h": 0.1})
    c881_cfail, _ = NostalgiaForInfinityX8_MMLiquiditySignals.compute_pos_reclaim_candidates(df_l_cpos_fail, {"881": True})
    assert not bool(c881_cfail.iloc[0])

    df_l_proxy = _df({
        "top_pos_ls": np.nan,
        "retail_ls": np.nan,
        "top_pos_ls_chg_1h": np.nan,
        "metrics_taker_ls": np.nan,
        "real_cvd_12_norm": 0.06,
        "mm_absorption": 2.0,
        "real_taker_buy_ratio": 0.6,
    })
    c881_proxy, _ = NostalgiaForInfinityX8_MMLiquiditySignals.compute_pos_reclaim_candidates(df_l_proxy, {"881": True})
    assert bool(c881_proxy.iloc[0])

    df_s = _df({
        "btc_ret_15m": 0.005,
        "btc_ret_1h": 0.005,
        "btc_rsi_5m": 60.0,
        "mm_dist_ema200_1h": -0.02,
        "mm_ema50_slope_1h": -0.003,
        "mm_vwap_z_4h": 1.2,
        "mm_bb_z_20": 1.0,
        "mm_rsi_15m": 62.0,
        "mm_quote_vol_1h": 5_000_000.0,
        "real_taker_buy_ratio": 0.4,
        "mm_ret_5m": -0.001,
        "whale_vs_retail_div": -0.8,
        "top_pos_ls_chg_1h": -0.1,
        "metrics_taker_ls": 0.8,
        "mm_cmf_20": -0.03,
    })
    _, c891 = NostalgiaForInfinityX8_MMLiquiditySignals.compute_pos_reclaim_candidates(df_s, {"891": True})
    assert bool(c891.iloc[0])

    df_s_cmf_fail = df_s.copy()
    df_s_cmf_fail.at[0, "mm_cmf_20"] = -0.05
    _, c891_cfail = NostalgiaForInfinityX8_MMLiquiditySignals.compute_pos_reclaim_candidates(df_s_cmf_fail, {"891": True})
    assert not bool(c891_cfail.iloc[0])

    df_s_proxy = _df({
        "btc_ret_15m": 0.005,
        "btc_ret_1h": 0.005,
        "btc_rsi_5m": 60.0,
        "mm_dist_ema200_1h": -0.02,
        "mm_ema50_slope_1h": -0.003,
        "mm_vwap_z_4h": 1.2,
        "mm_bb_z_20": 1.0,
        "mm_rsi_15m": 62.0,
        "mm_quote_vol_1h": 5_000_000.0,
        "real_taker_buy_ratio": 0.4,
        "mm_ret_5m": -0.001,
        "top_pos_ls": np.nan,
        "retail_ls": np.nan,
        "top_pos_ls_chg_1h": np.nan,
        "metrics_taker_ls": np.nan,
        "real_cvd_12_norm": -0.06,
        "mm_absorption": 2.0,
        "mm_cmf_20": -0.03,
    })
    _, c891_proxy = NostalgiaForInfinityX8_MMLiquiditySignals.compute_pos_reclaim_candidates(df_s_proxy, {"891": True})
    assert bool(c891_proxy.iloc[0])


def test_rs_continuation_long_short():
    df_l = _df({
        "mm_rel_btc_15m": 0.01,
        "mm_rel_btc_1h": 0.02,
        "mm_ret_24h": 0.05,
        "mm_vwap_z_4h": 0.2,
        "mm_rsi_15m": 50.0,
        "mm_ret_5m": 0.002,
        "real_taker_buy_ratio": 0.62,
        "btc_ret_1h": 0.0,
        "btc_rsi_5m": 50.0,
        "real_cvd_12_norm": 0.15,
        "mm_cmf_20": 0.15,
        "mm_close_pos_24h": 0.7,
        "mm_absorption": 2.0,
        "whale_vs_retail_div": 0.0,
        "top_pos_ls_chg_1h": 0.02,
        "metrics_taker_ls": 1.6,
    })
    c882, c892 = NostalgiaForInfinityX8_MMLiquiditySignals.compute_rs_continuation_candidates(df_l, {"882": True})
    assert bool(c882.iloc[0])
    assert not bool(c892.iloc[0])

    df_l_bad_flow = df_l.copy()
    df_l_bad_flow["real_cvd_12_norm"] = 0.05
    c882_bad, _ = NostalgiaForInfinityX8_MMLiquiditySignals.compute_rs_continuation_candidates(df_l_bad_flow, {"882": True})
    assert not bool(c882_bad.iloc[0])

    c882_off, _ = NostalgiaForInfinityX8_MMLiquiditySignals.compute_rs_continuation_candidates(df_l, {})
    assert not bool(c882_off.iloc[0])

    df_s = _df({
        "mm_rel_btc_15m": -0.01,
        "mm_rel_btc_1h": -0.02,
        "mm_ret_24h": 0.0,
        "mm_dist_ema200_1h": -0.02,
        "mm_ema50_slope_1h": -0.003,
        "mm_vwap_z_4h": 0.0,
        "mm_rsi_15m": 50.0,
        "mm_ret_5m": -0.010,
        "mm_ret_1h": -0.010,
        "real_taker_buy_ratio": 0.4,
        "btc_ret_1h": 0.0,
        "btc_ret_15m": -0.001,
        "btc_rsi_5m": 50.0,
        "mm_cmf_20": -0.1,
        "real_cvd_12_norm": -0.05,
    })
    _, c892 = NostalgiaForInfinityX8_MMLiquiditySignals.compute_rs_continuation_candidates(df_s, {"892": True})
    assert bool(c892.iloc[0])

    df_s_bad_btc = df_s.copy()
    df_s_bad_btc["btc_ret_15m"] = 0.0
    _, c892_bad = NostalgiaForInfinityX8_MMLiquiditySignals.compute_rs_continuation_candidates(df_s_bad_btc, {"892": True})
    assert not bool(c892_bad.iloc[0])


def test_entrylogic_exit_branch():
    now = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
    trade = SimpleNamespace(
        enter_tag="881_MM_POS_L",
        leverage=6.0,
        open_rate=100.0,
        max_rate=100.5,
        min_rate=99.0,
        is_short=False,
        open_date_utc=now - timedelta(hours=1),
    )
    reason = NostalgiaForInfinityX8_MMLiquiditySignals.check_mm_exit(
        "BTC/USDT:USDT", trade, now, 96.0, -0.21, dp=None
    )
    assert reason is not None and "exit_mm_entrylogic_hard_sl" in reason

    trade_ts = SimpleNamespace(
        enter_tag="891_MM_POS_S",
        leverage=6.0,
        open_rate=100.0,
        max_rate=100.5,
        min_rate=99.5,
        is_short=True,
        open_date_utc=now - timedelta(hours=19),
    )
    reason_ts = NostalgiaForInfinityX8_MMLiquiditySignals.check_mm_exit(
        "ETH/USDT:USDT", trade_ts, now, 100.1, -0.06, dp=None
    )
    assert reason_ts is not None and "exit_mm_entrylogic_timestop_18h" in reason_ts


def test_entrylogic_tag_lists_and_toggles():
    sig = NostalgiaForInfinityX8_MMLiquiditySignals({})
    assert sig.tag_toggles.get("881") is True
    assert sig.tag_toggles.get("882") is True
    assert sig.tag_toggles.get("891") is True
    assert sig.tag_toggles.get("892") is True
    assert "881_MM_POS_L" in sig.mm_long_tags
    assert "882_MM_RS_L" in sig.mm_long_tags
    assert "891_MM_POS_S" in sig.mm_short_tags
    assert "892_MM_RS_S" in sig.mm_short_tags
