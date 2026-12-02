# -*- coding: utf-8 -*-
"""
NostalgiaForInfinityX8_SM8_Standalone
Independent Standalone Strategy running ONLY the 8 Smart Money / Market Maker tags:
  - Long:  811_MM_SFP_L, 812_MM_SQZ_L, 813_MM_ABS_L, 814_MM_FLS_L
  - Short: 861_MM_SFP_S, 862_MM_SQZ_S, 863_MM_DST_S, 864_MM_CAS_S
Completely isolated from v13.7 (801-803, 851-853) and main NFI tags.
"""
from __future__ import annotations

from datetime import datetime
from typing import List, Optional, Tuple

from pandas import DataFrame

from freqtrade.persistence import Trade
from freqtrade.strategy import IStrategy
from NostalgiaForInfinityX8_MMLiquiditySignals import NostalgiaForInfinityX8_MMLiquiditySignals


class NostalgiaForInfinityX8_SM8_Standalone(IStrategy):
    INTERFACE_VERSION = 3

    timeframe = "5m"
    can_short = True
    startup_candle_count = 300

    stoploss = -0.26
    minimal_roi = {"0": 10.0}
    use_exit_signal = True
    process_only_new_candles = True

    futures_mode_leverage: float = 6.0

    def __init__(self, config: dict) -> None:
        super().__init__(config)
        sm_cfg = dict(config or {})
        sm_cfg["mm_liquidity_toggles"] = {
            "801": False, "802": False, "803": False,
            "851": False, "852": False, "853": False,
            "811": True, "812": True, "813": True, "814": True,
            "861": True, "862": True, "863": True, "864": True,
        }
        self.mm_signals = NostalgiaForInfinityX8_MMLiquiditySignals(sm_cfg)
        self._peak_equity: float = float(config.get("dry_run_wallet", 200.0) or 200.0)

    def informative_pairs(self) -> List[Tuple[str, str]]:
        pairs = self.dp.current_whitelist() if self.dp else []
        if any(":USDT" in p for p in pairs):
            return [("BTC/USDT:USDT", "5m")]
        return [("BTC/USDT", "5m")]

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
        return self.mm_signals.populate_indicators(
            dataframe, metadata, dp=self.dp, is_live_mode=self._is_live_mode()
        )

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        df = dataframe
        df["enter_long"] = 0
        df["enter_short"] = 0
        df["enter_tag"] = ""
        return self.mm_signals.populate_entry_trend(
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
                    "mm_ai_prob", "mm_ai_req_th",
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
            same_side = sum(1 for t in open_trades if (t.is_short and side == "short") or ((not t.is_short) and side == "long"))
            if same_side >= 7:
                return False
        except Exception:
            pass
        return self.mm_signals.allow_sm_entry(entry_tag, current_time, cooldown_sec=0.0)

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
        total_wallet = float(proposed_stake)
        if getattr(self, "wallets", None) is not None:
            try:
                total_wallet = float(self.wallets.get_total_stake_amount())
            except Exception:
                pass
        if total_wallet <= 0.0:
            return float(proposed_stake)

        self._peak_equity = max(self._peak_equity, total_wallet)
        base_stake = total_wallet * 0.105

        tag = str(entry_tag or "")
        if any(t in tag for t in ("813_MM_ABS_L", "864_MM_CAS_S", "861_MM_SFP_S")):
            tag_mult = 1.20
        elif any(t in tag for t in ("814_MM_FLS_L", "811_MM_SFP_L")):
            tag_mult = 1.00
        else:
            tag_mult = 0.85

        ai_mult = 1.00
        if self.dp is not None:
            try:
                df_pair, _ = self.dp.get_analyzed_dataframe(pair, self.timeframe)
                if len(df_pair) > 0:
                    rows = df_pair.loc[df_pair["date"] <= current_time]
                    if len(rows) > 0:
                        last_row = rows.iloc[-1]
                        margin = float(last_row.get("mm_ai_prob", 0.0)) - float(last_row.get("mm_ai_req_th", 0.0))
                        if margin >= 0.025:
                            ai_mult = 1.35
                        elif margin >= 0.012:
                            ai_mult = 1.18
            except Exception:
                pass

        dd_pct = (self._peak_equity - total_wallet) / max(self._peak_equity, 1e-6)
        dd_mult = 0.65 if dd_pct >= 0.035 else 1.00

        mult = min(1.80, max(0.55, tag_mult * ai_mult * dd_mult))
        stake = base_stake * mult
        lo = float(min_stake or 5.0)
        hi = min(float(max_stake), total_wallet * 0.185)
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
        return self.mm_signals.check_mm_exit(
            pair=pair,
            trade=trade,
            current_time=current_time,
            current_rate=current_rate,
            current_profit=current_profit,
            dp=self.dp,
            timeframe=self.timeframe,
        )
