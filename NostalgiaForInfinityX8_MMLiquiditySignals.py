# -*- coding: utf-8 -*-
"""
NostalgiaForInfinityX8_MMLiquiditySignals (Production v5.0)
Market Maker / Order Flow / Synthetic Liquidation Heatmap + LightGBM AI v2 (500-pair models).

Proven on 500-pair independent 5m backtest (6.0x leverage, Exit v1):
  - Full 12M: 339 trades | WR 95.58% | Avg +5.35% | Closed MaxDD 6.97% | PF 4.40
  - Pure OOS:  61 trades | WR 96.72% | Avg +4.81% | Closed MaxDD 3.61% | PF 5.26

Tags:
  Long  (ATR <= 0.008 & Long AI v2 >= 0.83 & 60m cooldown max 2 Longs/60m):
    - 801_MM_AI: 24h Low Liquidity Sweep + Lower Wick Absorption + RVOL
    - 802_MM_AI: Real CVD Divergence + Absorption + Deep VWAP -2.5sigma + MFI < 35
    - 803_MM_AI: 20x Liquidation Cascade + Taker Buy Reclaim + OI Flush <= -2%
  Short (ATR <= 0.009-0.010 & <1h EMA200 & Short AI v2 >= 0.82):
    - 851_MM_AI: 24h High Liquidity Sweep + Upper Wick Rejection + RVOL
    - 852_MM_AI: Real CVD Bearish Divergence + Absorption + VWAP +2.5sigma
    - 853_MM_AI: 20x Short Squeeze Exhaustion + Taker Sell Flip
"""
from __future__ import annotations

import logging
import pickle
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

import numpy as np
import pandas as pd
from pandas import DataFrame
import talib.abstract as ta

from BinanceMMDataProvider import BinanceMMDataProvider

log = logging.getLogger(__name__)


