# -*- coding: utf-8 -*-
"""
NostalgiaForInfinityX8_TradFi_Standalone
Version: v1.8.0 (commodity hour guard, 953 ret24 guard, same-side cap 2, exit profiles 954/904)
Independent Standalone Strategy running ONLY the Binance TradFi Market-Maker /
Capital-Flow / Liquidity tags:
  - Long:  901_TF_SFP_L, 902_TF_ABS_L, 903_TF_FLS_L, 904_TF_NYO_L, 905_TF_PBK_L
  - Short: 951_TF_SFP_S, 952_TF_DST_S, 953_TF_SQZ_S, 954_TF_GAP_S
Leverage: 6.0x (with cluster anti-correlation and leveraged-ETF stake scaling).
"""
from __future__ import annotations

from datetime import datetime
from typing import List, Optional, Tuple

from pandas import DataFrame

from freqtrade.persistence import Trade
from freqtrade.strategy import IStrategy
from NostalgiaForInfinityX8_TradFiMMSignals import (
    NostalgiaForInfinityX8_TradFiMMSignals,
    classify_tradfi_asset,
    get_correlation_cluster,
)


class NostalgiaForInfinityX8_TradFi_Standalone(IStrategy):
    INTERFACE_VERSION = 3

    timeframe = "15m"
    can_short = True
    startup_candle_count = 960

    def version(self) -> str:
        return "v1.8.0_TradFi_CommodityHour_953Ret24_SameSide2"

    stoploss = -0.25
    minimal_roi = {"0": 10.0}
    use_exit_signal = True
    process_only_new_candles = True

    protections = [
        {
            "method": "MaxDrawdown",
            "lookback_period_candles": 192,
            "trade_limit": 4,
            "max_allowed_drawdown": 0.06,
            "calculation_mode": "equity",
            "stop_duration_candles": 48,
        }
    ]

    futures_mode_leverage: float = 6.0

    # Tag-tier stake multipliers (modeled after NostalgiaForInfinityX8 main strategy)
    base_stake_ratio: float = 0.10
    high_wr_mode_tags = {"951_TF_SFP_S", "954_TF_GAP_S", "903_TF_FLS_L"}
    medium_wr_mode_tags = {"902_TF_ABS_L", "904_TF_NYO_L"}
    standard_mode_tags = {
        "901_TF_SFP_L", "952_TF_DST_S", "953_TF_SQZ_S",
        "905_TF_PBK_L", "906_TF_DIV_L", "907_TF_COM_L",
        "955_TF_PBK_S", "956_TF_DIV_S", "957_TF_SWP24_S",
    }

    high_wr_mode_stake_multiplier: float = 1.50
    medium_wr_mode_stake_multiplier: float = 1.35
    standard_mode_stake_multiplier: float = 0.85
    max_single_trade_wallet_ratio: float = 0.15

    def __init__(self, config: dict) -> None:
        super().__init__(config)
        self.tradfi_signals = NostalgiaForInfinityX8_TradFiMMSignals(config)
        # Dry-run/backtest start from the simulated wallet; live starts from 0 so the first real
        # wallet reading becomes the peak (otherwise drawdown is measured against a fake 200 USDT).
        if bool((config or {}).get("dry_run", True)):
            self._peak_equity: float = float((config or {}).get("dry_run_wallet", 200.0) or 200.0)
        else:
            self._peak_equity = 0.0
        fixed_val = (config or {}).get("tradfi_fixed_stake_amount")
        self.fixed_stake_amount: Optional[float] = float(fixed_val) if fixed_val is not None else None
        self.tag_stake_overrides: dict = dict((config or {}).get("tradfi_tag_stake_multipliers") or {})
        self.max_same_side_trades: int = int((config or {}).get("tradfi_max_same_side_trades", 6) or 6)

    def _resolve_tag_stake_multiplier(self, entry_tag: Optional[str]) -> float:
        """Resolve stake multiplier from entry tags using main-style tier matching."""
        enter_tags = (entry_tag or "empty").split()
        for t in enter_tags:
            if t in self.tag_stake_overrides:
                return float(self.tag_stake_overrides[t])
        if all(c in self.high_wr_mode_tags for c in enter_tags) or any(
            c in self.high_wr_mode_tags for c in enter_tags
        ):
            return self.high_wr_mode_stake_multiplier
        if all(c in self.medium_wr_mode_tags for c in enter_tags) or any(
            c in self.medium_wr_mode_tags for c in enter_tags
        ):
            return self.medium_wr_mode_stake_multiplier
        if all(c in self.standard_mode_tags for c in enter_tags):
            return self.standard_mode_stake_multiplier
        return self.standard_mode_stake_multiplier

    def informative_pairs(self) -> List[Tuple[str, str]]:
        pairs = self.dp.current_whitelist() if self.dp else []
        if any(":USDT" in p for p in pairs):
            return [("BTC/USDT:USDT", self.timeframe)]
        return [("BTC/USDT", self.timeframe)]

    def leverage(
        self,
        pair: str,
        current_time: datetime,
        current_rate: float,
        proposed_leverage: float,
        max_leverage: float,
        entry_tag: Optional[str],
        side: str,
        **kwargs,
    ) -> float:
        return min(float(self.futures_mode_leverage), float(max_leverage))

    def _is_live_mode(self) -> bool:
        if self.dp is not None and getattr(self.dp, "runmode", None) is not None:
            return getattr(self.dp.runmode, "value", "") in ("live", "dry_run")
        return False

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        return self.tradfi_signals.populate_indicators(
            dataframe, metadata, dp=self.dp, is_live_mode=self._is_live_mode(), timeframe=self.timeframe
        )

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        df = dataframe
        df["enter_long"] = 0
        df["enter_short"] = 0
        df["enter_tag"] = ""
        return self.tradfi_signals.populate_entry_trend(
            df, metadata, is_live_mode=self._is_live_mode()
        )

    def populate_exit_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        df = dataframe
        df["exit_long"] = 0
        df["exit_short"] = 0
        if self.dp and getattr(self.dp.runmode, "value", "") == "backtest":
            keep = [
                c for c in (
                    "date", "open", "high", "low", "close", "volume",
                    "enter_long", "enter_short", "enter_tag",
                    "exit_long", "exit_short", "mm_vwap_4h",
                ) if c in df.columns
            ]
            return df[keep].copy()
        return df

    def confirm_trade_entry(
        self,
        pair: str,
        order_type: str,
        amount: float,
        rate: float,
        time_in_force: str,
        current_time: datetime,
        entry_tag: Optional[str],
        side: str,
        **kwargs,
    ) -> bool:
        try:
            open_trades = Trade.get_open_trades()
            same_side = [
                t for t in open_trades
                if (t.is_short and side == "short") or ((not t.is_short) and side == "long")
            ]
            if len(same_side) >= self.max_same_side_trades:
                return False
            new_cluster = get_correlation_cluster(pair)
            if new_cluster is not None:
                for t in same_side:
                    if get_correlation_cluster(t.pair) == new_cluster:
                        return False
        except Exception:
            pass
        return True

    def custom_stake_amount(
        self,
        pair: str,
        current_time: datetime,
        current_rate: float,
        proposed_stake: float,
        min_stake: Optional[float],
        max_stake: float,
        leverage: float,
        entry_tag: Optional[str],
        side: str,
        **kwargs,
    ) -> float:
        if self.fixed_stake_amount is not None:
            lo = float(min_stake or 5.0)
            hi = float(max_stake)
            if hi < lo:
                return float(proposed_stake)
            return max(lo, min(self.fixed_stake_amount, hi))

        total_wallet = float(proposed_stake)
        if getattr(self, "wallets", None) is not None:
            try:
                total_wallet = float(self.wallets.get_total_stake_amount())
            except Exception:
                pass
        if total_wallet <= 0.0:
            return float(proposed_stake)

        self._peak_equity = max(self._peak_equity, total_wallet)
        base_stake = total_wallet * self.base_stake_ratio

        asset_class = classify_tradfi_asset(pair)
        class_mult = 0.60 if asset_class == "LEVERAGED_ETF" else 1.00

        tag_mult = self._resolve_tag_stake_multiplier(entry_tag)

        dd_pct = (self._peak_equity - total_wallet) / max(self._peak_equity, 1e-6)
        dd_mult = 0.70 if dd_pct >= 0.080 else 1.00

        stake = base_stake * class_mult * tag_mult * dd_mult
        lo = float(min_stake or 5.0)
        hi = min(float(max_stake), total_wallet * self.max_single_trade_wallet_ratio)
        if hi < lo:
            return float(proposed_stake)
        return max(lo, min(stake, hi))

    def custom_exit(
        self,
        pair: str,
        trade: Trade,
        current_time: datetime,
        current_rate: float,
        current_profit: float,
        **kwargs,
    ) -> Optional[str]:
        return self.tradfi_signals.check_tradfi_exit(
            pair=pair,
            trade=trade,
            current_time=current_time,
            current_rate=current_rate,
            current_profit=current_profit,
            dp=self.dp,
            timeframe=self.timeframe,
            exit_cfg=self.tradfi_signals.get_exit_cfg_for_tag(getattr(trade, "enter_tag", "")),
        )
