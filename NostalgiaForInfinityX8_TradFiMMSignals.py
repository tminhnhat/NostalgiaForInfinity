# -*- coding: utf-8 -*-
"""
NostalgiaForInfinityX8_TradFiMMSignals
Version: v1.8.0 (commodity hour guard, 953 ret24 guard, same-side cap config, exit profiles)
Market-Maker (Nhà cái) / Capital-Flow (Dòng tiền) / Liquidity (Thanh khoản)
Signal & Exit Engine dedicated to Binance TradFi Perpetuals (TRADIFI_PERPETUAL + RWA).

Long Tags (901-904):
  - 901_TF_SFP_L: Session/Off-Hours Liquidity Sweep & Reclaim (Stop-Hunt Below 12h/24h Low)
  - 902_TF_ABS_L: Institutional Absorption & Bullish CVD Divergence at Deep VWAP Discount
  - 903_TF_FLS_L: Leverage/OI Flush + Funding Reset + Taker Buy Reclaim
  - 904_TF_NYO_L: Cash-Session Open Institutional Flow Continuation Pullback to 4h VWAP

Short Tags (951-954):
  - 951_TF_SFP_S: Liquidity Sweep & Bull-Trap Rejection Above 12h/24h High
  - 952_TF_DST_S: Institutional Distribution & Bearish CVD Divergence at Stretched VWAP
  - 953_TF_SQZ_S: Over-Crowded Funding / Short-Squeeze Exhaustion + Taker Sell Flip
  - 954_TF_GAP_S: Off-Hours / Weekend Retail Premium Fade Back to VWAP
"""
from __future__ import annotations

import logging
import pickle
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Set

import numpy as np
import pandas as pd
from pandas import DataFrame
import talib.abstract as ta

from BinanceMMDataProvider import BinanceMMDataProvider

log = logging.getLogger(__name__)

# =============================================================================
# Complete Binance TradFi Perpetuals Registry (251+ active TRADIFI_PERPETUAL + RWA)
# =============================================================================
TRADIFI_COMMODITIES: Set[str] = {
    "XAU", "XAG", "XPT", "XPD", "CL", "BZ", "NATGAS", "COPPER", "PAXG", "XAUT",
    "USO", "NG", "XCU",
}

TRADIFI_CRYPTO_PROXIES: Set[str] = {
    "MSTR", "MSTU", "COIN", "CRCL", "HOOD", "MARA", "IREN", "HUT",
    "IBIT", "BITO", "BMNR", "CYPH", "STRC",
}

TRADIFI_LEVERAGED_ETFS: Set[str] = {
    "SOXL", "SOXS", "TQQQ", "SQQQ", "NVDL", "TSLL", "AMDL", "TMF", "TBT",
    "TZA", "UVXY", "SPXL", "KORU", "SNXX", "MUU", "MVLL", "STXX",
    "CSOPSAMSUNG2L", "CSOPSKHYNIX2L", "SKUU", "SKDD", "AGPU", "INTW",
}

TRADIFI_ASIA_EQUITIES: Set[str] = {
    "SAMSUNG", "SAMSUNGEM", "SKHYNIX", "SKHY", "HYUNDAI", "NAVER", "HANMI",
    "LGELECTRONICS", "KODEX200", "EWY", "EWJ", "EWT",
    "BYD", "TENCENT", "XIAOMI", "MEITUAN", "KUAISHOU", "POPMART", "GIGADEV",
    "MINIMAX", "ZHIPU", "ZHONGJI", "HK0625", "HK0700", "HK0992", "HK1810", "HK1888",
    "CXMT", "UNITREE", "ASE", "FOXCONN", "MEDIATEK", "SONY",
    "DRAM", "CBRS", "BSP",
}

TRADIFI_FX: Set[str] = {"USDBRL", "USDEX"}

TRADIFI_PREMARKET: Set[str] = {"OPENAI", "ANTHROPIC", "MOONSHOT", "OURA"}

TRADIFI_US_EQUITIES: Set[str] = {
    "AAOI", "AAPL", "ABBV", "ACN", "ADBE", "AKAM", "ALAB", "AMAT", "AMC", "AMD",
    "AMGN", "AMZN", "ANET", "ANT", "APLD", "APP", "ARM", "ARTY", "ASML", "ASTS",
    "AVGO", "AXTI", "BABA", "BAC", "BBX", "BE", "BNC", "BOT", "BRKB", "BWET",
    "BX", "CAT", "CCJ", "CEG", "CIEN", "COHR", "COST", "CRDO", "CRM", "CRML",
    "CRWD", "CRWV", "CSCO", "CVNA", "DDOG", "DELL", "DIS", "DJT", "DKNG", "EBAY",
    "EIDO", "EQT", "ETN", "EWZ", "EWZS", "FLEX", "FLNC", "FRHC", "FWDI", "GDX",
    "GEV", "GLW", "GME", "GOOGL", "GPRO", "GS", "GTLB", "HD", "HIMS", "HPE",
    "IBKR", "IBM", "IGV", "INTC", "IONQ", "IWM", "JNJ", "JPM", "KLAC",
    "KO", "KSTR", "LITE", "LLY", "LRCX", "LYTE", "MCD", "MDB", "MDT", "MELI",
    "META", "MP", "MRK", "MRNA", "MRVL", "MSFT", "MU", "NBIS", "NET", "NFLX",
    "NIO", "NKE", "NOK", "NOW", "NU", "NVDA", "NVO", "OKLO", "ONDS", "ORCL",
    "OXY", "PANW", "PATH", "PAYP", "PDD", "PENG", "PFE", "PLTR", "PYPL", "QCOM",
    "QNTX", "QQQ", "RAM", "RDDT", "RDW", "RIVN", "RKLB", "RUM", "SECZ", "SHAZ",
    "SHOP", "SMCI", "SMH", "SMR", "SNDK", "SNOW", "SNPS", "SOFI", "SOXX", "SPCX",
    "SPY", "STM", "TEAM", "TEM", "TER", "TSLA", "TSM", "TTWO", "TWLO", "TWST",
    "TXN", "UBER", "UNH", "URNM", "USAR", "V", "VKTX", "VRT", "VST", "WDC",
    "WEN", "WMT", "XBI", "XLE", "XOM", "ZCSH", "ZM", "ZS",
}

ALL_TRADIFI_BASES: Set[str] = (
    TRADIFI_COMMODITIES
    | TRADIFI_CRYPTO_PROXIES
    | TRADIFI_LEVERAGED_ETFS
    | TRADIFI_ASIA_EQUITIES
    | TRADIFI_FX
    | TRADIFI_PREMARKET
    | TRADIFI_US_EQUITIES
)

ASSET_CLASS_PARAMS: Dict[str, dict] = {
    "COMMODITY": {
        "min_atr_pct": 0.0004,
        "max_atr_pct": 0.0085,
        "btc_gate": False,
        "vwap_z_entry": 1.15,
        "min_qvol_1h": 150_000.0,
        "min_qvol_24h": 500_000.0,
    },
    "FX": {
        "min_atr_pct": 0.0003,
        "max_atr_pct": 0.0065,
        "btc_gate": False,
        "vwap_z_entry": 1.15,
        "min_qvol_1h": 100_000.0,
        "min_qvol_24h": 200_000.0,
    },
    "US_EQUITY": {
        "min_atr_pct": 0.0005,
        "max_atr_pct": 0.0120,
        "btc_gate": False,
        "vwap_z_entry": 1.25,
        "min_qvol_1h": 250_000.0,
        "min_qvol_24h": 500_000.0,
    },
    "ASIA_EQUITY": {
        "min_atr_pct": 0.0005,
        "max_atr_pct": 0.0120,
        "btc_gate": False,
        "vwap_z_entry": 1.25,
        "min_qvol_1h": 200_000.0,
        "min_qvol_24h": 250_000.0,
    },
    "PREMARKET": {
        "min_atr_pct": 0.0008,
        "max_atr_pct": 0.0180,
        "btc_gate": False,
        "vwap_z_entry": 1.35,
        "min_qvol_1h": 200_000.0,
        "min_qvol_24h": 300_000.0,
    },
    "CRYPTO_PROXY": {
        "min_atr_pct": 0.0010,
        "max_atr_pct": 0.0160,
        "btc_gate": True,
        "vwap_z_entry": 1.35,
        "min_qvol_1h": 300_000.0,
        "min_qvol_24h": 500_000.0,
    },
    "LEVERAGED_ETF": {
        "min_atr_pct": 0.0010,
        "max_atr_pct": 0.0220,
        "btc_gate": False,
        "vwap_z_entry": 1.40,
        "min_qvol_1h": 150_000.0,
        "min_qvol_24h": 300_000.0,
    },
}