class NostalgiaForInfinityX8_MMLiquiditySignals:
    def __init__(self, config: Optional[dict] = None) -> None:
        self.config = config or {}
        nfi_params = self.config.get("nfi_parameters", {}) if isinstance(self.config, dict) else {}

        self.enable_mm_long: bool = bool(
            self.config.get("mm_enable_long", nfi_params.get("mm_enable_long", True))
        )
        self.enable_mm_short: bool = bool(
            self.config.get("mm_enable_short", nfi_params.get("mm_enable_short", True))
        )
        self.ai_long_threshold: float = float(
            self.config.get("mm_ai_long_threshold", nfi_params.get("mm_ai_long_threshold", 0.83))
        )
        self.ai_short_threshold: float = float(
            self.config.get("mm_ai_short_threshold", nfi_params.get("mm_ai_short_threshold", 0.82))
        )
        self.ai_v4_long_threshold: float = float(
            self.config.get("mm_ai_v4_long_threshold", nfi_params.get("mm_ai_v4_long_threshold", 0.79))
        )
        self.ai_v4_short_threshold: float = float(
            self.config.get("mm_ai_v4_short_threshold", nfi_params.get("mm_ai_v4_short_threshold", 0.78))
        )

        self.tag_toggles: Dict[str, bool] = {
            # v13.7 Core proven tags (AI v2)
            "801": True,   # Enabled: optimized guards + calibrated exit (+1.75 USDT 365d)
            "802": True,   # Enabled: calibrated exit (+28.52 USDT 365d)
            "803": True,   # Enabled: optimized guards + exit (+2.99 USDT 365d)
            # Smart Money v4 tags (independent AI Gatekeeper v4)
            "811": True,
            "812": False,  # Disabled: -30.98 USDT even with redesigned entry logic (57.1% WR)
            "813": True,   # Enabled: tighter entry + BTC 4h guard (+1.29 USDT 365d)
            "814": True,
            # v13.7 Core short tags (AI v2 - untouched)
            "851": False,  # Disabled: only 1 trade (+0.85 USDT) after overlap with 852
            "852": True,
            "853": True,
            # Smart Money Short v4 tags (independent AI Gatekeeper v4)
            "861": False,  # Disabled: lowest WR (71.8%) and near-zero EV (+8.7$ in 365d baseline)
            "862": False,  # Disabled: negative EV (-0.59$ in v2, 66.7% WR)
            "863": True,
            "864": False,  # Disabled: near-zero EV (+0.52$ in v2, 66.7% WR)
            # Trend/Breakout/Trap Alpha tags (v15.0)
            "821": False,  # Disabled: -470.5$ in 365d A/B (5m noise hits -22% SL & starves 173/64)
            "822": False,  # Disabled
            "871": False,  # Disabled: -462.3$ in 365d A/B (5m bull-trap noise at 6x)
            "872": False,  # Disabled: best A/B still -2.37 USDT after guards/exit tuning
            "881": True,
            "882": True,
            "891": True,
            "892": True,
        }
        overrides = self.config.get("mm_liquidity_toggles", nfi_params.get("mm_liquidity_toggles", {}))
        if isinstance(overrides, dict):
            for k, v in overrides.items():
                if str(k) in self.tag_toggles:
                    self.tag_toggles[str(k)] = bool(v)

        self.mm_long_tags: List[str] = [
            "801_MM_AI", "802_MM_AI", "803_MM_AI",
            "811_MM_SFP_L", "812_MM_SQZ_L", "813_MM_ABS_L", "814_MM_FLS_L",
            "821_MM_TREND_PB_L", "822_MM_SQUEEZE_BO_L",
            "881_MM_POS_L", "882_MM_RS_L",
        ]
        self.mm_short_tags: List[str] = [
            "851_MM_AI", "852_MM_AI", "853_MM_AI",
            "861_MM_SFP_S", "862_MM_SQZ_S", "863_MM_DST_S", "864_MM_CAS_S",
            "871_MM_FAILED_BO_S", "872_MM_BLOWOFF_S",
            "891_MM_POS_S", "892_MM_RS_S",
        ]
        self.all_mm_tags: List[str] = self.mm_long_tags + self.mm_short_tags

        self.data_provider = BinanceMMDataProvider()
        # Engine 1: Exact v13.7 AI v2 models (untouched)
        self.long_ai = self._load_model("user_data/models/mm_long_gatekeeper_v2_500p.pkl")
        self.short_ai = self._load_model("user_data/models/mm_short_gatekeeper_v2_500p.pkl")
        # Engine 2: Dedicated AI v8_500p / v6 / v4 models for 8 Smart Money tags (811-814, 861-864)
        self.long_ai_v4 = (
            self._load_model("user_data/models/mm_long_gatekeeper_v8_500p_sm.pkl")
            or self._load_model("user_data/models/mm_long_gatekeeper_v6_sm.pkl")
            or self._load_model("user_data/models/mm_long_gatekeeper_v4_sm.pkl")
        )
        self.short_ai_v4 = (
            self._load_model("user_data/models/mm_short_gatekeeper_v8_500p_sm.pkl")
            or self._load_model("user_data/models/mm_short_gatekeeper_v6_sm.pkl")
            or self._load_model("user_data/models/mm_short_gatekeeper_v4_sm.pkl")
        )

        # Anti-correlation cooldown trackers
        self._recent_long_entry_ts: List[float] = []
        self._recent_sm_long_ts: Optional[float] = None
        self._recent_sm_short_ts: Optional[float] = None
        self._recent_sm_tag_ts: Dict[str, float] = {}

    def allow_sm_entry(self, tag_str: Optional[str], current_time: datetime, cooldown_sec: float = 0.0) -> bool:
        """Global anti-correlation lock: per-tag cooldown for guarded SM tags, side-level otherwise."""
        raw = str(tag_str or "")
        guarded = ("813_MM_ABS_L", "864_MM_CAS_S", "814_MM_FLS_L", "862_MM_SQZ_S")
        matched = next((t for t in guarded if t in raw), None)
        if matched is not None:
            cur_ts = current_time.timestamp()
            prev_ts = self._recent_sm_tag_ts.get(matched)
            if prev_ts is not None and 0.0 <= (cur_ts - prev_ts) < cooldown_sec:
                return False
            self._recent_sm_tag_ts[matched] = cur_ts
            return True
        is_sm_long = any(t in raw for t in ("811_MM_", "812_MM_", "813_MM_", "814_MM_"))
        is_sm_short = any(t in raw for t in ("861_MM_", "862_MM_", "863_MM_", "864_MM_"))
        if not (is_sm_long or is_sm_short):
            return True
        cur_ts = current_time.timestamp()
        if is_sm_long:
            if self._recent_sm_long_ts is not None and 0.0 <= (cur_ts - self._recent_sm_long_ts) < cooldown_sec:
                return False
            self._recent_sm_long_ts = cur_ts
            return True
        if self._recent_sm_short_ts is not None and 0.0 <= (cur_ts - self._recent_sm_short_ts) < cooldown_sec:
            return False
        self._recent_sm_short_ts = cur_ts
        return True

    @staticmethod
    def _load_model(path_str: str) -> Optional[dict]:
        for base in [Path("."), Path("/freqtrade"), Path("/content/NostalgiaForInfinity")]:
            p = base / path_str
            if p.exists():
                try:
                    with open(p, "rb") as f:
                        obj = pickle.load(f)
                    log.info("Loaded MM AI v2 model from %s (OOS AUC=%.4f)", p, float(obj.get("auc_oos", 0.0)))
                    return obj
                except Exception as e:
                    log.warning("Failed loading MM AI model %s: %s", p, e)
        log.warning("MM AI v2 model not found at %s; MM signals will not fire.", path_str)
        return None

    @staticmethod
    def is_mm_tag(tag_str: Optional[str]) -> bool:
        raw = str(tag_str or "")
        return ("_MM_AI" in raw) or ("_MM_" in raw)

    def allow_mm_long_entry(self, current_time: datetime, max_per_hour: int = 2) -> bool:
        ts = current_time.timestamp()
        cutoff = ts - 3600.0
        self._recent_long_entry_ts = [t for t in self._recent_long_entry_ts if t > cutoff]
        if len(self._recent_long_entry_ts) >= max_per_hour:
            return False
        self._recent_long_entry_ts.append(ts)
        return True

    def populate_indicators(
        self,
        dataframe: DataFrame,
        metadata: dict,
        dp=None,
        is_live_mode: bool = False,
    ) -> DataFrame:
        df = dataframe
        eps = 1e-10
        pair = metadata.get("pair", "")

        # 1. Merge offline enriched Binance Vision features in backtest mode
        if not is_live_mode and pair:
            df = self.data_provider.merge_offline_enriched(df, pair)

        # 2. Core 5m Geometry & Volatility
        candle_range = (df["high"] - df["low"]).clip(lower=eps)
        body = (df["close"] - df["open"]).abs()
        lower_wick = np.minimum(df["open"], df["close"]) - df["low"]
        upper_wick = df["high"] - np.maximum(df["open"], df["close"])

        df["mm_lower_wick_ratio"] = (lower_wick / candle_range).clip(0.0, 1.0).astype(np.float32)
        df["mm_upper_wick_ratio"] = (upper_wick / candle_range).clip(0.0, 1.0).astype(np.float32)
        df["mm_body_pct"] = (body / df["close"].clip(lower=eps)).astype(np.float32)

        atr_14 = ta.ATR(df, timeperiod=14)
        df["mm_atr_pct"] = (atr_14 / df["close"].clip(lower=eps)).clip(lower=1e-5).astype(np.float32)
        df["mm_range_atr"] = (candle_range / atr_14.clip(lower=eps)).astype(np.float32)
        df["mm_rsi_5m"] = ta.RSI(df, timeperiod=14).astype(np.float32)

        # 3. Order Flow (Real Binance Taker Buy Quote Volume if available, else OHLCV proxy fallback)
        if "quote_volume" in df.columns and df["quote_volume"].notna().sum() > 20:
            qvol = df["quote_volume"].fillna(df["volume"] * df["close"]).clip(lower=eps)
        else:
            qvol = (df["volume"] * df["close"]).clip(lower=eps)

        buy_ratio_proxy = ((df["close"] - df["low"]) / candle_range).clip(0.0, 1.0)
        if "taker_buy_quote_volume" in df.columns and df["taker_buy_quote_volume"].notna().sum() > 20:
            tb_qvol = df["taker_buy_quote_volume"].fillna(qvol * buy_ratio_proxy).clip(lower=0.0)
            df["real_taker_buy_ratio"] = (tb_qvol / qvol).clip(0.0, 1.0).astype(np.float32)
        else:
            tb_qvol = qvol * buy_ratio_proxy
            df["real_taker_buy_ratio"] = buy_ratio_proxy.astype(np.float32)

        real_delta = 2.0 * tb_qvol - qvol
        qvol_ma_48 = qvol.rolling(48, min_periods=10).mean().clip(lower=eps)
        df["mm_rvol"] = (qvol / qvol_ma_48).astype(np.float32)
        df["real_taker_delta_norm"] = (real_delta / qvol_ma_48).astype(np.float32)

        real_cvd_12 = real_delta.rolling(12, min_periods=1).sum()
        real_cvd_48 = real_delta.rolling(48, min_periods=1).sum()
        df["real_cvd_12_norm"] = (real_cvd_12 / (qvol_ma_48 * 12.0)).astype(np.float32)
        df["real_cvd_48_norm"] = (real_cvd_48 / (qvol_ma_48 * 48.0)).astype(np.float32)
        prev_cvd_low = real_cvd_48.rolling(48, min_periods=12).min().shift(3)
        prev_cvd_high = real_cvd_48.rolling(48, min_periods=12).max().shift(3)
        df["real_cvd_div_long"] = ((real_cvd_48 - prev_cvd_low) / (qvol_ma_48 * 48.0)).astype(np.float32)
        df["real_cvd_div_short"] = ((prev_cvd_high - real_cvd_48) / (qvol_ma_48 * 48.0)).astype(np.float32)

        if "count" in df.columns and df["count"].notna().sum() > 20:
            avg_trade_sz = qvol / df["count"].fillna(1.0).clip(lower=1.0)
            df["whale_trade_size_ratio"] = (avg_trade_sz / avg_trade_sz.rolling(48, min_periods=10).mean().clip(lower=eps)).astype(np.float32)
        else:
            df["whale_trade_size_ratio"] = np.float32(1.0)

        qvol_1h = qvol.rolling(12, min_periods=1).sum()
        df["mm_quote_vol_1h"] = qvol_1h.astype(np.float32)
        df["mm_log_qvol_1h"] = np.log1p(qvol_1h.clip(lower=0.0)).astype(np.float32)
        df["mm_absorption"] = (df["mm_rvol"] / np.maximum(df["mm_body_pct"] / df["mm_atr_pct"], 0.25)).astype(np.float32)

        df["mm_mfi_14"] = ta.MFI(df, timeperiod=14).astype(np.float32)
        mfm = ((df["close"] - df["low"]) - (df["high"] - df["close"])) / candle_range
        df["mm_cmf_20"] = (
            (mfm * df["volume"]).rolling(20, min_periods=5).sum()
            / df["volume"].rolling(20, min_periods=5).sum().clip(lower=eps)
        ).astype(np.float32)

        # 4. Synthetic Liquidation Heatmap (VWAP Z-scores + 24h Swing Pools)
        typical = (df["high"] + df["low"] + df["close"]) / 3.0
        pv = typical * df["volume"]
        vwap_4h = pv.rolling(48, min_periods=12).sum() / df["volume"].rolling(48, min_periods=12).sum().clip(lower=eps)
        vwap_24h = pv.rolling(288, min_periods=24).sum() / df["volume"].rolling(288, min_periods=24).sum().clip(lower=eps)
        df["mm_vwap_4h"] = vwap_4h.astype(np.float32)
        std_4h = (df["close"] - vwap_4h).rolling(48, min_periods=12).std().clip(lower=eps)
        std_24h = (df["close"] - vwap_24h).rolling(288, min_periods=24).std().clip(lower=eps)
        df["mm_vwap_z_4h"] = ((df["close"] - vwap_4h) / std_4h).astype(np.float32)
        df["mm_vwap_z_24h"] = ((df["close"] - vwap_24h) / std_24h).astype(np.float32)
        df["mm_dist_vwap_24h"] = ((df["close"] - vwap_24h) / vwap_24h.clip(lower=eps)).astype(np.float32)

        sw_low_24h = df["low"].rolling(288, min_periods=48).min().shift(1)
        sw_high_24h = df["high"].rolling(288, min_periods=48).max().shift(1)
        df["mm_dist_swing_low_24h"] = ((df["close"] - sw_low_24h) / df["close"].clip(lower=eps)).astype(np.float32)
        df["mm_dist_swing_high_24h"] = ((sw_high_24h - df["close"]) / df["close"].clip(lower=eps)).astype(np.float32)
        df["mm_prev_sw_low_12h"] = df["low"].rolling(144, min_periods=24).min().shift(1).astype(np.float32)
        df["mm_prev_sw_high_12h"] = df["high"].rolling(144, min_periods=24).max().shift(1).astype(np.float32)
        df["mm_close_pos_24h"] = ((df["close"] - sw_low_24h) / (sw_high_24h - sw_low_24h).clip(lower=eps)).clip(0.0, 1.0).astype(np.float32)

        # 4b. Multi-Horizon Returns, Volatility Regime & Bollinger Features (for AI v6)
        df["mm_ret_5m"] = df["close"].pct_change(1).fillna(0.0).astype(np.float32)
        df["mm_ret_15m"] = df["close"].pct_change(3).fillna(0.0).astype(np.float32)
        df["mm_ret_1h"] = df["close"].pct_change(12).fillna(0.0).astype(np.float32)
        df["mm_ret_4h"] = df["close"].pct_change(48).fillna(0.0).astype(np.float32)
        df["mm_ret_24h"] = df["close"].pct_change(288).fillna(0.0).astype(np.float32)
        df["mm_vol_surge_3"] = (qvol.rolling(3, min_periods=1).mean() / qvol_ma_48).astype(np.float32)
        atr_ma_288 = atr_14.rolling(288, min_periods=24).mean().clip(lower=eps)
        df["mm_atr_regime"] = (atr_14 / atr_ma_288).astype(np.float32)
        bb_mid = df["close"].rolling(20, min_periods=10).mean()
        bb_std = df["close"].rolling(20, min_periods=10).std().clip(lower=eps)
        df["mm_bb_z_20"] = ((df["close"] - bb_mid) / bb_std).astype(np.float32)
        df["mm_bb_width_20"] = ((4.0 * bb_std) / bb_mid.clip(lower=eps)).astype(np.float32)

        # 5. Causal 15m & 1h Resampled Features (self-contained, zero extra informative dependency)
        orig_dt = pd.to_datetime(df["date"], utc=True).astype("datetime64[ns, UTC]")
        d_idx = pd.DataFrame({"close": df["close"].to_numpy()}, index=orig_dt)
        df15 = d_idx["close"].resample("15min").last().dropna().to_frame("close")
        df15["mm_rsi_15m"] = ta.RSI(df15, timeperiod=14).shift(1)
        df15 = df15[["mm_rsi_15m"]].reset_index().rename(columns={"date": "_dt"})
        df15["_dt"] = pd.to_datetime(df15["_dt"], utc=True).astype("datetime64[ns, UTC]")

        df1h = d_idx["close"].resample("1h").last().dropna().to_frame("close")
        df1h["mm_rsi_1h"] = ta.RSI(df1h, timeperiod=14).shift(1)
        e50 = ta.EMA(df1h, timeperiod=50)
        e200 = ta.EMA(df1h, timeperiod=200)
        df1h["mm_ema200_1h"] = e200.shift(1)
        df1h["mm_ema50_slope_1h"] = ((e50 - e50.shift(4)) / e50.shift(4).clip(lower=eps)).shift(1)
        df1h = df1h[["mm_rsi_1h", "mm_ema200_1h", "mm_ema50_slope_1h"]].reset_index().rename(columns={"date": "_dt"})
        df1h["_dt"] = pd.to_datetime(df1h["_dt"], utc=True).astype("datetime64[ns, UTC]")

        tmp = pd.DataFrame({"_dt": orig_dt})
        m15 = pd.merge_asof(tmp, df15, on="_dt", direction="backward")
        m1h = pd.merge_asof(tmp, df1h, on="_dt", direction="backward")
        df["mm_rsi_15m"] = m15["mm_rsi_15m"].fillna(50.0).to_numpy(dtype=np.float32)
        df["mm_rsi_1h"] = m1h["mm_rsi_1h"].fillna(50.0).to_numpy(dtype=np.float32)
        e200_arr = m1h["mm_ema200_1h"].to_numpy(dtype=np.float64)
        df["mm_dist_ema200_1h"] = ((df["close"].to_numpy(dtype=np.float64) - e200_arr) / np.maximum(e200_arr, eps)).astype(np.float32)
        df["mm_ema50_slope_1h"] = m1h["mm_ema50_slope_1h"].fillna(0.0).to_numpy(dtype=np.float32)

        # 6. BTC Macro Context (5m)
        if dp is not None:
            btc_pair = "BTC/USDT:USDT" if ":USDT" in pair else "BTC/USDT"
            btc_5m = dp.get_pair_dataframe(pair=btc_pair, timeframe="5m")
            if btc_5m is not None and len(btc_5m) > 30:
                bdf = pd.DataFrame({"_dt": pd.to_datetime(btc_5m["date"], utc=True).astype("datetime64[ns, UTC]")})
                bdf["btc_ret_1h"] = btc_5m["close"].pct_change(12).shift(1).to_numpy()
                bdf["btc_ret_4h"] = btc_5m["close"].pct_change(48).shift(1).to_numpy()
                bdf["btc_ret_24h"] = btc_5m["close"].pct_change(288).shift(1).to_numpy()
                bdf["btc_ret_15m"] = btc_5m["close"].pct_change(3).shift(1).to_numpy()
                bdf["btc_rsi_5m"] = ta.RSI(btc_5m, timeperiod=14).shift(1).to_numpy()
                mb = pd.merge_asof(tmp, bdf.sort_values("_dt"), on="_dt", direction="backward")
                df["btc_ret_1h"] = mb["btc_ret_1h"].fillna(0.0).to_numpy(dtype=np.float32)
                df["btc_ret_4h"] = mb["btc_ret_4h"].fillna(0.0).to_numpy(dtype=np.float32)
                df["btc_ret_24h"] = mb["btc_ret_24h"].fillna(0.0).to_numpy(dtype=np.float32)
                df["btc_ret_15m"] = mb["btc_ret_15m"].fillna(0.0).to_numpy(dtype=np.float32)
                df["btc_rsi_5m"] = mb["btc_rsi_5m"].fillna(50.0).to_numpy(dtype=np.float32)

        for col, default_val in [
            ("btc_ret_1h", 0.0),
            ("btc_ret_4h", 0.0),
            ("btc_ret_24h", 0.0),
            ("btc_ret_15m", 0.0),
            ("btc_rsi_5m", 50.0),
            ("funding_rate", 0.0),
            ("funding_rate_z", 0.0),
            ("funding_interval_h", 8.0),
            ("log_oi_usdt", np.nan),
            ("oi_chg_15m", np.nan),
            ("oi_chg_1h", np.nan),
            ("oi_chg_4h", np.nan),
            ("oi_to_vol_ratio", np.nan),
            ("top_pos_ls", np.nan),
            ("top_acc_ls", np.nan),
            ("retail_ls", np.nan),
            ("whale_vs_retail_div", np.nan),
            ("top_pos_ls_chg_1h", np.nan),
            ("metrics_taker_ls", np.nan),
        ]:
            if col not in df.columns:
                df[col] = np.float32(default_val)

        df["mm_rel_btc_1h"] = (df["mm_ret_1h"] - df["btc_ret_1h"]).astype(np.float32)
        df["mm_rel_btc_15m"] = (df["mm_ret_15m"] - df["btc_ret_15m"]).astype(np.float32)

        return df

    @staticmethod
    def compute_sm8_long_candidates(df: DataFrame, toggles: Optional[Dict[str, bool]] = None) -> tuple:
        """Compute relaxed + proxy-capable Smart Money Long candidate masks (811-814)."""
        toggles = toggles or {}
        has_liq = (df["volume"] > 0) & (df["mm_quote_vol_1h"] >= 150_000.0)
        has_funding = (df["funding_rate"] != 0.0) | (df["funding_rate_z"] != 0.0)
        has_whale = df["whale_trade_size_ratio"] != 1.0

        sm_l_pre = (
            has_liq
            & (df["mm_atr_pct"] >= 0.0025)
            & (df["mm_atr_pct"] <= 0.012)
            & (df["btc_ret_1h"] >= -0.017)
            & (df["btc_ret_15m"] >= -0.009)
            & (df["mm_rsi_1h"] >= 18.0)
        )
        c811 = (
            sm_l_pre
            & toggles.get("811", True)
            & (df["btc_ret_24h"] >= -0.030)
            & (df["mm_dist_swing_low_24h"] >= -0.012)
            & (df["mm_dist_swing_low_24h"] <= 0.020)
            & (df["mm_lower_wick_ratio"] >= 0.30)
            & (df["mm_rvol"] >= 1.5)
            & (df["mm_vwap_z_24h"] <= -1.4)
        )
        sqz_fund_ok = (df["funding_rate_z"] <= -1.0) | (df["funding_rate"] <= -0.00015)
        sqz_proxy_ok = (~has_funding) & (df["mm_vwap_z_24h"] <= -0.8) & (df["real_cvd_12_norm"] >= 0.04)
        c812 = (
            sm_l_pre
            & toggles.get("812", True)
            & (sqz_fund_ok | sqz_proxy_ok)
            & (df["real_taker_buy_ratio"] >= 0.54)
            & (df["mm_rvol"] >= 1.5)
            & (df["mm_atr_pct"] >= 0.004)
            & (df["mm_vwap_z_24h"] <= -1.5)
            & (df["mm_vwap_z_4h"] <= -0.8)
            & (df["mm_rsi_15m"] <= 44.0)
            & (df["mm_absorption"] >= 2.0)
            & (df["mm_lower_wick_ratio"] >= 0.25)
            & (df["btc_ret_1h"] >= -0.006)
        )
        whale_ok_l = (df["whale_trade_size_ratio"] >= 1.13) | ((~has_whale) & (df["mm_absorption"] >= 1.7))
        c813 = (
            sm_l_pre
            & toggles.get("813", True)
            & (df["btc_ret_4h"] >= -0.014)
            & (df["btc_ret_24h"] >= -0.050)
            & (df["mm_vwap_z_24h"] <= -1.35)
            & (df["mm_vwap_z_24h"] >= -5.50)
            & (df["mm_rsi_15m"] <= 45.0)
            & (df["mm_rvol"] >= 1.80)
            & (df["mm_absorption"] >= 3.50)
            & whale_ok_l
            & (df["real_cvd_div_long"] > 0.012)
            & (df["real_taker_buy_ratio"] >= 0.46)
        )
        c814 = (
            sm_l_pre
            & toggles.get("814", True)
            & (df["btc_ret_24h"] >= -0.0425)
            & ((df["oi_chg_1h"] <= -0.020) | (df["oi_chg_15m"] <= -0.012) | df["oi_chg_1h"].isna())
            & (df["mm_vwap_z_24h"] <= -1.5)
            & (df["mm_vwap_z_24h"] >= -5.50)
            & (df["mm_vwap_z_4h"] >= -4.00)
            & (df["mm_vwap_z_4h"] <= -2.30)
            & (df["mm_dist_ema200_1h"] <= -0.090)
            & (df["mm_ema50_slope_1h"] >= -0.010)
            & (df["mm_rsi_15m"] <= 38.0)
            & (df["real_taker_buy_ratio"] >= 0.48)
            & (df["mm_lower_wick_ratio"] >= 0.35)
            & (df["mm_absorption"] >= 6.00)
            & (df["mm_rvol"] >= 1.5)
            & (df["mm_rvol"] <= 3.12)
        )
        return c811, c812, c813, c814

    @staticmethod
    def compute_sm8_short_candidates(df: DataFrame, toggles: Optional[Dict[str, bool]] = None) -> tuple:
        """Compute relaxed + proxy-capable Smart Money Short candidate masks (861-864)."""
        toggles = toggles or {}
        has_liq = (df["volume"] > 0) & (df["mm_quote_vol_1h"] >= 150_000.0)
        has_funding = (df["funding_rate"] != 0.0) | (df["funding_rate_z"] != 0.0)
        has_whale = df["whale_trade_size_ratio"] != 1.0

        sm_s_pre = (
            has_liq
            & (df["mm_atr_pct"] >= 0.0025)
            & (df["mm_atr_pct"] <= 0.012)
            & (df["btc_ret_1h"] <= 0.025)
            & (df["btc_ret_15m"] <= 0.012)
            & (df["mm_rsi_1h"] <= 78.0)
        )
        c861 = (
            sm_s_pre
            & toggles.get("861", True)
            & (df["mm_dist_swing_high_24h"] >= -0.012)
            & (df["mm_dist_swing_high_24h"] <= 0.020)
            & (df["mm_upper_wick_ratio"] >= 0.30)
            & (df["mm_rvol"] >= 1.5)
            & (df["mm_vwap_z_24h"] >= 1.6)
            & (df["btc_ret_24h"] <= -0.010)
            & (df["btc_ret_1h"] <= 0.008)
            & (df["mm_dist_ema200_1h"] <= -0.04)
        )
        sqz_fund_s_ok = (df["funding_rate_z"] >= 1.0) | (df["funding_rate"] >= 0.00020)
        sqz_proxy_s_ok = (~has_funding) & (df["mm_vwap_z_24h"] >= 1.7) & (df["real_cvd_12_norm"] <= -0.04)
        c862 = (
            sm_s_pre
            & toggles.get("862", True)
            & (sqz_fund_s_ok | sqz_proxy_s_ok)
            & (df["mm_vwap_z_24h"] >= 1.6)
            & (df["mm_vwap_z_24h"] <= 2.25)
            & (df["mm_rsi_15m"] >= 70.0)
            & (df["real_taker_buy_ratio"] <= 0.44)
            & (df["mm_rvol"] >= 1.5)
            & (df["btc_ret_24h"] <= -0.005)
            & (df["mm_dist_ema200_1h"] <= -0.03)
        )
        whale_ok_s = (df["whale_trade_size_ratio"] >= 1.15) | ((~has_whale) & (df["mm_absorption"] >= 1.8))
        c863 = (
            sm_s_pre
            & toggles.get("863", True)
            & (df["mm_vwap_z_24h"] >= 1.6)
            & (df["mm_rvol"] >= 1.5)
            & (df["mm_absorption"] >= 1.7)
            & whale_ok_s
            & (df["real_cvd_div_short"] > 0.020)
            & (df["mm_dist_ema200_1h"] <= -0.03)
            & (df["real_taker_buy_ratio"] <= 0.46)
        )
        c864 = (
            sm_s_pre
            & toggles.get("864", True)
            & (df["mm_vwap_z_4h"] >= -1.00)
            & (df["mm_vwap_z_4h"] <= 0.20)
            & (df["real_taker_buy_ratio"] <= 0.43)
            & (df["real_taker_delta_norm"] <= -0.22)
            & (df["mm_rvol"] >= 1.35)
            & (df["mm_rvol"] <= 2.50)
            & (df["btc_ret_15m"] <= -0.001)
            & (df["btc_ret_1h"] <= -0.008)
            & (df["btc_ret_24h"] <= -0.015)
            & (df["btc_ret_24h"] >= -0.070)
            & (df["mm_dist_ema200_1h"] <= -0.01)
            & (df["mm_rsi_15m"] >= 28.0)
            & (df["mm_rsi_1h"] >= 30.0)
            & (df["mm_rsi_1h"] <= 50.0)
        )
        return c861, c862, c863, c864

    @staticmethod
    def compute_pos_reclaim_candidates(df: DataFrame, toggles: Optional[Dict[str, bool]] = None) -> tuple:
        toggles = toggles or {}
        has_liq = (df["volume"] > 0) & (df["mm_quote_vol_1h"] >= 400_000.0)
        base = (
            has_liq
            & (df["mm_atr_pct"] >= 0.0025)
            & (df["mm_atr_pct"] <= 0.012)
            & (df["mm_atr_regime"] <= 2.0)
            & (df["mm_rvol"] >= 1.25)
        )
        has_pos = (
            df["top_pos_ls"].notna()
            & df["retail_ls"].notna()
            & df["top_pos_ls_chg_1h"].notna()
            & df["metrics_taker_ls"].notna()
        )
        c881 = (
            base
            & toggles.get("881", False)
            & (df["btc_ret_15m"] >= -0.009)
            & (df["btc_ret_1h"] >= -0.015)
            & (df["btc_rsi_5m"] >= 30.0)
            & (df["mm_dist_ema200_1h"] >= 0.005)
            & (df["mm_ema50_slope_1h"] >= 0.0015)
            & (df["mm_vwap_z_4h"] >= -1.6)
            & (df["mm_vwap_z_4h"] <= -0.7)
            & (df["mm_bb_z_20"] <= -0.8)
            & (df["mm_rsi_15m"] <= 45.0)
            & (df["mm_close_pos_24h"] >= 0.225)
            & (df["mm_lower_wick_ratio"] >= 0.28)
            & (df["real_taker_buy_ratio"] >= 0.54)
            & (df["mm_ret_5m"] > 0.0)
            & (
                (
                    has_pos
                    & (df["whale_vs_retail_div"] >= 0.04)
                    & (df["top_pos_ls_chg_1h"] >= 0.015)
                    & (df["metrics_taker_ls"] >= 0.98)
                    & (df["mm_cmf_20"] >= 0.03)
                )
                | (
                    (df["real_cvd_12_norm"] >= 0.04)
                    & (df["mm_absorption"] >= 1.8)
                    & (df["real_taker_buy_ratio"] >= 0.56)
                )
            )
        )
        c891 = (
            base
            & toggles.get("891", False)
            & (df["btc_ret_15m"] <= 0.012)
            & (df["btc_ret_1h"] <= 0.015)
            & (df["btc_rsi_5m"] <= 70.0)
            & (df["mm_dist_ema200_1h"] <= -0.005)
            & (df["mm_ema50_slope_1h"] <= -0.0015)
            & (df["mm_vwap_z_4h"] >= 0.7)
            & (df["mm_vwap_z_4h"] <= 2.5)
            & (df["mm_cmf_20"] >= -0.04)
            & (df["mm_bb_z_20"] >= 0.8)
            & (df["mm_rsi_15m"] >= 58.0)
            & (df["mm_rsi_15m"] <= 64.63)
            & (df["mm_quote_vol_1h"] >= 4_206_000.0)
            & (df["mm_upper_wick_ratio"] >= 0.28)
            & (df["real_taker_buy_ratio"] <= 0.46)
            & (df["mm_ret_5m"] < 0.0)
            & (
                (
                    has_pos
                    & (df["whale_vs_retail_div"] <= -0.04)
                    & (df["top_pos_ls_chg_1h"] <= -0.015)
                    & (df["metrics_taker_ls"] <= 1.02)
                    & (df["mm_cmf_20"] <= -0.03)
                )
                | (
                    (df["real_cvd_12_norm"] <= -0.04)
                    & (df["mm_absorption"] >= 1.8)
                    & (df["real_taker_buy_ratio"] <= 0.44)
                )
            )
        )
        return c881, c891

    @staticmethod
    def compute_rs_continuation_candidates(df: DataFrame, toggles: Optional[Dict[str, bool]] = None) -> tuple:
        toggles = toggles or {}
        has_liq = (df["volume"] > 0) & (df["mm_quote_vol_1h"] >= 750_000.0)
        base = (
            has_liq
            & (df["mm_atr_pct"] >= 0.0028)
            & (df["mm_atr_pct"] <= 0.010)
            & (df["mm_atr_regime"] <= 1.8)
            & (df["mm_rvol"] >= 1.4)
            & (df["mm_rvol"] <= 6.0)
        )
        has_pos = (
            df["top_pos_ls"].notna()
            & df["retail_ls"].notna()
            & df["top_pos_ls_chg_1h"].notna()
            & df["metrics_taker_ls"].notna()
        )
        c882 = (
            base
            & toggles.get("882", False)
            & (df["mm_rel_btc_15m"] >= 0.004)
            & (df["mm_rel_btc_1h"] >= 0.008)
            & (df["mm_ret_24h"] >= -0.04)
            & (df["mm_ret_24h"] <= 0.18)
            & (df["mm_dist_ema200_1h"] >= 0.005)
            & (df["mm_ema50_slope_1h"] >= 0.002)
            & (df["mm_rsi_1h"] >= 45.0)
            & (df["mm_rsi_1h"] <= 70.0)
            & (df["mm_vwap_z_4h"] >= -0.6)
            & (df["mm_vwap_z_4h"] <= 1.5)
            & (df["mm_rsi_15m"] >= 35.0)
            & (df["mm_rsi_15m"] <= 65.0)
            & (df["mm_ret_5m"] > 0.0)
            & (df["mm_close_pos_24h"] >= 0.45)
            & (df["mm_cmf_20"] >= 0.08)
            & (df["mm_cmf_20"] <= 0.1933)
            & (df["real_taker_buy_ratio"] >= 0.58)
            & (df["real_cvd_12_norm"] >= 0.1339)
            & (df["mm_absorption"] >= 1.8)
            & (df["btc_ret_1h"] >= -0.008)
            & (df["btc_rsi_5m"] >= 45.0)
            & (df["btc_rsi_5m"] <= 58.0)
            & (
                (
                    has_pos
                    & (df["whale_vs_retail_div"] <= 0.12)
                    & (df["top_pos_ls_chg_1h"] >= 0.004)
                    & (df["metrics_taker_ls"] >= 1.35)
                )
                | (
                    (df["real_cvd_12_norm"] >= 0.08)
                    & (df["mm_absorption"] >= 1.8)
                    & (df["real_taker_buy_ratio"] >= 0.60)
                )
            )
        )
        c892 = (
            base
            & toggles.get("892", False)
            & (df["mm_rel_btc_15m"] <= -0.004)
            & (df["mm_rel_btc_1h"] <= -0.010)
            & (df["mm_ret_24h"] >= -0.15)
            & (df["mm_ret_24h"] <= 0.03)
            & (df["mm_dist_ema200_1h"] <= -0.007)
            & (df["mm_ema50_slope_1h"] <= -0.0025)
            & (df["mm_rsi_1h"] >= 45.0)
            & (df["mm_rsi_1h"] <= 58.0)
            & (df["mm_vwap_z_4h"] >= -0.9)
            & (df["mm_vwap_z_4h"] <= 0.6)
            & (df["mm_rsi_15m"] >= 35.0)
            & (df["mm_rsi_15m"] <= 65.0)
            & (df["mm_ret_5m"] <= -0.006)
            & (df["mm_ret_1h"] >= -0.019)
            & (df["btc_ret_15m"] <= -0.00015)
            & (df["funding_rate_z"] >= -0.625)
            & (df["mm_cmf_20"] <= -0.02)
            & (df["real_taker_buy_ratio"] <= 0.46)
            & (df["real_cvd_12_norm"] <= -0.01)
            & (df["mm_absorption"] >= 1.2)
            & (df["btc_ret_1h"] <= 0.005)
            & (df["btc_rsi_5m"] >= 42.0)
            & (df["btc_rsi_5m"] <= 58.0)
        )
        return c882, c892

    def _apply_live_snapshot(self, df: DataFrame, pair: str) -> None:
        """Fetch and apply live Binance Futures orderflow/OI/funding snapshot on the last candle."""
        if len(df) == 0 or not pair:
            return
        last_idx = df.index[-1]
        snap = self.data_provider.fetch_live_snapshot(pair, float(df.at[last_idx, "mm_quote_vol_1h"]))
        for k, v in snap.items():
            if k in df.columns and not np.isnan(v):
                df.at[last_idx, k] = np.float32(v)
        rvol = float(df.at[last_idx, "mm_rvol"])
        body_pct = float(df.at[last_idx, "mm_body_pct"])
        atr_pct = max(float(df.at[last_idx, "mm_atr_pct"]), 1e-10)
        df.at[last_idx, "mm_absorption"] = np.float32(rvol / max(body_pct / atr_pct, 0.25))

    def populate_entry_trend(
        self,
        dataframe: DataFrame,
        metadata: dict,
        is_live_mode: bool = False,
    ) -> DataFrame:
        df = dataframe
        if "enter_long" not in df.columns:
            df["enter_long"] = 0
        if "enter_short" not in df.columns:
            df["enter_short"] = 0
        if "enter_tag" not in df.columns:
            df["enter_tag"] = ""
        if "mm_ai_prob" not in df.columns:
            df["mm_ai_prob"] = np.float32(0.0)
        if "mm_ai_req_th" not in df.columns:
            df["mm_ai_req_th"] = np.float32(0.0)

        pair = metadata.get("pair", "")
        has_liq = (df["volume"] > 0) & (df["mm_quote_vol_1h"] >= 400_000.0)

        # =====================================================================
        # LONG CANDIDATES (801, 802, 803) + LightGBM Long AI v2 (>= 0.83)
        # =====================================================================
        if self.enable_mm_long and self.long_ai is not None:
            l_pre = (
                has_liq
                & (df["enter_long"] == 0)
                & (df["mm_atr_pct"] <= 0.008)
                & (df["mm_vwap_z_24h"] <= -2.2)
                & (df["mm_rsi_15m"] < 35.0)
                & (df["mm_rvol"] >= 2.2)
            )
            c801 = (
                l_pre
                & self.tag_toggles.get("801", True)
                & (df["mm_dist_swing_low_24h"] >= -0.005)
                & (df["mm_dist_swing_low_24h"] <= 0.015)
                & (df["mm_lower_wick_ratio"] >= 0.45)
                & (df["mm_rvol"] >= 2.8)
                & (df["real_taker_buy_ratio"] >= 0.46)
                & (df["mm_absorption"] >= 3.0)
                & (df["btc_ret_1h"] >= -0.015)
                & (df["btc_ret_4h"] >= -0.020)
                & (df["mm_dist_ema200_1h"] >= -0.08)
                & (df["mm_rsi_15m"] >= 19.2)
                & (df["mm_rsi_1h"] >= 21.0)
            )
            # 802_MM_AI (upgraded v14.5: knife-catch & shallow-pullback guards + BTC crash guard)
            c802 = (
                l_pre
                & self.tag_toggles.get("802", True)
                & (df["real_cvd_div_long"] > 0.05)
                & (df["mm_vwap_z_24h"] <= -2.5)
                & (df["mm_absorption"] >= 2.5)
                & (df["mm_mfi_14"] < 35.0)
                & (df["mm_rsi_15m"] >= 19.2)
                & (df["mm_rvol"] <= 8.0)
                & (df["mm_dist_ema200_1h"] <= -0.05)
                & (df["btc_ret_1h"] >= -0.015)
                & (df["btc_ret_4h"] >= -0.020)
                & (df["mm_rsi_1h"] >= 24.0)
            )
            l_pre_803 = (
                has_liq
                & (df["enter_long"] == 0)
                & (df["mm_atr_pct"] <= 0.010)
                & (df["mm_vwap_z_24h"] <= -2.4)
                & (df["mm_rsi_15m"] < 28.0)
                & (df["mm_rvol"] >= 2.2)
            )
            oi_flush_ok_803 = (df["oi_chg_1h"] <= -0.020) | df["oi_chg_1h"].isna()
            c803 = (
                l_pre_803
                & self.tag_toggles.get("803", True)
                & (df["mm_dist_vwap_24h"] <= -0.050)
                & (df["real_taker_buy_ratio"] >= 0.55)
                & (df["mm_lower_wick_ratio"] >= 0.25)
                & (df["mm_absorption"] >= 1.5)
                & (df["btc_ret_1h"] >= -0.015)
                & (df["btc_ret_4h"] >= -0.025)
                & (df["mm_dist_ema200_1h"] >= -0.115)
                & (df["mm_rsi_1h"] >= 26.0)
                & oi_flush_ok_803
            )

            cand_idx = df.index[c801 | c802 | c803]
            if len(cand_idx) > 0:
                # In live mode, enrich only the latest triggered row via Binance Futures API
                if is_live_mode and (df.index[-1] in cand_idx) and pair:
                    snap = self.data_provider.fetch_live_snapshot(pair, float(df.at[df.index[-1], "mm_quote_vol_1h"]))
                    for k, v in snap.items():
                        if k in df.columns and not np.isnan(v):
                            df.at[df.index[-1], k] = np.float32(v)

                feats = self.long_ai["features"]
                probs = self.long_ai["model"].predict_proba(df.loc[cand_idx, feats])[:, 1]
                req_mm_l_th = max(float(self.ai_long_threshold), 0.60)
                passed_idx = cand_idx[probs >= req_mm_l_th]
                last_l_pos = -1000
                for idx in passed_idx:
                    pos = int(df.index.get_loc(idx))
                    if pos - last_l_pos < 48:  # 4h cooldown per pair/side (matches 500p simulator)
                        continue
                    last_l_pos = pos
                    tag = "801_MM_AI" if c801.at[idx] else ("802_MM_AI" if c802.at[idx] else "803_MM_AI")
                    df.at[idx, "enter_long"] = 1
                    df.at[idx, "enter_tag"] = tag

        # =====================================================================
        # SMART MONEY LONG CANDIDATES (811-814) + Dedicated LightGBM Long AI v6/v4
        # =====================================================================
        if is_live_mode and pair and len(df) > 0:
            last_idx = df.index[-1]
            if (
                float(df.at[last_idx, "volume"]) > 0
                and float(df.at[last_idx, "mm_quote_vol_1h"]) >= 150_000.0
                and 0.0025 <= float(df.at[last_idx, "mm_atr_pct"]) <= 0.012
                and (
                    float(df.at[last_idx, "mm_vwap_z_24h"]) <= -1.0
                    or float(df.at[last_idx, "mm_vwap_z_24h"]) >= 1.4
                    or float(df.at[last_idx, "mm_vwap_z_4h"]) <= 0.25
                )
            ):
                self._apply_live_snapshot(df, pair)

        if self.enable_mm_long and self.long_ai_v4 is not None:
            c811, c812, c813, c814 = self.compute_sm8_long_candidates(df, self.tag_toggles)
            no_existing_l = df["enter_long"] == 0
            c811 = c811 & no_existing_l
            c812 = c812 & no_existing_l
            c813 = c813 & no_existing_l
            c814 = c814 & no_existing_l

            sm_l_cand = df.index[c811 | c812 | c813 | c814]
            if len(sm_l_cand) > 0:
                if is_live_mode and (df.index[-1] in sm_l_cand) and pair:
                    self._apply_live_snapshot(df, pair)

                setup_arr = np.where(
                    c811.loc[sm_l_cand], 0.0,
                    np.where(c812.loc[sm_l_cand], 1.0, np.where(c813.loc[sm_l_cand], 2.0, 3.0)),
                ).astype(np.float32)
                df.loc[sm_l_cand, "mm_setup_type"] = setup_arr

                feats = self.long_ai_v4["features"]
                probs = self.long_ai_v4["model"].predict_proba(df.loc[sm_l_cand, feats])[:, 1]
                th_map = dict(self.long_ai_v4.get("thresholds", {0: 0.60, 1: 0.58, 2: 0.60, 3: 0.60}))
                th_map[1] = max(float(th_map.get(1, 0.60)), 0.66)
                th_map[2] = max(float(th_map.get(2, 0.60)), 0.86)
                req_th = np.array([th_map.get(int(s), 0.60) for s in setup_arr], dtype=np.float32)
                passed_mask = probs >= req_th
                passed_idx = sm_l_cand[passed_mask]
                if len(passed_idx) > 0:
                    df.loc[passed_idx, "mm_ai_prob"] = probs[passed_mask].astype(np.float32)
                    df.loc[passed_idx, "mm_ai_req_th"] = req_th[passed_mask].astype(np.float32)
                last_sm_l_pos = -1000
                for idx in passed_idx:
                    pos = int(df.index.get_loc(idx))
                    if pos - last_sm_l_pos < 6:
                        continue
                    last_sm_l_pos = pos
                    if c811.at[idx]:
                        tag = "811_MM_SFP_L"
                    elif c812.at[idx]:
                        tag = "812_MM_SQZ_L"
                    elif c813.at[idx]:
                        tag = "813_MM_ABS_L"
                    else:
                        tag = "814_MM_FLS_L"
                    df.at[idx, "enter_long"] = 1
                    df.at[idx, "enter_tag"] = tag

        # =====================================================================
        # SHORT CANDIDATES (851, 852, 853) + LightGBM Short AI v2 (>= 0.82)
        # =====================================================================
        if self.enable_mm_short and self.short_ai is not None:
            s_pre = (
                has_liq
                & (df["enter_short"] == 0)
                & (df["enter_long"] == 0)
                & (df["mm_atr_pct"] <= 0.010)
                & (df["mm_vwap_z_24h"] >= 2.2)
                & (df["mm_rsi_15m"] > 65.0)
                & (df["mm_rvol"] >= 2.2)
            )
            # 851_MM_AI (redesigned: sweep + absorption + bearish CVD divergence + taker exhaustion)
            c851 = (
                s_pre
                & self.tag_toggles.get("851", True)
                & (df["mm_dist_swing_high_24h"] <= 0.015)
                & (df["mm_upper_wick_ratio"] >= 0.45)
                & (df["mm_rvol"] >= 2.8)
                & (df["mm_dist_ema200_1h"] < 0.012)
                & (df["mm_rsi_1h"] <= 68.0)
                & (df["mm_absorption"] >= 2.0)
                & (df["real_cvd_div_short"] > 0.02)
                & (df["real_taker_buy_ratio"] <= 0.50)
            )
            c852 = (
                s_pre
                & self.tag_toggles.get("852", True)
                & (df["real_cvd_div_short"] > 0.05)
                & (df["mm_vwap_z_24h"] >= 2.5)
                & (df["mm_absorption"] >= 2.5)
                & (df["mm_atr_pct"] <= 0.009)
                & (df["mm_dist_ema200_1h"] < 0.012)
                & (df["mm_mfi_14"] > 50.0)
            )
            s_pre_853 = (
                has_liq
                & (df["enter_short"] == 0)
                & (df["enter_long"] == 0)
                & (df["mm_atr_pct"] <= 0.011)
                & (df["mm_vwap_z_24h"] >= 2.5)
                & (df["mm_rsi_15m"] > 70.0)
                & (df["mm_rvol"] >= 2.2)
            )
            c853 = (
                s_pre_853
                & self.tag_toggles.get("853", True)
                & (df["mm_dist_vwap_24h"] >= 0.035)
                & (df["real_taker_buy_ratio"] <= 0.45)
                & (df["mm_dist_ema200_1h"] < 0.03)
                & (df["mm_rsi_1h"] < 70.0)
            )

            cand_idx = df.index[c851 | c852 | c853]
            if len(cand_idx) > 0:
                if is_live_mode and (df.index[-1] in cand_idx) and pair:
                    snap = self.data_provider.fetch_live_snapshot(pair, float(df.at[df.index[-1], "mm_quote_vol_1h"]))
                    for k, v in snap.items():
                        if k in df.columns and not np.isnan(v):
                            df.at[df.index[-1], k] = np.float32(v)

                feats = self.short_ai["features"]
                probs = self.short_ai["model"].predict_proba(df.loc[cand_idx, feats])[:, 1]
                req_short_th = np.where(
                    c851.loc[cand_idx].to_numpy(),
                    max(float(self.ai_short_threshold), 0.85),
                    float(self.ai_short_threshold),
                )
                passed_idx = cand_idx[probs >= req_short_th]
                last_s_pos = -1000
                for idx in passed_idx:
                    pos = int(df.index.get_loc(idx))
                    if pos - last_s_pos < 48:  # 4h cooldown per pair/side (matches 500p simulator)
                        continue
                    last_s_pos = pos
                    tag = "851_MM_AI" if c851.at[idx] else ("852_MM_AI" if c852.at[idx] else "853_MM_AI")
                    df.at[idx, "enter_short"] = 1
                    df.at[idx, "enter_tag"] = tag

        # =====================================================================
        # TREND / SQUEEZE / BULL-TRAP ALPHA CANDIDATES (821, 822, 871)
        # =====================================================================
        if self.enable_mm_long or self.enable_mm_short:
            e50_1h = df["EMA_50_1h"] if "EMA_50_1h" in df.columns else (df["ema_50_1h"] if "ema_50_1h" in df.columns else None)
            e200_1h = df["EMA_200_1h"] if "EMA_200_1h" in df.columns else (df["ema_200_1h"] if "ema_200_1h" in df.columns else None)
            e21_5m = df["ema_21"] if "ema_21" in df.columns else (df["EMA_21"] if "EMA_21" in df.columns else df["close"])
            e50_5m = df["ema_50"] if "ema_50" in df.columns else (df["EMA_50"] if "EMA_50" in df.columns else df["close"])
            e200_5m = df["ema_200"] if "ema_200" in df.columns else (df["EMA_200"] if "EMA_200" in df.columns else df["close"])
            rsi_5m = df["rsi_14"] if "rsi_14" in df.columns else df["mm_rsi_5m"]
            btc_rsi_1h = df["BTC_RSI_14_1h"] if "BTC_RSI_14_1h" in df.columns else (df["BTC_RSI_14_4h"] if "BTC_RSI_14_4h" in df.columns else pd.Series(50.0, index=df.index))

            if "bb_upperband2" in df.columns and "bb_lowerband2" in df.columns and "bb_middleband2" in df.columns:
                bb_bw = (df["bb_upperband2"] - df["bb_lowerband2"]) / df["bb_middleband2"].clip(lower=1e-10)
                bb_up = df["bb_upperband2"]
            else:
                bb_bw = pd.Series(0.05, index=df.index)
                bb_up = df["high"] * 1.05

            body_ratio = (df["close"] - df["open"]).abs() / (df["high"] - df["low"]).clip(lower=1e-10)
            trend_1h_up = (e50_1h > e200_1h) & (df["close"] > e200_1h * 1.005) if (e50_1h is not None and e200_1h is not None) else (df["mm_dist_ema200_1h"] > 0.005)

            if self.enable_mm_long and self.tag_toggles.get("821", True):
                c821 = (
                    has_liq
                    & (df["enter_long"] == 0)
                    & (df["enter_short"] == 0)
                    & trend_1h_up
                    & (btc_rsi_1h >= 46.0)
                    & (df["btc_ret_1h"] >= -0.012)
                    & (df["close"] <= e21_5m * 1.002)
                    & (df["close"] >= e200_5m * 0.995)
                    & (rsi_5m >= 35.0)
                    & (rsi_5m <= 48.0)
                    & (df["real_taker_buy_ratio"] >= 0.56)
                    & (df["mm_lower_wick_ratio"] >= 0.30)
                    & (df["mm_rvol"] >= 1.15)
                    & (df["mm_atr_pct"] <= 0.012)
                )
                last_821_pos = -1000
                for idx in df.index[c821]:
                    pos = int(df.index.get_loc(idx))
                    if pos - last_821_pos < 12:
                        continue
                    last_821_pos = pos
                    df.at[idx, "enter_long"] = 1
                    df.at[idx, "enter_tag"] = "821_MM_TREND_PB_L"

            if self.enable_mm_long and self.tag_toggles.get("822", True):
                bb_squeeze_recent = (bb_bw.shift(1) <= 0.045) | (bb_bw.shift(2) <= 0.045) | (bb_bw.shift(3) <= 0.045)
                c822 = (
                    has_liq
                    & (df["enter_long"] == 0)
                    & (df["enter_short"] == 0)
                    & bb_squeeze_recent
                    & (bb_bw > bb_bw.shift(1))
                    & (df["close"] > df["open"])
                    & (body_ratio >= 0.38)
                    & (df["close"] > e21_5m)
                    & (df["close"] > e50_5m)
                    & (rsi_5m >= 48.0)
                    & (rsi_5m <= 66.0)
                    & (df["mm_rvol"] >= 1.50)
                    & (df["real_taker_buy_ratio"] >= 0.55)
                    & (btc_rsi_1h >= 45.0)
                    & (df["btc_ret_1h"] >= -0.010)
                    & (df["mm_atr_pct"] <= 0.012)
                )
                last_822_pos = -1000
                for idx in df.index[c822]:
                    pos = int(df.index.get_loc(idx))
                    if pos - last_822_pos < 24:
                        continue
                    last_822_pos = pos
                    df.at[idx, "enter_long"] = 1
                    df.at[idx, "enter_tag"] = "822_MM_SQUEEZE_BO_L"

            if self.enable_mm_short and self.tag_toggles.get("871", True):
                prev_high_72 = df["high"].shift(1).rolling(72, min_periods=24).max()
                c871 = (
                    has_liq
                    & (df["enter_short"] == 0)
                    & (df["enter_long"] == 0)
                    & ((df["high"] > prev_high_72) | (df["high"] > bb_up))
                    & (df["close"] < prev_high_72)
                    & (df["mm_vwap_z_24h"] >= 1.5)
                    & (df["mm_upper_wick_ratio"] >= 0.42)
                    & (rsi_5m >= 62.0)
                    & (df["mm_rvol"] >= 2.20)
                    & (df["real_taker_buy_ratio"] <= 0.42)
                    & (btc_rsi_1h <= 62.0)
                    & (df["mm_atr_pct"] <= 0.012)
                )
                last_871_pos = -1000
                for idx in df.index[c871]:
                    pos = int(df.index.get_loc(idx))
                    if pos - last_871_pos < 48:
                        continue
                    last_871_pos = pos
                    df.at[idx, "enter_short"] = 1
                    df.at[idx, "enter_tag"] = "871_MM_FAILED_BO_S"

            if self.enable_mm_short and self.tag_toggles.get("872", True) and self.short_ai_v4 is not None:
                c872 = (
                    has_liq
                    & (df["enter_short"] == 0)
                    & (df["enter_long"] == 0)
                    & (df["mm_rsi_15m"] >= 70.0)
                    & (df["mm_vwap_z_24h"] >= 2.4)
                    & (df["mm_upper_wick_ratio"] >= 0.32)
                    & (df["real_taker_buy_ratio"] <= 0.42)
                    & (df["mm_rvol"] >= 2.0)
                    & (df["btc_ret_1h"] <= 0.015)
                    & (df["btc_ret_24h"] <= -0.005)
                    & (df["btc_ret_4h"] <= 0.005)
                    & (btc_rsi_1h <= 60.0)
                    & (df["mm_quote_vol_1h"] >= 1_000_000.0)
                    & (df["mm_atr_pct"] >= 0.004)
                    & (df["mm_atr_pct"] <= 0.012)
                    & (df["mm_dist_ema200_1h"] <= 0.02)
                )
                cand_872 = df.index[c872]
                if len(cand_872) > 0:
                    if is_live_mode and (df.index[-1] in cand_872) and pair:
                        self._apply_live_snapshot(df, pair)
                    df.loc[cand_872, "mm_setup_type"] = np.float32(2.0)
                    feats = self.short_ai_v4["features"]
                    probs_872 = self.short_ai_v4["model"].predict_proba(df.loc[cand_872, feats])[:, 1]
                    passed_872 = cand_872[probs_872 >= 0.78]
                    last_872_pos = -1000
                    for idx in passed_872:
                        pos = int(df.index.get_loc(idx))
                        if pos - last_872_pos < 96:
                            continue
                        last_872_pos = pos
                        df.at[idx, "enter_short"] = 1
                        df.at[idx, "enter_tag"] = "872_MM_BLOWOFF_S"

        # =====================================================================
        # SMART MONEY SHORT CANDIDATES (861-864) + Dedicated LightGBM Short AI v6/v4
        # =====================================================================
        if self.enable_mm_short and self.short_ai_v4 is not None:
            c861, c862, c863, c864 = self.compute_sm8_short_candidates(df, self.tag_toggles)
            no_existing_s = (df["enter_short"] == 0) & (df["enter_long"] == 0)
            c861 = c861 & no_existing_s
            c862 = c862 & no_existing_s
            c863 = c863 & no_existing_s
            c864 = c864 & no_existing_s

            sm_s_cand = df.index[c861 | c862 | c863 | c864]
            if len(sm_s_cand) > 0:
                if is_live_mode and (df.index[-1] in sm_s_cand) and pair:
                    self._apply_live_snapshot(df, pair)

                setup_arr = np.where(
                    c861.loc[sm_s_cand], 0.0,
                    np.where(c862.loc[sm_s_cand], 1.0, np.where(c863.loc[sm_s_cand], 2.0, 3.0)),
                ).astype(np.float32)
                df.loc[sm_s_cand, "mm_setup_type"] = setup_arr

                feats = self.short_ai_v4["features"]
                probs = self.short_ai_v4["model"].predict_proba(df.loc[sm_s_cand, feats])[:, 1]
                th_map = dict(self.short_ai_v4.get("thresholds", {0: 0.60, 1: 0.60, 2: 0.60, 3: 0.60}))
                th_map[0] = max(float(th_map.get(0, 0.60)), 0.72)
                th_map[2] = max(float(th_map.get(2, 0.60)), 0.66)
                th_map[3] = max(float(th_map.get(3, 0.60)), 0.823)
                req_th = np.array([th_map.get(int(s), 0.60) for s in setup_arr], dtype=np.float32)
                passed_mask = probs >= req_th
                passed_idx = sm_s_cand[passed_mask]
                if len(passed_idx) > 0:
                    df.loc[passed_idx, "mm_ai_prob"] = probs[passed_mask].astype(np.float32)
                    df.loc[passed_idx, "mm_ai_req_th"] = req_th[passed_mask].astype(np.float32)
                last_sm_s_pos = -1000
                for idx in passed_idx:
                    pos = int(df.index.get_loc(idx))
                    if pos - last_sm_s_pos < 12:
                        continue
                    last_sm_s_pos = pos
                    if c861.at[idx]:
                        tag = "861_MM_SFP_S"
                    elif c862.at[idx]:
                        tag = "862_MM_SQZ_S"
                    elif c863.at[idx]:
                        tag = "863_MM_DST_S"
                    else:
                        tag = "864_MM_CAS_S"
                    df.at[idx, "enter_short"] = 1
                    df.at[idx, "enter_tag"] = tag

        # =====================================================================
        # TREND / SQUEEZE / BULL-TRAP ALPHA CANDIDATES (821, 822, 871)
        # =====================================================================
        if self.enable_mm_long or self.enable_mm_short:
            e50_1h = df["EMA_50_1h"] if "EMA_50_1h" in df.columns else (df["ema_50_1h"] if "ema_50_1h" in df.columns else None)
            e200_1h = df["EMA_200_1h"] if "EMA_200_1h" in df.columns else (df["ema_200_1h"] if "ema_200_1h" in df.columns else None)
            e21_5m = df["ema_21"] if "ema_21" in df.columns else (df["EMA_21"] if "EMA_21" in df.columns else df["close"])
            e50_5m = df["ema_50"] if "ema_50" in df.columns else (df["EMA_50"] if "EMA_50" in df.columns else df["close"])
            e200_5m = df["ema_200"] if "ema_200" in df.columns else (df["EMA_200"] if "EMA_200" in df.columns else df["close"])
            rsi_5m = df["rsi_14"] if "rsi_14" in df.columns else df["mm_rsi_5m"]
            btc_rsi_1h = df["BTC_RSI_14_1h"] if "BTC_RSI_14_1h" in df.columns else (df["BTC_RSI_14_4h"] if "BTC_RSI_14_4h" in df.columns else pd.Series(50.0, index=df.index))

            if "bb_upperband2" in df.columns and "bb_lowerband2" in df.columns and "bb_middleband2" in df.columns:
                bb_bw = (df["bb_upperband2"] - df["bb_lowerband2"]) / df["bb_middleband2"].clip(lower=1e-10)
                bb_up = df["bb_upperband2"]
            else:
                bb_bw = pd.Series(0.05, index=df.index)
                bb_up = df["high"] * 1.05

            body_ratio = (df["close"] - df["open"]).abs() / (df["high"] - df["low"]).clip(lower=1e-10)
            trend_1h_up = (e50_1h > e200_1h) & (df["close"] > e200_1h * 1.005) if (e50_1h is not None and e200_1h is not None) else (df["mm_dist_ema200_1h"] > 0.005)

            if self.enable_mm_long and self.tag_toggles.get("821", True):
                c821 = (
                    has_liq
                    & (df["enter_long"] == 0)
                    & (df["enter_short"] == 0)
                    & trend_1h_up
                    & (btc_rsi_1h >= 46.0)
                    & (df["btc_ret_1h"] >= -0.012)
                    & (df["close"] <= e21_5m * 1.002)
                    & (df["close"] >= e200_5m * 0.995)
                    & (rsi_5m >= 35.0)
                    & (rsi_5m <= 48.0)
                    & (df["real_taker_buy_ratio"] >= 0.56)
                    & (df["mm_lower_wick_ratio"] >= 0.30)
                    & (df["mm_rvol"] >= 1.15)
                    & (df["mm_atr_pct"] <= 0.012)
                )
                last_821_pos = -1000
                for idx in df.index[c821]:
                    pos = int(df.index.get_loc(idx))
                    if pos - last_821_pos < 12:
                        continue
                    last_821_pos = pos
                    df.at[idx, "enter_long"] = 1
                    df.at[idx, "enter_tag"] = "821_MM_TREND_PB_L"

            if self.enable_mm_long and self.tag_toggles.get("822", True):
                bb_squeeze_recent = (bb_bw.shift(1) <= 0.045) | (bb_bw.shift(2) <= 0.045) | (bb_bw.shift(3) <= 0.045)
                c822 = (
                    has_liq
                    & (df["enter_long"] == 0)
                    & (df["enter_short"] == 0)
                    & bb_squeeze_recent
                    & (bb_bw > bb_bw.shift(1))
                    & (df["close"] > df["open"])
                    & (body_ratio >= 0.38)
                    & (df["close"] > e21_5m)
                    & (df["close"] > e50_5m)
                    & (rsi_5m >= 48.0)
                    & (rsi_5m <= 66.0)
                    & (df["mm_rvol"] >= 1.50)
                    & (df["real_taker_buy_ratio"] >= 0.55)
                    & (btc_rsi_1h >= 45.0)
                    & (df["btc_ret_1h"] >= -0.010)
                    & (df["mm_atr_pct"] <= 0.012)
                )
                last_822_pos = -1000
                for idx in df.index[c822]:
                    pos = int(df.index.get_loc(idx))
                    if pos - last_822_pos < 24:
                        continue
                    last_822_pos = pos
                    df.at[idx, "enter_long"] = 1
                    df.at[idx, "enter_tag"] = "822_MM_SQUEEZE_BO_L"

            if self.enable_mm_short and self.tag_toggles.get("871", True):
                prev_high_72 = df["high"].shift(1).rolling(72, min_periods=24).max()
                c871 = (
                    has_liq
                    & (df["enter_short"] == 0)
                    & (df["enter_long"] == 0)
                    & ((df["high"] > prev_high_72) | (df["high"] > bb_up))
                    & (df["close"] < prev_high_72)
                    & (df["mm_vwap_z_24h"] >= 1.5)
                    & (df["mm_upper_wick_ratio"] >= 0.42)
                    & (rsi_5m >= 62.0)
                    & (df["mm_rvol"] >= 2.20)
                    & (df["real_taker_buy_ratio"] <= 0.42)
                    & (btc_rsi_1h <= 62.0)
                    & (df["mm_atr_pct"] <= 0.012)
                )
                last_871_pos = -1000
                for idx in df.index[c871]:
                    pos = int(df.index.get_loc(idx))
                    if pos - last_871_pos < 48:
                        continue
                    last_871_pos = pos
                    df.at[idx, "enter_short"] = 1
                    df.at[idx, "enter_tag"] = "871_MM_FAILED_BO_S"

            if self.enable_mm_short and self.tag_toggles.get("872", True) and self.short_ai_v4 is not None:
                c872 = (
                    has_liq
                    & (df["enter_short"] == 0)
                    & (df["enter_long"] == 0)
                    & (df["mm_rsi_15m"] >= 70.0)
                    & (df["mm_vwap_z_24h"] >= 2.4)
                    & (df["mm_upper_wick_ratio"] >= 0.32)
                    & (df["real_taker_buy_ratio"] <= 0.42)
                    & (df["mm_rvol"] >= 2.0)
                    & (df["btc_ret_1h"] <= 0.015)
                    & (df["btc_ret_24h"] <= -0.005)
                    & (df["btc_ret_4h"] <= 0.005)
                    & (btc_rsi_1h <= 60.0)
                    & (df["mm_quote_vol_1h"] >= 1_000_000.0)
                    & (df["mm_atr_pct"] >= 0.004)
                    & (df["mm_atr_pct"] <= 0.012)
                    & (df["mm_dist_ema200_1h"] <= 0.02)
                )
                cand_872 = df.index[c872]
                if len(cand_872) > 0:
                    if is_live_mode and (df.index[-1] in cand_872) and pair:
                        self._apply_live_snapshot(df, pair)
                    df.loc[cand_872, "mm_setup_type"] = np.float32(2.0)
                    feats = self.short_ai_v4["features"]
                    probs_872 = self.short_ai_v4["model"].predict_proba(df.loc[cand_872, feats])[:, 1]
                    passed_872 = cand_872[probs_872 >= 0.78]
                    last_872_pos = -1000
                    for idx in passed_872:
                        pos = int(df.index.get_loc(idx))
                        if pos - last_872_pos < 96:
                            continue
                        last_872_pos = pos
                        df.at[idx, "enter_short"] = 1
                        df.at[idx, "enter_tag"] = "872_MM_BLOWOFF_S"

        if self.enable_mm_long or self.enable_mm_short:
            c881, c891 = self.compute_pos_reclaim_candidates(df, self.tag_toggles)
            c882, c892 = self.compute_rs_continuation_candidates(df, self.tag_toggles)

            no_fire = (df["enter_long"] == 0) & (df["enter_short"] == 0)
            c881 = c881 & no_fire
            if self.enable_mm_long and c881.any() and self.long_ai is not None:
                cand_idx = df.index[c881]
                feats = self.long_ai["features"]
                probs = self.long_ai["model"].predict_proba(df.loc[cand_idx, feats])[:, 1]
                passed_mask = probs >= 0.75
                passed_idx = cand_idx[passed_mask]
                if len(passed_idx) > 0:
                    df.loc[passed_idx, "mm_ai_prob"] = probs[passed_mask].astype(np.float32)
                    df.loc[passed_idx, "mm_ai_req_th"] = np.float32(0.75)
                last_pos = -1000
                for idx in passed_idx:
                    pos = int(df.index.get_loc(idx))
                    if pos - last_pos < 24:
                        continue
                    last_pos = pos
                    df.at[idx, "enter_long"] = 1
                    df.at[idx, "enter_tag"] = "881_MM_POS_L"

            no_fire = (df["enter_long"] == 0) & (df["enter_short"] == 0)
            c882 = c882 & no_fire
            if self.enable_mm_long and c882.any() and self.long_ai is not None:
                cand_idx = df.index[c882]
                feats = self.long_ai["features"]
                probs = self.long_ai["model"].predict_proba(df.loc[cand_idx, feats])[:, 1]
                passed_mask = probs >= 0.75
                passed_idx = cand_idx[passed_mask]
                if len(passed_idx) > 0:
                    df.loc[passed_idx, "mm_ai_prob"] = probs[passed_mask].astype(np.float32)
                    df.loc[passed_idx, "mm_ai_req_th"] = np.float32(0.75)
                last_pos = -1000
                for idx in passed_idx:
                    pos = int(df.index.get_loc(idx))
                    if pos - last_pos < 48:
                        continue
                    last_pos = pos
                    df.at[idx, "enter_long"] = 1
                    df.at[idx, "enter_tag"] = "882_MM_RS_L"

            no_fire = (df["enter_long"] == 0) & (df["enter_short"] == 0)
            c891 = c891 & no_fire
            if self.enable_mm_short and c891.any() and self.short_ai_v4 is not None:
                cand_idx = df.index[c891]
                if "mm_setup_type" not in df.columns:
                    df["mm_setup_type"] = np.float32(0.0)
                df.loc[cand_idx, "mm_setup_type"] = np.float32(0.0)
                feats = self.short_ai_v4["features"]
                probs = self.short_ai_v4["model"].predict_proba(df.loc[cand_idx, feats])[:, 1]
                passed_mask = probs >= 0.75
                passed_idx = cand_idx[passed_mask]
                if len(passed_idx) > 0:
                    df.loc[passed_idx, "mm_ai_prob"] = probs[passed_mask].astype(np.float32)
                    df.loc[passed_idx, "mm_ai_req_th"] = np.float32(0.75)
                last_pos = -1000
                for idx in passed_idx:
                    pos = int(df.index.get_loc(idx))
                    if pos - last_pos < 24:
                        continue
                    last_pos = pos
                    df.at[idx, "enter_short"] = 1
                    df.at[idx, "enter_tag"] = "891_MM_POS_S"

            no_fire = (df["enter_long"] == 0) & (df["enter_short"] == 0)
            c892 = c892 & no_fire
            if self.enable_mm_short and c892.any() and self.short_ai_v4 is not None:
                cand_idx = df.index[c892]
                if "mm_setup_type" not in df.columns:
                    df["mm_setup_type"] = np.float32(0.0)
                df.loc[cand_idx, "mm_setup_type"] = np.float32(0.0)
                feats = self.short_ai_v4["features"]
                probs = self.short_ai_v4["model"].predict_proba(df.loc[cand_idx, feats])[:, 1]
                passed_mask = probs >= 0.75
                passed_idx = cand_idx[passed_mask]
                if len(passed_idx) > 0:
                    df.loc[passed_idx, "mm_ai_prob"] = probs[passed_mask].astype(np.float32)
                    df.loc[passed_idx, "mm_ai_req_th"] = np.float32(0.75)
                last_pos = -1000
                for idx in passed_idx:
                    pos = int(df.index.get_loc(idx))
                    if pos - last_pos < 36:
                        continue
                    last_pos = pos
                    df.at[idx, "enter_short"] = 1
                    df.at[idx, "enter_tag"] = "892_MM_RS_S"

        # Free temporary MM/OI feature columns after scoring (keep exit/sizing columns)
        drop_cols = [
            c for c in df.columns
            if c not in ("mm_vwap_4h", "mm_ai_prob", "mm_ai_req_th") and (
                c.startswith("mm_") or c.startswith("real_") or c.startswith("oi_")
                or c in (
                    "quote_volume", "count", "taker_buy_quote_volume", "whale_trade_size_ratio",
                    "funding_rate", "funding_rate_z", "funding_interval_h", "log_oi_usdt",
                    "top_pos_ls", "top_acc_ls", "retail_ls", "whale_vs_retail_div",
                    "top_pos_ls_chg_1h", "metrics_taker_ls", "btc_ret_1h", "btc_ret_15m", "btc_rsi_5m",
                )
            )
        ]
        if drop_cols:
            df.drop(columns=drop_cols, inplace=True, errors="ignore")

        return df

    @staticmethod
    def check_mm_exit(
        pair: str,
        trade,
        current_time: datetime,
        current_rate: float,
        current_profit: float,
        dp=None,
        timeframe: str = "5m",
    ) -> Optional[str]:
        """Exit v1 Engine (proven 95.58% WR 12M / 96.72% WR OOS, PF 4.40 / 5.26)."""
        orig_tag = getattr(trade, "enter_tag", "") or "MM_AI"
        leverage = float(getattr(trade, "leverage", 6.0) or 6.0)
        open_rate = float(trade.open_rate)
        dur_hours = (current_time - trade.open_date_utc).total_seconds() / 3600.0

        if trade.is_short:
            best_rate = float(trade.min_rate) if trade.min_rate is not None else open_rate
            mfe_roe = (open_rate - best_rate) / open_rate * leverage
        else:
            best_rate = float(trade.max_rate) if trade.max_rate is not None else open_rate
            mfe_roe = (best_rate - open_rate) / open_rate * leverage

        # Keep reference tags 802_MM_AI & 851_MM_AI on exact Exit v1;
        # apply calibrated exits for 852_MM_AI / 853_MM_AI / 801_MM_AI / 803_MM_AI.
        is_alpha_trend = any(t in orig_tag for t in ("821_MM_TREND_PB_L", "822_MM_SQUEEZE_BO_L", "871_MM_FAILED_BO_S"))
        if is_alpha_trend:
            if mfe_roe >= 0.24 and current_profit <= mfe_roe - 0.05 and current_profit >= 0.16:
                return f"exit_mm_alpha_trail_t3 ( {orig_tag})"
            if mfe_roe >= 0.15 and current_profit <= 0.115 and current_profit >= 0.090:
                return f"exit_mm_alpha_trail_t2 ( {orig_tag})"
            if mfe_roe >= 0.095 and current_profit <= 0.068 and current_profit >= 0.052:
                return f"exit_mm_alpha_trail_t1 ( {orig_tag})"
            if mfe_roe >= 0.060 and current_profit <= 0.036 and current_profit >= 0.022:
                return f"exit_mm_alpha_mfe_protect ( {orig_tag})"
            hard_sl = -0.20 if "822_MM_SQUEEZE_BO_L" in orig_tag else -0.22
            if current_profit <= hard_sl:
                return f"exit_mm_alpha_hard_sl ( {orig_tag})"
            max_dur = 36.0 if "821_MM_TREND_PB_L" in orig_tag else 24.0
            if dur_hours >= 12.0 and current_profit <= -0.04:
                return f"exit_mm_alpha_timestop_12h ( {orig_tag})"
            if dur_hours >= max_dur:
                return f"exit_mm_alpha_max_dur ( {orig_tag})"
            return None

        is_opt_short = trade.is_short and (("852_MM_AI" in orig_tag) or ("853_MM_AI" in orig_tag) or ("851_MM_AI" in orig_tag))
        is_opt_801 = (not trade.is_short) and ("801_MM_AI" in orig_tag)
        is_opt_802 = (not trade.is_short) and ("802_MM_AI" in orig_tag)
        is_opt_803 = (not trade.is_short) and ("803_MM_AI" in orig_tag)
        is_872 = "872_MM_BLOWOFF_S" in orig_tag
        is_sm_calibrated = any(
            t in orig_tag for t in ("812_MM_SQZ_L", "813_MM_ABS_L", "864_MM_CAS_S", "814_MM_FLS_L", "862_MM_SQZ_S")
        )
        is_sm_momentum = any(t in orig_tag for t in ("812_MM_SQZ_L", "862_MM_SQZ_S", "864_MM_CAS_S"))
        is_sm_sfp = any(t in orig_tag for t in ("811_MM_SFP_L", "861_MM_SFP_S"))
        is_sm_abs = any(t in orig_tag for t in ("813_MM_ABS_L", "814_MM_FLS_L", "863_MM_DST_S", "872_MM_BLOWOFF_S"))

        if is_sm_calibrated:
            # Calibrated High-WR Exit for 813/864/814/862 (early MFE lock + tighter SL/timestop)
            if mfe_roe >= 0.22 and current_profit <= mfe_roe - 0.05 and current_profit >= 0.15:
                return f"exit_mm_sm_trail_t3 ( {orig_tag})"
            if mfe_roe >= 0.155 and current_profit <= 0.120 and current_profit >= 0.095:
                return f"exit_mm_sm_trail_t2 ( {orig_tag})"
            if mfe_roe >= 0.115 and current_profit <= 0.088 and current_profit >= 0.070:
                return f"exit_mm_sm_trail_t1 ( {orig_tag})"
            if mfe_roe >= 0.085 and current_profit <= 0.062 and current_profit >= 0.045:
                return f"exit_mm_sm_mfe_protect ( {orig_tag})"
            if current_profit >= 0.075 and dp is not None:
                df_pair, _ = dp.get_analyzed_dataframe(pair, timeframe)
                if len(df_pair) > 0:
                    rows = df_pair.loc[df_pair["date"] <= current_time]
                    if len(rows) > 0:
                        vw = rows.iloc[-1].get("mm_vwap_4h", np.nan)
                        if vw is not None and not np.isnan(float(vw)):
                            if (not trade.is_short) and current_rate >= float(vw):
                                return f"exit_mm_vwap_reversion ( {orig_tag})"
                            if trade.is_short and current_rate <= float(vw):
                                return f"exit_mm_vwap_reversion ( {orig_tag})"
            hard_sl = -0.17 if trade.is_short else -0.18
            if current_profit <= hard_sl:
                return f"exit_mm_sm_hard_sl ( {orig_tag})"
            if dur_hours >= 6.0 and current_profit <= -0.04:
                return f"exit_mm_sm_timestop_6h ( {orig_tag})"
            if dur_hours >= 24.0:
                return f"exit_mm_sm_max_24h ( {orig_tag})"
            return None

        if is_872:
            if mfe_roe >= 0.35 and current_profit <= mfe_roe - 0.06 and current_profit >= 0.25:
                return f"exit_mm_sm_trail_t4 ( {orig_tag})"
            if mfe_roe >= 0.24 and current_profit <= mfe_roe - 0.05 and current_profit >= 0.16:
                return f"exit_mm_sm_trail_t3 ( {orig_tag})"
            if mfe_roe >= 0.165 and current_profit <= 0.130 and current_profit >= 0.105:
                return f"exit_mm_sm_trail_t2 ( {orig_tag})"
            if mfe_roe >= 0.140 and current_profit <= 0.108 and current_profit >= 0.092:
                return f"exit_mm_sm_trail_t1 ( {orig_tag})"
            if mfe_roe >= 0.123 and current_profit <= 0.092 and current_profit >= 0.078:
                return f"exit_mm_sm_mfe_protect ( {orig_tag})"
            if current_profit >= 0.125 and dp is not None:
                df_pair, _ = dp.get_analyzed_dataframe(pair, timeframe)
                if len(df_pair) > 0:
                    rows = df_pair.loc[df_pair["date"] <= current_time]
                    if len(rows) > 0:
                        vw = rows.iloc[-1].get("mm_vwap_4h", np.nan)
                        if vw is not None and not np.isnan(float(vw)):
                            if current_rate <= float(vw):
                                return f"exit_mm_vwap_reversion ( {orig_tag})"
            if current_profit <= -0.14:
                return f"exit_mm_sm_hard_sl ( {orig_tag})"
            if dur_hours >= 8.0 and current_profit <= -0.03:
                return f"exit_mm_sm_timestop_8h ( {orig_tag})"
            if dur_hours >= 48.0:
                return f"exit_mm_sm_max_48h ( {orig_tag})"
            return None

        is_entrylogic = any(
            t in orig_tag for t in ("881_MM_POS_L", "882_MM_RS_L", "891_MM_POS_S", "892_MM_RS_S")
        )
        if is_entrylogic:
            if mfe_roe >= 0.50 and current_profit <= mfe_roe - 0.08 and current_profit >= 0.35:
                return f"exit_mm_entrylogic_trail_t5 ( {orig_tag})"
            if mfe_roe >= 0.35 and current_profit <= mfe_roe - 0.06 and current_profit >= 0.24:
                return f"exit_mm_entrylogic_trail_t4 ( {orig_tag})"
            if mfe_roe >= 0.24 and current_profit <= mfe_roe - 0.05 and current_profit >= 0.16:
                return f"exit_mm_entrylogic_trail_t3 ( {orig_tag})"
            if mfe_roe >= 0.14 and current_profit <= 0.105 and current_profit >= 0.085:
                return f"exit_mm_entrylogic_trail_t2 ( {orig_tag})"
            if mfe_roe >= 0.090 and current_profit <= 0.068 and current_profit >= 0.052:
                return f"exit_mm_entrylogic_trail_t1 ( {orig_tag})"
            if mfe_roe >= 0.075 and current_profit <= 0.025 and current_profit >= 0.015:
                return f"exit_mm_entrylogic_mfe_protect ( {orig_tag})"
            if current_profit >= 0.075 and dp is not None:
                df_pair, _ = dp.get_analyzed_dataframe(pair, timeframe)
                if len(df_pair) > 0:
                    rows = df_pair.loc[df_pair["date"] <= current_time]
                    if len(rows) > 0:
                        vw = rows.iloc[-1].get("mm_vwap_4h", np.nan)
                        if vw is not None and not np.isnan(float(vw)):
                            if (not trade.is_short) and current_rate >= float(vw):
                                return f"exit_mm_entrylogic_vwap_reversion ( {orig_tag})"
                            if trade.is_short and current_rate <= float(vw):
                                return f"exit_mm_entrylogic_vwap_reversion ( {orig_tag})"
            if current_profit <= -0.20:
                return f"exit_mm_entrylogic_hard_sl ( {orig_tag})"
            if dur_hours >= 18.0 and current_profit <= -0.05:
                return f"exit_mm_entrylogic_timestop_18h ( {orig_tag})"
            if dur_hours >= 48.0:
                return f"exit_mm_entrylogic_max_48h ( {orig_tag})"
            return None

        if is_sm_momentum or is_sm_sfp or is_sm_abs:
            # High-Avg Exit Engine v4 (mfe_protect >= +7.2% at 11.5% MFE)
            if mfe_roe >= 0.35 and current_profit <= mfe_roe - 0.06 and current_profit >= 0.25:
                return f"exit_mm_sm_trail_t4 ( {orig_tag})"
            if mfe_roe >= 0.24 and current_profit <= mfe_roe - 0.05 and current_profit >= 0.16:
                return f"exit_mm_sm_trail_t3 ( {orig_tag})"
            if mfe_roe >= 0.165 and current_profit <= 0.130 and current_profit >= 0.105:
                return f"exit_mm_sm_trail_t2 ( {orig_tag})"
            if mfe_roe >= 0.140 and current_profit <= 0.108 and current_profit >= 0.092:
                return f"exit_mm_sm_trail_t1 ( {orig_tag})"
            if mfe_roe >= 0.123 and current_profit <= 0.092 and current_profit >= 0.078:
                return f"exit_mm_sm_mfe_protect ( {orig_tag})"
            if current_profit >= 0.125 and dp is not None:
                df_pair, _ = dp.get_analyzed_dataframe(pair, timeframe)
                if len(df_pair) > 0:
                    rows = df_pair.loc[df_pair["date"] <= current_time]
                    if len(rows) > 0:
                        vw = rows.iloc[-1].get("mm_vwap_4h", np.nan)
                        if vw is not None and not np.isnan(float(vw)):
                            if (not trade.is_short) and current_rate >= float(vw):
                                return f"exit_mm_vwap_reversion ( {orig_tag})"
                            if trade.is_short and current_rate <= float(vw):
                                return f"exit_mm_vwap_reversion ( {orig_tag})"
            hard_sl = -0.22 if trade.is_short else -0.26
            if current_profit <= hard_sl:
                return f"exit_mm_sm_hard_sl ( {orig_tag})"
            if dur_hours >= 18.0 and current_profit <= -0.05:
                return f"exit_mm_sm_timestop_18h ( {orig_tag})"
            if dur_hours >= 48.0:
                return f"exit_mm_sm_max_48h ( {orig_tag})"
            return None

        if is_opt_short:
            # 1. Short Exit v2 Adaptive Trailing Profit Lock (higher AvgWin, avoids +2.8% choke)
            if mfe_roe >= 0.30 and current_profit <= mfe_roe - 0.06 and current_profit >= 0.22:
                return f"exit_mm_trail_t4 ( {orig_tag})"
            if mfe_roe >= 0.20 and current_profit <= mfe_roe - 0.05 and current_profit >= 0.14:
                return f"exit_mm_trail_t3 ( {orig_tag})"
            if mfe_roe >= 0.145 and current_profit <= 0.110 and current_profit >= 0.088:
                return f"exit_mm_trail_t2 ( {orig_tag})"
            if mfe_roe >= 0.102 and current_profit <= 0.075 and current_profit >= 0.060:
                return f"exit_mm_trail_t1 ( {orig_tag})"
            if "853_MM_AI" in orig_tag:
                if mfe_roe >= 0.075 and current_profit <= 0.058 and current_profit >= 0.042:
                    return f"exit_mm_mfe_protect ( {orig_tag})"
            else:
                if mfe_roe >= 0.080 and current_profit <= 0.055 and current_profit >= 0.040:
                    return f"exit_mm_mfe_protect ( {orig_tag})"

            # 2. Mean-Reversion 4h VWAP Harvest once >= +8.5% ROE
            if current_profit >= 0.085 and dp is not None:
                df_pair, _ = dp.get_analyzed_dataframe(pair, timeframe)
                if len(df_pair) > 0:
                    rows = df_pair.loc[df_pair["date"] <= current_time]
                    if len(rows) > 0:
                        vw = rows.iloc[-1].get("mm_vwap_4h", np.nan)
                        if vw is not None and not np.isnan(float(vw)):
                            if current_rate <= float(vw):
                                return f"exit_mm_vwap_reversion ( {orig_tag})"

            # 3. Tighter Short Hard SL (-18% ROE + 12h timestop for 851_MM_AI; -28% ROE for 852/853)
            if "851_MM_AI" in orig_tag:
                if current_profit <= -0.18:
                    return f"exit_mm_short_hard_sl ( {orig_tag})"
                if dur_hours >= 12.0 and current_profit <= -0.05:
                    return f"exit_mm_short_timestop_12h ( {orig_tag})"
            elif current_profit <= -0.28:
                return f"exit_mm_short_hard_sl ( {orig_tag})"
            if dur_hours >= 72.0:
                return f"exit_mm_short_max_72h ( {orig_tag})"
            return None

        if is_opt_801:
            # Calibrated Exit for 801_MM_AI (preserves 7.0%+ bounce protection, raises lock band above +4.0%)
            if mfe_roe >= 0.30 and current_profit <= mfe_roe - 0.06 and current_profit >= 0.22:
                return f"exit_mm_trail_t4 ( {orig_tag})"
            if mfe_roe >= 0.20 and current_profit <= mfe_roe - 0.05 and current_profit >= 0.14:
                return f"exit_mm_trail_t3 ( {orig_tag})"
            if mfe_roe >= 0.13 and current_profit <= 0.095 and current_profit >= 0.075:
                return f"exit_mm_trail_t2 ( {orig_tag})"
            if mfe_roe >= 0.088 and current_profit <= 0.068 and current_profit >= 0.054:
                return f"exit_mm_trail_t1 ( {orig_tag})"
            if mfe_roe >= 0.070 and current_profit <= 0.056 and current_profit >= 0.040:
                return f"exit_mm_mfe_protect ( {orig_tag})"

            if current_profit >= 0.075 and dp is not None:
                df_pair, _ = dp.get_analyzed_dataframe(pair, timeframe)
                if len(df_pair) > 0:
                    rows = df_pair.loc[df_pair["date"] <= current_time]
                    if len(rows) > 0:
                        vw = rows.iloc[-1].get("mm_vwap_4h", np.nan)
                        if vw is not None and not np.isnan(float(vw)):
                            if current_rate >= float(vw):
                                return f"exit_mm_vwap_reversion ( {orig_tag})"

            if current_profit <= -0.20:
                return f"exit_mm_long_hard_sl ( {orig_tag})"
            if dur_hours >= 18.0 and current_profit <= -0.04:
                return f"exit_mm_long_timestop_18h ( {orig_tag})"
            if dur_hours >= 144.0:
                return f"exit_mm_long_max_144h ( {orig_tag})"
            return None

        if is_opt_802:
            if mfe_roe >= 0.30 and current_profit <= mfe_roe - 0.06 and current_profit >= 0.22:
                return f"exit_mm_trail_t4 ( {orig_tag})"
            if mfe_roe >= 0.20 and current_profit <= mfe_roe - 0.05 and current_profit >= 0.14:
                return f"exit_mm_trail_t3 ( {orig_tag})"
            if mfe_roe >= 0.13 and current_profit <= 0.095 and current_profit >= 0.075:
                return f"exit_mm_trail_t2 ( {orig_tag})"
            if mfe_roe >= 0.088 and current_profit <= 0.068 and current_profit >= 0.054:
                return f"exit_mm_trail_t1 ( {orig_tag})"
            if mfe_roe >= 0.070 and current_profit <= 0.056 and current_profit >= 0.040:
                return f"exit_mm_mfe_protect ( {orig_tag})"
            if current_profit >= 0.075 and dp is not None:
                df_pair, _ = dp.get_analyzed_dataframe(pair, timeframe)
                if len(df_pair) > 0:
                    rows = df_pair.loc[df_pair["date"] <= current_time]
                    if len(rows) > 0:
                        vw = rows.iloc[-1].get("mm_vwap_4h", np.nan)
                        if vw is not None and not np.isnan(float(vw)):
                            if current_rate >= float(vw):
                                return f"exit_mm_vwap_reversion ( {orig_tag})"
            if current_profit <= -0.22:
                return f"exit_mm_long_hard_sl ( {orig_tag})"
            if dur_hours >= 24.0 and current_profit <= -0.05:
                return f"exit_mm_long_timestop_24h ( {orig_tag})"
            if dur_hours >= 72.0:
                return f"exit_mm_long_max_72h ( {orig_tag})"
            return None

        if is_opt_803:
            # Calibrated Exit for 803_MM_AI (Liquidation Cascade Reclaim)
            if mfe_roe >= 0.30 and current_profit <= mfe_roe - 0.06 and current_profit >= 0.22:
                return f"exit_mm_trail_t4 ( {orig_tag})"
            if mfe_roe >= 0.20 and current_profit <= mfe_roe - 0.05 and current_profit >= 0.14:
                return f"exit_mm_trail_t3 ( {orig_tag})"
            if mfe_roe >= 0.13 and current_profit <= 0.095 and current_profit >= 0.075:
                return f"exit_mm_trail_t2 ( {orig_tag})"
            if mfe_roe >= 0.088 and current_profit <= 0.068 and current_profit >= 0.054:
                return f"exit_mm_trail_t1 ( {orig_tag})"
            if mfe_roe >= 0.072 and current_profit <= 0.056 and current_profit >= 0.042:
                return f"exit_mm_mfe_protect ( {orig_tag})"

            if current_profit >= 0.080 and dp is not None:
                df_pair, _ = dp.get_analyzed_dataframe(pair, timeframe)
                if len(df_pair) > 0:
                    rows = df_pair.loc[df_pair["date"] <= current_time]
                    if len(rows) > 0:
                        vw = rows.iloc[-1].get("mm_vwap_4h", np.nan)
                        if vw is not None and not np.isnan(float(vw)):
                            if current_rate >= float(vw):
                                return f"exit_mm_vwap_reversion ( {orig_tag})"

            if current_profit <= -0.24:
                return f"exit_mm_long_hard_sl ( {orig_tag})"
            if dur_hours >= 24.0 and current_profit <= -0.05:
                return f"exit_mm_long_timestop_24h ( {orig_tag})"
            if dur_hours >= 144.0:
                return f"exit_mm_long_max_144h ( {orig_tag})"
            return None

        # 1. Exit v1 Adaptive Trailing Profit Lock (untouched for 851)
        if mfe_roe >= 0.30 and current_profit <= mfe_roe - 0.06 and current_profit >= 0.22:
            return f"exit_mm_trail_t4 ( {orig_tag})"
        if mfe_roe >= 0.20 and current_profit <= mfe_roe - 0.05 and current_profit >= 0.14:
            return f"exit_mm_trail_t3 ( {orig_tag})"
        if mfe_roe >= 0.13 and current_profit <= 0.095 and current_profit >= 0.075:
            return f"exit_mm_trail_t2 ( {orig_tag})"
        if mfe_roe >= 0.088 and current_profit <= 0.065 and current_profit >= 0.052:
            return f"exit_mm_trail_t1 ( {orig_tag})"
        if mfe_roe >= 0.070 and current_profit <= 0.045 and current_profit >= 0.028:
            return f"exit_mm_mfe_protect ( {orig_tag})"

        # 2. Mean-Reversion 4h VWAP Harvest once >= +7.5% ROE
        if current_profit >= 0.075 and dp is not None:
            df_pair, _ = dp.get_analyzed_dataframe(pair, timeframe)
            if len(df_pair) > 0:
                rows = df_pair.loc[df_pair["date"] <= current_time]
                if len(rows) > 0:
                    vw = rows.iloc[-1].get("mm_vwap_4h", np.nan)
                    if vw is not None and not np.isnan(float(vw)):
                        if (not trade.is_short) and current_rate >= float(vw):
                            return f"exit_mm_vwap_reversion ( {orig_tag})"
                        if trade.is_short and current_rate <= float(vw):
                            return f"exit_mm_vwap_reversion ( {orig_tag})"

        # 3. Hard SL & Max Duration
        if trade.is_short:
            if current_profit <= -0.34:
                return f"exit_mm_short_hard_sl ( {orig_tag})"
            if dur_hours >= 72.0:
                return f"exit_mm_short_max_72h ( {orig_tag})"
        elif "802_MM_AI" in orig_tag:
            if current_profit <= -0.32:
                return f"exit_mm_long_hard_sl ( {orig_tag})"
            if dur_hours >= 144.0:
                return f"exit_mm_long_max_144h ( {orig_tag})"
        else:
            if current_profit <= -0.36:
                return f"exit_mm_long_hard_sl ( {orig_tag})"
            if dur_hours >= 144.0:
                return f"exit_mm_long_max_144h ( {orig_tag})"

        return None
