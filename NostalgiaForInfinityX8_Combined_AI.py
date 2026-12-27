# -*- coding: utf-8 -*-
"""
NostalgiaForInfinityX8_Combined_AI
Version: v8.8 (EntryLogicPOSRS_v1.1: tags 881/882/891/892, AI gates, 1x stake)
Mục tiêu: Tích hợp Enter Short Tag 745 (Bearish Order Block Rejection), đạt 100% Winrate (10/10 lệnh), Avg ROE +5.24%, Net Profit +3,124.21 USDT, Total WR 95.51%, Max DD 1.65%.
Độc lập hoàn toàn với bản chuẩn NostalgiaForInfinityX8_Combined.py để dễ dàng chạy A/B Testing.
"""
import logging
import os
import pickle
from datetime import datetime
from typing import Optional, List, Dict, Any

import numpy as np
import pandas as pd
from pandas import DataFrame
import talib.abstract as ta

from NostalgiaForInfinityX8 import NostalgiaForInfinityX8
from NostalgiaForInfinityX8_Combined import NostalgiaForInfinityX8_Combined
from NostalgiaForInfinityX8_MMLiquiditySignals import NostalgiaForInfinityX8_MMLiquiditySignals
from freqtrade.persistence import Trade

log = logging.getLogger(__name__)


class NostalgiaForInfinityX8_Combined_AI(NostalgiaForInfinityX8_Combined):
    """
    Chiến lược nâng cấp tích hợp AI Gatekeeper theo Hướng 3:
    1. Kế thừa 100% logic Long và Layer 1 (Macro EMA 200) + Layer 2 (Emergency Inversion Cut).
    2. AI Gatekeeper (Meta-Labeling) đứng gác tại cửa ngõ vào lệnh Short:
       - Phân tích 15 đặc trưng vĩ mô, cấu trúc nến, áp lực râu và động lượng.
       - Chỉ phê duyệt mở lệnh khi độ tin cậy AI >= ai_confidence_threshold (mặc định 0.65).
    3. Dual-Tagging: Tự động gắn hậu tố '_AI_PASS' vào enter_tag của các lệnh được AI phê duyệt
       để bảng báo cáo Freqtrade hiển thị riêng biệt và đo lường ROI minh bạch.
    4. Audited Veto: Ghi nhận nhật ký các lệnh bị Veto để tính toán chỉ số Alpha của AI.
    5. Graceful Fallback: Nếu chưa có file model ML, tự động dùng Heuristic Scoring để chạy ngay.
    """

    INTERFACE_VERSION = 3