CORRELATION_CLUSTERS: Dict[str, Set[str]] = {
    "GOLD": {"XAU", "PAXG", "XAUT"},
    "OIL": {"CL", "BZ"},
    "US_SEMI": {"NVDA", "NVDL", "AMD", "AMDL", "SOXL", "SOXS", "SOXX", "SMH", "TSM", "ASML", "AVGO"},
    "KR_SEMI": {"SAMSUNG", "CSOPSAMSUNG2L", "SKHYNIX", "SKHY", "CSOPSKHYNIX2L", "KORU", "EWY", "DRAM"},
    "BTC_PROXY": {"MSTR", "MSTU", "COIN", "CRCL", "IBIT", "BITO", "MARA", "IREN", "HUT"},
    "NASDAQ": {"QQQ", "TQQQ", "SQQQ"},
    "SP500": {"SPY", "SPXL"},
}

TRADFI_EXIT_CFG_KEYS = (
    "hard_sl",
    "timestop_hours",
    "timestop_roe",
    "max_hours",
    "vwap_early_profit",
    "vwap_early_hours",
    "vwap_target_roe",
    "vwap_late_roe",
    "vwap_late_hours",
    "mfe_protect_enable",
    "mfe_protect_mfe",
    "mfe_protect_hi",
    "mfe_protect_lo",
)

TRADFI_MEANREV_TAGS: Set[str] = {
    "901_TF_SFP_L", "902_TF_ABS_L", "951_TF_SFP_S", "952_TF_DST_S",
    "953_TF_SQZ_S", "954_TF_GAP_S", "907_TF_COM_L",
}

TRADFI_TREND_TAGS: Set[str] = {
    "903_TF_FLS_L", "904_TF_NYO_L", "905_TF_PBK_L",
    "955_TF_PBK_S", "956_TF_DIV_S", "957_TF_SWP24_S",
}


def extract_base_symbol(pair: str) -> str:
    """Extract base ticker from Freqtrade pair, e.g. 'XAU/USDT:USDT' -> 'XAU'."""
    return pair.split("/")[0].strip().upper()


def classify_tradfi_asset(pair: str) -> str:
    """Classify a Binance TradFi pair into its microstructure asset class."""
    base = extract_base_symbol(pair)
    if base in TRADIFI_COMMODITIES:
        return "COMMODITY"
    if base in TRADIFI_FX:
        return "FX"
    if base in TRADIFI_LEVERAGED_ETFS:
        return "LEVERAGED_ETF"
    if base in TRADIFI_CRYPTO_PROXIES:
        return "CRYPTO_PROXY"
    if base in TRADIFI_ASIA_EQUITIES:
        return "ASIA_EQUITY"
    if base in TRADIFI_PREMARKET:
        return "PREMARKET"
    return "US_EQUITY"


def get_correlation_cluster(pair: str) -> Optional[str]:
    """Return correlation cluster name for a TradFi pair, or None if unclustered."""
    base = extract_base_symbol(pair)
    for cluster, members in CORRELATION_CLUSTERS.items():
        if base in members:
            return cluster
    return None


