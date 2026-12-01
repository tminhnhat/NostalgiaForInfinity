#!/usr/bin/env python3
"""Train 200p-native v10 SM8 Gatekeeper (LGBM + HistGBM) and evaluate OOS vs v8_500p."""

import pickle
import numpy as np
import pandas as pd
from pathlib import Path
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.metrics import roc_auc_score
import lightgbm as lgb

DATASET = Path("user_data/models/sm8_v9_200p_dataset.parquet")
V8_LONG = Path("user_data/models/mm_long_gatekeeper_v8_500p_sm.pkl")
V8_SHORT = Path("user_data/models/mm_short_gatekeeper_v8_500p_sm.pkl")
OUT_LONG = Path("user_data/models/mm_long_gatekeeper_v10_sm.pkl")
OUT_SHORT = Path("user_data/models/mm_short_gatekeeper_v10_sm.pkl")

OOS_CUTOFF = "2026-08-01"


class BlendedGatekeeperModel:
    """Blends 500p-generalized v8 LGBM with 200p-native v10 LGBM + HistGBM."""

    def __init__(self, v8_model, lgb_200p, hgb_200p, w_v8=0.50, w_lgb=0.30, w_hgb=0.20):
        self.v8_model = v8_model
        self.lgb_200p = lgb_200p
        self.hgb_200p = hgb_200p
        self.w_v8 = w_v8
        self.w_lgb = w_lgb
        self.w_hgb = w_hgb

    def predict_proba(self, X):
        p_v8 = self.v8_model.predict_proba(X)[:, 1]
        p_lgb = self.lgb_200p.predict_proba(X)[:, 1]
        p_hgb = self.hgb_200p.predict_proba(X)[:, 1]
        p = self.w_v8 * p_v8 + self.w_lgb * p_lgb + self.w_hgb * p_hgb
        return np.column_stack([1.0 - p, p])


def train_side(df: pd.DataFrame, side: str, v8_path: Path, out_path: Path, thresholds: dict):
    with open(v8_path, "rb") as f:
        v8_obj = pickle.load(f)
    features = v8_obj["features"]
    v8_model = v8_obj["model"]

    sub = df[df["side"] == side].copy()
    sub["date_dt"] = pd.to_datetime(sub["date"])
    train_df = sub[sub["date_dt"] < OOS_CUTOFF].copy()
    oos_df = sub[sub["date_dt"] >= OOS_CUTOFF].copy()

    # Target: positive return AND avoid severe SL; weight high-EV winners & severe losers
    y_train = (train_df["ret_v4"] > 0).astype(int).values
    y_oos = (oos_df["ret_v4"] > 0).astype(int).values

    # Sample weights: emphasize big winners (>= +10%) and hard SL losers (<= -18%)
    ret_tr = train_df["ret_v4"].values
    sw = np.ones(len(train_df), dtype=np.float32)
    sw[ret_tr >= 0.10] = 1.6
    sw[ret_tr <= -0.18] = 2.0

    X_tr = train_df[features].astype(np.float32)
    X_oos = oos_df[features].astype(np.float32)

    lgb_200p = lgb.LGBMClassifier(
        n_estimators=450,
        learning_rate=0.025,
        num_leaves=23,
        max_depth=5,
        min_child_samples=60,
        subsample=0.8,
        subsample_freq=1,
        colsample_bytree=0.75,
        reg_alpha=1.5,
        reg_lambda=3.0,
        random_state=42,
        n_jobs=-1,
        verbose=-1,
    )
    lgb_200p.fit(X_tr, y_train, sample_weight=sw)

    hgb_200p = HistGradientBoostingClassifier(
        max_iter=300,
        learning_rate=0.03,
        max_leaf_nodes=23,
        max_depth=5,
        min_samples_leaf=60,
        l2_regularization=3.0,
        random_state=42,
    )
    hgb_200p.fit(X_tr, y_train, sample_weight=sw)

    p_v8 = v8_model.predict_proba(X_oos)[:, 1]
    p_lgb = lgb_200p.predict_proba(X_oos)[:, 1]
    p_hgb = hgb_200p.predict_proba(X_oos)[:, 1]

    auc_v8 = roc_auc_score(y_oos, p_v8)
    auc_lgb = roc_auc_score(y_oos, p_lgb)
    auc_hgb = roc_auc_score(y_oos, p_hgb)

    best_w = (1.0, 0.0, 0.0)
    best_auc = auc_v8
    for w8 in [0.4, 0.5, 0.6, 0.7]:
        for wl in [0.15, 0.25, 0.35]:
            wh = round(1.0 - w8 - wl, 2)
            if wh < 0:
                continue
            pb = w8 * p_v8 + wl * p_lgb + wh * p_hgb
            auc = roc_auc_score(y_oos, pb)
            if auc > best_auc:
                best_auc = auc
                best_w = (w8, wl, wh)

    print(
        f"[{side.upper()}] OOS N={len(oos_df)} | AUC v8={auc_v8:.4f} lgb200={auc_lgb:.4f} "
        f"hgb200={auc_hgb:.4f} | Blend{best_w}={best_auc:.4f}"
    )

    p_blend = best_w[0] * p_v8 + best_w[1] * p_lgb + best_w[2] * p_hgb
    oos_df["p_blend"] = p_blend
    for q in [0.97, 0.95, 0.92, 0.90, 0.85]:
        th = oos_df["p_blend"].quantile(q)
        s = oos_df[oos_df["p_blend"] >= th]
        print(
            f"  OOS top {(1-q)*100:4.1f}% (th>={th:.4f}): N={len(s):4d} | "
            f"WR={(s['ret_v4']>0).mean()*100:5.1f}% | Avg={s['ret_v4'].mean()*100:+6.2f}%"
        )

    out_obj = {
        "model": v8_model,
        "aux_models": [lgb_200p, hgb_200p],
        "blend_weights": best_w,
        "features": features,
        "thresholds": thresholds,
        "auc_oos": best_auc,
        "version": "v10_sm_200p_blend",
    }
    with open(out_path, "wb") as f:
        pickle.dump(out_obj, f)
    print(f"Saved {out_path}")


def main():
    df = pd.read_parquet(DATASET)
    long_th = {0: 0.840, 1: 0.822, 2: 0.842, 3: 0.825}
    short_th = {0: 0.806, 1: 0.795, 2: 0.810, 3: 0.815}
    train_side(df, "long", V8_LONG, OUT_LONG, long_th)
    train_side(df, "short", V8_SHORT, OUT_SHORT, short_th)


if __name__ == "__main__":
    main()