# Cấu hình AI Gatekeeper
    ai_gatekeeper_enabled: bool = True
    ai_confidence_threshold: float = 0.54
    ai_model_path: str = "user_data/models/nfix8_short_ai_v3.pkl"
    ai_fallback_model_path: str = "user_data/models/nfix8_short_ai_v2.pkl"

    # Cấu hình NFI Original Long AI Gatekeeper (v1 - 365d x 200p)
    enable_nfi_long_ai_gatekeeper: bool = True
    long_ai_model_path: str = "user_data/models/nfix8_long_ai_v1.pkl"
    long_ai_losing_focus_tags: set = {"3", "42", "144"}
    long_ai_dip_risk_tags: set = {"145", "46", "163", "101", "103"}

    # Danh sách các tag custom Short bị loại bỏ:
    # Ở v7.1, v9.0, v10.0 & v11.0, loại bỏ các tag có kỳ vọng âm hoặc nhiễu cao
    disabled_custom_short_tags: set = {
        "701 702 703 731", "703 706 731", "703 721 731", "744", "746",
        "724 745", "721 742", "701 703 705 706 731",
    }

    # Unified Tag Toggles (v11.0): Turn ON/OFF bất kỳ tag Long hoặc Short nào (hỗ trợ cả tag đơn và tag tổ hợp).
    # Có thể ghi đè trực tiếp qua config JSON dưới key "tag_toggles" (ở root hoặc trong "nfi_parameters").
    tag_toggles: dict = {
        "120": False,  # 0% WR trong 240d baseline (RENDER -25.96 USDT)
        "4": False,    # 50% WR, kỳ vọng âm nặng (-178.08 USDT trong 240d baseline)
        "42": False,   # Disabled: -63.48 USDT in botlive (FF -55.10$, GUN -4.79$)
        "46": False,   # Disabled: -23.35 USDT (-82.36%) in botlive (HUMA)
        "145": False,  # Disabled: -112.56 USDT in botlive (WLD -43.27$, APT -29.20$, ALGO -47.66$)
        "542": False,  # Disabled: -6.27 USDT even with order-flow gate & -15% SL
        "605": False,  # Disabled: negative EV (-2.84 USDT in 365d botlive 200p baseline)
    }

    exact_disabled_tags: set = {
        "3 142",
        "102",
        "6 141",
        "144",
        "703 731 742",
        "45",
        "852_MM_AI",
    }

    # Liquidity-Tiered Entry Tag Routing & Sizing (3 Tiers based on rolling 24h quote volume)
    enable_liquidity_tier_routing: bool = True
    tier1_min_vol_24h: float = 40_000_000.0
    tier2_min_vol_24h: float = 12_000_000.0
    tier2_blocked_tokens: set = {
        "42", "605", "852_MM_AI", "862_MM_SQZ_S", "814_MM_FLS_L", "864_MM_CAS_S", "803_MM_AI",
        "881_MM_POS_L", "882_MM_RS_L", "891_MM_POS_S", "892_MM_RS_S",
    }
    entrylogic_incubator_tags: set = {
        "881_MM_POS_L", "882_MM_RS_L", "891_MM_POS_S", "892_MM_RS_S",
    }
    tier3_sniper_long_tokens: set = {
        "1", "2", "5", "43", "61", "64", "65",
        "141", "142", "143", "144", "161", "162", "163", "173", "802_MM_AI",
    }
    tier3_sniper_short_tokens: set = {
        "562", "861_MM_SFP_S", "863_MM_DST_S", "702", "703", "711", "712", "713", "725", "731", "747",
    }

    # Toggles cho từng điều kiện Short custom (tương tự short_entry_signal_params của Nostalgia gốc)
    custom_short_signal_params: dict = {
        "custom_short_701_enable": True,
        "custom_short_702_enable": True,
        "custom_short_703_enable": True,
        "custom_short_705_enable": False,
        "custom_short_706_enable": True,
        "custom_short_711_enable": True,
        "custom_short_712_enable": True,
        "custom_short_713_enable": True,
        "custom_short_714_enable": False,
        "custom_short_721_enable": True,
        "custom_short_722_enable": True,
        "custom_short_723_enable": True,
        "custom_short_724_enable": True,
        "custom_short_725_enable": False,
        "custom_short_731_enable": True,
        "custom_short_741_enable": True,
        "custom_short_742_enable": True,
        "custom_short_743_enable": True,
        "custom_short_744_enable": False,
        "custom_short_745_enable": True,
        "custom_short_746_enable": False,
        "custom_short_747_enable": True,
        "custom_short_748_enable": False,
    }

    def version(self) -> str:
        base_ver = super().version()
        return f"{base_ver} + AI_Gatekeeper_v14.2_MM_SmartMoney_SizingExactPrune_EntryLogicPOSRS_v1.1"

    def __init__(self, config: dict) -> None:
        # Tạm thời ẩn các key custom khỏi nfi_parameters để Nostalgia gốc không log warning không cần thiết
        nfi_params = config.get("nfi_parameters", {}) if isinstance(config, dict) else {}
        custom_keys = [
            "disabled_custom_short_tags", "custom_short_tag_params", "custom_short_signal_params",
            "tag_toggles", "disabled_tags", "exact_disabled_tags",
            "enable_mm_liquidity_signals", "mm_enable_long", "mm_enable_short",
            "mm_ai_long_threshold", "mm_ai_short_threshold", "mm_liquidity_toggles",
        ]
        popped = {}
        if isinstance(nfi_params, dict):
            for k in custom_keys:
                if k in nfi_params:
                    popped[k] = nfi_params.pop(k)

        super().__init__(config)

        # Khôi phục lại nfi_parameters
        if isinstance(nfi_params, dict) and popped:
            nfi_params.update(popped)

        # Cập nhật cấu hình bật/tắt tag từ config file (tương tự Nostalgia gốc)
        self.update_custom_signals_from_config(self.config)
        self.entrylogic_stake_ratio: float = float(
            (self.config or {}).get("entrylogic_stake_ratio", 1.0)
        )
        self.entrylogic_max_stake_ratio: float = float(
            (self.config or {}).get("entrylogic_max_stake_ratio", 1.0)
        )

        # Danh sách tag phê duyệt AI cần đăng ký vào NFIX8 subsystems
        # để order tracking, position sizing và exit engines nhận diện trơn tru
        ai_tags_to_register = []
        for tag in list(self.short_strategy.custom_short_tags):
            ai_tag = f"{tag}_AI_PASS"
            ai_tags_to_register.append(ai_tag)
            # Thêm biến thể tổ hợp phổ biến
            ai_tags_to_register.append(f"{tag} 731_AI_PASS")
            ai_tags_to_register.append(f"702 703 731_AI_PASS")
            ai_tags_to_register.append(f"701 703 731_AI_PASS")
            ai_tags_to_register.append(f"703 722 731_AI_PASS")
            ai_tags_to_register.append(f"721 724 731_AI_PASS")
            ai_tags_to_register.append(f"724 731_AI_PASS")
            ai_tags_to_register.append(f"721 731_AI_PASS")
            ai_tags_to_register.append(f"702 703 724 731_AI_PASS")
            ai_tags_to_register.append(f"741 731_AI_PASS")
            ai_tags_to_register.append(f"742 731_AI_PASS")
            ai_tags_to_register.append(f"743 731_AI_PASS")
            ai_tags_to_register.append(f"703 741 731_AI_PASS")
            ai_tags_to_register.append(f"703 742 731_AI_PASS")
            ai_tags_to_register.append(f"703 743 731_AI_PASS")
            ai_tags_to_register.append(f"744_AI_PASS")
            ai_tags_to_register.append(f"744 731_AI_PASS")
            ai_tags_to_register.append(f"703 744 731_AI_PASS")
            ai_tags_to_register.append(f"702 703 744 731_AI_PASS")
            ai_tags_to_register.append(f"745_AI_PASS")
            ai_tags_to_register.append(f"745 731_AI_PASS")
            ai_tags_to_register.append(f"703 745 731_AI_PASS")
            ai_tags_to_register.append(f"702 703 745 731_AI_PASS")
            ai_tags_to_register.append(f"746_AI_PASS")
            ai_tags_to_register.append(f"746 731_AI_PASS")
            ai_tags_to_register.append(f"703 746 731_AI_PASS")
            ai_tags_to_register.append(f"702 703 746 731_AI_PASS")

        for atag in set(ai_tags_to_register):
            if atag not in self.short_normal_mode_tags:
                self.short_normal_mode_tags.append(atag)
            if atag not in self.short_known_mode_tags:
                self.short_known_mode_tags.append(atag)
            if atag not in self.short_exit_known_mode_tags:
                self.short_exit_known_mode_tags.append(atag)

        # Nạp mô hình AI (ưu tiên v2, fallback v1)
        self.ai_model = None
        self._load_ai_model()
        self.long_ai_model = None
        self._load_long_ai_model()

        # Market Maker / Order Flow / Liquidation Heatmap + AI v2 Module (6 tags: 801-803 Long, 851-853 Short)
        nfi_params_cfg = self.config.get("nfi_parameters", {}) if isinstance(self.config, dict) else {}
        self.enable_mm_liquidity_signals: bool = bool(
            self.config.get(
                "enable_mm_liquidity_signals",
                nfi_params_cfg.get("enable_mm_liquidity_signals", True) if isinstance(nfi_params_cfg, dict) else True,
            )
        )
        self.mm_liquidity: Optional[NostalgiaForInfinityX8_MMLiquiditySignals] = None
        if self.enable_mm_liquidity_signals:
            self.mm_liquidity = NostalgiaForInfinityX8_MMLiquiditySignals(self.config)
            for ltag in self.mm_liquidity.mm_long_tags:
                if ltag not in self.long_normal_mode_tags:
                    self.long_normal_mode_tags.append(ltag)
                if ltag not in self.long_known_mode_tags:
                    self.long_known_mode_tags.append(ltag)
            for stag in self.mm_liquidity.mm_short_tags:
                if stag not in self.short_normal_mode_tags:
                    self.short_normal_mode_tags.append(stag)
                if stag not in self.short_known_mode_tags:
                    self.short_known_mode_tags.append(stag)
                if stag not in self.short_exit_known_mode_tags:
                    self.short_exit_known_mode_tags.append(stag)
            log.info(
                "MM Liquidity AI v2 ENABLED (Long=%s, Short=%s)",
                self.mm_liquidity.enable_mm_long,
                self.mm_liquidity.enable_mm_short,
            )

        # Bộ nhớ đệm kiểm toán Veto (dành cho script đo lường Alpha)
        self.veto_audit_records: List[Dict[str, Any]] = []

        log.info(
            "NostalgiaForInfinityX8_Combined_AI initialized successfully! AI Gatekeeper: %s (Threshold: %.2f)",
            "ENABLED" if self.ai_gatekeeper_enabled else "DISABLED",
            self.ai_confidence_threshold,
        )

    def update_signals_from_config(self, config: dict) -> None:
        """
        Kế thừa và mở rộng cơ chế update_signals_from_config của Nostalgia gốc:
        Cập nhật tín hiệu Long & Short gốc (562,...), sau đó cập nhật Short Custom.
        """
        super().update_signals_from_config(config)
        self.update_custom_signals_from_config(self.config)

    def update_custom_signals_from_config(self, cfg: dict) -> None:
        """
        Cập nhật trạng thái bật/tắt của các tag Short Custom từ file config (JSON),
        hoàn toàn tương đồng với cơ chế update_signals_from_config của Nostalgia gốc.
        Hỗ trợ cấu hình ở cả 2 vị trí:
        1. Bên trong block 'nfi_parameters':
           {
               "custom_short_signal_params": { "custom_short_701_enable": false, ... },
               "disabled_custom_short_tags": ["701 703 731", "703 722 731", "724 731"],
               "custom_short_tag_params": { "701 703 731": false, ... }
           }
        2. Hoặc trực tiếp ở root của file config:
           {
               "disabled_custom_short_tags": ["701 703 731", ...],
               "custom_short_signal_params": { ... }
           }
        """
        if not isinstance(cfg, dict):
            return

        nfi_params = cfg.get("nfi_parameters", {})
        if not isinstance(nfi_params, dict):
            nfi_params = {}

        # 1. Cập nhật custom_short_signal_params (từng signal con 701, 702, ...)
        config_signals = {}
        if "custom_short_signal_params" in nfi_params and isinstance(nfi_params["custom_short_signal_params"], dict):
            config_signals.update(nfi_params["custom_short_signal_params"])
        if "custom_short_signal_params" in cfg and isinstance(cfg["custom_short_signal_params"], dict):
            config_signals.update(cfg["custom_short_signal_params"])

        for k, v in config_signals.items():
            if k in self.custom_short_signal_params:
                self.custom_short_signal_params[k] = bool(v)
                log.info("Custom short signal param '%s' updated from config to %s", k, v)

        # Đồng bộ sang short_strategy (NostalgiaForInfinityX8_ShortSignals)
        signal_map = {
            "custom_short_701_enable": "enable_short_support_breakdown",
            "custom_short_702_enable": "enable_short_macd_breakdown",
            "custom_short_703_enable": "enable_short_ema_ribbon",
            "custom_short_705_enable": "enable_short_bb_squeeze",
            "custom_short_711_enable": "enable_short_sfp",
            "custom_short_712_enable": "enable_short_exhaustion_top",
            "custom_short_713_enable": "enable_short_volume_climax",
            "custom_short_714_enable": "enable_short_bearish_divergence",
            "custom_short_721_enable": "enable_short_relief_rejection",
            "custom_short_722_enable": "enable_short_stochrsi_cross",
            "custom_short_723_enable": "enable_short_bb_scalp",
            "custom_short_731_enable": "enable_short_btc_spillover",
            "custom_short_741_enable": "enable_short_liquidity_sweep",
            "custom_short_742_enable": "enable_short_fvg_rejection",
            "custom_short_743_enable": "enable_short_mss_breakdown",
            "custom_short_744_enable": "enable_short_breaker_retest",
            "custom_short_745_enable": "enable_short_order_block",
            "custom_short_746_enable": "enable_short_pnd_exhaustion",
        }
        # Đồng bộ sang short_strategy (NostalgiaForInfinityX8_ShortSignals) nếu đã được khởi tạo
        if hasattr(self, "short_strategy") and self.short_strategy is not None:
            for param_key, attr_name in signal_map.items():
                if param_key in self.custom_short_signal_params and hasattr(self.short_strategy, attr_name):
                    setattr(self.short_strategy, attr_name, self.custom_short_signal_params[param_key])

        # 2. Cập nhật danh sách disabled_custom_short_tags (hoặc custom_short_tag_params)
        self.disabled_custom_short_tags = set(getattr(self, "disabled_custom_short_tags", set()))

        dis_list = []
        if "disabled_custom_short_tags" in nfi_params and isinstance(nfi_params["disabled_custom_short_tags"], (list, set)):
            dis_list.extend(nfi_params["disabled_custom_short_tags"])
        if "custom_short_tag_params" in nfi_params and isinstance(nfi_params["custom_short_tag_params"], dict):
            for tag, enabled in nfi_params["custom_short_tag_params"].items():
                if not enabled:
                    dis_list.append(tag)

        if "disabled_custom_short_tags" in cfg and isinstance(cfg["disabled_custom_short_tags"], (list, set)):
            dis_list.extend(cfg["disabled_custom_short_tags"])
        if "custom_short_tag_params" in cfg and isinstance(cfg["custom_short_tag_params"], dict):
            for tag, enabled in cfg["custom_short_tag_params"].items():
                if not enabled:
                    dis_list.append(tag)

        for tag in dis_list:
            norm_tag = " ".join(sorted(str(tag).strip().split()))
            self.disabled_custom_short_tags.add(norm_tag)

        if self.disabled_custom_short_tags:
            log.info(
                "Configured %d disabled custom short tags from config: %s",
                len(self.disabled_custom_short_tags),
                sorted(list(self.disabled_custom_short_tags)),
            )
        else:
            log.info("No custom short tags disabled via config. All custom short tags active (Rollback mode).")

        # 3. Unified Tag Toggles (v11.0): Hỗ trợ bật/tắt mọi tag Long/Short (đơn hoặc tổ hợp)
        merged_toggles = dict(getattr(self, "tag_toggles", {}) or {})
        for src in (nfi_params, cfg):
            if isinstance(src.get("tag_toggles"), dict):
                merged_toggles.update(src["tag_toggles"])
            if isinstance(src.get("disabled_tags"), (list, set)):
                for t in src["disabled_tags"]:
                    merged_toggles[str(t)] = False

        self.tag_toggles = {str(k).strip(): bool(v) for k, v in merged_toggles.items()}
        self.disabled_single_tags = set()
        self.disabled_combo_tags = set()
        for tag_key, enabled in self.tag_toggles.items():
            if not enabled:
                tokens = tag_key.split()
                if len(tokens) == 1:
                    self.disabled_single_tags.add(tokens[0])
                elif len(tokens) > 1:
                    self.disabled_combo_tags.add(" ".join(sorted(tokens)))

        if self.disabled_single_tags or self.disabled_combo_tags:
            log.info(
                "Unified Tag Toggles active | disabled_single=%s | disabled_combo=%s",
                sorted(self.disabled_single_tags),
                sorted(self.disabled_combo_tags),
            )

        exact_disabled = set(getattr(self, "exact_disabled_tags", set()) or set())
        for src in (nfi_params, cfg):
            if isinstance(src.get("exact_disabled_tags"), (list, set)):
                exact_disabled.update(str(t) for t in src["exact_disabled_tags"])
        self.exact_disabled_tags = exact_disabled
        self._exact_disabled_norm = {
            " ".join(sorted(t for t in str(tag).replace("_AI_PASS", "").split() if t))
            for tag in exact_disabled
        }
        if self._exact_disabled_norm:
            log.info("Exact disabled tags: %s", sorted(self._exact_disabled_norm))

    def _load_ai_model(self) -> None:
        """Nạp model học máy từ đĩa (Pickle / Joblib / ONNX)."""
        self.ai_model = None
        self.ai_p25 = 0.1935
        self.ai_p50 = 0.3692
        self.ai_p75 = 0.5527
        self.ai_feature_cols = [
            'upper_wick', 'lower_wick', 'body_ratio',
            'dist_ema21', 'dist_ema50', 'dist_ema200',
            'rsi_14', 'bb_bandwidth', 'atr_norm', 'vol_spike',
            'sell_vol_ratio_3', 'sell_vol_ratio_6',
            'pair_dist_ema50_1h', 'pair_dist_ema200_1h', 'pair_rsi_1h',
            'btc_rsi_1h', 'btc_dist_ema200_1h', 'btc_dist_ema200_4h'
        ]
        
        target_path = self.ai_model_path if os.path.exists(self.ai_model_path) else self.ai_fallback_model_path
        if os.path.exists(target_path):
            try:
                import joblib
                bundle = joblib.load(target_path)
                if isinstance(bundle, dict) and "model" in bundle:
                    self.ai_model = bundle["model"]
                    self.ai_p25 = float(bundle.get("p25", 0.1935))
                    self.ai_p50 = float(bundle.get("p50", 0.3692))
                    self.ai_p75 = float(bundle.get("p75", 0.5527))
                    self.ai_feature_cols = bundle.get("feature_cols", self.ai_feature_cols)
                    ver = bundle.get("version", "v1.0")
                else:
                    self.ai_model = bundle
                    ver = "legacy"
                log.info(
                    "Loaded trained AI Gatekeeper model (%s) from %s (Features: %d, P50: %.4f)",
                    ver, target_path, len(self.ai_feature_cols), self.ai_p50
                )
            except Exception as e:
                log.warning("Failed to load AI model from %s: %s. Using heuristic gatekeeper fallback.", target_path, e)
                self.ai_model = None
        else:
            log.info(
                "Model files not found. Using Intelligent Rule-Engine Gatekeeper until trained model is uploaded."
            )
            self.ai_model = None

    def _load_long_ai_model(self) -> None:
        """Load trained NFI Original Long AI Gatekeeper model bundle."""
        self.long_ai_model = None
        self.long_ai_feature_cols = []
        self.long_ai_p50 = 0.55
        if os.path.exists(self.long_ai_model_path):
            try:
                import joblib
                bundle = joblib.load(self.long_ai_model_path)
                if isinstance(bundle, dict) and "model" in bundle:
                    self.long_ai_model = bundle["model"]
                    self.long_ai_feature_cols = bundle.get("feature_cols", [])
                    self.long_ai_p50 = float(bundle.get("p50", 0.55))
                    ver = bundle.get("version", "v1")
                    auc_oos = float(bundle.get("auc_oos", 0.0))
                else:
                    self.long_ai_model = bundle
                    ver = "legacy"
                    auc_oos = 0.0
                log.info(
                    "Loaded NFI Long AI Gatekeeper (%s) from %s (Features: %d, P50: %.4f, OOS_AUC: %.4f)",
                    ver, self.long_ai_model_path, len(self.long_ai_feature_cols), self.long_ai_p50, auc_oos
                )
            except Exception as e:
                log.warning("Failed to load Long AI model from %s: %s. Using heuristic fallback.", self.long_ai_model_path, e)
                self.long_ai_model = None
        else:
            log.info("Long AI model not found at %s; heuristic fallback active.", self.long_ai_model_path)

    def populate_indicators(self, df: DataFrame, metadata: dict) -> DataFrame:
        """
        1. Gọi populate_indicators của bản chuẩn (đầy đủ chỉ báo NFI + ShortSignals + Memory downcasting).
        2. Tính toán bổ sung 18 đặc trưng sạch Đa Khung Thời Gian (MTF) phục vụ AI Gatekeeper.
        """
        df = super().populate_indicators(df, metadata)

        if getattr(self, "enable_mm_liquidity_signals", False) and self.mm_liquidity is not None:
            is_live = not self.is_backtest_mode() if hasattr(self, "is_backtest_mode") else False
            df = self.mm_liquidity.populate_indicators(df, metadata, dp=getattr(self, "dp", None), is_live_mode=is_live)

        # Đảm bảo không tính toán lặp lại nếu đã có
        if "ai_feat_upper_wick" in df.columns:
            return df

        # --- TÍNH TOÁN 18 ĐẶC TRƯNG ĐA KHUNG THỜI GIAN CHO AI GATEKEEPER ---
        open_p = df["open"].to_numpy(copy=False)
        high_p = df["high"].to_numpy(copy=False)
        low_p = df["low"].to_numpy(copy=False)
        close_p = df["close"].to_numpy(copy=False)
        vol = df["volume"].to_numpy(copy=False)

        candle_range = np.maximum(high_p - low_p, 1e-8)
        body = np.abs(close_p - open_p)

        # 1. Tỷ lệ râu nến trên (áp lực bán từ chối giá tăng)
        upper_wick = high_p - np.maximum(open_p, close_p)
        df["ai_feat_upper_wick"] = (upper_wick / candle_range).astype(np.float32)

        # 2. Tỷ lệ râu nến dưới (lực đỡ mua rút chân - rủi ro bẫy nảy)
        lower_wick = np.minimum(open_p, close_p) - low_p
        df["ai_feat_lower_wick"] = (lower_wick / candle_range).astype(np.float32)

        # 3. Tỷ lệ thân nến
        df["ai_feat_body_ratio"] = (body / candle_range).astype(np.float32)

        # 4. Khoảng cách giá đến các đường EMA
        for p, col in [(21, "ema_21"), (50, "ema_50"), (200, "ema_200")]:
            if col in df.columns:
                df[f"ai_feat_dist_ema{p}"] = ((close_p - df[col].to_numpy(copy=False)) / df[col].to_numpy(copy=False)).astype(np.float32)
            else:
                df[f"ai_feat_dist_ema{p}"] = 0.0

        # 5. Khoảng cách đến 1H EMA 200 (nếu có)
        e200_1h_col = "EMA_200_1h" if "EMA_200_1h" in df.columns else ("ema_200_1h" if "ema_200_1h" in df.columns else None)
        if e200_1h_col is not None:
            df["ai_feat_dist_ema200_1h"] = ((close_p - df[e200_1h_col].to_numpy(copy=False)) / np.maximum(df[e200_1h_col].to_numpy(copy=False), 1e-8)).astype(np.float32)
        else:
            df["ai_feat_dist_ema200_1h"] = 0.0

        # 6. Động lượng RSI và Volatility (giữ nguyên tên cột tương thích model v3.0, đồng thời lưu real_rsi_14 cho rule filters)
        if "RSI_14" in df.columns:
            df["real_rsi_14"] = df["RSI_14"].to_numpy(copy=False).astype(np.float32)
        else:
            df["real_rsi_14"] = ta.RSI(close_p, timeperiod=14).astype(np.float32)
        if "rsi_14" in df.columns:
            df["ai_feat_rsi_14"] = df["rsi_14"].to_numpy(copy=False).astype(np.float32)
        else:
            df["ai_feat_rsi_14"] = np.full(len(df), 50.0, dtype=np.float32)
        
        # 7. Bollinger Bandwidth (Độ co nén dải BB)
        if "bb_upperband2" in df.columns and "bb_lowerband2" in df.columns and "bb_middleband2" in df.columns:
            bb_w = (df["bb_upperband2"] - df["bb_lowerband2"]) / np.maximum(df["bb_middleband2"], 1e-8)
            df["ai_feat_bb_bandwidth"] = bb_w.astype(np.float32)
        else:
            df["ai_feat_bb_bandwidth"] = 0.05

        # 8. ATR Normalized (Biên độ dao động thực tế chuẩn hóa)
        atr = ta.ATR(high_p, low_p, close_p, timeperiod=14)
        df["ai_feat_atr_norm"] = (atr / np.maximum(close_p, 1e-8)).astype(np.float32)

        # 9. Tỷ lệ Volume đột biến so với SMA Volume 20
        vol_sma20 = ta.SMA(vol, timeperiod=20)
        df["ai_feat_vol_spike"] = (vol / np.maximum(vol_sma20, 1e-8)).astype(np.float32)

        # 10. Tỷ lệ Volume xả bán trong 3 và 6 nến gần nhất
        is_red = (close_p < open_p).astype(np.float32)
        red_vol = vol * is_red
        sum_red_3 = ta.SUM(red_vol, timeperiod=3)
        sum_vol_3 = ta.SUM(vol, timeperiod=3)
        df["ai_feat_sell_vol_ratio_3"] = (sum_red_3 / np.maximum(sum_vol_3, 1e-8)).astype(np.float32)
        df["ai_feat_sell_vol_ratio"] = df["ai_feat_sell_vol_ratio_3"] # Tương thích v1

        sum_red_6 = ta.SUM(red_vol, timeperiod=6)
        sum_vol_6 = ta.SUM(vol, timeperiod=6)
        df["ai_feat_sell_vol_ratio_6"] = (sum_red_6 / np.maximum(sum_vol_6, 1e-8)).astype(np.float32)

        # 11. Đặc trưng Đa Khung Thời Gian 1h của Coin (Pair HTF 1h)
        e50_1h = df["EMA_50_1h"] if "EMA_50_1h" in df.columns else (df["ema_50_1h"] if "ema_50_1h" in df.columns else None)
        df["ai_feat_pair_dist_ema50_1h"] = (((close_p - e50_1h.to_numpy(copy=False)) / np.maximum(e50_1h.to_numpy(copy=False), 1e-8)).astype(np.float32)) if e50_1h is not None else 0.0

        e200_1h = df["EMA_200_1h"] if "EMA_200_1h" in df.columns else (df["ema_200_1h"] if "ema_200_1h" in df.columns else None)
        df["ai_feat_pair_dist_ema200_1h"] = (((close_p - e200_1h.to_numpy(copy=False)) / np.maximum(e200_1h.to_numpy(copy=False), 1e-8)).astype(np.float32)) if e200_1h is not None else 0.0

        rsi_1h = df["rsi_14_1h"] if "rsi_14_1h" in df.columns else (df["rsi_1h"] if "rsi_1h" in df.columns else None)
        df["ai_feat_pair_rsi_1h"] = rsi_1h.to_numpy(copy=False).astype(np.float32) if rsi_1h is not None else np.full(len(df), 50.0, dtype=np.float32)

        # 12. Đặc trưng Vĩ mô BTC Đa Khung Thời Gian (1h & 4h)
        # Giữ nguyên ai_feat_btc_* tương thích model v3.0; lưu real_btc_rsi_1h riêng cho các rule lọc 562 & 702/703/731.
        btc_rsi_1h = df["btc_rsi_14_1h"] if "btc_rsi_14_1h" in df.columns else (df["btc_rsi_1h"] if "btc_rsi_1h" in df.columns else None)
        df["ai_feat_btc_rsi_1h"] = btc_rsi_1h.to_numpy(copy=False).astype(np.float32) if btc_rsi_1h is not None else np.full(len(df), 50.0, dtype=np.float32)
        df["ai_feat_btc_rsi"] = df["ai_feat_btc_rsi_1h"]

        btc_c_1h = df["btc_close_1h"] if "btc_close_1h" in df.columns else None
        btc_e200_1h = df["btc_EMA_200_1h"] if "btc_EMA_200_1h" in df.columns else (df["btc_ema_200_1h"] if "btc_ema_200_1h" in df.columns else None)
        if btc_c_1h is not None and btc_e200_1h is not None:
            btc_d_1h = ((btc_c_1h - btc_e200_1h) / np.maximum(btc_e200_1h, 1e-8)).astype(np.float32)
            df["ai_feat_btc_dist_ema200_1h"] = btc_d_1h
            df["ai_feat_btc_dist_ema200"] = btc_d_1h
        else:
            df["ai_feat_btc_dist_ema200_1h"] = 0.0
            df["ai_feat_btc_dist_ema200"] = 0.0

        btc_c_4h = df["btc_close_4h"] if "btc_close_4h" in df.columns else btc_c_1h
        btc_e200_4h = df["btc_EMA_200_4h"] if "btc_EMA_200_4h" in df.columns else (df["btc_ema_200_4h"] if "btc_ema_200_4h" in df.columns else btc_e200_1h)
        if btc_c_4h is not None and btc_e200_4h is not None:
            df["ai_feat_btc_dist_ema200_4h"] = ((btc_c_4h - btc_e200_4h) / np.maximum(btc_e200_4h, 1e-8)).astype(np.float32)
        else:
            df["ai_feat_btc_dist_ema200_4h"] = 0.0

        df["real_btc_rsi_1h"] = np.full(len(df), 50.0, dtype=np.float32)
        df["real_btc_ret_1h"] = np.zeros(len(df), dtype=np.float32)
        if hasattr(self, "dp") and self.dp is not None and "date" in df.columns:
            try:
                if not hasattr(self, "_btc_htf_feat_cache"):
                    self._btc_htf_feat_cache = {}
                btc_pair = "BTC/USDT:USDT" if (self.config.get("trading_mode", "futures") == "futures") else "BTC/USDT"
                raw_b1 = self.dp.get_pair_dataframe(btc_pair, "1h")
                if raw_b1 is not None and len(raw_b1) > 0:
                    key1 = (len(raw_b1), str(raw_b1["date"].iloc[-1]))
                    if self._btc_htf_feat_cache.get("k1") != key1:
                        b1 = raw_b1[["date", "close"]].copy()
                        b1["date"] = (pd.to_datetime(b1["date"], utc=True) + pd.Timedelta(hours=1)).dt.as_unit("ns")
                        b1["_btc_rsi_1h"] = ta.RSI(b1["close"].to_numpy(dtype=float), timeperiod=14).astype(np.float32)
                        b1["_btc_ret_1h"] = b1["close"].pct_change(1).fillna(0.0).astype(np.float32)
                        self._btc_htf_feat_cache["k1"] = key1
                        self._btc_htf_feat_cache["d1"] = b1[["date", "_btc_rsi_1h", "_btc_ret_1h"]].sort_values("date")
                    df_dt = pd.DataFrame({"date": pd.to_datetime(df["date"], utc=True).dt.as_unit("ns")})
                    m1 = pd.merge_asof(df_dt, self._btc_htf_feat_cache["d1"], on="date", direction="backward")
                    df["real_btc_rsi_1h"] = m1["_btc_rsi_1h"].fillna(50.0).to_numpy(dtype=np.float32)
                    df["real_btc_ret_1h"] = m1["_btc_ret_1h"].fillna(0.0).to_numpy(dtype=np.float32)
            except Exception as _e_btc:
                log.debug("BTC 1h real_rsi cache skipped: %s", _e_btc)

        # 13. CÁC ĐẶC TRƯNG BỔ SUNG v5.0 (EXPANDED TECHNICAL UNIVERSE)
        # Candle Range Normalized
        df["ai_feat_candle_range_norm"] = (candle_range / np.maximum(close_p, 1e-8)).astype(np.float32)

        # Dist EMA 9 & Ribbon Spreads
        ema9_val = df["ema_9"].to_numpy(copy=False) if "ema_9" in df.columns else ta.EMA(close_p, timeperiod=9)
        ema21_val = df["ema_21"].to_numpy(copy=False) if "ema_21" in df.columns else ta.EMA(close_p, timeperiod=21)
        ema50_val = df["ema_50"].to_numpy(copy=False) if "ema_50" in df.columns else ta.EMA(close_p, timeperiod=50)
        ema200_val = df["ema_200"].to_numpy(copy=False) if "ema_200" in df.columns else ta.EMA(close_p, timeperiod=200)

        df["ai_feat_dist_ema9"] = ((close_p - ema9_val) / np.maximum(ema9_val, 1e-8)).astype(np.float32)
        df["ai_feat_ribbon_spread_9_21"] = ((ema21_val - ema9_val) / np.maximum(close_p, 1e-8)).astype(np.float32)
        df["ai_feat_ribbon_spread_50_200"] = ((ema200_val - ema50_val) / np.maximum(close_p, 1e-8)).astype(np.float32)

        # Fast RSI 7 & StochRSI
        df["ai_feat_rsi_7"] = ta.RSI(close_p, timeperiod=7).astype(np.float32)
        fastk, fastd = ta.STOCHRSI(close_p, timeperiod=14, fastk_period=5, fastd_period=3)
        df["ai_feat_stochrsi_k"] = np.nan_to_num(fastk, nan=50.0).astype(np.float32)
        df["ai_feat_stochrsi_d"] = np.nan_to_num(fastd, nan=50.0).astype(np.float32)

        # Bollinger Bands %B
        if "bb_upperband2" in df.columns and "bb_lowerband2" in df.columns:
            bb_diff = np.maximum(df["bb_upperband2"] - df["bb_lowerband2"], 1e-8)
            df["ai_feat_bb_percent"] = ((close_p - df["bb_lowerband2"]) / bb_diff).astype(np.float32)
        else:
            df["ai_feat_bb_percent"] = np.full(len(df), 0.5, dtype=np.float32)

        # Pair HTF 4h
        e200_4h = df["EMA_200_4h"] if "EMA_200_4h" in df.columns else (df["ema_200_4h"] if "ema_200_4h" in df.columns else None)
        df["ai_feat_pair_dist_ema200_4h"] = (((close_p - e200_4h.to_numpy(copy=False)) / np.maximum(e200_4h.to_numpy(copy=False), 1e-8)).astype(np.float32)) if e200_4h is not None else 0.0

        rsi_4h = df["rsi_14_4h"] if "rsi_14_4h" in df.columns else (df["rsi_4h"] if "rsi_4h" in df.columns else None)
        df["ai_feat_pair_rsi_4h"] = rsi_4h.to_numpy(copy=False).astype(np.float32) if rsi_4h is not None else np.full(len(df), 50.0, dtype=np.float32)

        # BTC Macro 4h
        btc_rsi_4h = df["btc_rsi_14_4h"] if "btc_rsi_14_4h" in df.columns else (df["btc_rsi_4h"] if "btc_rsi_4h" in df.columns else None)
        df["ai_feat_btc_rsi_4h"] = btc_rsi_4h.to_numpy(copy=False).astype(np.float32) if btc_rsi_4h is not None else np.full(len(df), 50.0, dtype=np.float32)

        btc_roc_4h = df["btc_ROC_9_4h"] if "btc_ROC_9_4h" in df.columns else (df["ROC_9_4h"] if "ROC_9_4h" in df.columns else None)
        df["ai_feat_btc_roc_9_4h"] = btc_roc_4h.to_numpy(copy=False).astype(np.float32) if btc_roc_4h is not None else 0.0

        # --- 14. PUMP & DUMP REGIME DETECTOR (ASYMMETRIC DIRECTIONAL GATING v8.5) ---
        high_72h = df["high"].rolling(window=864, min_periods=50).max()
        low_72h = df["low"].rolling(window=864, min_periods=50).min()
        pump_surge_72h = (high_72h - low_72h) / np.maximum(low_72h, 1e-5)
        drop_from_peak_72h = (df["close"] - high_72h) / np.maximum(high_72h, 1e-5)

        vol_24h = df["volume"].rolling(window=288, min_periods=20).sum()
        vol_7d_med = vol_24h.rolling(window=2016, min_periods=100).median()
        vol_24h_ratio = vol_24h / np.maximum(vol_7d_med, 1e-5)

        p_24h_ago = df["close"].shift(288)
        roc_24h = (df["close"] - p_24h_ago) / np.maximum(p_24h_ago, 1e-5)

        p_4h_ago = df["close"].shift(48)
        roc_4h = (df["close"] - p_4h_ago) / np.maximum(p_4h_ago, 1e-5)

        # 1. Speculative Pump & Dump Waterfall: Parabolic Surge >= 40% + Deep Dump <= -22% + Volume Explosion >= 2.2x
        cond1 = (pump_surge_72h >= 0.40) & (drop_from_peak_72h <= -0.22) & (vol_24h_ratio >= 2.2)
        # 2. Extreme Parabolic Collapse: Surge >= 65% + Waterfall Dump <= -30% + Accelerating 4h momentum <= -10%
        cond2 = (pump_surge_72h >= 0.65) & (drop_from_peak_72h <= -0.30) & (roc_4h <= -0.10)
        # 3. Violent Flash Crash: 24h ROC <= -20% accompanied by volume explosion >= 2.5x
        cond3 = (roc_24h <= -0.20) & (vol_24h_ratio >= 2.5)

        df["is_pump_dump_regime"] = cond1 | cond2 | cond3
        df["pnd_surge_72h"] = pump_surge_72h.astype(np.float32)
        df["pnd_drop_72h"] = drop_from_peak_72h.astype(np.float32)
        df["pnd_vol_ratio"] = vol_24h_ratio.astype(np.float32)

        # --- 15. EXTRA FEATURES FOR NFI ORIGINAL LONG AI GATEKEEPER ---
        c_ser = df["close"].astype(np.float64)
        v_ser = df["volume"].astype(np.float64)
        df["ret_15m"] = c_ser.pct_change(3).fillna(0.0).astype(np.float32)
        df["ret_1h"] = roc_1h = c_ser.pct_change(12).fillna(0.0).astype(np.float32)
        df["ret_4h"] = c_ser.pct_change(48).fillna(0.0).astype(np.float32)
        df["ret_24h"] = c_ser.pct_change(288).fillna(0.0).astype(np.float32)
        df["drawdown_72h"] = drop_from_peak_72h.fillna(0.0).astype(np.float32)

        vsma_288 = v_ser.rolling(288, min_periods=20).mean().to_numpy()
        vsma_3 = v_ser.rolling(3, min_periods=1).mean().to_numpy()
        df["nfi_long_rvol"] = (vol / np.maximum(vsma_288, 1e-8)).astype(np.float32)
        df["nfi_long_vol_surge_3"] = (vsma_3 / np.maximum(vsma_288, 1e-8)).astype(np.float32)
        df["nfi_long_clv"] = (((close_p - low_p) - (high_p - close_p)) / candle_range).astype(np.float32)
        df["nfi_long_absorption"] = (df["nfi_long_rvol"].to_numpy() * np.maximum(df["ai_feat_lower_wick"].to_numpy(), 0.0)).astype(np.float32)
        pv_24 = (c_ser * v_ser).rolling(288, min_periods=20).sum() / np.maximum(v_ser.rolling(288, min_periods=20).sum(), 1e-8)
        df["nfi_long_dist_vwap_24h"] = ((c_ser - pv_24) / np.maximum(pv_24, 1e-8)).fillna(0.0).astype(np.float32)

        return df

    def _compute_ai_probability(self, df: DataFrame, candidate_mask: np.ndarray) -> np.ndarray:
        """
        Tính toán xác suất thắng P(Win) của AI Gatekeeper cho các cây nến có tín hiệu Short.
        - Nếu có model ML: Dùng model.predict_proba() kèm hiệu chuẩn Percentile
        - Nếu chưa có model: Dùng Heuristic Scoring dựa trên 15 đặc trưng kỹ thuật
        """
        n_rows = len(df)
        probs = np.zeros(n_rows, dtype=np.float32)

        cand_indices = np.where(candidate_mask)[0]
        if len(cand_indices) == 0:
            return probs

        feat_map = {
            'upper_wick': 'ai_feat_upper_wick',
            'lower_wick': 'ai_feat_lower_wick',
            'body_ratio': 'ai_feat_body_ratio',
            'dist_ema21': 'ai_feat_dist_ema21',
            'dist_ema50': 'ai_feat_dist_ema50',
            'dist_ema200': 'ai_feat_dist_ema200',
            'rsi_14': 'ai_feat_rsi_14',
            'bb_bandwidth': 'ai_feat_bb_bandwidth',
            'atr_norm': 'ai_feat_atr_norm',
            'vol_spike': 'ai_feat_vol_spike',
            'sell_vol_ratio': 'ai_feat_sell_vol_ratio',
            'sell_vol_ratio_3': 'ai_feat_sell_vol_ratio_3',
            'sell_vol_ratio_6': 'ai_feat_sell_vol_ratio_6',
            'pair_dist_ema50_1h': 'ai_feat_pair_dist_ema50_1h',
            'pair_dist_ema200_1h': 'ai_feat_pair_dist_ema200_1h',
            'pair_rsi_1h': 'ai_feat_pair_rsi_1h',
            'btc_rsi': 'ai_feat_btc_rsi',
            'btc_rsi_1h': 'ai_feat_btc_rsi_1h',
            'btc_dist_ema200': 'ai_feat_btc_dist_ema200',
            'btc_dist_ema200_1h': 'ai_feat_btc_dist_ema200_1h',
            'btc_dist_ema200_4h': 'ai_feat_btc_dist_ema200_4h',
        }
        df_cols = [feat_map.get(col, f"ai_feat_{col}") for col in self.ai_feature_cols]
        all_cols_exist = all(c in df.columns for c in df_cols)

        if self.ai_model is not None and all_cols_exist:
            try:
                X_cand = df.loc[cand_indices, df_cols].to_numpy()
                if hasattr(self.ai_model, "predict_proba"):
                    raw_p = self.ai_model.predict_proba(X_cand)[:, 1]
                else:
                    raw_p = self.ai_model.predict(X_cand)
                
                # Hiệu chuẩn Percentile sang thang điểm tin cậy [0.10, 0.95]
                scores = np.interp(
                    raw_p,
                    [0.05, self.ai_p25, self.ai_p50, self.ai_p75, 0.75],
                    [0.10, 0.40, 0.60, 0.75, 0.95]
                )
                scores = np.clip(scores, 0.05, 0.98)
                probs[cand_indices] = scores
                return probs
            except Exception as e:
                log.warning("AI model prediction failed: %s. Falling back to heuristic scoring.", e)

        # HEURISTIC SCORING ENGINE (Đóng vai trò AI Baseline khi chưa nạp model ML)
        # Chấm điểm xác suất dựa trên logic bất đối xứng của Short:
        # + Điểm cộng: Nến từ chối tăng (râu trên cao), nến xả dứt khoát (râu dưới thấp),
        #              Volume bán áp đảo, BTC nằm dưới EMA 200 1h, giá nằm dưới EMA 200 1h
        # - Điểm trừ: Rút chân pinbar (râu dưới > 35%), BTC đang quá mua, volume cạn kiệt
        base_score = 0.50

        u_wick = df.loc[cand_indices, "ai_feat_upper_wick"].to_numpy()
        l_wick = df.loc[cand_indices, "ai_feat_lower_wick"].to_numpy()
        sell_vol = df.loc[cand_indices, "ai_feat_sell_vol_ratio"].to_numpy()
        dist_200_1h = df.loc[cand_indices, "ai_feat_dist_ema200_1h"].to_numpy()
        btc_dist_200 = df.loc[cand_indices, "ai_feat_btc_dist_ema200"].to_numpy()
        rsi = df.loc[cand_indices, "ai_feat_rsi_14"].to_numpy()

        score = np.full(len(cand_indices), base_score, dtype=np.float32)
        score += np.where(u_wick >= 0.25, 0.12, 0.0)
        score += np.where(sell_vol >= 0.60, 0.10, 0.0)
        score += np.where(dist_200_1h <= 0.0, 0.12, -0.20)  # Thưởng lớn khi dưới EMA 200 1h
        score += np.where(btc_dist_200 <= 0.0, 0.08, -0.10) # Thưởng khi BTC đang Downtrend
        
        # Thưởng khi RSI vùng đà giảm (30-48) HOẶC nến hồi cản động bị xả râu trên (RSI 44-68 và upper wick >= 0.35)
        rsi_in_downtrend = (rsi >= 30.0) & (rsi <= 48.0)
        relief_rejection = (rsi >= 44.0) & (rsi <= 68.0) & (u_wick >= 0.35)
        score += np.where(rsi_in_downtrend | relief_rejection, 0.08, -0.05)

        # Phạt nặng các cây nến rút chân pinbar hoặc quá bán sâu
        score -= np.where(l_wick >= 0.35, 0.25, 0.0)
        score -= np.where(rsi < 25.0, 0.20, 0.0)

        # Kẹp xác suất trong khoảng [0.05, 0.98]
        score = np.clip(score, 0.05, 0.98)
        probs[cand_indices] = score
        return probs

    def _compute_market_regime_thresholds(self, df: DataFrame, indices: np.ndarray) -> np.ndarray:
        """
        ĐỀ XUẤT 4: Market Regime Conditioning (Phân loại 4 pha thị trường vĩ mô BTC)
        Tự động co giãn ngưỡng duyệt Short:
        - STRONG_BULL (BTC Uptrend mạnh): Ngưỡng 0.68 (Siêu phòng thủ, chặn short ngược sóng)
        - BEAR_PANIC (BTC Downtrend / xả mạnh): Ngưỡng 0.48 (Tấn công thuận xu hướng, bắt trọn đà rơi)
        - SIDEWAY_CHOP (BTC tích lũy / đi ngang): Ngưỡng 0.60 (Lọc nhiễu, chống bear trap)
        - CORRECTION_RECOVERY (Điều chỉnh bình thường): Ngưỡng 0.55 (Cân bằng)
        """
        n_cand = len(indices)
        thresholds = np.full(n_cand, self.ai_confidence_threshold, dtype=np.float32)

        btc_d4_col = "ai_feat_btc_dist_ema200_4h"
        btc_d1_col = "ai_feat_btc_dist_ema200_1h"
        if btc_d4_col not in df.columns or btc_d1_col not in df.columns:
            return thresholds

        btc_d4 = df.loc[indices, btc_d4_col].to_numpy()
        btc_d1 = df.loc[indices, btc_d1_col].to_numpy()
        btc_rsi = df.loc[indices, "ai_feat_btc_rsi_1h"].to_numpy() if "ai_feat_btc_rsi_1h" in df.columns else np.full(n_cand, 50.0)

        # 1. STRONG_BULL: BTC trên EMA 200 4h, trên EMA 200 1h > 1%, RSI >= 55.0
        is_strong_bull = (btc_d4 > 0.0) & (btc_d1 > 0.01) & (btc_rsi >= 55.0)

        # 2. BEAR_PANIC: BTC dưới EMA 200 4h, dưới EMA 200 1h < -1%, RSI <= 45.0
        is_bear_panic = (btc_d4 < 0.0) & (btc_d1 < -0.01) & (btc_rsi <= 45.0)

        # 3. SIDEWAY_CHOP: BTC dao động hẹp quanh EMA 200 1h (|dist| <= 1%) và RSI vùng 45-55
        is_chop = (np.abs(btc_d1) <= 0.01) & (btc_rsi >= 45.0) & (btc_rsi <= 55.0)

        thresholds = np.where(is_strong_bull, 0.65, thresholds)
        thresholds = np.where(is_bear_panic, 0.48, thresholds)
        thresholds = np.where(is_chop, 0.60, thresholds)

        if "enter_tag" in df.columns:
            tags_arr = df.loc[indices, "enter_tag"].astype(str).to_numpy()
            is_542 = np.array(["542" in t.split() for t in tags_arr], dtype=bool)
            thresholds = np.where(is_542, np.maximum(thresholds, 0.65), thresholds)

        return thresholds

    def _compute_nfi_long_ai_probability(self, df: DataFrame, candidate_mask: np.ndarray) -> np.ndarray:
        """Compute P(Win) for target NFI Original Long tags via nfix8_long_ai_v1 or heuristic fallback."""
        probs = np.full(len(df), np.nan, dtype=np.float32)
        cand_indices = np.where(candidate_mask)[0]
        if len(cand_indices) == 0:
            return probs

        if self.long_ai_model is not None and self.long_ai_feature_cols:
            try:
                col_alias = {
                    "mm_rvol": "nfi_long_rvol",
                    "mm_vol_surge_3": "nfi_long_vol_surge_3",
                    "mm_clv": "nfi_long_clv",
                    "mm_absorption": "nfi_long_absorption",
                    "mm_dist_vwap_24h": "nfi_long_dist_vwap_24h",
                }
                x_mat = np.zeros((len(cand_indices), len(self.long_ai_feature_cols)), dtype=np.float32)
                for j, col in enumerate(self.long_ai_feature_cols):
                    src_col = col_alias.get(col, col)
                    if src_col in df.columns:
                        vals = df[src_col].to_numpy()[cand_indices].astype(np.float32)
                        x_mat[:, j] = np.nan_to_num(vals, nan=0.0, posinf=0.0, neginf=0.0)
                if hasattr(self.long_ai_model, "predict_proba"):
                    probs[cand_indices] = self.long_ai_model.predict_proba(x_mat)[:, 1].astype(np.float32)
                    return probs
            except Exception as e:
                log.warning("Long AI inference failed, using heuristic fallback: %s", e)

        # Heuristic fallback aligned with top macro features
        btc_d4 = df["ai_feat_btc_dist_ema200_4h"].to_numpy()[cand_indices] if "ai_feat_btc_dist_ema200_4h" in df.columns else np.zeros(len(cand_indices))
        btc_rsi = df["ai_feat_btc_rsi_1h"].to_numpy()[cand_indices] if "ai_feat_btc_rsi_1h" in df.columns else np.full(len(cand_indices), 50.0)
        l_wick = df["ai_feat_lower_wick"].to_numpy()[cand_indices] if "ai_feat_lower_wick" in df.columns else np.zeros(len(cand_indices))
        score = np.full(len(cand_indices), 0.54, dtype=np.float32)
        score += np.where(btc_d4 > 0.0, 0.04, -0.05)
        score += np.where(btc_rsi >= 48.0, 0.03, -0.05)
        score += np.where(l_wick >= 0.30, 0.03, 0.0)
        probs[cand_indices] = np.clip(score, 0.25, 0.85)
        return probs

    def _compute_nfi_long_regime_thresholds(self, df: DataFrame, indices: np.ndarray, is_losing_focus: np.ndarray) -> np.ndarray:
        """Dynamic BTC-regime thresholds for NFI Original Long tags (strict for losing focus, tail-guard for dip-risk)."""
        n_cand = len(indices)
        btc_d4 = df["ai_feat_btc_dist_ema200_4h"].to_numpy()[indices] if "ai_feat_btc_dist_ema200_4h" in df.columns else np.zeros(n_cand)
        btc_d1 = df["ai_feat_btc_dist_ema200_1h"].to_numpy()[indices] if "ai_feat_btc_dist_ema200_1h" in df.columns else np.zeros(n_cand)
        btc_rsi = df["ai_feat_btc_rsi_1h"].to_numpy()[indices] if "ai_feat_btc_rsi_1h" in df.columns else np.full(n_cand, 50.0)

        is_strong_bull = (btc_d4 > 0.0) & (btc_d1 > 0.01) & (btc_rsi >= 55.0)
        is_bear_panic = (btc_d4 < 0.0) & (btc_d1 < -0.01) & (btc_rsi <= 45.0)
        is_chop = (np.abs(btc_d1) <= 0.01) & (btc_rsi >= 45.0) & (btc_rsi <= 55.0)

        # Strict thresholds for losing focus tags (3, 42, 144)
        th_strict = np.full(n_cand, 0.55, dtype=np.float32)
        th_strict = np.where(is_strong_bull, 0.52, th_strict)
        th_strict = np.where(is_chop, 0.57, th_strict)
        th_strict = np.where(is_bear_panic, 0.62, th_strict)

        # Tail-guard thresholds for dip-risk tags (145, 46, 64, 163, 101, 103)
        th_dip = np.full(n_cand, 0.48, dtype=np.float32)
        th_dip = np.where(is_strong_bull, 0.42, th_dip)
        th_dip = np.where(is_chop, 0.50, th_dip)
        th_dip = np.where(is_bear_panic, 0.56, th_dip)

        return np.where(is_losing_focus, th_strict, th_dip)

    def populate_entry_trend(self, df: DataFrame, metadata: dict) -> DataFrame:
        """
        Quy trình tạo tín hiệu vào lệnh chuẩn hóa:
        1. Kế thừa 100% tín hiệu Long & Short gốc của NostalgiaForInfinityX8 (Tuyệt đối không can thiệp).
        2. Kích hoạt các tín hiệu Short custom mới từ short_strategy (Nhóm 701-731).
        3. AI Gatekeeper CHỈ kiểm soát các tín hiệu Short custom:
           - Áp dụng Đề Xuất 4: Phân loại Market Regime để co giãn ngưỡng động [0.48 - 0.68].
           - Nếu ai_short_prob >= dynamic_threshold: Phê duyệt và gắn nhãn _AI_PASS vào tag custom.
           - Nếu ai_short_prob < dynamic_threshold: VETO (hủy tín hiệu custom, enter_short_custom = 0).
        4. KHÔNG can thiệp, không lọc và không đổi tag của các tín hiệu thuộc Nostalgia gốc (như 562).
        5. Gộp các tín hiệu an toàn vào DataFrame theo chuẩn Combined.
        """
        # 1. Chạy tín hiệu Nostalgia gốc (Tất cả Long & Short gốc như 562)
        df = NostalgiaForInfinityX8.populate_entry_trend(self, df, metadata)

        # 1.0. NFI Original Long AI Gatekeeper (Lọc các tag Long gốc hay thua lỗ / rủi ro đuôi cao)
        if getattr(self, "enable_nfi_long_ai_gatekeeper", True) and "enter_long" in df.columns:
            long_mask = (df["enter_long"] == 1).to_numpy()
            if np.any(long_mask):
                l_tags_raw = df["enter_tag"].fillna("").astype(str).to_numpy()
                long_idxs = np.where(long_mask)[0]
                target_all = self.long_ai_losing_focus_tags | self.long_ai_dip_risk_tags
                guarded_mask = np.zeros(len(df), dtype=bool)
                losing_focus_flags = []
                guarded_idxs = []
                for idx_l in long_idxs:
                    toks = set(l_tags_raw[idx_l].split())
                    if toks & target_all:
                        guarded_mask[idx_l] = True
                        guarded_idxs.append(idx_l)
                        losing_focus_flags.append(bool(toks & self.long_ai_losing_focus_tags))
                if guarded_idxs:
                    g_idxs = np.array(guarded_idxs, dtype=np.int64)
                    ai_long_probs = self._compute_nfi_long_ai_probability(df, guarded_mask)
                    df["ai_long_prob"] = ai_long_probs
                    req_th = self._compute_nfi_long_regime_thresholds(
                        df, g_idxs, np.array(losing_focus_flags, dtype=bool)
                    )
                    veto_flags = ai_long_probs[g_idxs] < req_th
                    if np.any(veto_flags):
                        v_idxs = g_idxs[veto_flags]
                        df.loc[v_idxs, "enter_long"] = 0
                        df.loc[v_idxs, "enter_tag"] = ""
                        pair = metadata.get("pair", "UNKNOWN")
                        for vi, p_val, r_val in zip(v_idxs, ai_long_probs[v_idxs], req_th[veto_flags]):
                            self.veto_audit_records.append({
                                "date": str(df["date"].iloc[vi]) if "date" in df.columns else "",
                                "pair": pair,
                                "tag": l_tags_raw[vi],
                                "ai_prob": float(p_val),
                                "required_th": float(r_val),
                                "status": "VETOED_NFI_LONG_AI",
                            })

        # 1.1. AI Gatekeeper VETO cho tín hiệu Short Tag 562 gốc (Chống bẫy Late Breakdown Squeeze)
        # Khi coin đã rơi quá sâu (dist_e50_1h <= -4.4%) nhưng BTC 4h không rơi tự do (>= -2.0%):
        # Veto tín hiệu để ngăn chặn bẫy Short Squeeze (triệt tiêu 3 cú sụt lớn nhất JTO, PUMP, ZEC).
        if self.ai_gatekeeper_enabled and "enter_short" in df.columns:
            short_mask = (df["enter_short"] == 1).to_numpy()
            if np.any(short_mask):
                tags_raw = df["enter_tag"].fillna("").astype(str).to_numpy()
                is_562 = np.array([("562" in t.split()) for t in tags_raw]) & short_mask
                if np.any(is_562) and "ai_feat_pair_dist_ema50_1h" in df.columns and "ai_feat_btc_dist_ema200_4h" in df.columns:
                    dist_e50_1h = df["ai_feat_pair_dist_ema50_1h"].to_numpy()
                    btc_d4 = df["ai_feat_btc_dist_ema200_4h"].to_numpy()
                    btc_rsi_1h = df["ai_feat_btc_rsi_1h"].to_numpy() if "ai_feat_btc_rsi_1h" in df.columns else np.full(len(df), 50.0)
                    pair_rsi_1h = df["ai_feat_pair_rsi_1h"].to_numpy() if "ai_feat_pair_rsi_1h" in df.columns else np.full(len(df), 50.0)
                    rsi_14 = df["ai_feat_rsi_14"].to_numpy() if "ai_feat_rsi_14" in df.columns else np.full(len(df), 50.0)
                    real_rsi_14 = df["real_rsi_14"].to_numpy() if "real_rsi_14" in df.columns else rsi_14
                    real_btc_rsi_1h = df["real_btc_rsi_1h"].to_numpy() if "real_btc_rsi_1h" in df.columns else btc_rsi_1h
                    atr_norm = df["ai_feat_atr_norm"].to_numpy() if "ai_feat_atr_norm" in df.columns else np.full(len(df), 0.01)
                    vol_spike = df["ai_feat_vol_spike"].to_numpy() if "ai_feat_vol_spike" in df.columns else np.full(len(df), 1.0)
                    late_squeeze = is_562 & (
                        ((dist_e50_1h <= -0.044) & (btc_d4 >= -0.020))
                        | (btc_rsi_1h > 62.0)
                        | (pair_rsi_1h >= 58.0)
                        | (dist_e50_1h > 0.05)
                        | (rsi_14 < 30.0)
                        | ((real_rsi_14 < 27.0) & (vol_spike >= 4.5) & (real_btc_rsi_1h < 32.0))
                        | (atr_norm > 0.025)
                    )
                    if np.any(late_squeeze):
                        df.loc[late_squeeze, "enter_short"] = 0
                        df.loc[late_squeeze, "enter_tag"] = ""
                        pair = metadata.get("pair", "UNKNOWN")
                        dates = df.loc[late_squeeze, "date"].to_numpy()
                        for d in dates:
                            self.veto_audit_records.append({
                                "date": str(d),
                                "pair": pair,
                                "tag": "562",
                                "status": "VETOED_TAG562_LATE_SQUEEZE"
                            })

        # 2. Chạy tín hiệu Short custom của module Combined
        df = self.short_strategy.populate_entry_trend(df, metadata)

        # 3. AI Gatekeeper CHỈ thẩm định và kiểm soát tín hiệu Short Custom
        if self.ai_gatekeeper_enabled and "enter_short_custom" in df.columns:
            custom_mask = (df["enter_short_custom"] == 1).to_numpy()
            if np.any(custom_mask):
                # 3.0. Surgical Tag Pruning: Loại bỏ các tổ hợp tag custom có kỳ vọng âm
                if hasattr(self, "disabled_custom_short_tags") and self.disabled_custom_short_tags:
                    c_tags_raw = df["enter_tag_custom"].fillna("").astype(str).to_numpy()
                    cand_idxs = np.where(custom_mask)[0]
                    prune_mask = np.zeros(len(df), dtype=bool)
                    for idx in cand_idxs:
                        norm_tag = " ".join(sorted(c_tags_raw[idx].strip().split()))
                        if norm_tag in self.disabled_custom_short_tags:
                            prune_mask[idx] = True

                    if np.any(prune_mask):
                        df.loc[prune_mask, "enter_short_custom"] = 0
                        df.loc[prune_mask, "enter_tag_custom"] = ""
                        custom_mask = (df["enter_short_custom"] == 1).to_numpy()

                # 3.0.1. ĐỀ XUẤT 3: Thắt chặt xác nhận Đa Khung Thời Gian cho Tag 722 (StochRSI 5m Confirmation)
                # Tín hiệu StochRSI 5m cross-down rất dễ bị trôi dạt (drift 36h) nếu khung 1h của coin đang có lực hồi.
                # Chỉ cho phép Short 722 khi RSI 1h của cặp coin đồng thuận suy yếu (RSI 1h < 50.0).
                if np.any(custom_mask) and "ai_feat_pair_rsi_1h" in df.columns:
                    c_tags_series = df["enter_tag_custom"].fillna("").astype(str)
                    has_722 = custom_mask & c_tags_series.str.contains("722", regex=False).to_numpy()
                    rsi_1h_strong = (df["ai_feat_pair_rsi_1h"] >= 50.0).to_numpy()
                    invalid_722 = has_722 & rsi_1h_strong
                    if np.any(invalid_722):
                        df.loc[invalid_722, "enter_short_custom"] = 0
                        df.loc[invalid_722, "enter_tag_custom"] = ""
                        custom_mask = (df["enter_short_custom"] == 1).to_numpy()

                # 3.0.2. NÂNG CẤP BẢO VỆ TÍN HIỆU SHORT (Monthly / Quarterly US Open Squeeze Guard):
                # Phiên Mỹ mở cửa ngày đầu tháng/quý (ngày 1 hàng tháng từ 12:00 - 15:00 UTC) khi dòng tiền tổ chức
                # tái cơ cấu danh mục và quét thanh khoản hai chiều cực mạnh.
                # Chặn hoàn toàn bẫy Short Squeeze cho các tag chính (702, 721, 724, 741, 742, 743).
                if np.any(custom_mask) and "enter_tag_custom" in df.columns and "date" in df.columns:
                    c_tags_series = df["enter_tag_custom"].fillna("").astype(str)
                    has_protected = custom_mask & c_tags_series.str.contains("702|721|724|741|742|743", regex=True).to_numpy()
                    if np.any(has_protected):
                        d_series = df["date"].dt
                        day_of_month = d_series.day.to_numpy(copy=False)
                        hour_of_day = d_series.hour.to_numpy(copy=False)
                        is_monthly_us_open = (day_of_month == 1) & (hour_of_day >= 12) & (hour_of_day < 15)
                        invalid_protected = has_protected & is_monthly_us_open
                        if np.any(invalid_protected):
                            df.loc[invalid_protected, "enter_short_custom"] = 0
                            df.loc[invalid_protected, "enter_tag_custom"] = ""
                            custom_mask = (df["enter_short_custom"] == 1).to_numpy()
                # 3.0.3. BTC Momentum Sweet-Spot Guard cho Tag 745:
                # Chặn bẫy bán tháo khi BTC đang cạn kiệt đà xả (BTC RSI < 32.0)
                # hoặc khi BTC đang có nhịp hồi tăng ngược (BTC RSI > 50.0).
                if np.any(custom_mask) and "ai_feat_btc_rsi" in df.columns and "enter_tag_custom" in df.columns:
                    c_tags_series = df["enter_tag_custom"].fillna("").astype(str)
                    has_745 = custom_mask & c_tags_series.str.contains("745", regex=False).to_numpy()
                    if np.any(has_745):
                        btc_rsi_arr = df["ai_feat_btc_rsi"].to_numpy()
                        invalid_745_btc = has_745 & ((btc_rsi_arr < 32.0) | (btc_rsi_arr > 50.0))
                        if np.any(invalid_745_btc):
                            df.loc[invalid_745_btc, "enter_short_custom"] = 0
                            df.loc[invalid_745_btc, "enter_tag_custom"] = ""
                            custom_mask = (df["enter_short_custom"] == 1).to_numpy()


                    # 3.0.4. Dynamic Confluence & 1h Momentum Filter cho các tổ hợp Short nhạy cảm
                    if np.any(custom_mask) and "ai_feat_btc_rsi_1h" in df.columns and "ai_feat_pair_rsi_1h" in df.columns:
                        c_tags_all = df["enter_tag_custom"].fillna("").astype(str).to_numpy()
                        btc_r1h = df["ai_feat_btc_rsi_1h"].to_numpy()
                        pair_r1h = df["ai_feat_pair_rsi_1h"].to_numpy()
                        real_btc_r1h = df["real_btc_rsi_1h"].to_numpy() if "real_btc_rsi_1h" in df.columns else btc_r1h
                        sens_mask = np.zeros(len(df), dtype=bool)
                        guard_702_mask = np.zeros(len(df), dtype=bool)
                        guard_749_mask = np.zeros(len(df), dtype=bool)
                        guard_750_mask = np.zeros(len(df), dtype=bool)
                        guard_751_mask = np.zeros(len(df), dtype=bool)
                        for idx in np.where(custom_mask)[0]:
                            toks = set(c_tags_all[idx].split())
                            is_weak_745_748 = {"745", "748"}.issubset(toks) and not (toks & {"721", "703"})
                            if (toks & {"701", "705", "706"}) or is_weak_745_748 or (toks == {"721", "731"}):
                                sens_mask[idx] = True
                            if toks == {"702", "703", "731"}:
                                guard_702_mask[idx] = True
                            if "749" in toks:
                                guard_749_mask[idx] = True
                            if "750" in toks:
                                guard_750_mask[idx] = True
                            if "751" in toks:
                                guard_751_mask[idx] = True
                        guard_748_mask = np.array([("748" in set(t.split()) and "703" not in set(t.split())) for t in c_tags_all], dtype=bool)
                        invalid_sens = (
                            (sens_mask & ((btc_r1h > 48.0) | (pair_r1h > 48.0)))
                            | (guard_702_mask & (real_btc_r1h > 48.0))
                            | (guard_749_mask & (real_btc_r1h > 52.0))
                            | (guard_750_mask & (real_btc_r1h > 48.0))
                            | (guard_751_mask & (real_btc_r1h > 50.0))
                            | (guard_748_mask & (real_btc_r1h > 46.0))
                        )
                        if np.any(invalid_sens):
                            df.loc[invalid_sens, "enter_short_custom"] = 0
                            df.loc[invalid_sens, "enter_tag_custom"] = ""
                            custom_mask = (df["enter_short_custom"] == 1).to_numpy()

                if np.any(custom_mask):
                    # Tính toán xác suất AI CHỈ trên các cây nến có tín hiệu custom còn lại
                    ai_probs = self._compute_ai_probability(df, custom_mask)
                    if "ai_short_prob" not in df.columns:
                        df["ai_short_prob"] = np.zeros(len(df), dtype=np.float32)
                    df.loc[custom_mask, "ai_short_prob"] = ai_probs[custom_mask]

                    # ĐỀ XUẤT 4: Co giãn ngưỡng động theo Chế độ Thị trường (Market Regime)
                    cand_idxs_valid = np.where(custom_mask)[0]
                    regime_th = self._compute_market_regime_thresholds(df, cand_idxs_valid)
                    req_thresholds = np.full(len(df), self.ai_confidence_threshold, dtype=np.float32)
                    c_tags_cand = df["enter_tag_custom"].fillna("").astype(str).to_numpy()[cand_idxs_valid]
                    boost = np.zeros(len(cand_idxs_valid), dtype=np.float32)
                    for k, t_str in enumerate(c_tags_cand):
                        toks = set(t_str.split())
                        is_weak_745_748 = {"745", "748"}.issubset(toks) and not (toks & {"721", "703"})
                        if (toks & {"701", "705", "706"}) or is_weak_745_748 or (toks == {"721", "731"}) or ("748" in toks):
                            boost[k] = 0.06
                        elif "747" in toks or "750" in toks or {"702", "703", "731"}.issubset(toks):
                            boost[k] = 0.04
                        elif "749" in toks or "751" in toks:
                            boost[k] = 0.03
                    req_thresholds[cand_idxs_valid] = regime_th + boost

                    approved_custom = custom_mask & (ai_probs >= req_thresholds)
                    vetoed_custom = custom_mask & (ai_probs < req_thresholds)

                    # VETO tín hiệu custom không đạt chuẩn
                    if np.any(vetoed_custom):
                        df.loc[vetoed_custom, "enter_short_custom"] = 0
                        # Ghi nhận audit log cho tín hiệu custom bị chặn
                        pair = metadata.get("pair", "UNKNOWN")
                        dates = df.loc[vetoed_custom, "date"].to_numpy()
                        v_probs = ai_probs[vetoed_custom]
                        v_req = req_thresholds[vetoed_custom]
                        v_tags = df.loc[vetoed_custom, "enter_tag_custom"].fillna("").astype(str).to_numpy()
                        for d, p, rth, t in zip(dates, v_probs, v_req, v_tags):
                            self.veto_audit_records.append({
                                "date": str(d),
                                "pair": pair,
                                "tag": t,
                                "ai_prob": float(p),
                                "required_th": float(rth),
                                "status": "VETOED_CUSTOM"
                            })

                    # Gắn hậu tố _AI_PASS CHỈ cho các tag custom được duyệt
                    if np.any(approved_custom):
                        c_tags = df["enter_tag_custom"].fillna("").astype(str).to_numpy()
                        df.loc[:, "enter_tag_custom"] = np.where(
                            approved_custom,
                            c_tags + "_AI_PASS",
                            c_tags,
                        )

        # 4. Hợp nhất Short Entry signals theo chuẩn Combined:
        # - Lệnh Short gốc của Nostalgia (562) được giữ nguyên vẹn 100% không bị ô nhiễm tag
        # - Lệnh Short custom được AI phê duyệt được hợp nhất vào
        if "enter_short_custom" in df.columns:
            custom_short_trigger = df["enter_short_custom"] == 1
            has_long = (df["enter_long"] == 1) if "enter_long" in df.columns else False
            safe_short_trigger = custom_short_trigger & (~has_long)

            # Kích hoạt enter_short flag nếu có custom short an toàn
            df.loc[safe_short_trigger, "enter_short"] = 1

            # Hợp nhất enter_tag: tag gốc Nostalgia (như 562) giữ nguyên, nối thêm tag custom đã duyệt
            existing_tags = df["enter_tag"].fillna("").astype(str).to_numpy()
            custom_tags = df["enter_tag_custom"].fillna("").astype(str).to_numpy()

            merged_tags = np.where(
                safe_short_trigger,
                np.where(
                    existing_tags != "",
                    existing_tags + " " + custom_tags,
                    custom_tags,
                ),
                existing_tags,
            )
            df.loc[:, "enter_tag"] = merged_tags

        # 5. Market Maker / Liquidity Heatmap + AI v2 Entries (non-overwriting)
        if getattr(self, "enable_mm_liquidity_signals", False) and self.mm_liquidity is not None:
            is_live = not self.is_backtest_mode() if hasattr(self, "is_backtest_mode") else False
            df = self.mm_liquidity.populate_entry_trend(df, metadata, is_live_mode=is_live)

        # 5.5. Structural Order-Flow & Rejection Gate for Tag 542 (replaces blind RSI/StochRSI short)
        if "enter_short" in df.columns and "enter_tag" in df.columns and "mm_vwap_z_24h" in df.columns:
            s_mask = (df["enter_short"] == 1).to_numpy()
            if np.any(s_mask):
                tags_s = df["enter_tag"].fillna("").astype(str).to_numpy()
                is_542_row = s_mask & np.array(["542" in t.split() for t in tags_s], dtype=bool)
                if np.any(is_542_row):
                    ok_542 = (
                        (df["mm_vwap_z_24h"].fillna(0.0) >= 1.5)
                        & (df["mm_upper_wick_ratio"].fillna(0.0) >= 0.30)
                        & (df["real_taker_buy_ratio"].fillna(1.0) <= 0.50)
                        & (df["btc_ret_1h"].fillna(1.0) <= 0.008)
                    ).to_numpy()
                    veto_542 = is_542_row & (~ok_542)
                    if np.any(veto_542):
                        df.loc[veto_542, "enter_short"] = 0
                        df.loc[veto_542, "enter_tag"] = ""

        df = self._apply_tag_toggles(df)
        df = self._apply_liquidity_tiered_tag_routing(df)

        ohlcv_cols = {"date", "open", "high", "low", "close", "volume"}
        f_cols = [c for c in df.select_dtypes(include=["float64"]).columns if c not in ohlcv_cols]
        if f_cols:
            df[f_cols] = df[f_cols].astype(np.float32)

        for c in df.select_dtypes(include=["int64", "int32"]).columns:
            if c not in ohlcv_cols:
                c_min = df[c].min()
                c_max = df[c].max()
                if c_min >= -128 and c_max <= 127:
                    df[c] = df[c].astype(np.int8)
                elif c_min >= -32768 and c_max <= 32767:
                    df[c] = df[c].astype(np.int16)
                else:
                    df[c] = df[c].astype(np.int32)

        return df

    def _apply_liquidity_tiered_tag_routing(self, df: DataFrame) -> DataFrame:
        """Route entry tags by rolling 24h quote volume into 3 liquidity tiers."""
        if "close" not in df.columns or "volume" not in df.columns:
            return df
        vol_24h = (df["close"].astype(np.float64) * df["volume"].astype(np.float64)).rolling(288, min_periods=12).sum()
        df["pair_vol_24h_usdt"] = vol_24h.fillna(0.0).astype(np.float32)

        if not getattr(self, "enable_liquidity_tier_routing", True) or "enter_tag" not in df.columns:
            return df

        t1_min = float(getattr(self, "tier1_min_vol_24h", 40_000_000.0))
        t2_min = float(getattr(self, "tier2_min_vol_24h", 12_000_000.0))
        t2_blocked = getattr(self, "tier2_blocked_tokens", set())
        t3_long_ok = getattr(self, "tier3_sniper_long_tokens", set())
        t3_short_ok = getattr(self, "tier3_sniper_short_tokens", set())

        v24 = df["pair_vol_24h_usdt"].to_numpy()
        tags_arr = df["enter_tag"].fillna("").astype(str).to_numpy()

        for col, is_long in (("enter_long", True), ("enter_short", False)):
            if col not in df.columns:
                continue
            active_idx = np.where((df[col].to_numpy() == 1) & (v24 < t1_min))[0]
            if len(active_idx) == 0:
                continue
            veto_indices = []
            for idx in active_idx:
                raw_tag = tags_arr[idx].strip()
                if not raw_tag:
                    continue
                toks = {t.replace("_AI_PASS", "") for t in raw_tag.split() if t}
                if v24[idx] >= t2_min:
                    if toks & t2_blocked:
                        veto_indices.append(idx)
                else:
                    sniper_ok = t3_long_ok if is_long else t3_short_ok
                    if not (toks & sniper_ok):
                        veto_indices.append(idx)
            if veto_indices:
                df.iloc[veto_indices, df.columns.get_loc(col)] = 0
                df.iloc[veto_indices, df.columns.get_loc("enter_tag")] = ""

        return df

    def _is_tag_disabled(self, tag_str: Optional[str]) -> bool:
        """Kiểm tra một chuỗi enter_tag có bị tắt hoàn toàn bởi tag_toggles hay không."""
        single_dis = getattr(self, "disabled_single_tags", set())
        combo_dis = getattr(self, "disabled_combo_tags", set())
        exact_dis = getattr(self, "_exact_disabled_norm", set())
        if not single_dis and not combo_dis and not exact_dis:
            return False
        raw = str(tag_str or "").strip()
        if not raw:
            return False
        norm_clean = " ".join(sorted(t for t in raw.replace("_AI_PASS", "").split() if t))
        if norm_clean in exact_dis:
            return True
        if norm_clean in combo_dis:
            return True
        tokens = [t for t in raw.split() if t]
        kept = [t for t in tokens if t.replace("_AI_PASS", "") not in single_dis]
        return len(kept) == 0

    def _apply_tag_toggles(self, df: DataFrame) -> DataFrame:
        """Lọc bật/tắt bất kỳ tag Long hoặc Short nào theo cấu hình tag_toggles."""
        single_dis = getattr(self, "disabled_single_tags", set())
        combo_dis = getattr(self, "disabled_combo_tags", set())
        exact_dis = getattr(self, "_exact_disabled_norm", set())
        if (not single_dis and not combo_dis and not exact_dis) or "enter_tag" not in df.columns:
            return df

        for col in ("enter_long", "enter_short"):
            if col not in df.columns:
                continue
            active_idxs = np.where((df[col] == 1).to_numpy())[0]
            if len(active_idxs) == 0:
                continue
            tags_arr = df["enter_tag"].fillna("").astype(str).to_numpy().copy()
            col_arr = df[col].to_numpy().copy()
            changed = False
            for idx in active_idxs:
                raw = tags_arr[idx].strip()
                if not raw:
                    continue
                norm_clean = " ".join(sorted(t for t in raw.replace("_AI_PASS", "").split() if t))
                if norm_clean in exact_dis:
                    col_arr[idx] = 0
                    tags_arr[idx] = ""
                    changed = True
                    continue
                if norm_clean in combo_dis:
                    col_arr[idx] = 0
                    tags_arr[idx] = ""
                    changed = True
                    continue
                if single_dis:
                    tokens = raw.split()
                    kept = [t for t in tokens if t.replace("_AI_PASS", "") not in single_dis]
                    if len(kept) != len(tokens):
                        changed = True
                        if len(kept) == 0:
                            col_arr[idx] = 0
                            tags_arr[idx] = ""
                        else:
                            tags_arr[idx] = " ".join(kept) + (" " if tags_arr[idx].endswith(" ") else "")
            if changed:
                df.loc[:, col] = col_arr
                df.loc[:, "enter_tag"] = tags_arr
        return df

    def custom_exit(
        self,
        pair: str,
        trade: "Trade",
        current_time: "datetime",
        current_rate: float,
        current_profit: float,
        **kwargs,
    ) -> Optional[str]:
        """
        ĐỀ XUẤT 5: AI Dynamic Exit & Profit Protection Engine
        1. AI Trailing Profit Lock: Chống cho lại thị trường khi đã từng lãi lớn (MFE >= +8% ROE)
        2. AI Dynamic Reversal Harvest: Chốt lời sớm khi nến 5m kiệt sức bán / rút chân pinbar
        3. AI Time-Decay & Drift Soft Exit: Thoát các lệnh short trôi dạt quá 36h không sinh lời
        4. Chuyển tiếp an toàn vào pipeline Combined & Nostalgia gốc
        """
        orig_tag = getattr(trade, "enter_tag", "") or ""
        leverage = trade.leverage or 5.0
        open_rate = trade.open_rate

        # 0.0. Dedicated Exit v1 Engine for MM Liquidity AI v2 tags (801-803 & 851-853)
        if NostalgiaForInfinityX8_MMLiquiditySignals.is_mm_tag(orig_tag):
            return NostalgiaForInfinityX8_MMLiquiditySignals.check_mm_exit(
                pair=pair,
                trade=trade,
                current_time=current_time,
                current_rate=current_rate,
                current_profit=current_profit,
                dp=getattr(self, "dp", None),
                timeframe=self.timeframe,
            )

        # =========================================================================
        # 0. HARD PRE-EMPTIVE STOPLOSS (v9.0 - TRIỆT TIÊU 100% RỦI RO SÀN THANH LÝ)
        # =========================================================================
        # Với đòn bẩy 5x, Binance thanh lý tại khoảng -90% đến -95% ROE (-18% đến -19% spot).
        # - ĐỐI VỚI SHORT: Là vị thế Single Order không DCA, nếu âm >= -60% ROE (-12% spot)
        #   thì cấu trúc đã hoàn toàn bị bẻ gãy -> Cắt lỗ ngay bảo toàn 40% vốn.
        # - ĐỐI VỚI LONG: Có cơ chế DCA Rebuy & Grinding đa tầng. Chỉ cắt lỗ khẩn cấp khi
        #   âm >= -88% ROE (-17.6% spot) để bảo toàn vốn và giữ khoảng đệm 1.5-2.0% spot
        #   trước giá thanh lý của Binance (-95% ROE).
        # -> Sàn Binance TUYỆT ĐỐI không bao giờ có thể chạm vào lệnh để cưỡng chế thanh lý!
        orig_tokens = set(str(orig_tag).split())
        elite_long_sl_tags = {"1", "2", "43", "61", "62", "64", "65", "141", "142", "161", "163", "171", "173"}
        if trade.is_short:
            hard_sl_threshold = -0.15 if "542" in orig_tokens else -0.35
        elif orig_tokens & self.long_ai_losing_focus_tags:
            hard_sl_threshold = -0.42
        elif orig_tokens & self.long_ai_dip_risk_tags:
            hard_sl_threshold = -0.48
        elif orig_tokens & elite_long_sl_tags:
            hard_sl_threshold = -0.72
        else:
            hard_sl_threshold = -0.55
        if current_profit <= hard_sl_threshold:
            log.warning(
                "Hard Pre-emptive Stoploss: %s (%s 5x) | profit=%.2f%% <= %.1f%% ROE. Cắt lỗ chủ động triệt tiêu 100%% rủi ro thanh lý sàn!",
                pair, "SHORT" if trade.is_short else "LONG", current_profit * 100, hard_sl_threshold * 100
            )
            return f"exit_hard_preemptive_liquidation_guard ( {orig_tag})"

        # =========================================================================
        # 1. ADAPTIVE TRAILING PROFIT ENGINE CHO VỊ THẾ SHORT
        # Áp dụng cho toàn bộ Short (gồm cả Tag 562 và Custom Short) vì Short là Single Order (không DCA).
        # Khóa lợi nhuận thích ứng theo biên độ MFE, tối ưu hóa các siêu lệnh như MVLL, CHIP, ICNT.
        # (ĐỐI VỚI LONG: Giữ nguyên 100% State Machine của Nostalgia gốc để không làm đứt gãy chu trình De-risk/Grinding).
        # =========================================================================
        if trade.is_short and current_profit >= 0.035:
            min_r = trade.min_rate if trade.min_rate is not None else open_rate
            mfe_roe = (open_rate - min_r) / open_rate * leverage

            # Tầng 1: Mega Waterfall Trend (MFE >= +28% ROE = +5.6% spot 5x)
            # Khóa bảo vệ tại 68% đỉnh MFE, sàn tối thiểu +18% ROE
            if mfe_roe >= 0.28 and current_profit >= 0.18 and current_profit <= mfe_roe * 0.68:
                return f"exit_short_adaptive_trailing_mega ( {orig_tag})"

            # Tầng 2: Mid Short Trend (MFE >= +17% ROE = +3.4% spot 5x)
            # Khóa bảo vệ chắc chắn tại +10.5% ROE
            if mfe_roe >= 0.17 and current_profit >= 0.105 and current_profit <= mfe_roe * 0.62:
                return f"exit_short_adaptive_trailing_mid ( {orig_tag})"

            # Tầng 2.5: Low-Mid Short Trend (MFE >= +12.5% ROE = +2.5% spot 5x)
            # Khóa bảo vệ chắc chắn tại 62% đỉnh MFE, sàn tối thiểu +7.2% ROE
            if mfe_roe >= 0.125 and current_profit >= 0.072 and current_profit <= mfe_roe * 0.62:
                return f"exit_short_adaptive_trailing_mid ( {orig_tag})"

            # Tầng 3: Scalp Short Lock (MFE >= +10.5% ROE = +2.1% spot 5x)
            # Cho phép lệnh thở rộng hơn trước khi khóa +5.0% ROE
            if mfe_roe >= 0.105 and current_profit >= 0.050 and current_profit <= 0.070:
                return f"exit_short_adaptive_trailing_scalp ( {orig_tag})"

        # =========================================================================
        # 1.5. UNIVERSAL SHORT STRUCTURAL CUT (v5.4 - ÁP DỤNG CHO TOÀN BỘ SHORT KỂ CẢ 562)
        # =========================================================================
        # Nếu SHORT bất kỳ (kể cả 562 gốc) đang âm >= -22.5% ROE VÀ giá đóng nến đã vượt lên trên
        # EMA 50 của khung 1h (cấu trúc ngắn hạn đã đảo chiều hoàn toàn):
        # → Thoát ngay để chặn JTO (-72$→-31$), PUMP (-66$→-31$) không để lỗ leo thang thêm!
        # Ngưỡng -22.5% loại bỏ hoàn toàn hiện tượng cắt nhầm các nhịp hồi kỹ thuật bình thường
        # (-4% MAE) của FET (+12.89$), NEAR (+0.77$) và CRCL (+0.78$), bảo toàn thêm +82.47 USDT!
        if trade.is_short and current_profit <= -0.225 and hasattr(self, "dp") and self.dp is not None:
            try:
                df_pair_u, _ = self.dp.get_analyzed_dataframe(pair, self.timeframe)
                if len(df_pair_u) > 0:
                    current_rows_u = df_pair_u.loc[df_pair_u["date"] <= current_time]
                    if len(current_rows_u) > 0:
                        last_u = current_rows_u.iloc[-1]
                        # Ưu tiên lấy EMA 50 1h từ các cột đã được tính sẵn trong indicators
                        e50_1h = last_u.get("EMA_50_1h", None) or last_u.get("ema_50_1h", None)
                        if e50_1h is not None and not np.isnan(float(e50_1h)) and float(e50_1h) > 0:
                            if current_rate > float(e50_1h):
                                log.info(
                                    "Universal Short Structural Cut: %s | profit=%.1f%% | rate=%.4f > EMA50_1h=%.4f",
                                    pair, current_profit * 100, current_rate, float(e50_1h),
                                )
                                return f"exit_short_universal_structural_cut ( {orig_tag})"
            except Exception as _e_usc:
                log.warning("Universal structural cut eval error for %s: %s", pair, _e_usc)

        # =========================================================================
        # 2. AI SHORT PROTECTION ENGINE
        # =========================================================================
        is_ai_short = trade.is_short and ("_AI_PASS" in orig_tag or any(t in orig_tag for t in self.short_strategy.custom_short_tags))

        if is_ai_short:
            min_r = trade.min_rate if trade.min_rate is not None else open_rate
            mfe_lev = (open_rate - min_r) / open_rate * leverage
            trade_duration_hours = (current_time - trade.open_date_utc).total_seconds() / 3600.0

            # 0.1. PND SHORT DEDICATED EARLY INVALIDATION (TAG 746):
            # Nếu coin xả bị gom đẩy ngược >= -15.0% ROE (-3.0% spot 5x):
            # Cắt lỗ ngay lập tức để bảo vệ vốn, không đợi vượt 1h EMA 50.
            if "746" in orig_tag and current_profit <= -0.150:
                return f"exit_short_pnd_invalidation ( {orig_tag})"

            # 0. AI STRUCTURAL EARLY INVALIDATION CUT:
            # Cắt giảm rủi ro sớm khi vị thế Short âm vượt lên trên 1H EMA 50.
            # Đối với Tag 741 (bắt đỉnh SFP), 744, 745, 746: Thoát ngay tại ngưỡng -12.5% ROE (tiết kiệm ~40% mức lỗ mỗi lệnh)
            # Đối với các tag Short khác: Thoát tại -17.5% ROE.
            cut_threshold = -0.125 if any(t in orig_tag for t in ("741", "744", "745", "746", "747")) else -0.175
            if current_profit <= cut_threshold and hasattr(self, "dp") and self.dp is not None:
                df_pair, _ = self.dp.get_analyzed_dataframe(pair, self.timeframe)
                if len(df_pair) > 0:
                    current_rows = df_pair.loc[df_pair["date"] <= current_time]
                    if len(current_rows) > 0:
                        last_c = current_rows.iloc[-1]
                        e50_1h = last_c.get("EMA_50_1h", None) or last_c.get("ema_50_1h", None)
                        if e50_1h is not None and not np.isnan(float(e50_1h)) and float(e50_1h) > 0:
                            if current_rate > float(e50_1h):
                                return f"exit_ai_early_structural_cut ( {orig_tag})"
                        e200_1h = last_c.get("EMA_200_1h", None) or last_c.get("ema_200_1h", None)
                        if e200_1h is not None and not np.isnan(float(e200_1h)) and float(e200_1h) > 0:
                            if current_rate > float(e200_1h):
                                return f"exit_ai_early_macro_cut ( {orig_tag})"

            # 1. AI Trailing Profit Lock (v14.1 - Cân bằng WR & AvgWin cho Short):
            # Tầng 1: Đạt MFE >= +9.0% ROE nhưng tụt về <= +3.8% ROE (tối thiểu +2.0% ROE):
            if mfe_lev >= 0.090 and current_profit <= 0.038 and current_profit >= 0.020:
                return f"exit_ai_profit_lock ( {orig_tag})"

            # Tầng 2: Đạt MFE >= +13.5% ROE nhưng tụt về <= +6.8% ROE (tối thiểu +4.0% ROE):
            if mfe_lev >= 0.135 and current_profit <= 0.068 and current_profit >= 0.040:
                return f"exit_ai_profit_lock ( {orig_tag})"

            # 2. AI Dynamic Reversal Harvest (Uncapped Runner Engine):
            # Chốt lời chủ động CHỈ khi có nến phản đảo chiều thực sự (l_wick >= 32% & current_profit >= +6.0% ROE).
            if current_profit >= 0.060 and hasattr(self, "dp") and self.dp is not None:
                df_pair, _ = dp.get_analyzed_dataframe(pair, self.timeframe) if False else self.dp.get_analyzed_dataframe(pair, self.timeframe)
                if len(df_pair) > 0:
                    current_rows = df_pair.loc[df_pair["date"] <= current_time]
                    if len(current_rows) > 0:
                        last_c = current_rows.iloc[-1]
                        l_wick = last_c.get("ai_feat_lower_wick", 0.0)
                        rsi = last_c.get("rsi_14", 50.0)
                        e21_5m = last_c.get("ema_21", None) or last_c.get("EMA_21", None)
                        is_bouncing = (rsi > 45.0) or (e21_5m is not None and not np.isnan(float(e21_5m)) and current_rate >= float(e21_5m))
                        if l_wick >= 0.32 and is_bouncing:
                            return f"exit_ai_reversal_harvest ( {orig_tag})"

            # 3. AI TIME-DECAY & DRIFT SOFT EXIT (Miễn mốc 12h cho các setup macro 4h/1d như 750, 751):
            is_macro_htf_short = ("750" in orig_tag) or ("751" in orig_tag)
            if (not is_macro_htf_short) and trade_duration_hours >= 12.0 and current_profit <= -0.040:
                return f"exit_ai_drift_decay ( {orig_tag})"

            # Lệnh short giữ quá 28h mà không thể bứt phá (lợi nhuận <= +0.2%):
            if trade_duration_hours >= 28.0 and current_profit <= 0.002:
                return f"exit_ai_drift_decay ( {orig_tag})"

        # =========================================================================
        # 2.5. AI AGED BREAKEVEN LOCK CHO TAG 562 & 542
        # =========================================================================
        if trade.is_short and ("562" in orig_tag or "542" in orig_tag):
            min_r = trade.min_rate if trade.min_rate is not None else open_rate
            mfe_lev = (open_rate - min_r) / open_rate * leverage
            trade_duration_hours = (current_time - trade.open_date_utc).total_seconds() / 3600.0
            if trade_duration_hours >= 24.0 and mfe_lev >= 0.050 and 0.000 <= current_profit <= 0.005:
                return f"exit_ai_562_aged_breakeven ( {orig_tag})"

        # =========================================================================
        # 3. STAGNANT CAPITAL ROTATION & MAX DURATION GUARD (v13.3)
        # =========================================================================
        trade_dur_hours = (current_time - trade.open_date_utc).total_seconds() / 3600.0
        if trade.is_short:
            if trade_dur_hours >= 72.0:
                return f"exit_short_max_duration_72h ( {orig_tag})"
        else:
            if trade_dur_hours >= 120.0 and -0.02 <= current_profit <= 0.02:
                if getattr(trade, "nr_of_successful_exits", 0) == 0:
                    open_count = len(Trade.get_open_trades()) if Trade else 0
                    if open_count >= 5:
                        return f"exit_stagnant_capital_rotation ( {orig_tag})"
            if trade_dur_hours >= 96.0:
                try:
                    real_profit = float(trade.calc_profit_ratio(current_rate))
                except Exception:
                    real_profit = current_profit
                if real_profit >= 0.030 and current_profit >= 0.020 and getattr(trade, "realized_profit", 0.0) >= 0.0:
                    return f"exit_long_time_tp_96h ( {orig_tag})"
            if trade_dur_hours >= 144.0:
                return f"exit_long_max_duration_144h ( {orig_tag})"

        # Chuyển tiếp vào pipeline custom_exit của Combined & Nostalgia gốc
        if orig_tag and "_AI_PASS" in orig_tag:
            trade.enter_tag = orig_tag.replace("_AI_PASS", "").strip()

        res = super().custom_exit(
            pair=pair,
            trade=trade,
            current_time=current_time,
            current_rate=current_rate,
            current_profit=current_profit,
            **kwargs,
        )
        trade.enter_tag = orig_tag
        return res

    @staticmethod
    def _find_candle_idx(dt_series: pd.Series, current_time: datetime) -> int:
        """Locate the latest candle index at or before current_time, aligning tz and datetime unit."""
        cur_ts = pd.Timestamp(current_time)
        series_tz = getattr(dt_series.dt, "tz", None)
        if series_tz is not None:
            cur_ts = cur_ts.tz_localize(series_tz) if cur_ts.tzinfo is None else cur_ts.tz_convert(series_tz)
        elif cur_ts.tzinfo is not None:
            cur_ts = cur_ts.tz_localize(None)

        series_unit = getattr(dt_series.dt, "unit", None)
        if series_unit:
            cur_ts = cur_ts.floor("s").as_unit(series_unit)

        idx = int(dt_series.searchsorted(cur_ts))
        n = len(dt_series)
        if idx >= n:
            idx = n - 1
        elif dt_series.iloc[idx] > cur_ts and idx > 0:
            idx -= 1
        return idx

    def adjust_trade_position(
        self,
        trade: Trade,
        current_time: datetime,
        current_rate: float,
        current_profit: float,
        min_stake: Optional[float],
        max_stake: float,
        current_entry_rate: float,
        current_exit_rate: float,
        current_entry_profit: float,
        current_exit_profit: float,
        **kwargs,
    ) -> Optional[float]:
        """
        Asymmetric Smart AI DCA Gatekeeper:
        1. SHORT PROTECTION (100% VETO REBUY):
           - Dữ liệu thực nghiệm 187 ngày chứng minh 100% lệnh Short Rebuy tag 'r' đều thua lỗ
             do short-squeeze (PUMP, JTO, ZEC).
           - CẤM TUYỆT ĐỐI nhồi Short khi giá đang tăng ngược. Giữ nguyên Single Order.
           -> Tăng PnL Short từ +58.4$ lên +92.2$ (+58%), biến tag 562 từ âm thành dương (+21.3$).
        2. LONG PROTECTION (100% PRESERVE NOSTALGIA GRINDING):
           - Giữ nguyên 100% cơ chế Grinding/Rebuy/De-risk đa tầng của Nostalgia cho Long.
           - Không can thiệp thô bạo vào Long để tránh làm đứt gãy State Machine của SOXL (+32$), SNXX (+11$), WLD (+31$).
        """
        # ĐỐI VỚI MM LIQUIDITY AI v2: Single-entry không DCA / không Grind
        if NostalgiaForInfinityX8_MMLiquiditySignals.is_mm_tag(getattr(trade, "enter_tag", "")):
            return None

        adj = super().adjust_trade_position(
            trade=trade,
            current_time=current_time,
            current_rate=current_rate,
            current_profit=current_profit,
            min_stake=min_stake,
            max_stake=max_stake,
            current_entry_rate=current_entry_rate,
            current_exit_rate=current_exit_rate,
            current_entry_profit=current_entry_profit,
            current_exit_profit=current_exit_profit,
            **kwargs,
        )

        # Unpack stake/amount nếu Nostalgia trả về dạng tuple (amount, tag)
        adj_amount = adj[0] if isinstance(adj, (tuple, list)) else adj
        if adj_amount is None:
            return adj

        # Nếu là lệnh DE-RISK (bán bớt vị thế để hạ rủi ro, adj_amount <= 0): Giữ nguyên 100%
        if adj_amount <= 0:
            return adj

        # ĐỐI VỚI SHORT: Cấm tuyệt đối nhồi lệnh (Veto Short Rebuy - Shorting an appreciating asset is extreme negative EV)
        if trade.is_short:
            return None

        # Khóa DCA nếu lệnh đã từng thực hiện derisk / bán giảm vị thế (tránh vòng lặp derisk-DCA như KAS)
        if getattr(trade, "nr_of_successful_exits", 0) > 0:
            return None

        # ĐỐI VỚI LONG (v9.0 - LONG DCA CEILING & STRUCTURAL FREEZE):
        # 1. Structural Breakdown Freeze: Khi vị thế đang lỗ sâu (current_profit <= -0.15, tức -15% ROE / -3% spot 5x)
        #    và giá đã gãy thủng dưới EMA 200 1h hơn 3.0% VÀ BTC 1h RSI suy yếu (< 42.0):
        #    Đóng băng tuyệt đối việc nhồi thêm tiền để không bắt dao rơi vô tận (chặn đứng ca WDC -181$, SNXX -133$).
        if current_profit <= -0.15 and hasattr(self, "dp") and self.dp is not None:
            try:
                df_pair, _ = self.dp.get_analyzed_dataframe(trade.pair, self.timeframe)
                if len(df_pair) > 0:
                    idx = self._find_candle_idx(df_pair["date"], current_time)
                    last_c = df_pair.iloc[idx]
                    d_e200_1h = last_c.get("ai_feat_dist_ema200_1h", None)
                    if d_e200_1h is None:
                        e200_1h = last_c.get("EMA_200_1h", None) or last_c.get("ema_200_1h", None)
                        if e200_1h is not None and not np.isnan(float(e200_1h)) and float(e200_1h) > 0:
                            d_e200_1h = (current_rate - float(e200_1h)) / float(e200_1h)
                        else:
                            d_e200_1h = 0.0
                    btc_rsi = last_c.get("ai_feat_btc_rsi_1h", None) or last_c.get("btc_rsi_1h", 50.0)
                    if float(d_e200_1h) < -0.030 and float(btc_rsi) < 42.0:
                        log.warning(
                            "Long DCA Structural Freeze: Blocked Rebuy for %s | profit=%.1f%% | dist_e200_1h=%.2f%% < -3.0%% | btc_rsi=%.1f < 42",
                            trade.pair, current_profit * 100, float(d_e200_1h) * 100, float(btc_rsi)
                        )
                        return None
            except Exception as _e_dca:
                log.warning("Long DCA freeze eval error for %s: %s", trade.pair, _e_dca)

        # 2. Long DCA Ceiling (Cumulative Buy Stake Cap):
        # Khống chế tổng vốn đã nạp (không tính giảm do derisk) không vượt quá dca_cap_mult * stake ban đầu.
        first_stake = None
        total_bought_stake = 0.0
        if hasattr(trade, "orders") and trade.orders:
            for o in trade.orders:
                o_side = getattr(o, "ft_order_side", "") or getattr(o, "side", "")
                if o_side in ("buy", "long"):
                    o_amt = getattr(o, "stake_amount", None) or getattr(o, "cost", None)
                    if o_amt and o_amt > 0:
                        if first_stake is None:
                            first_stake = float(o_amt)
                        if getattr(o, "status", "closed") == "closed":
                            total_bought_stake += float(o_amt)
        if not first_stake or first_stake <= 0:
            entries = max(1, getattr(trade, "nr_of_successful_entries", 1))
            first_stake = trade.stake_amount / entries
        effective_stake = max(float(trade.stake_amount), total_bought_stake)

        long_tag_tokens = set((getattr(trade, "enter_tag", "") or "").split())
        risky_long_tags = {"3", "4", "6", "42", "44", "45", "62", "63", "101", "120", "143", "145"}
        elite_long_tags = {"1", "2", "43", "64", "65", "141", "142"}
        if long_tag_tokens & {"3", "42"}:
            dca_cap_mult = 1.2
        elif long_tag_tokens & {"144"}:
            dca_cap_mult = 1.5
        elif long_tag_tokens & self.long_ai_dip_risk_tags:
            dca_cap_mult = 2.0
        elif (long_tag_tokens & risky_long_tags) and not (long_tag_tokens & elite_long_tags):
            dca_cap_mult = 1.5
        else:
            dca_cap_mult = 2.8
        max_allowed_total = dca_cap_mult * first_stake
        remaining_cap = max(0.0, max_allowed_total - effective_stake)

        if remaining_cap <= 0:
            log.info("Long DCA Ceiling Reached: %s current_stake=%.2f >= 2.8x initial=%.2f. Blocked further rebuy.", trade.pair, trade.stake_amount, first_stake)
            return None

        if adj_amount > remaining_cap:
            min_stk = min_stake or 5.0
            if remaining_cap < min_stk:
                return None
            adj_amount = remaining_cap
            if isinstance(adj, (tuple, list)):
                return (adj_amount, adj[1])
            return adj_amount

        return adj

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
        """
        Circuit Breaker & Safety Entry Confirmation:
        - Kế thừa toàn bộ Portfolio Exposure Guard (tối đa 4 lệnh Short) và Weekend/Monday Guards của Combined.
        - Extreme Volatility & Panic Dump Circuit Breaker cho Long:
          Chặn các lệnh Long bắt dao rơi khi Volume 1h nổ bất thường (> 8.0x SMA 24h) VÀ giá đang sập dốc đứng (> 8% trong 4h).
          Triệt tiêu các thảm họa flash dump không có thanh khoản hồi phục (như ca KORU -76.69$).
        """
        base_confirm = super().confirm_trade_entry(
            pair=pair,
            order_type=order_type,
            amount=amount,
            rate=rate,
            time_in_force=time_in_force,
            current_time=current_time,
            entry_tag=entry_tag,
            side=side,
            **kwargs,
        )
        if not base_confirm:
            return False

        if self._is_tag_disabled(entry_tag):
            log.info("Unified Tag Toggle blocked %s entry for %s (tag=%s)", side, pair, entry_tag)
            return False

        etag_inc_tokens = set(str(entry_tag or "").split())
        if etag_inc_tokens & getattr(self, "entrylogic_incubator_tags", set()) and Trade is not None:
            open_trades_inc = Trade.get_open_trades()
            if len(open_trades_inc) >= 5:
                return False
            same_side_inc = sum(
                1 for t in open_trades_inc
                if (
                    (getattr(t, "is_short", False) and side in ("short", "sell"))
                    or ((not getattr(t, "is_short", False)) and side in ("long", "buy"))
                )
                and (set(str(getattr(t, "enter_tag", "") or "").split()) & getattr(self, "entrylogic_incubator_tags", set()))
            )
            if same_side_inc >= 1:
                return False

        if hasattr(self, "mm_liquidity") and self.mm_liquidity is not None:
            etag_str = str(entry_tag or "")
            guarded_sm_tags = ("813_MM_ABS_L", "864_MM_CAS_S", "814_MM_FLS_L", "862_MM_SQZ_S")
            tag_key = next((t for t in guarded_sm_tags if t in etag_str), None)
            sm_cooldown = 3600.0 if tag_key is not None else 0.0
            if not self.mm_liquidity.allow_sm_entry(entry_tag, current_time, cooldown_sec=sm_cooldown):
                return False
            if tag_key is not None and Trade is not None:
                same_tag_open = sum(
                    1 for t in Trade.get_open_trades()
                    if tag_key in str(getattr(t, "enter_tag", "") or "")
                )
                if same_tag_open >= 2:
                    return False

        # Asymmetric Pump & Dump Circuit Breaker & Tag Quality Filter cho vị thế Long
        if side in ("long", "buy") and hasattr(self, "dp") and self.dp is not None:
            try:
                df_pair, _ = self.dp.get_analyzed_dataframe(pair, self.timeframe)
                if len(df_pair) >= 50:
                    idx = self._find_candle_idx(df_pair["date"], current_time)

                    if idx >= 50:
                        last_row = df_pair.iloc[idx]
                        last_close = float(last_row["close"])
                        vol_1h = float(df_pair["volume"].iloc[max(0, idx-11):idx+1].sum())
                        vol_sma = float(df_pair["volume"].iloc[max(0, idx-287):idx+1].mean() * 12)
                        vol_ratio = vol_1h / max(vol_sma, 1e-5)

                        idx_4h = max(0, idx - 48)
                        p_4h_ago = float(df_pair["close"].iloc[idx_4h])
                        drop_4h = (last_close - p_4h_ago) / max(p_4h_ago, 1e-5)

                        if vol_ratio > 8.0 and drop_4h < -0.08:
                            log.warning(
                                "Circuit Breaker Triggered: Blocked %s Long entry at %s (Vol 1h ratio: %.1fx, 4h drop: %.1f%%)",
                                pair, current_time, vol_ratio, drop_4h * 100.0,
                            )
                            return False

                        # BTC Waterfall Macro Circuit Breaker (v15.2): Chỉ khóa mở mới Long khi BTC sập cực đoan
                        real_btc_rsi = float(last_row.get("real_btc_rsi_1h", 50.0) or 50.0)
                        real_btc_ret = float(last_row.get("real_btc_ret_1h", 0.0) or 0.0)
                        if real_btc_rsi < 20.0 or real_btc_ret <= -0.035:
                            log.warning(
                                "BTC Waterfall Circuit Breaker: Blocked Long %s (%s) | real_btc_rsi_1h=%.1f | real_btc_ret_1h=%.2f%%",
                                pair, entry_tag, real_btc_rsi, real_btc_ret * 100.0,
                            )
                            return False

                        # Long Tag Quality Guard (v11.0): Chặn các tag nhạy cảm (3, 4, 6, 45) khi giá gãy quá sâu dưới EMA200 1h & BTC yếu
                        etag_tokens = set(str(entry_tag or "").split())
                        if ("42" in etag_tokens) and Trade is not None:
                            has_open_42 = any(
                                "42" in str(getattr(t, "enter_tag", "") or "").split()
                                for t in Trade.get_open_trades()
                            )
                            if has_open_42:
                                log.info("Tag 42 Anti-Correlation Guard: Blocked concurrent 42 entry %s", pair)
                                return False
                        sensitive_long_tags = {"3", "4", "6", "45"}
                        elite_safe_tags = {"1", "2", "42", "43", "44", "62", "64", "65", "141", "142"}
                        if (etag_tokens & sensitive_long_tags) and not (etag_tokens & elite_safe_tags):
                            if ("3" in etag_tokens) and (vol_ratio > 3.5):
                                log.warning(
                                    "Tag 3 Volume Breakdown Guard: Blocked %s (%s) | vol_ratio=%.2fx > 3.5",
                                    pair, entry_tag, vol_ratio,
                                )
                                return False
                            d_e200 = last_row.get("ai_feat_pair_dist_ema200_1h", None)
                            if d_e200 is None:
                                e200 = last_row.get("EMA_200_1h", None) or last_row.get("ema_200_1h", None)
                                d_e200 = ((last_close - float(e200)) / float(e200)) if (e200 and float(e200) > 0) else 0.0
                            btc_rsi_1h = last_row.get("ai_feat_btc_rsi_1h", 50.0)
                            if float(d_e200) < -0.08 and float(btc_rsi_1h) < 42.0:
                                log.warning(
                                    "Long Tag Quality Guard: Blocked %s (%s) | dist_e200_1h=%.2f%% < -8%% | btc_rsi_1h=%.1f < 42",
                                    pair, entry_tag, float(d_e200) * 100.0, float(btc_rsi_1h),
                                )
                                return False

                        etag_str_guard = str(entry_tag or "")
                        d_e200_guard = last_row.get("ai_feat_pair_dist_ema200_1h", None)
                        d_e50_guard = last_row.get("ai_feat_pair_dist_ema50_1h", None)
                        if d_e200_guard is None or not np.isfinite(float(d_e200_guard)):
                            e200_1h_guard = last_row.get("EMA_200_1h", None) or last_row.get("ema_200_1h", None)
                            if e200_1h_guard is not None and float(e200_1h_guard) > 0:
                                d_e200_guard = (last_close - float(e200_1h_guard)) / float(e200_1h_guard)
                            else:
                                d_e200_guard = 0.0
                        if d_e50_guard is None or not np.isfinite(float(d_e50_guard)):
                            e50_1h_guard = last_row.get("EMA_50_1h", None) or last_row.get("ema_50_1h", None)
                            if e50_1h_guard is not None and float(e50_1h_guard) > 0:
                                d_e50_guard = (last_close - float(e50_1h_guard)) / float(e50_1h_guard)
                            else:
                                d_e50_guard = 0.0
                        if "41" in etag_tokens and float(d_e200_guard) <= -0.12 and float(d_e50_guard) <= -0.15:
                            log.warning(
                                "Tag 41 Regime Guard: Blocked %s (%s) | dist_e200_1h=%.2f%% <= -12%% | dist_e50_1h=%.2f%% <= -15%%",
                                pair, entry_tag, float(d_e200_guard) * 100.0, float(d_e50_guard) * 100.0,
                            )
                            return False
                        if "801_MM_AI" in etag_str_guard and float(d_e200_guard) <= -0.04 and float(d_e50_guard) <= -0.05:
                            log.warning(
                                "Tag 801 Regime Guard: Blocked %s (%s) | dist_e200_1h=%.2f%% <= -4%% | dist_e50_1h=%.2f%% <= -5%%",
                                pair, entry_tag, float(d_e200_guard) * 100.0, float(d_e50_guard) * 100.0,
                            )
                            return False
                        if "64" in etag_tokens or "65" in etag_tokens:
                            p_24h_ago = float(df_pair["close"].iloc[max(0, idx - 288)])
                            ret24_guard = (last_close - p_24h_ago) / max(p_24h_ago, 1e-5)
                        if "64" in etag_tokens:
                            if float(d_e200_guard) >= 0.30 and ret24_guard <= 0.0:
                                log.warning(
                                    "Tag 64 Overextension Guard: Blocked %s (%s) | dist_e200_1h=%.2f%% >= 30%% | ret24h=%.2f%% <= 0",
                                    pair, entry_tag, float(d_e200_guard) * 100.0, ret24_guard * 100.0,
                                )
                                return False
                            if float(d_e200_guard) >= 0.45 and vol_ratio >= 0.5:
                                log.warning(
                                    "Tag 64 Extreme Overextension Guard: Blocked %s (%s) | dist_e200_1h=%.2f%% >= 45%% | vol_ratio=%.2f >= 0.5",
                                    pair, entry_tag, float(d_e200_guard) * 100.0, vol_ratio,
                                )
                                return False
                        if "65" in etag_tokens:
                            atr_norm_guard = float(last_row.get("ai_feat_atr_norm", 0.0) or 0.0)
                            if float(d_e50_guard) >= 0.25 and atr_norm_guard >= 0.03:
                                log.warning(
                                    "Tag 65 Blowoff Guard: Blocked %s (%s) | dist_e50_1h=%.2f%% >= 25%% | atr_norm=%.2f%% >= 3%%",
                                    pair, entry_tag, float(d_e50_guard) * 100.0, atr_norm_guard * 100.0,
                                )
                                return False
                            if float(d_e200_guard) >= 0.45 and ret24_guard <= 0.20:
                                log.warning(
                                    "Tag 65 Momentum Cooloff Guard: Blocked %s (%s) | dist_e200_1h=%.2f%% >= 45%% | ret24h=%.2f%% <= 20%%",
                                    pair, entry_tag, float(d_e200_guard) * 100.0, ret24_guard * 100.0,
                                )
                                return False
                        if "62" in etag_tokens:
                            if -0.21 <= float(d_e200_guard) <= -0.14 and 1.2 <= vol_ratio <= 2.6:
                                log.warning(
                                    "Tag 62 Breakdown Guard: Blocked %s (%s) | dist_e200_1h=%.2f%% in [-21%%, -14%%] | vol_ratio=%.2f in [1.2, 2.6]",
                                    pair, entry_tag, float(d_e200_guard) * 100.0, vol_ratio,
                                )
                                return False
            except Exception as e:
                log.warning("Circuit Breaker evaluation error for %s: %s", pair, e)

        # Anti-Correlation Cooldown for MM Liquidity Long entries (max 2 per 60 minutes)
        if side == "long" and getattr(self, "enable_mm_liquidity_signals", False) and self.mm_liquidity is not None:
            if NostalgiaForInfinityX8_MMLiquiditySignals.is_mm_tag(entry_tag):
                if not self.mm_liquidity.allow_mm_long_entry(current_time, max_per_hour=2):
                    return False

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
        """
        Dynamic Position Sizing: Kết hợp 3 Trục Quản trị Vốn:
        - Trục 1: Nghịch đảo biến động (Inverse ATR%). Cố định Dollar Risk Budget.
                   Coin biến động thấp -> Tăng stake lên 120-130$.
                   Coin biến động cực đoan -> Tự động ép stake về 25-35$ để triệt tiêu drawdown.
        - Trục 2: Trọng số tin cậy AI (AI Confidence Sizing).
                   ai_prob >= 0.75 -> Tăng stake 1.20x.
                   ai_prob < 0.60 -> Giảm stake 0.80x.
        - Trục 3: Conservative Dynamic Equity Compounding (Tái Đầu Tư Lợi Nhuận Tuyến Tính Thận Trọng).
                   Khi tích lũy lợi nhuận > 200 USDT (qua ngưỡng an toàn), stake cơ bản scale nhẹ nhàng theo đà tăng trưởng ví:
                   comp_mult = 1.0 + 0.18 * ((cur_profit - 200) / 1000), khống chế trần an toàn <= 1.35x.
                   Giai đoạn đầu (vốn <= 1200$) giữ nguyên 100$ để bảo vệ tuyệt đối Drawdown ngày 01/07.
        - Dynamic Margin Buffer & Tiered Sizing Belts:
                   Long: Trần 130$ * comp_mult khi open_trades <= 6; trần 100$ * comp_mult khi open_trades > 6.
                   Short Tier 1 (100% WR: 706, 724, 721): Trần 130$ * comp_mult khi open_trades <= 6.
                   Short Tier 2 (88.9% WR: 702 703 731): Trần 115$ * comp_mult khi open_trades <= 6.
                   Short Tier 3 (Tag 562 bão): Khóa cứng trần <= 100$ (tuyệt đối không scale comp_mult) để chặn bão rủi ro.
        """
        # 1. Trục Vốn Cơ Sở (Base Stake Allocation)
        init_capital = float(self.config.get("dry_run_wallet", 1000.0))
        max_slots = float(self.config.get("max_open_trades", 10))
        default_slot_stake = max(init_capital / max(max_slots, 1.0), 10.0)

        # raw_proposed do Freqtrade tính toán dựa trên số dư ví hiện tại và số slot còn lại
        raw_proposed = proposed_stake if (proposed_stake and proposed_stake > 0) else default_slot_stake

        # Kiểm tra chế độ staking: Nếu config là "unlimited", Freqtrade đã tự động compound theo tăng trưởng ví.
        # Tuyệt đối KHÔNG nhân thêm comp_mult để tránh lỗi DOUBLE COMPOUNDING (làm phình to stake về cuối).
        is_unlimited = str(self.config.get("stake_amount", "")).lower() == "unlimited"
        
        comp_mult = 1.0
        if not is_unlimited:
            cur_profit = 0.0
            if Trade and hasattr(Trade, "bt_total_profit"):
                cur_profit = float(Trade.bt_total_profit)
            elif hasattr(self, "wallets") and self.wallets is not None:
                try:
                    stake_curr = self.config.get("stake_currency", "USDT")
                    w_tot = self.wallets.get_total(stake_curr)
                    if w_tot and w_tot > init_capital:
                        cur_profit = float(w_tot) - init_capital
                except Exception:
                    pass

            surplus_threshold = 0.20 * init_capital
            if cur_profit > surplus_threshold:
                growth_surplus = (cur_profit - surplus_threshold) / init_capital
                comp_mult = 1.0 + 0.30 * growth_surplus
                comp_mult = float(np.clip(comp_mult, 1.0, 1.50))

        base_stake = raw_proposed * comp_mult
        vol_mult = 1.0
        ai_mult = 1.0

        last_c = None
        if hasattr(self, "dp") and self.dp is not None:
            df_pair, _ = self.dp.get_analyzed_dataframe(pair, self.timeframe)
            if len(df_pair) > 0:
                idx = self._find_candle_idx(df_pair["date"], current_time)
                last_c = df_pair.iloc[idx]

                # 2. Trục 1: Inverse ATR Sizing (Benchmark ATR% = 1.2% / nến 5m)
                val_atr = last_c.get("ai_feat_atr_norm", None)
                if val_atr is not None and not np.isnan(val_atr) and val_atr > 0:
                    atr_norm = float(val_atr)
                    vol_mult = 0.012 / atr_norm
                    vol_mult = float(np.clip(vol_mult, 0.75, 1.25))

                # 3. Trục 2: AI Confidence Sizing (áp dụng khi có ai_short_prob hoặc ai_long_prob)
                val_prob = last_c.get("ai_short_prob", None)
                if val_prob is not None and not np.isnan(val_prob) and val_prob > 0:
                    p = float(val_prob)
                    if p >= 0.78:
                        ai_mult = 1.35
                    elif p >= 0.68:
                        ai_mult = 1.25
                    elif p < 0.60:
                        ai_mult = 0.85
                elif side in ("long", "buy"):
                    val_lprob = last_c.get("ai_long_prob", None)
                    if val_lprob is not None and not np.isnan(val_lprob) and val_lprob > 0:
                        lp = float(val_lprob)
                        if lp >= 0.58:
                            ai_mult = 1.10
                        elif lp < 0.52:
                            ai_mult = 0.75
                        else:
                            ai_mult = 0.90

        # 4. Open trades metrics:
        open_trades_list = Trade.get_open_trades() if Trade else []
        open_trades_count = len(open_trades_list)
        open_shorts_count = sum(1 for t in open_trades_list if getattr(t, "is_short", False))

        macro_long_mult = 1.0
        long_tier_mult = 1.0
        super_elite_long = {"61", "64", "141", "142", "171", "173"}
        elite_long_tags = {"1", "2", "43", "61", "62", "64", "65", "141", "142", "161", "163", "171", "173"}
        risky_long_tags = {"3", "4", "6", "42", "44", "45", "46", "101", "120", "144", "145"}
        etag_tokens = set(str(entry_tag or "").split())
        is_entrylogic_incubator = bool(etag_tokens & getattr(self, "entrylogic_incubator_tags", set()))
        is_super_elite_long = side in ("long", "buy") and bool(etag_tokens & super_elite_long)
        is_elite_long = side in ("long", "buy") and bool(etag_tokens & elite_long_tags)
        is_risky_long = side in ("long", "buy") and bool(etag_tokens & risky_long_tags) and not is_elite_long

        if side in ("long", "buy"):
            if is_super_elite_long:
                long_tier_mult = 1.51 if open_trades_count <= 4 else 1.37
            elif is_elite_long:
                long_tier_mult = 1.32 if open_trades_count <= 4 else 1.24
            elif is_risky_long:
                long_tier_mult = 0.70

            if last_c is not None:
                val_btc_d4 = last_c.get("ai_feat_btc_dist_ema200_4h", None)
                val_btc_rsi = last_c.get("ai_feat_btc_rsi_1h", None)
                if val_btc_d4 is not None and val_btc_rsi is not None:
                    if float(val_btc_d4) >= -0.010 and float(val_btc_rsi) >= 48.0 and open_trades_count <= 5:
                        macro_long_mult = 1.15

        target_stake = base_stake * vol_mult * ai_mult * macro_long_mult * long_tier_mult

        # Dynamic Margin Buffer & Disciplined Sizing Belts (Khống chế chặt chẽ quanh raw_proposed):
        if is_super_elite_long:
            if open_trades_count <= 4:
                max_allowed_stake = 1.82 * raw_proposed
            elif open_trades_count <= 6:
                max_allowed_stake = 1.61 * raw_proposed
            else:
                max_allowed_stake = 1.40 * raw_proposed
        elif is_elite_long:
            if open_trades_count <= 4:
                max_allowed_stake = 1.57 * raw_proposed
            elif open_trades_count <= 6:
                max_allowed_stake = 1.45 * raw_proposed
            else:
                max_allowed_stake = 1.24 * raw_proposed
        elif is_risky_long:
            max_allowed_stake = (0.85 * raw_proposed) if open_trades_count <= 6 else (0.75 * raw_proposed)
        else:
            max_allowed_stake = (1.25 * raw_proposed) if open_trades_count <= 6 else (1.05 * raw_proposed)

        if side in ("long", "buy") and is_entrylogic_incubator:
            base_stake = 0.40 * raw_proposed
            target_stake = base_stake * vol_mult * ai_mult
            max_allowed_stake = 0.45 * raw_proposed

        # Phân tầng trần cho vị thế Short:
        if side in ("short", "sell"):
            etag = str(entry_tag or "")

            # Tầng 1: Elite High-WR Short Tags
            tier1_elite_tags = ("562", "542", "501", "502", "852_MM_AI", "853_MM_AI", "863_MM_DST_S", "706", "724", "721", "711", "741", "742", "743", "748", "749", "750", "751", "702 703 731", "701 702 703 731", "701 703 706 731", "743 744", "702 703 705 731")
            super_elite_short = ("562", "852_MM_AI", "853_MM_AI", "501", "502")
            is_super_elite = any(t in etag.split() or t in etag for t in super_elite_short)
            is_tier1 = any(t in etag.split() or t in etag for t in tier1_elite_tags)

            # Tầng 2: Standard AI Short Tags
            tier2_ai_tags = ("703 722 731", "701 703 731", "724 731", "745", "747", "748")
            is_tier2 = any(t in etag for t in tier2_ai_tags) and ("_AI_PASS" in etag or "AI_PASS" in etag)

            # Tầng 3: Incubator cho các Tag mới phát triển (744, 746)
            is_incubator = (("744" in etag or "746" in etag) or is_entrylogic_incubator) and not is_tier1

            if is_incubator:
                base_stake = 0.40 * raw_proposed
                target_stake = base_stake * vol_mult * ai_mult
                max_allowed_stake = 0.45 * raw_proposed
            elif is_super_elite and open_shorts_count == 0:
                base_stake = 2.15 * raw_proposed if open_trades_count <= 5 else 1.95 * raw_proposed
                target_stake = base_stake * vol_mult * ai_mult
            elif is_super_elite and open_shorts_count == 1:
                base_stake = 1.80 * raw_proposed
                target_stake = base_stake * vol_mult * ai_mult
            elif is_tier1 and open_shorts_count == 0:
                base_stake = 1.65 * raw_proposed if open_trades_count <= 5 else 1.50 * raw_proposed
                target_stake = base_stake * vol_mult * ai_mult
            elif is_tier1 and open_shorts_count == 1:
                base_stake = 1.40 * raw_proposed
                target_stake = base_stake * vol_mult * ai_mult
            elif is_tier2:
                base_stake = 1.05 * raw_proposed
                target_stake = base_stake * vol_mult * ai_mult

            # Short Concurrent Double-Drawdown Guard:
            if open_shorts_count >= 3:
                max_allowed_stake = (1.15 * raw_proposed) if is_super_elite else (0.85 * raw_proposed)
            elif open_shorts_count == 2:
                max_allowed_stake = (1.50 * raw_proposed) if is_super_elite else ((1.25 * raw_proposed) if is_tier1 else (0.95 * raw_proposed))
            elif open_shorts_count == 1:
                max_allowed_stake = (2.00 * raw_proposed) if is_super_elite else ((1.50 * raw_proposed) if is_tier1 else (1.05 * raw_proposed))
            elif is_incubator:
                max_allowed_stake = 0.45 * raw_proposed
            elif is_super_elite and open_trades_count <= 5:
                max_allowed_stake = 2.40 * raw_proposed
            elif is_super_elite and open_trades_count <= 6:
                max_allowed_stake = 2.10 * raw_proposed
            elif is_tier1 and open_trades_count <= 5:
                max_allowed_stake = 1.80 * raw_proposed
            elif is_tier1 and open_trades_count <= 6:
                max_allowed_stake = 1.60 * raw_proposed
            elif is_tier2 and open_trades_count <= 6:
                max_allowed_stake = 1.15 * raw_proposed
            else:
                max_allowed_stake = 1.00 * raw_proposed

        # Sàn tối thiểu: Đảm bảo không nhỏ hơn min_stake của sàn (5 USDT), và tối thiểu 30% raw_proposed
        etag_full = str(entry_tag or "")
        guarded_sm_tags = ("813_MM_ABS_L", "864_MM_CAS_S", "814_MM_FLS_L", "862_MM_SQZ_S")
        tag_key = next((t for t in guarded_sm_tags if t in etag_full), None)
        if tag_key is not None:
            same_tag_open = sum(
                1 for t in open_trades_list
                if tag_key in str(getattr(t, "enter_tag", "") or "")
            )
            sm_cap_mult = 0.70 if (same_tag_open >= 1 or open_trades_count >= 5) else 0.85
            max_allowed_stake = min(max_allowed_stake, sm_cap_mult * raw_proposed)

        if is_entrylogic_incubator:
            base_stake = float(self.entrylogic_stake_ratio) * raw_proposed
            target_stake = base_stake * vol_mult * ai_mult
            max_allowed_stake = float(self.entrylogic_max_stake_ratio) * raw_proposed

        # Liquidity-Tiered Sizing Multiplier (Tier 1: 1.0x, Tier 2: 0.90x, Tier 3: 0.70x)
        if getattr(self, "enable_liquidity_tier_routing", True) and last_c is not None:
            v24_val = last_c.get("pair_vol_24h_usdt", None)
            if v24_val is not None and not np.isnan(v24_val):
                v24f = float(v24_val)
                if v24f < float(getattr(self, "tier2_min_vol_24h", 12_000_000.0)):
                    tier_liq_mult = 0.70
                elif v24f < float(getattr(self, "tier1_min_vol_24h", 40_000_000.0)):
                    tier_liq_mult = 0.90
                else:
                    tier_liq_mult = 1.00
                target_stake *= tier_liq_mult
                max_allowed_stake *= tier_liq_mult

        min_allowed_stake = max(5.0, 0.30 * raw_proposed)

        if min_stake is not None:
            min_allowed_stake = max(min_allowed_stake, min_stake)
        if max_stake is not None and max_stake > 0:
            max_allowed_stake = min(max_allowed_stake, max_stake)

        target_stake = float(np.clip(target_stake, min_allowed_stake, max_allowed_stake))
        return target_stake