class NostalgiaForInfinityX8_TradFiMMSignals:
    """Market-Maker & Liquidity signal generator for Binance TradFi Perpetuals."""

    def __init__(self, config: Optional[dict] = None) -> None:
        self.config = config or {}
        nfi_params = self.config.get("nfi_parameters", {}) if isinstance(self.config, dict) else {}

        self.enable_long: bool = bool(
            self.config.get("tradfi_enable_long", nfi_params.get("tradfi_enable_long", True))
        )
        self.enable_short: bool = bool(
            self.config.get("tradfi_enable_short", nfi_params.get("tradfi_enable_short", True))
        )
        self.include_leveraged_etfs: bool = bool(
            self.config.get("tradfi_include_leveraged_etfs", nfi_params.get("tradfi_include_leveraged_etfs", False))
        )

        self.tag_toggles: Dict[str, bool] = {
            "901": True,
            "902": True,
            "903": True,
            "904": True,
            "905": True,
            "906": True,
            "907": True,
            "951": True,
            "952": True,
            "953": True,
            "954": True,
            "955": True,
            "956": True,
            "957": True,
        }
        overrides = self.config.get("mm_tradfi_toggles", nfi_params.get("mm_tradfi_toggles", {}))
        if isinstance(overrides, dict):
            for k, v in overrides.items():
                if str(k) in self.tag_toggles:
                    self.tag_toggles[str(k)] = bool(v)

        self.tradfi_long_tags: List[str] = [
            "901_TF_SFP_L", "902_TF_ABS_L", "903_TF_FLS_L", "904_TF_NYO_L",
            "905_TF_PBK_L", "906_TF_DIV_L", "907_TF_COM_L",
        ]
        self.tradfi_short_tags: List[str] = [
            "951_TF_SFP_S", "952_TF_DST_S", "953_TF_SQZ_S", "954_TF_GAP_S",
            "955_TF_PBK_S", "956_TF_DIV_S", "957_TF_SWP24_S",
        ]
        self.all_tradfi_tags: List[str] = self.tradfi_long_tags + self.tradfi_short_tags
        self.data_provider = BinanceMMDataProvider()

        exit_cfg = self.config.get("tradfi_exit_config", nfi_params.get("tradfi_exit_config", {}))
        self.exit_cfg: Dict[str, float] = self._parse_exit_cfg(exit_cfg)
        profiles = self.config.get(
            "tradfi_exit_profiles", nfi_params.get("tradfi_exit_profiles", {})
        )
        self.exit_profiles: Dict[str, dict] = profiles if isinstance(profiles, dict) else {}

        self.commodity_max_hour: int = int(
            self.config.get(
                "tradfi_commodity_max_hour",
                nfi_params.get("tradfi_commodity_max_hour", 24),
            ) or 24
        )
        _ret24_953 = self.config.get(
            "tradfi_953_max_ret24", nfi_params.get("tradfi_953_max_ret24")
        )
        self.ret_953_max_ret24: Optional[float] = (
            float(_ret24_953) if _ret24_953 is not None else None
        )

        self.use_ai_gatekeeper: bool = bool(
            self.config.get("tradfi_use_ai_gatekeeper", nfi_params.get("tradfi_use_ai_gatekeeper", False))
        )
        self.use_legacy_ai_conditions: bool = bool(
            self.config.get(
                "tradfi_use_legacy_ai_conditions",
                nfi_params.get("tradfi_use_legacy_ai_conditions", False),
            )
        )
        self.long_ai_path: str = str(
            self.config.get(
                "tradfi_long_ai_model",
                nfi_params.get("tradfi_long_ai_model", "user_data/models/tradfi_long_gatekeeper_v1.pkl"),
            )
        )
        self.short_ai_path: str = str(
            self.config.get(
                "tradfi_short_ai_model",
                nfi_params.get("tradfi_short_ai_model", "user_data/models/tradfi_short_gatekeeper_v1.pkl"),
            )
        )
        raw_ai_th = self.config.get("tradfi_ai_thresholds", nfi_params.get("tradfi_ai_thresholds", {}))
        self.ai_thresholds: Dict[str, Dict[int, float]] = {"long": {}, "short": {}}
        if isinstance(raw_ai_th, dict):
            if "long" in raw_ai_th or "short" in raw_ai_th:
                for side in ("long", "short"):
                    src = raw_ai_th.get(side)
                    if isinstance(src, dict):
                        self.ai_thresholds[side] = {int(k): float(v) for k, v in src.items()}
            else:
                parsed = {int(k): float(v) for k, v in raw_ai_th.items()}
                self.ai_thresholds["long"] = dict(parsed)
                self.ai_thresholds["short"] = dict(parsed)
        self.long_ai = self._load_model(self.long_ai_path)
        self.short_ai = self._load_model(self.short_ai_path)

    @staticmethod
    def _parse_exit_cfg(raw: Optional[dict]) -> Dict[str, float]:
        out: Dict[str, float] = {}
        if not isinstance(raw, dict):
            return out
        for _key in TRADFI_EXIT_CFG_KEYS:
            _val = raw.get(_key)
            if _val is not None:
                try:
                    out[_key] = float(_val)
                except (TypeError, ValueError):
                    pass
        return out

    def get_exit_cfg_for_tag(self, entry_tag: Optional[str]) -> Dict[str, float]:
        cfg = dict(self.exit_cfg)
        if not isinstance(self.exit_profiles, dict) or not self.exit_profiles:
            return cfg
        tag_str = str(entry_tag or "")
        tokens = set(tag_str.split())
        if tokens & TRADFI_MEANREV_TAGS and isinstance(self.exit_profiles.get("meanrev"), dict):
            cfg.update(self._parse_exit_cfg(self.exit_profiles["meanrev"]))
        if tokens & TRADFI_TREND_TAGS and isinstance(self.exit_profiles.get("trend"), dict):
            cfg.update(self._parse_exit_cfg(self.exit_profiles["trend"]))
        for key, prof in self.exit_profiles.items():
            if key in ("meanrev", "trend") or not isinstance(prof, dict):
                continue
            if key in tokens or key in tag_str:
                cfg.update(self._parse_exit_cfg(prof))
        return cfg

    @staticmethod
    def _load_model(path_str: str) -> Optional[dict]:
        for base in [Path("."), Path("/freqtrade"), Path("/content/NostalgiaForInfinity")]:
            p = base / path_str
            if p.exists():
                try:
                    with open(p, "rb") as f:
                        obj = pickle.load(f)
                    log.info("Loaded TradFi AI Gatekeeper from %s (OOS AUC=%.4f)", p, float(obj.get("auc_oos", 0.0)))
                    return obj
                except Exception as e:
                    log.warning("Failed loading TradFi AI model %s: %s", p, e)
        return None

    @staticmethod
    def is_tradfi_pair(pair: str) -> bool:
        return extract_base_symbol(pair) in ALL_TRADIFI_BASES

    def populate_indicators(
        self,
        dataframe: DataFrame,
        metadata: dict,
        dp=None,
        is_live_mode: bool = False,
        timeframe: str = "5m",
    ) -> DataFrame:
        df = dataframe
        pair = (metadata or {}).get("pair", "")
        eps = 1e-10
        bph = 4 if timeframe == "15m" else (1 if timeframe == "1h" else 12)
        b4h = 4 * bph
        b12h = 12 * bph
        b24h = 24 * bph
        df["_tf_bph"] = np.int16(bph)

        # 1. Offline enriched MM parquet merge (real taker buy, OI, funding, top trader L/S)
        if not is_live_mode and pair and "taker_buy_quote_volume" not in df.columns:
            df = self.data_provider.merge_offline_enriched(df, pair)

        # 2. Order-flow & candle microstructure features (with OHLCV proxy fallback)
        if "quote_volume" in df.columns and df["quote_volume"].notna().any():
            qvol = df["quote_volume"].fillna(df["volume"] * df["close"])
        else:
            qvol = df["volume"] * df["close"]
        df["mm_quote_vol_1h"] = qvol.rolling(bph, min_periods=1).sum().astype(np.float32)
        df["mm_quote_vol_24h"] = qvol.rolling(b24h, min_periods=1).sum().astype(np.float32)
        df["mm_empty_ratio_24h"] = (
            (df["volume"] <= 0).astype(np.float32).rolling(b24h, min_periods=1).mean().fillna(0.0).astype(np.float32)
        )

        candle_range = (df["high"] - df["low"]).clip(lower=eps)
        clv = ((df["close"] - df["low"]) / candle_range).clip(0.0, 1.0)
        if "taker_buy_quote_volume" in df.columns and df["taker_buy_quote_volume"].notna().any():
            tb_ratio = (df["taker_buy_quote_volume"] / qvol.clip(lower=eps)).fillna(clv).clip(0.0, 1.0)
        else:
            tb_ratio = clv
        df["real_taker_buy_ratio"] = tb_ratio.astype(np.float32)

        buy_vol = df["volume"] * tb_ratio
        sell_vol = df["volume"] * (1.0 - tb_ratio)
        bar_delta = buy_vol - sell_vol
        vol_ma_4h = df["volume"].rolling(b4h, min_periods=max(4, b4h // 4)).mean().clip(lower=eps)
        qvol_ma_4h = qvol.rolling(b4h, min_periods=max(4, b4h // 4)).mean().clip(lower=eps)

        df["mm_rvol"] = (qvol / qvol_ma_4h).astype(np.float32)
        df["mm_lower_wick_ratio"] = ((np.minimum(df["open"], df["close"]) - df["low"]) / candle_range).astype(np.float32)
        df["mm_upper_wick_ratio"] = ((df["high"] - np.maximum(df["open"], df["close"])) / candle_range).astype(np.float32)

        body_pct = ((df["close"] - df["open"]).abs() / df["close"].clip(lower=eps)).clip(lower=0.0002)
        df["mm_absorption"] = (df["mm_rvol"] / (body_pct / 0.002)).astype(np.float32)

        cvd_1h = bar_delta.rolling(bph, min_periods=1).sum()
        cvd_4h = bar_delta.rolling(b4h, min_periods=1).sum()
        df["real_cvd_12_norm"] = (cvd_1h / (vol_ma_4h * bph)).astype(np.float32)
        df["real_cvd_48_norm"] = (cvd_4h / (vol_ma_4h * b4h)).astype(np.float32)
        prev_cvd_low_4h = cvd_4h.rolling(b4h, min_periods=max(4, b4h // 4)).min().shift(1)
        prev_cvd_high_4h = cvd_4h.rolling(b4h, min_periods=max(4, b4h // 4)).max().shift(1)
        df["real_cvd_div_long"] = ((cvd_4h - prev_cvd_low_4h) / (vol_ma_4h * b4h)).fillna(0.0).astype(np.float32)
        df["real_cvd_div_short"] = ((prev_cvd_high_4h - cvd_4h) / (vol_ma_4h * b4h)).fillna(0.0).astype(np.float32)

        # 3. Volatility, VWAP Z-scores & 12h/24h Liquidity Swing Pools
        atr_14 = ta.ATR(df, timeperiod=14)
        df["mm_atr_pct"] = (atr_14 / df["close"].clip(lower=eps)).fillna(0.0).astype(np.float32)

        typical = (df["high"] + df["low"] + df["close"]) / 3.0
        pv = typical * df["volume"]
        vwap_4h = pv.rolling(b4h, min_periods=max(4, b4h // 4)).sum() / df["volume"].rolling(b4h, min_periods=max(4, b4h // 4)).sum().clip(lower=eps)
        vwap_24h = pv.rolling(b24h, min_periods=max(8, b24h // 12)).sum() / df["volume"].rolling(b24h, min_periods=max(8, b24h // 12)).sum().clip(lower=eps)
        df["mm_vwap_4h"] = vwap_4h.astype(np.float32)
        std_4h = (df["close"] - vwap_4h).rolling(b4h, min_periods=max(4, b4h // 4)).std().clip(lower=eps)
        std_24h = (df["close"] - vwap_24h).rolling(b24h, min_periods=max(8, b24h // 12)).std().clip(lower=eps)
        df["mm_vwap_z_4h"] = ((df["close"] - vwap_4h) / std_4h).fillna(0.0).astype(np.float32)
        df["mm_vwap_z_24h"] = ((df["close"] - vwap_24h) / std_24h).fillna(0.0).astype(np.float32)
        df["mm_dist_vwap_24h"] = ((df["close"] - vwap_24h) / vwap_24h.clip(lower=eps)).fillna(0.0).astype(np.float32)

        sw_low_24h = df["low"].rolling(b24h, min_periods=max(12, b24h // 6)).min().shift(1)
        sw_high_24h = df["high"].rolling(b24h, min_periods=max(12, b24h // 6)).max().shift(1)
        df["mm_prev_sw_low_24h"] = sw_low_24h.astype(np.float32)
        df["mm_prev_sw_high_24h"] = sw_high_24h.astype(np.float32)
        df["mm_prev_sw_low_12h"] = df["low"].rolling(b12h, min_periods=max(6, b12h // 6)).min().shift(1).astype(np.float32)
        df["mm_prev_sw_high_12h"] = df["high"].rolling(b12h, min_periods=max(6, b12h // 6)).max().shift(1).astype(np.float32)
        df["mm_dist_swing_low_24h"] = ((df["close"] - sw_low_24h) / df["close"].clip(lower=eps)).fillna(0.05).astype(np.float32)
        df["mm_dist_swing_high_24h"] = ((sw_high_24h - df["close"]) / df["close"].clip(lower=eps)).fillna(0.05).astype(np.float32)
        df["mm_close_pos_24h"] = ((df["close"] - sw_low_24h) / (sw_high_24h - sw_low_24h).clip(lower=eps)).clip(0.0, 1.0).fillna(0.5).astype(np.float32)

        # 3b. Multi-horizon returns, volatility regime, Bollinger & MFI features (for LightGBM Gatekeeper)
        df["mm_ret_5m"] = df["close"].pct_change(1).fillna(0.0).astype(np.float32)
        df["mm_ret_15m"] = df["close"].pct_change(max(1, bph // 4)).fillna(0.0).astype(np.float32)
        df["mm_ret_1h"] = df["close"].pct_change(bph).fillna(0.0).astype(np.float32)
        df["mm_ret_4h"] = df["close"].pct_change(b4h).fillna(0.0).astype(np.float32)
        df["mm_ret_24h"] = df["close"].pct_change(b24h).fillna(0.0).astype(np.float32)
        df["mm_vol_surge_3"] = (qvol.rolling(3, min_periods=1).mean() / qvol_ma_4h).fillna(1.0).astype(np.float32)
        atr_ma_24h = atr_14.rolling(b24h, min_periods=max(8, b24h // 12)).mean().clip(lower=eps)
        df["mm_atr_regime"] = (atr_14 / atr_ma_24h).fillna(1.0).astype(np.float32)
        bb_mid = df["close"].rolling(20, min_periods=10).mean()
        bb_std = df["close"].rolling(20, min_periods=10).std().clip(lower=eps)
        df["mm_bb_z_20"] = ((df["close"] - bb_mid) / bb_std).fillna(0.0).astype(np.float32)
        df["mm_bb_width_20"] = ((4.0 * bb_std) / bb_mid.clip(lower=eps)).fillna(0.01).astype(np.float32)
        df["mm_mfi_14"] = ta.MFI(df, timeperiod=14).fillna(50.0).astype(np.float32)
        class_map = {
            "COMMODITY": 0.0, "FX": 1.0, "US_EQUITY": 2.0,
            "ASIA_EQUITY": 3.0, "PREMARKET": 4.0, "CRYPTO_PROXY": 5.0, "LEVERAGED_ETF": 6.0,
        }
        df["tf_asset_class_id"] = np.float32(class_map.get(classify_tradfi_asset(pair), 2.0))
        df["mm_setup_type"] = np.float32(0.0)

        # 4. Causal 15m & 1h Resampled Trend / Momentum
        orig_dt = pd.to_datetime(df["date"], utc=True).astype("datetime64[ns, UTC]")
        d_idx = pd.DataFrame({"close": df["close"].to_numpy()}, index=orig_dt)

        if timeframe == "15m":
            df["mm_rsi_15m"] = ta.RSI(df, timeperiod=14).shift(1).fillna(50.0).astype(np.float32)
        else:
            df15 = d_idx["close"].resample("15min").last().dropna().to_frame("close")
            df15["mm_rsi_15m"] = ta.RSI(df15, timeperiod=14).shift(1)
            df15 = df15[["mm_rsi_15m"]].reset_index().rename(columns={"date": "_dt", "index": "_dt"})
            df15["_dt"] = pd.to_datetime(df15["_dt"], utc=True).astype("datetime64[ns, UTC]")

        df1h = d_idx["close"].resample("1h").last().dropna().to_frame("close")
        df1h["mm_rsi_1h"] = ta.RSI(df1h, timeperiod=14).shift(1)
        e50 = ta.EMA(df1h, timeperiod=50)
        e200 = ta.EMA(df1h, timeperiod=200)
        df1h["mm_ema200_1h"] = e200.shift(1)
        df1h["mm_ema50_slope_1h"] = ((e50 - e50.shift(4)) / e50.shift(4).clip(lower=eps)).shift(1)
        df1h = df1h[["mm_rsi_1h", "mm_ema200_1h", "mm_ema50_slope_1h"]].reset_index().rename(columns={"date": "_dt", "index": "_dt"})
        df1h["_dt"] = pd.to_datetime(df1h["_dt"], utc=True).astype("datetime64[ns, UTC]")

        tmp = pd.DataFrame({"_dt": orig_dt})
        if timeframe != "15m":
            m15 = pd.merge_asof(tmp, df15, on="_dt", direction="backward")
            df["mm_rsi_15m"] = m15["mm_rsi_15m"].fillna(50.0).to_numpy(dtype=np.float32)
        m1h = pd.merge_asof(tmp, df1h, on="_dt", direction="backward")
        df["mm_rsi_1h"] = m1h["mm_rsi_1h"].fillna(50.0).to_numpy(dtype=np.float32)
        e200_arr = m1h["mm_ema200_1h"].to_numpy(dtype=np.float64)
        df["mm_dist_ema200_1h"] = np.where(
            np.isfinite(e200_arr) & (e200_arr > 0),
            (df["close"].to_numpy(dtype=np.float64) - e200_arr) / np.maximum(e200_arr, eps),
            0.0,
        ).astype(np.float32)
        df["mm_ema50_slope_1h"] = m1h["mm_ema50_slope_1h"].fillna(0.0).to_numpy(dtype=np.float32)

        # 5. TradFi Session Flags (UTC)
        hour_utc = orig_dt.dt.hour
        min_utc = orig_dt.dt.minute
        dow_utc = orig_dt.dt.dayofweek  # 0=Mon..4=Fri, 5=Sat, 6=Sun
        is_weekday = dow_utc < 5
        df["tf_is_weekday"] = is_weekday.astype(np.int8)
        df["tf_is_fri_close"] = ((dow_utc == 4) & (hour_utc >= 19)).astype(np.int8)
        df["tf_is_mon_reopen"] = ((dow_utc == 0) & (hour_utc < 3)).astype(np.int8)
        df["tf_is_us_open_drive"] = (
            is_weekday & (((hour_utc == 13) & (min_utc >= 30)) | ((hour_utc == 14) & (min_utc < 30)))
        ).astype(np.int8)
        df["tf_in_us_session"] = (is_weekday & (hour_utc >= 13) & (hour_utc <= 20)).astype(np.int8)
        df["tf_in_asia_session"] = (is_weekday & (hour_utc >= 0) & (hour_utc <= 7)).astype(np.int8)
        df["tf_in_metals_session"] = (is_weekday & (hour_utc >= 7) & (hour_utc <= 16)).astype(np.int8)
        df["tf_is_off_hours"] = (~(is_weekday & ((hour_utc >= 13) & (hour_utc <= 20)))).astype(np.int8)
        df["tf_hour_utc"] = hour_utc.astype(np.int8)

        # 6. BTC Context (used ONLY for CRYPTO_PROXY pairs)
        if dp is not None and classify_tradfi_asset(pair) == "CRYPTO_PROXY":
            btc_pair = "BTC/USDT:USDT" if ":USDT" in pair else "BTC/USDT"
            btc_df = dp.get_pair_dataframe(pair=btc_pair, timeframe=timeframe)
            if btc_df is not None and len(btc_df) > max(15, bph + 2):
                bdf = pd.DataFrame({
                    "_dt": pd.to_datetime(btc_df["date"], utc=True).astype("datetime64[ns, UTC]"),
                    "btc_ret_1h": btc_df["close"].pct_change(bph).shift(1).to_numpy(),
                }).sort_values("_dt")
                mb = pd.merge_asof(tmp, bdf, on="_dt", direction="backward")
                df["btc_ret_1h"] = mb["btc_ret_1h"].fillna(0.0).to_numpy(dtype=np.float32)

        # Ensure optional enriched columns exist with safe defaults
        for col, default_val in [
            ("btc_ret_1h", 0.0),
            ("funding_rate", 0.0),
            ("funding_rate_z", 0.0),
            ("log_oi_usdt", np.nan),
            ("oi_chg_15m", np.nan),
            ("oi_chg_1h", np.nan),
            ("oi_chg_4h", np.nan),
            ("oi_to_vol_ratio", np.nan),
            ("top_pos_ls", np.nan),
            ("retail_ls", np.nan),
            ("whale_vs_retail_div", np.nan),
            ("top_pos_ls_chg_1h", np.nan),
            ("metrics_taker_ls", np.nan),
        ]:
            if col not in df.columns:
                df[col] = np.float32(default_val)

        return df

    def _apply_live_snapshot(self, df: DataFrame, pair: str) -> None:
        last_idx = df.index[-1]
        snap = self.data_provider.fetch_live_snapshot(
            pair, float(df.at[last_idx, "mm_quote_vol_1h"]), include_extra=False
        )
        for k, v in snap.items():
            if k in df.columns and not np.isnan(v):
                df.at[last_idx, k] = np.float32(v)

    def _compute_tiered_volume_guard(self, df: DataFrame, params: dict) -> pd.Series:
        """3-tier liquidity filter modeled after main: 24h integrity/macro, 1h active, bar-level guard."""
        return (
            (df["volume"] > 0)
            & (df["high"] > df["low"])
            & (df["mm_empty_ratio_24h"] <= 0.12)
            & (df["mm_quote_vol_24h"] >= params.get("min_qvol_24h", 500_000.0))
            & (df["mm_quote_vol_1h"] >= params["min_qvol_1h"])
            & (df["mm_vol_surge_3"] >= 0.35)
        )

    def _compute_session_entry_guard(self, df: DataFrame, asset_class: str) -> pd.Series:
        """Block new entries on weekends, late Friday and late-session commodities."""
        guard = df["tf_is_weekday"] == 1
        if asset_class in ("US_EQUITY", "LEVERAGED_ETF", "CRYPTO_PROXY"):
            guard = guard & (df["tf_is_fri_close"] == 0)
        if asset_class == "COMMODITY" and self.commodity_max_hour < 24:
            guard = guard & (df["tf_hour_utc"] < self.commodity_max_hour)
        return guard

    @staticmethod
    def _in_early_cash_session(df: DataFrame, asset_class: str) -> pd.Series:
        """Active cash session with >=2h runway before market close (avoids late-day dead entries)."""
        hr = df["tf_hour_utc"]
        if asset_class == "ASIA_EQUITY":
            return (df["tf_in_asia_session"] == 1) & (hr < 7)
        if asset_class == "COMMODITY":
            return (df["tf_in_metals_session"] == 1) | ((df["tf_in_us_session"] == 1) & (hr < 19))
        return (df["tf_in_us_session"] == 1) & (hr < 19)

    def _compute_long_candidates(self, df: DataFrame, asset_class: str) -> tuple:
        params = ASSET_CLASS_PARAMS.get(asset_class, ASSET_CLASS_PARAMS["US_EQUITY"])
        vwap_z_th = params["vwap_z_entry"]

        is_15m = ("_tf_bph" in df.columns) and (int(df["_tf_bph"].iloc[0]) == 4)
        max_atr = params["max_atr_pct"] * (1.75 if is_15m else 1.0)
        pre = (
            self._compute_tiered_volume_guard(df, params)
            & self._compute_session_entry_guard(df, asset_class)
            & (df["mm_atr_pct"] >= params["min_atr_pct"])
            & (df["mm_atr_pct"] <= max_atr)
            & (df["mm_atr_regime"] <= 2.2)
            & (df["mm_rsi_1h"] >= 25.0)
            & (df["mm_dist_ema200_1h"] >= -0.025)
        )
        if params["btc_gate"]:
            pre = pre & (df["btc_ret_1h"] >= -0.025)

        # 901_TF_SFP_L: Stop-hunt sweep below 12h swing low strictly inside confirmed 1h uptrend
        sweep_low = (df["low"] < df["mm_prev_sw_low_12h"]) & (df["close"] > df["mm_prev_sw_low_12h"])
        cap_ok = (df["oi_chg_15m"] <= -0.005) | (df["mm_rsi_15m"] <= 36.0)
        if asset_class == "ASIA_EQUITY":
            in_cash_open = df["tf_in_asia_session"] == 1
        elif asset_class == "COMMODITY":
            in_cash_open = (df["tf_in_metals_session"] == 1) | (df["tf_in_us_session"] == 1)
        else:
            in_cash_open = df["tf_in_us_session"] == 1

        oi_flush = (df["oi_chg_1h"] <= -0.035) | (df["oi_chg_15m"] <= -0.025)
        fund_reset = (df["funding_rate_z"] <= -1.0) | (df["funding_rate"] <= -0.0001) | (df["funding_rate"] == 0.0)
        whale_ok = df["whale_vs_retail_div"].isna() | (df["whale_vs_retail_div"] > 0.10)

        if self.use_ai_gatekeeper and self.use_legacy_ai_conditions:
            c901 = (
                pre
                & self.tag_toggles.get("901", True)
                & sweep_low
                & (df["mm_dist_ema200_1h"] >= -0.005)
                & (df["mm_ema50_slope_1h"] >= -0.001)
                & (df["mm_bb_z_20"] <= -1.3)
                & (df["mm_mfi_14"] <= 40.0)
                & (df["mm_lower_wick_ratio"] >= 0.28)
                & (df["mm_rvol"] >= 1.2)
                & (df["real_taker_buy_ratio"] >= 0.52)
                & (df["mm_ret_5m"] > 0.0)
            )
            c902 = (
                pre
                & self.tag_toggles.get("902", True)
                & (df["mm_dist_ema200_1h"] >= -0.010)
                & (df["mm_vwap_z_24h"] <= -(vwap_z_th + 0.50))
                & (df["mm_rsi_15m"] <= 38.0)
                & (df["mm_mfi_14"] <= 38.0)
                & (df["mm_lower_wick_ratio"] >= 0.25)
                & (df["real_cvd_12_norm"] > 0.008)
                & (df["real_taker_buy_ratio"] >= 0.52)
                & (df["mm_ret_5m"] > 0.0)
            )
            c903 = (
                pre
                & self.tag_toggles.get("903", True)
                & (df["mm_ema50_slope_1h"] >= 0.003)
                & (df["mm_dist_ema200_1h"] >= 0.010)
                & (df["mm_rsi_1h"] >= 50.0)
                & (df["mm_rsi_15m"] <= 48.0)
                & (df["mm_vwap_z_4h"] >= -1.4)
                & (df["mm_vwap_z_4h"] <= -0.15)
                & (df["mm_lower_wick_ratio"] >= 0.22)
                & (df["real_taker_buy_ratio"] >= 0.54)
                & (df["mm_ret_5m"] > 0.0)
            )
            c904 = (
                pre
                & self.tag_toggles.get("904", True)
                & in_cash_open
                & (df["mm_ema50_slope_1h"] >= 0.002)
                & (df["mm_dist_ema200_1h"] >= 0.005)
                & (df["mm_vwap_z_4h"] >= -1.2)
                & (df["mm_vwap_z_4h"] <= -0.1)
                & (df["mm_lower_wick_ratio"] >= 0.25)
                & (df["mm_mfi_14"] <= 48.0)
                & (df["real_taker_buy_ratio"] >= 0.54)
                & (df["mm_ret_5m"] > 0.0)
            )
            c905 = pd.Series(False, index=df.index)
            c906 = pd.Series(False, index=df.index)
            c907 = pd.Series(False, index=df.index)
            return c901, c902, c903, c904, c905, c906, c907

        in_early_cash = self._in_early_cash_session(df, asset_class)

        c901 = (
            pre
            & self.tag_toggles.get("901", True)
            & in_early_cash
            & (df["tf_is_us_open_drive"] == 0)
            & sweep_low
            & (df["mm_dist_ema200_1h"] >= 0.005)
            & (df["mm_ema50_slope_1h"] >= 0.001)
            & (df["mm_bb_z_20"] <= -1.8)
            & (df["mm_mfi_14"] <= 32.0)
            & (df["mm_lower_wick_ratio"] >= 0.38)
            & (df["mm_rvol"] >= 1.5)
            & (df["real_taker_buy_ratio"] >= 0.55)
            & (df["mm_ret_5m"] > 0.0)
        )

        # 902_TF_ABS_L: US-session COMMODITY/US_EQUITY oversold BB+MFI absorption in uptrend
        is_us_or_cmd = asset_class in ("COMMODITY", "US_EQUITY")
        c902 = (
            pre
            & is_us_or_cmd
            & self.tag_toggles.get("902", True)
            & (df["tf_in_us_session"] == 1)
            & (df["mm_dist_ema200_1h"] >= 0.005)
            & (df["mm_ema50_slope_1h"] >= 0.0015)
            & (df["mm_bb_z_20"] <= -1.7)
            & (df["mm_mfi_14"] <= 32.0)
            & (df["mm_lower_wick_ratio"] >= 0.35)
            & (df["mm_rvol"] >= 1.5)
            & (df["mm_rvol"] <= 8.0)
            & (df["real_taker_buy_ratio"] >= 0.55)
            & (df["mm_ret_5m"] > 0.0)
            & (df["mm_ret_5m"] <= 0.005)
        )

        # 903_TF_FLS_L: Deep flush / bear-trap reclaim in strong 1h uptrend (symmetric to 953_TF_SQZ_S)
        c903 = (
            pre
            & self.tag_toggles.get("903", True)
            & (df["mm_ema50_slope_1h"] >= 0.004)
            & (df["mm_dist_ema200_1h"] >= 0.015)
            & (df["mm_rsi_1h"] >= 52.0)
            & (df["mm_rsi_1h"] <= 70.0)
            & (df["mm_vwap_z_4h"] <= -1.25)
            & (df["mm_bb_z_20"] <= -1.45)
            & (df["mm_rsi_15m"] <= 38.0)
            & (df["mm_mfi_14"] <= 34.0)
            & (df["mm_lower_wick_ratio"] >= 0.35)
            & (df["mm_rvol"] >= 1.35)
            & (df["real_taker_buy_ratio"] >= 0.55)
            & (df["mm_ret_5m"] > 0.0)
            & (df["mm_ret_5m"] <= 0.005)
        )

        # 904_TF_NYO_L: Early cash-session reversal bounce in strong uptrend (avoids US open drive & late close)
        c904 = (
            pre
            & self.tag_toggles.get("904", True)
            & in_early_cash
            & (df["tf_is_us_open_drive"] == 0)
            & (df["mm_ema50_slope_1h"] >= 0.003)
            & (df["mm_dist_ema200_1h"] >= 0.015)
            & (df["mm_rsi_1h"] >= 52.0)
            & (df["mm_rsi_1h"] <= 70.0)
            & (df["mm_vwap_z_4h"] >= -1.6)
            & (df["mm_vwap_z_4h"] <= -0.8)
            & (df["mm_bb_z_20"] <= -1.2)
            & (df["mm_lower_wick_ratio"] >= 0.30)
            & (df["mm_rvol"] >= 1.3)
            & (df["real_taker_buy_ratio"] >= 0.54)
            & (df["mm_ret_5m"] > 0.0)
            & (df["mm_ret_5m"] <= 0.005)
        )

        # 905_TF_PBK_L (V2): Early cash-session 1h uptrend pullback to 4h VWAP with wick & CVD confirmation
        c905 = (
            pre
            & self.tag_toggles.get("905", True)
            & in_early_cash
            & (df["tf_is_us_open_drive"] == 0)
            & (df["mm_ema50_slope_1h"] >= 0.003)
            & (df["mm_dist_ema200_1h"] >= 0.012)
            & (df["mm_rsi_1h"] >= 52.0)
            & (df["mm_rsi_1h"] <= 70.0)
            & (df["mm_vwap_z_4h"] >= -1.25)
            & (df["mm_vwap_z_4h"] <= -0.35)
            & (df["mm_bb_z_20"] <= -1.0)
            & (df["mm_rsi_15m"] <= 42.0)
            & (df["mm_lower_wick_ratio"] >= 0.28)
            & (df["mm_rvol"] >= 1.2)
            & (df["real_cvd_12_norm"] > 0.008)
            & (df["real_taker_buy_ratio"] >= 0.54)
            & (df["mm_ret_5m"] > 0.0)
        )

        # 906_TF_DIV_L: 4h bullish CVD divergence absorption near 24h swing low
        c906 = (
            pre
            & self.tag_toggles.get("906", True)
            & (df["mm_dist_swing_low_24h"] <= 0.015)
            & (df["real_cvd_div_long"] >= 0.08)
            & (df["mm_rsi_15m"] <= 42.0)
            & (df["mm_mfi_14"] <= 42.0)
            & (df["mm_lower_wick_ratio"] >= 0.25)
            & (df["real_taker_buy_ratio"] >= 0.54)
            & (df["mm_ret_5m"] > 0.0)
        )

        # 907_TF_COM_L: Commodity & Asia equity session deep mean-reversion Long
        c907 = (
            pre
            & (asset_class in ("COMMODITY", "ASIA_EQUITY"))
            & self.tag_toggles.get("907", True)
            & in_early_cash
            & (df["mm_dist_ema200_1h"] >= 0.005)
            & (df["mm_ema50_slope_1h"] >= 0.001)
            & (df["mm_vwap_z_24h"] <= -1.0)
            & (df["mm_rsi_15m"] <= 38.0)
            & (df["mm_lower_wick_ratio"] >= 0.30)
            & (df["mm_rvol"] >= 1.25)
            & (df["real_taker_buy_ratio"] >= 0.55)
            & (df["mm_ret_5m"] > 0.0)
        )

        return c901, c902, c903, c904, c905, c906, c907

    def _compute_short_candidates(self, df: DataFrame, asset_class: str) -> tuple:
        params = ASSET_CLASS_PARAMS.get(asset_class, ASSET_CLASS_PARAMS["US_EQUITY"])
        vwap_z_th = params["vwap_z_entry"]

        is_15m = ("_tf_bph" in df.columns) and (int(df["_tf_bph"].iloc[0]) == 4)
        max_atr = params["max_atr_pct"] * (1.75 if is_15m else 1.0)
        pre = (
            self._compute_tiered_volume_guard(df, params)
            & self._compute_session_entry_guard(df, asset_class)
            & (df["mm_atr_pct"] >= params["min_atr_pct"])
            & (df["mm_atr_pct"] <= max_atr)
            & (df["mm_atr_regime"] <= 2.2)
            & (df["mm_rsi_1h"] <= 75.0)
            & (df["mm_dist_ema200_1h"] <= 0.025)
        )
        if params["btc_gate"]:
            pre = pre & (df["btc_ret_1h"] <= 0.030)

        # 951_TF_SFP_S: Bull-trap sweep above 12h swing high + red rejection + 15m RSI & 1h slope guard
        sweep_high = (df["high"] > df["mm_prev_sw_high_12h"]) & (df["close"] < df["mm_prev_sw_high_12h"])
        crowd_fund = (df["funding_rate_z"] >= 2.0) & (df["funding_rate"] >= 0.00015)

        if self.use_ai_gatekeeper and self.use_legacy_ai_conditions:
            c951 = (
                pre
                & self.tag_toggles.get("951", True)
                & sweep_high
                & (df["mm_rsi_15m"] >= 58.0)
                & (df["mm_ema50_slope_1h"] <= 0.002)
                & (df["mm_upper_wick_ratio"] >= 0.35)
                & (df["mm_rvol"] >= 1.5)
                & (df["mm_vwap_z_24h"] >= (vwap_z_th + 0.25))
                & (df["real_taker_buy_ratio"] <= 0.46)
                & (df["mm_ret_5m"] < 0.0)
            )
            c952 = (
                pre
                & self.tag_toggles.get("952", True)
                & (df["mm_dist_ema200_1h"] <= 0.020)
                & (df["mm_ema50_slope_1h"] <= 0.002)
                & (df["mm_rsi_1h"] <= 72.0)
                & (df["mm_bb_z_20"] >= 1.5)
                & (df["mm_vwap_z_24h"] >= (vwap_z_th + 0.40))
                & (df["mm_mfi_14"] >= 64.0)
                & (df["mm_rsi_15m"] >= 60.0)
                & (df["mm_upper_wick_ratio"] >= 0.28)
                & (df["mm_rvol"] >= 1.3)
                & (df["real_taker_buy_ratio"] <= 0.47)
                & (df["mm_ret_5m"] < 0.0)
            )
            c953 = (
                pre
                & self.tag_toggles.get("953", True)
                & (df["mm_ret_4h"] >= 0.020)
                & (df["mm_vwap_z_24h"] >= (vwap_z_th + 0.70))
                & (df["mm_close_pos_24h"] >= 0.80)
                & (df["mm_rsi_15m"] >= 62.0)
                & (df["mm_upper_wick_ratio"] >= 0.30)
                & (df["real_taker_buy_ratio"] <= 0.46)
                & (df["mm_ret_5m"] < 0.0)
            )
            c954 = (
                pre
                & self.tag_toggles.get("954", True)
                & (df["tf_is_off_hours"] == 1)
                & (df["mm_dist_ema200_1h"] <= 0.020)
                & (df["mm_vwap_z_24h"] >= (vwap_z_th + 0.55))
                & (df["mm_dist_vwap_24h"] >= 0.012)
                & (df["mm_rsi_15m"] >= 58.0)
                & (df["mm_upper_wick_ratio"] >= 0.25)
                & (df["mm_ema50_slope_1h"] <= 0.002)
                & (df["real_cvd_12_norm"] < -0.012)
                & (df["real_taker_buy_ratio"] <= 0.47)
                & (df["mm_ret_5m"] < 0.0)
            )
            c955 = pd.Series(False, index=df.index)
            c956 = pd.Series(False, index=df.index)
            c957 = pd.Series(False, index=df.index)
            return c951, c952, c953, c954, c955, c956, c957

        c951 = (
            pre
            & self.tag_toggles.get("951", True)
            & sweep_high
            & (df["mm_rsi_15m"] >= 62.0)
            & (df["mm_ema50_slope_1h"] <= 0.001)
            & (df["mm_upper_wick_ratio"] >= 0.45)
            & (df["mm_rvol"] >= 2.0)
            & (df["mm_vwap_z_24h"] >= (vwap_z_th + 0.50))
            & (df["real_taker_buy_ratio"] <= 0.44)
            & (df["mm_ret_5m"] < 0.0)
        )

        # 952_TF_DST_S: Overbought Bollinger + MFI exhaustion fade (avoid US market open drive)
        c952 = (
            pre
            & self.tag_toggles.get("952", True)
            & (df["tf_is_us_open_drive"] == 0)
            & (df["mm_dist_ema200_1h"] <= 0.015)
            & (df["mm_ema50_slope_1h"] <= 0.001)
            & (df["mm_rsi_1h"] <= 70.0)
            & (df["mm_bb_z_20"] >= 1.8)
            & (df["mm_vwap_z_24h"] >= (vwap_z_th + 0.65))
            & (df["mm_mfi_14"] >= 68.0)
            & (df["mm_rsi_15m"] >= 64.0)
            & (df["mm_upper_wick_ratio"] >= 0.35)
            & (df["mm_rvol"] >= 1.5)
            & (df["real_cvd_12_norm"] < -0.010)
            & (df["real_taker_buy_ratio"] <= 0.45)
            & (df["mm_ret_5m"] < 0.0)
        )

        # 953_TF_SQZ_S: Downtrend dead-cat bounce fade into resistance
        ret24_953_ok = (
            df["mm_ret_24h"] <= self.ret_953_max_ret24
            if self.ret_953_max_ret24 is not None
            else (df["tf_is_weekday"] == df["tf_is_weekday"])
        )
        c953 = (
            pre
            & self.tag_toggles.get("953", True)
            & (df["mm_ema50_slope_1h"] <= -0.001)
            & (df["mm_dist_ema200_1h"] <= 0.005)
            & (df["mm_rsi_1h"] <= 55.0)
            & (df["mm_vwap_z_4h"] >= 1.4)
            & (df["mm_bb_z_20"] >= 1.6)
            & (df["mm_rsi_15m"] >= 62.0)
            & (df["mm_upper_wick_ratio"] >= 0.38)
            & (df["mm_rvol"] >= 1.5)
            & (df["real_cvd_12_norm"] < -0.015)
            & (df["real_taker_buy_ratio"] <= 0.44)
            & (df["mm_ret_5m"] < 0.0)
            & ret24_953_ok
        )

        # 954_TF_GAP_S: Off-hours retail premium fade back to VWAP (avoid Monday reopen macro gap)
        c954 = (
            pre
            & self.tag_toggles.get("954", True)
            & (df["tf_is_off_hours"] == 1)
            & (df["tf_is_mon_reopen"] == 0)
            & (df["mm_dist_ema200_1h"] <= 0.015)
            & (df["mm_vwap_z_24h"] >= (vwap_z_th + 0.85))
            & (df["mm_dist_vwap_24h"] >= 0.015)
            & (df["mm_rsi_15m"] >= 62.0)
            & (df["mm_upper_wick_ratio"] >= 0.30)
            & (df["mm_ema50_slope_1h"] <= 0.001)
            & (df["real_cvd_12_norm"] < -0.020)
            & (df["real_taker_buy_ratio"] <= 0.46)
            & (df["mm_ret_5m"] < 0.0)
        )

        # 955_TF_PBK_S (V2): Hardened 1h downtrend pullback to 4h VWAP (open-drive/reopen + wick + CVD guards)
        c955 = (
            pre
            & self.tag_toggles.get("955", True)
            & (df["tf_is_us_open_drive"] == 0)
            & (df["tf_is_mon_reopen"] == 0)
            & (df["mm_ema50_slope_1h"] <= -0.0025)
            & (df["mm_dist_ema200_1h"] <= -0.010)
            & (df["mm_rsi_1h"] >= 36.0)
            & (df["mm_rsi_1h"] <= 50.0)
            & (df["mm_atr_regime"] <= 1.6)
            & (df["mm_vwap_z_4h"] >= 0.50)
            & (df["mm_vwap_z_4h"] <= 1.35)
            & (df["mm_bb_z_20"] >= 1.0)
            & (df["mm_upper_wick_ratio"] >= 0.25)
            & (df["mm_rvol"] >= 1.2)
            & (df["real_cvd_12_norm"] < -0.012)
            & (df["real_taker_buy_ratio"] <= 0.45)
            & (df["mm_ret_5m"] < 0.0)
        )

        # 956_TF_DIV_S: 4h bearish CVD divergence distribution near 24h swing high
        c956 = (
            pre
            & self.tag_toggles.get("956", True)
            & (df["mm_dist_swing_high_24h"] <= 0.015)
            & (df["real_cvd_div_short"] >= 0.08)
            & (df["mm_rsi_15m"] >= 58.0)
            & (df["mm_mfi_14"] >= 58.0)
            & (df["mm_upper_wick_ratio"] >= 0.25)
            & (df["real_taker_buy_ratio"] <= 0.46)
            & (df["mm_ret_5m"] < 0.0)
        )

        # 957_TF_SWP24_S: 24h high liquidity sweep & retail exhaustion rejection
        sweep_high_24h = (df["high"] > df["mm_prev_sw_high_24h"]) & (df["close"] < df["mm_prev_sw_high_24h"])
        c957 = (
            pre
            & self.tag_toggles.get("957", True)
            & (df["tf_is_us_open_drive"] == 0)
            & (df["tf_is_mon_reopen"] == 0)
            & sweep_high_24h
            & (df["mm_rsi_15m"] >= 58.0)
            & (df["mm_ema50_slope_1h"] <= 0.002)
            & (df["mm_upper_wick_ratio"] >= 0.35)
            & (df["mm_rvol"] >= 1.4)
            & (df["mm_vwap_z_24h"] >= (vwap_z_th + 0.40))
            & (df["real_cvd_12_norm"] < -0.010)
            & (df["real_taker_buy_ratio"] <= 0.45)
            & (df["mm_ret_5m"] < 0.0)
        )

        return c951, c952, c953, c954, c955, c956, c957

    def populate_entry_trend(
        self,
        dataframe: DataFrame,
        metadata: dict,
        is_live_mode: bool = False,
    ) -> DataFrame:
        df = dataframe
        pair = (metadata or {}).get("pair", "")
        if "enter_long" not in df.columns:
            df["enter_long"] = 0
        if "enter_short" not in df.columns:
            df["enter_short"] = 0
        if "enter_tag" not in df.columns:
            df["enter_tag"] = ""

        asset_class = classify_tradfi_asset(pair)
        if asset_class == "LEVERAGED_ETF" and not self.include_leveraged_etfs:
            return df

        if is_live_mode and pair and len(df) > 0:
            last_idx = df.index[-1]
            if float(df.at[last_idx, "volume"]) > 0 and abs(float(df.at[last_idx, "mm_vwap_z_24h"])) >= 0.8:
                self._apply_live_snapshot(df, pair)

        if self.enable_long:
            c901, c902, c903, c904, c905, c906, c907 = self._compute_long_candidates(df, asset_class)
            no_l = df["enter_long"] == 0
            c901, c902, c903, c904 = c901 & no_l, c902 & no_l, c903 & no_l, c904 & no_l
            c905, c906, c907 = c905 & no_l, c906 & no_l, c907 & no_l
            l_cand = df.index[c901 | c902 | c903 | c904 | c905 | c906 | c907]
            if len(l_cand) > 0 and self.use_ai_gatekeeper and self.long_ai is not None:
                setup_arr = np.where(
                    c901.loc[l_cand], 0.0,
                    np.where(
                        c902.loc[l_cand], 1.0,
                        np.where(
                            c903.loc[l_cand], 2.0,
                            np.where(
                                c904.loc[l_cand], 3.0,
                                np.where(
                                    c905.loc[l_cand], 4.0,
                                    np.where(c906.loc[l_cand], 5.0, 6.0),
                                ),
                            ),
                        ),
                    ),
                ).astype(np.float32)
                df.loc[l_cand, "mm_setup_type"] = setup_arr
                feats = self.long_ai["features"]
                probs = self.long_ai["model"].predict_proba(df.loc[l_cand, feats])[:, 1]
                th_map = {i: 0.65 for i in range(7)}
                th_map.update({int(k): float(v) for k, v in (self.long_ai.get("thresholds", {}) or {}).items()})
                th_map.update(self.ai_thresholds["long"])
                req_th = np.array([th_map.get(int(s), 0.65) for s in setup_arr], dtype=np.float32)
                l_cand = l_cand[probs >= req_th]

            cooldown_bars = 2 if ("_tf_bph" in df.columns and int(df["_tf_bph"].iloc[0]) == 4) else 6
            last_l_pos = -1000
            for idx in l_cand:
                pos = int(df.index.get_loc(idx))
                if pos - last_l_pos < cooldown_bars:  # 30m per-pair cooldown
                    continue
                last_l_pos = pos
                if c901.at[idx]:
                    tag = "901_TF_SFP_L"
                elif c902.at[idx]:
                    tag = "902_TF_ABS_L"
                elif c903.at[idx]:
                    tag = "903_TF_FLS_L"
                elif c904.at[idx]:
                    tag = "904_TF_NYO_L"
                elif c905.at[idx]:
                    tag = "905_TF_PBK_L"
                elif c906.at[idx]:
                    tag = "906_TF_DIV_L"
                else:
                    tag = "907_TF_COM_L"
                df.at[idx, "enter_long"] = 1
                df.at[idx, "enter_tag"] = tag

        if self.enable_short:
            c951, c952, c953, c954, c955, c956, c957 = self._compute_short_candidates(df, asset_class)
            no_s = (df["enter_short"] == 0) & (df["enter_long"] == 0)
            c951, c952, c953, c954 = c951 & no_s, c952 & no_s, c953 & no_s, c954 & no_s
            c955, c956, c957 = c955 & no_s, c956 & no_s, c957 & no_s
            s_cand = df.index[c951 | c952 | c953 | c954 | c955 | c956 | c957]
            if len(s_cand) > 0 and self.use_ai_gatekeeper and self.short_ai is not None:
                setup_arr = np.where(
                    c951.loc[s_cand], 0.0,
                    np.where(
                        c952.loc[s_cand], 1.0,
                        np.where(
                            c953.loc[s_cand], 2.0,
                            np.where(
                                c954.loc[s_cand], 3.0,
                                np.where(
                                    c955.loc[s_cand], 4.0,
                                    np.where(c956.loc[s_cand], 5.0, 6.0),
                                ),
                            ),
                        ),
                    ),
                ).astype(np.float32)
                df.loc[s_cand, "mm_setup_type"] = setup_arr
                feats = self.short_ai["features"]
                probs = self.short_ai["model"].predict_proba(df.loc[s_cand, feats])[:, 1]
                th_map = {i: 0.65 for i in range(7)}
                th_map.update({int(k): float(v) for k, v in (self.short_ai.get("thresholds", {}) or {}).items()})
                th_map.update(self.ai_thresholds["short"])
                req_th = np.array([th_map.get(int(s), 0.65) for s in setup_arr], dtype=np.float32)
                s_cand = s_cand[probs >= req_th]

            cooldown_bars = 2 if ("_tf_bph" in df.columns and int(df["_tf_bph"].iloc[0]) == 4) else 6
            last_s_pos = -1000
            for idx in s_cand:
                pos = int(df.index.get_loc(idx))
                if pos - last_s_pos < cooldown_bars:  # 30m per-pair cooldown
                    continue
                last_s_pos = pos
                if c951.at[idx]:
                    tag = "951_TF_SFP_S"
                elif c952.at[idx]:
                    tag = "952_TF_DST_S"
                elif c953.at[idx]:
                    tag = "953_TF_SQZ_S"
                elif c954.at[idx]:
                    tag = "954_TF_GAP_S"
                elif c955.at[idx]:
                    tag = "955_TF_PBK_S"
                elif c956.at[idx]:
                    tag = "956_TF_DIV_S"
                else:
                    tag = "957_TF_SWP24_S"
                df.at[idx, "enter_short"] = 1
                df.at[idx, "enter_tag"] = tag

        return df

    @staticmethod
    def check_tradfi_exit(
        pair: str,
        trade,
        current_time: datetime,
        current_rate: float,
        current_profit: float,
        dp=None,
        timeframe: str = "5m",
        exit_cfg: Optional[dict] = None,
    ) -> Optional[str]:
        """TradFi-calibrated Exit Engine (6.0x leverage, MFE tiers + 4h VWAP reversion)."""
        cfg = exit_cfg or {}
        orig_tag = getattr(trade, "enter_tag", "") or "TF_MM"
        leverage = float(getattr(trade, "leverage", 6.0) or 6.0)
        open_rate = float(trade.open_rate)
        dur_hours = (current_time - trade.open_date_utc).total_seconds() / 3600.0

        if trade.is_short:
            best_rate = float(trade.min_rate) if trade.min_rate is not None else open_rate
            mfe_roe = (open_rate - best_rate) / open_rate * leverage
        else:
            best_rate = float(trade.max_rate) if trade.max_rate is not None else open_rate
            mfe_roe = (best_rate - open_rate) / open_rate * leverage

        is_5m = str(timeframe) == "5m"
        hard_sl = cfg.get("hard_sl")
        if hard_sl is None:
            hard_sl = -0.085 if is_5m else -0.13
        ts_hours = cfg.get("timestop_hours")
        if ts_hours is None:
            ts_hours = 6.0 if is_5m else 8.0
        ts_roe = cfg.get("timestop_roe")
        if ts_roe is None:
            ts_roe = -0.028 if is_5m else -0.035
        max_hours = cfg.get("max_hours")
        if max_hours is None:
            max_hours = 24.0
        vwap_early_profit = cfg.get("vwap_early_profit")
        vwap_early_hours = cfg.get("vwap_early_hours")
        if vwap_early_hours is None:
            vwap_early_hours = 5.0

        # Hard SL checked before MFE lock
        if current_profit <= hard_sl:
            return f"exit_tf_hard_sl ( {orig_tag})"

        # Tiered MFE profit-lock + MFE Protect (only locks real net profit >= +2.5% ROE)
        if mfe_roe >= 0.24 and current_profit <= mfe_roe - 0.05 and current_profit >= 0.16:
            return f"exit_tf_trail_t3 ( {orig_tag})"
        if mfe_roe >= 0.14 and current_profit <= 0.105 and current_profit >= 0.085:
            return f"exit_tf_trail_t2 ( {orig_tag})"
        if mfe_roe >= 0.090 and current_profit <= 0.068 and current_profit >= 0.052:
            return f"exit_tf_trail_t1 ( {orig_tag})"
        if float(cfg.get("mfe_protect_enable", 1.0)) != 0.0:
            mp_mfe = float(cfg.get("mfe_protect_mfe", 0.075))
            mp_hi = float(cfg.get("mfe_protect_hi", 0.025))
            mp_lo = float(cfg.get("mfe_protect_lo", 0.015))
            if mfe_roe >= mp_mfe and current_profit <= mp_hi and current_profit >= mp_lo:
                return f"exit_tf_mfe_protect ( {orig_tag})"

        # VWAP 4h mean-reversion take-profit once ROE >= 6.0% (or >= 4.0% after 4h)
        early_vwap = (
            vwap_early_profit is not None
            and current_profit >= float(vwap_early_profit)
            and dur_hours >= float(vwap_early_hours)
        )
        vwap_target = float(cfg.get("vwap_target_roe", 0.060))
        vwap_late = float(cfg.get("vwap_late_roe", 0.040))
        vwap_late_hours = float(cfg.get("vwap_late_hours", 4.0))
        if (
            current_profit >= vwap_target
            or (current_profit >= vwap_late and dur_hours >= vwap_late_hours)
            or early_vwap
        ) and dp is not None:
            df_pair, _ = dp.get_analyzed_dataframe(pair, timeframe)
            if len(df_pair) > 0:
                rows = df_pair.loc[df_pair["date"] <= current_time]
                if len(rows) > 0:
                    vw = rows.iloc[-1].get("mm_vwap_4h", np.nan)
                    if vw is not None and not np.isnan(float(vw)):
                        if (not trade.is_short) and current_rate >= float(vw):
                            return f"exit_tf_vwap_reversion ( {orig_tag})"
                        if trade.is_short and current_rate <= float(vw):
                            return f"exit_tf_vwap_reversion ( {orig_tag})"

        if current_profit <= hard_sl:
            return f"exit_tf_hard_sl ( {orig_tag})"

        # TradFi markets pause over weekends (and US equities pause Fri >= 21:00 UTC);
        # avoid firing timestop while price is frozen outside active trading hours.
        asset_class = classify_tradfi_asset(pair)
        dow = current_time.weekday()
        is_market_closed = dow >= 5 or (
            asset_class in ("US_EQUITY", "LEVERAGED_ETF", "CRYPTO_PROXY")
            and dow == 4
            and current_time.hour >= 21
        )
        if not is_market_closed and dur_hours >= ts_hours and current_profit <= ts_roe:
            return f"exit_tf_timestop_8h ( {orig_tag})"
        if dur_hours >= max_hours:
            return f"exit_tf_max_24h ( {orig_tag})"
        return None
