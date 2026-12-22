#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Google Colab CLI High-RAM Backtest Runner & Cloudflare R2 Archiver for Binance TradFi.

Usage:
  1) Upload local TradFi data + models bundle to R2 (once or when candles update):
       uv run --with boto3 python3 scripts/colab_backtest_tradfi.py --upload-data
  2) Upload lightweight code + config bundle to R2 (after strategy/config edits):
       uv run --with boto3 python3 scripts/colab_backtest_tradfi.py --upload-code
  3) Run Full (365d) + Pure OOS backtests on Colab High-RAM & archive/index results to R2:
       python3 scripts/colab_backtest_tradfi.py --sync-code --label v140_baseline
  4) Run A/B test with inline mm_tradfi_toggles overrides:
       python3 scripts/colab_backtest_tradfi.py --sync-code --label v140_ab_955 --tag-overrides '{"955": true}'
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import subprocess
import sys
import time
import zipfile
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional

R2_ENDPOINT = os.environ.get("R2_ENDPOINT", "https://a52481108c8613c521b7670d797d8848.r2.cloudflarestorage.com")
R2_BUCKET = os.environ.get("R2_BUCKET", "goclaw-data")
R2_ACCESS_KEY = os.environ.get("R2_ACCESS_KEY", "0da5c6eb0ad37511c20061f4217197f0")
R2_SECRET_KEY = os.environ.get("R2_SECRET_KEY", "aeb545c076f75b051be1128efd91fe7e47bd6d042fe9577e3b19fb0bf6e218c4")

R2_DATA_BUNDLE_KEY = "botx8_cache/tradfi_data_bundle.tar.gz"
R2_CODE_BUNDLE_KEY = "botx8_cache/tradfi_code_bundle.tar.gz"
R2_RESULTS_PREFIX = "botx8_cache/tradfi_backtests"
R2_INDEX_KEY = f"{R2_RESULTS_PREFIX}/index.json"

DEFAULT_WORKDIR = "/content/botx8" if os.path.exists("/content") else os.getcwd()
DATA_BUNDLE_PATH = "/tmp/tradfi_data_bundle.tar.gz"
CODE_BUNDLE_PATH = "/tmp/tradfi_code_bundle.tar.gz"


def get_r2_client():
    import boto3
    return boto3.client(
        "s3",
        endpoint_url=R2_ENDPOINT,
        aws_access_key_id=R2_ACCESS_KEY,
        aws_secret_access_key=R2_SECRET_KEY,
        region_name="auto",
    )


def run(cmd: str, cwd: Optional[str] = None, env: Optional[dict] = None, log_file: Optional[Path] = None) -> int:
    print(f"\n>>> $ {cmd}", flush=True)
    t0 = time.time()
    proc = subprocess.Popen(
        cmd,
        shell=True,
        cwd=cwd,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )
    assert proc.stdout is not None
    lines: List[str] = []
    for line in proc.stdout:
        print(line, end="", flush=True)
        lines.append(line)
    rc = proc.wait()
    if log_file is not None:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        with open(log_file, "a", encoding="utf-8") as f:
            f.write(f"\n$ {cmd}\n")
            f.writelines(lines)
    dt = time.time() - t0
    print(f">>> exit={rc} ({dt:.1f}s)", flush=True)
    return rc


def ensure_deps() -> None:
    need = []
    for mod, pkg in [("boto3", "boto3"), ("lightgbm", "lightgbm"), ("freqtrade", "freqtrade"), ("talib", "TA-Lib")]:
        try:
            __import__(mod)
        except ImportError:
            need.append(pkg)
    if need:
        print(f"Installing missing packages: {need}", flush=True)
        rc = run(f"{sys.executable} -m pip install -q {' '.join(need)}")
        if rc != 0:
            sys.exit(rc)


def _upload_tar_bundle(workdir: str, items: List[str], tar_path: str, r2_key: str) -> None:
    s3 = get_r2_client()
    existing = [p for p in items if os.path.exists(os.path.join(workdir, p))]
    if not existing:
        raise RuntimeError(f"No matching files found for {r2_key} in {workdir}")
    cmd = f"tar -czf {tar_path} " + " ".join(existing)
    rc = run(cmd, cwd=workdir)
    if rc != 0:
        sys.exit(rc)
    size_mb = os.path.getsize(tar_path) / (1024 * 1024)
    print(f"Uploading {tar_path} ({size_mb:.2f} MB) -> s3://{R2_BUCKET}/{r2_key} ...", flush=True)
    s3.upload_file(tar_path, R2_BUCKET, r2_key)
    print(f"Upload complete: {r2_key}", flush=True)


def upload_data_bundle(workdir: str) -> None:
    items = [
        "user_data/models/tradfi_long_gatekeeper_v1.pkl",
        "user_data/models/tradfi_short_gatekeeper_v1.pkl",
        "user_data/data/binance/futures",
        "user_data/data/binance/mm_enriched",
    ]
    _upload_tar_bundle(workdir, items, DATA_BUNDLE_PATH, R2_DATA_BUNDLE_KEY)


def upload_code_bundle(workdir: str) -> None:
    items = [
        "BinanceMMDataProvider.py",
        "NostalgiaForInfinityX8_TradFiMMSignals.py",
        "NostalgiaForInfinityX8_TradFi_Standalone.py",
        "configs/tradfi_backtest_config.json",
        "configs/tradfi_backtest_fixed_stake_config.json",
        "scripts/colab_backtest_tradfi.py",
        "scripts/patch_offline_markets.py",
        "user_data/markets_binance_futures.pkl.gz",
    ]
    _upload_tar_bundle(workdir, items, CODE_BUNDLE_PATH, R2_CODE_BUNDLE_KEY)


def sync_bundles(workdir: str, force_code: bool = False) -> None:
    """Download heavy data bundle once if missing; download lightweight code bundle when requested or missing."""
    os.makedirs(workdir, exist_ok=True)
    s3 = get_r2_client()

    data_dir = os.path.join(workdir, "user_data/data/binance/futures")
    if not os.path.exists(data_dir) or not glob.glob(os.path.join(data_dir, "*-futures.feather")):
        print(f"Downloading s3://{R2_BUCKET}/{R2_DATA_BUNDLE_KEY} -> {DATA_BUNDLE_PATH} ...", flush=True)
        s3.download_file(R2_BUCKET, R2_DATA_BUNDLE_KEY, DATA_BUNDLE_PATH)
        rc = run(f"tar -xzf {DATA_BUNDLE_PATH} -C {workdir}")
        if rc != 0:
            sys.exit(rc)
    else:
        print("Data bundle already cached in Colab workspace; skipping heavy R2 download.", flush=True)

    marker = os.path.join(workdir, "NostalgiaForInfinityX8_TradFi_Standalone.py")
    if force_code or not os.path.exists(marker):
        print(f"Syncing code bundle s3://{R2_BUCKET}/{R2_CODE_BUNDLE_KEY} -> {workdir} ...", flush=True)
        s3.download_file(R2_BUCKET, R2_CODE_BUNDLE_KEY, CODE_BUNDLE_PATH)
        rc = run(f"tar -xzf {CODE_BUNDLE_PATH} -C {workdir}")
        if rc != 0:
            sys.exit(rc)


def get_available_tradfi_pairs(
    workdir: str,
    config_path: str = "configs/tradfi_backtest_config.json",
    timeframe: str = "15m",
) -> List[str]:
    sys.path.insert(0, workdir)
    from NostalgiaForInfinityX8_TradFiMMSignals import ALL_TRADIFI_BASES
    bl = set()
    cfg_fp = os.path.join(workdir, config_path)
    if os.path.exists(cfg_fp):
        bl = set(json.loads(Path(cfg_fp).read_text(encoding="utf-8")).get("exchange", {}).get("pair_blacklist", []))
    files = glob.glob(os.path.join(workdir, f"user_data/data/binance/futures/*-{timeframe}-futures.feather"))
    bases = sorted({Path(f).name.split("_USDT_USDT")[0] for f in files})
    return [f"{b}/USDT:USDT" for b in bases if b in ALL_TRADIFI_BASES and f"{b}/USDT:USDT" not in bl]


def parse_latest_backtest_metrics(workdir: str, min_mtime: float) -> Optional[dict]:
    res_dir = Path(workdir) / "user_data" / "backtest_results"
    zips = sorted(
        [p for p in res_dir.glob("backtest-result-*.zip") if p.stat().st_mtime >= min_mtime - 2.0],
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    if not zips:
        return None
    zpath = zips[0]
    with zipfile.ZipFile(zpath) as z:
        jname = [n for n in z.namelist() if n.endswith(".json") and not n.endswith("_config.json")][0]
        data = json.loads(z.read(jname))
    s = data["strategy"]["NostalgiaForInfinityX8_TradFi_Standalone"]
    by_tag: Dict[str, dict] = defaultdict(lambda: {"trades": 0, "wins": 0, "pnl": 0.0})
    by_exit: Dict[str, dict] = defaultdict(lambda: {"trades": 0, "wins": 0, "pnl": 0.0})
    by_asset_class: Dict[str, dict] = defaultdict(lambda: {"trades": 0, "wins": 0, "pnl": 0.0})
    by_session: Dict[str, dict] = defaultdict(lambda: {"trades": 0, "wins": 0, "pnl": 0.0})
    try:
        sys.path.insert(0, workdir)
        from NostalgiaForInfinityX8_TradFiMMSignals import classify_tradfi_asset
    except Exception:
        def classify_tradfi_asset(pair: str) -> str:
            return "UNKNOWN"

    def _session_bucket(ts: str) -> str:
        try:
            from datetime import datetime as _dt
            dt = _dt.fromisoformat(str(ts).replace(" ", "T").replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            h, m, dow = dt.hour, dt.minute, dt.weekday()
        except Exception:
            return "UNKNOWN"
        if dow >= 5:
            return "WEEKEND"
        if (h == 13 and m >= 30) or (h == 14 and m < 30):
            return "US_OPEN"
        if 0 <= h <= 7:
            return "ASIA"
        if 13 <= h <= 20:
            return "US"
        return "OFF_HOURS"

    def _bump(bucket: Dict[str, dict], key: str, p: float, w: int) -> None:
        bucket[key]["trades"] += 1
        bucket[key]["wins"] += w
        bucket[key]["pnl"] += p

    for t in s.get("trades", []):
        p = float(t["profit_abs"])
        w = 1 if p > 0 else 0
        tg = t.get("enter_tag", "unknown")
        er = t.get("exit_reason", "unknown").split(" ")[0]
        _bump(by_tag, tg, p, w)
        _bump(by_exit, er, p, w)
        _bump(by_asset_class, classify_tradfi_asset(t.get("pair", "")), p, w)
        _bump(by_session, _session_bucket(t.get("open_date", "")), p, w)

    return {
        "zip_file": zpath.name,
        "total_trades": int(s.get("total_trades", 0)),
        "wins": int(s.get("wins", 0)),
        "losses": int(s.get("losses", 0)),
        "winrate_pct": round(float(s.get("winrate", 0.0)) * 100.0, 2),
        "profit_abs": round(float(s.get("profit_total_abs", 0.0)), 3),
        "profit_pct": round(float(s.get("profit_total", 0.0)) * 100.0, 2),
        "max_dd_pct": round(float(s.get("max_drawdown_account", 0.0)) * 100.0, 2),
        "sharpe": round(float(s.get("sharpe", 0.0)), 2),
        "sortino": round(float(s.get("sortino", 0.0)), 2),
        "calmar": round(float(s.get("calmar", 0.0)), 2),
        "by_tag": {k: {"trades": v["trades"], "wins": v["wins"], "pnl": round(v["pnl"], 3)} for k, v in sorted(by_tag.items())},
        "by_exit": {k: {"trades": v["trades"], "wins": v["wins"], "pnl": round(v["pnl"], 3)} for k, v in sorted(by_exit.items())},
        "by_asset_class": {k: {"trades": v["trades"], "wins": v["wins"], "pnl": round(v["pnl"], 3)} for k, v in sorted(by_asset_class.items())},
        "by_session": {k: {"trades": v["trades"], "wins": v["wins"], "pnl": round(v["pnl"], 3)} for k, v in sorted(by_session.items())},
    }


def upload_backtest_artifacts_to_r2(workdir: str, run_id: str, log_file: Path, meta: dict, min_mtime: float) -> None:
    s3 = get_r2_client()
    prefix = f"{R2_RESULTS_PREFIX}/{run_id}"
    uploaded: List[str] = []

    if log_file.exists():
        key = f"{prefix}/{log_file.name}"
        s3.upload_file(str(log_file), R2_BUCKET, key)
        uploaded.append(key)

    res_dir = Path(workdir) / "user_data" / "backtest_results"
    if res_dir.exists():
        recent = sorted(
            [p for p in res_dir.glob("backtest-result-*") if p.is_file() and p.stat().st_mtime >= min_mtime - 2.0],
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        for fp in recent:
            key = f"{prefix}/{fp.name}"
            s3.upload_file(str(fp), R2_BUCKET, key)
            uploaded.append(key)

    meta["uploaded_r2_keys"] = uploaded
    meta_path = Path(workdir) / "user_data" / "backtest_results" / f"tradfi_meta_{run_id}.json"
    meta_path.parent.mkdir(parents=True, exist_ok=True)
    meta_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")
    meta_key = f"{prefix}/summary.json"
    s3.upload_file(str(meta_path), R2_BUCKET, meta_key)

    # Update shared R2 index.json for fast future comparisons
    index_list = []
    try:
        obj = s3.get_object(Bucket=R2_BUCKET, Key=R2_INDEX_KEY)
        index_list = json.loads(obj["Body"].read().decode("utf-8"))
        if not isinstance(index_list, list):
            index_list = []
    except Exception:
        index_list = []

    index_entry = {
        "run_id": run_id,
        "label": meta.get("label", ""),
        "timeframe": meta.get("timeframe", "15m"),
        "tag_overrides": meta.get("tag_overrides", {}),
        "r2_prefix": prefix,
        "metrics": meta.get("metrics", {}),
    }
    index_list = [e for e in index_list if e.get("run_id") != run_id]
    index_list.append(index_entry)
    s3.put_object(
        Bucket=R2_BUCKET,
        Key=R2_INDEX_KEY,
        Body=json.dumps(index_list, indent=2).encode("utf-8"),
        ContentType="application/json",
    )
    print(f"Uploaded {len(uploaded) + 1} artifacts + updated index -> s3://{R2_BUCKET}/{prefix}/", flush=True)


def run_backtest(
    workdir: str,
    config_path: str,
    timerange: str,
    label: str,
    timeframe: str,
    log_file: Path,
) -> int:
    pairs = get_available_tradfi_pairs(workdir, config_path=config_path, timeframe=timeframe)
    if not pairs:
        raise RuntimeError(f"No local TradFi {timeframe} futures feather files found.")
    print(f"\n{'=' * 72}\nTRADFI BACKTEST [{label}] tf={timeframe} ({timerange}) | pairs={len(pairs)}\n{'=' * 72}", flush=True)
    env = os.environ.copy()
    env["FREQTRADE__STRATEGY"] = "NostalgiaForInfinityX8_TradFi_Standalone"
    env["PYTHONPATH"] = workdir
    cmd = (
        "freqtrade backtesting "
        f"-c {config_path} "
        "--strategy NostalgiaForInfinityX8_TradFi_Standalone "
        "--strategy-path . "
        "--userdir user_data "
        f"--timeframe {timeframe} "
        f"--timerange {timerange} "
        "--cache none "
        "--export trades "
        f"--pairs {' '.join(pairs)}"
    )
    return run(cmd, cwd=workdir, env=env, log_file=log_file)


def main() -> None:
    parser = argparse.ArgumentParser(description="Colab High-RAM TradFi Backtest + R2 Archiver")
    parser.add_argument("--workdir", default=DEFAULT_WORKDIR)
    parser.add_argument("--config", default="configs/tradfi_backtest_config.json")
    parser.add_argument("--timeframe", default="15m")
    parser.add_argument("--timerange", default=None, help="Optional single timerange override (e.g. 20260915-20261205)")
    parser.add_argument("--label", default="tradfi_run", help="Human-readable label for R2 index")
    parser.add_argument("--tag-overrides", default=None, help="JSON dict of mm_tradfi_toggles overrides")
    parser.add_argument("--upload-data", action="store_true", help="Package local TradFi data+models and upload to R2")
    parser.add_argument("--upload-code", action="store_true", help="Package strategy+configs and upload to R2")
    parser.add_argument("--upload-bundle", action="store_true", help="Upload both data and code bundles to R2")
    parser.add_argument("--sync-code", action="store_true", help="Force-download latest code bundle from R2")
    parser.add_argument("--skip-r2-upload", action="store_true", help="Skip uploading backtest results to R2")
    args = parser.parse_args()

    if args.upload_data or args.upload_bundle:
        upload_data_bundle(args.workdir)
    if args.upload_code or args.upload_bundle:
        upload_code_bundle(args.workdir)
    if args.upload_data or args.upload_code or args.upload_bundle:
        return

    run("free -h && python3 --version")
    ensure_deps()
    sync_bundles(args.workdir, force_code=args.sync_code)
    if os.path.exists("/content"):
        patch_script = os.path.join(args.workdir, "scripts", "patch_offline_markets.py")
        if os.path.exists(patch_script):
            run(f"{sys.executable} {patch_script}", cwd=args.workdir)

    tag_overrides = {}
    run_config_path = args.config
    if args.tag_overrides:
        tag_overrides = json.loads(args.tag_overrides)
        cfg_fp = Path(args.workdir) / args.config
        cfg_data = json.loads(cfg_fp.read_text(encoding="utf-8"))
        toggles = dict(cfg_data.get("mm_tradfi_toggles", {}))
        toggles.update({str(k): bool(v) for k, v in tag_overrides.items()})
        cfg_data["mm_tradfi_toggles"] = toggles
        tmp_cfg = Path("/tmp/tradfi_run_config.json")
        tmp_cfg.write_text(json.dumps(cfg_data, indent=2), encoding="utf-8")
        run_config_path = str(tmp_cfg)
        print(f"Applied tag overrides -> {tmp_cfg}: {tag_overrides}", flush=True)

    run_id = f"{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}_{args.label}"
    log_file = Path(args.workdir) / "user_data" / "backtest_results" / f"tradfi_backtest_{run_id}.log"

    ranges = [(args.timerange, "CUSTOM")] if args.timerange else [
        ("20251214-20261205", "FULL_365D_TRADFI"),
        ("20260915-20261205", "PURE_OOS_TRADFI"),
    ]
    batch_start = time.time()
    exit_codes = {}
    metrics_by_range = {}
    for tr, lbl in ranges:
        t_start = time.time()
        rc = run_backtest(args.workdir, run_config_path, tr, lbl, args.timeframe, log_file)
        exit_codes[lbl] = rc
        if rc != 0:
            break
        m = parse_latest_backtest_metrics(args.workdir, t_start)
        if m:
            metrics_by_range[lbl] = m
            print(
                f"SUMMARY [{lbl}]: {m['total_trades']} trades | WR {m['winrate_pct']}% | "
                f"PnL {m['profit_abs']:+.3f} ({m['profit_pct']:+.2f}%) | DD {m['max_dd_pct']}% | Sharpe {m['sharpe']}",
                flush=True,
            )
            print(f"BY_TAG [{lbl}]: {m.get('by_tag', {})}", flush=True)
            print(f"BY_ASSET_CLASS [{lbl}]: {m.get('by_asset_class', {})}", flush=True)
            print(f"BY_SESSION [{lbl}]: {m.get('by_session', {})}", flush=True)

    if not args.skip_r2_upload:
        upload_backtest_artifacts_to_r2(
            args.workdir,
            run_id,
            log_file,
            {
                "run_id": run_id,
                "label": args.label,
                "timeframe": args.timeframe,
                "config": args.config,
                "tag_overrides": tag_overrides,
                "ranges": ranges,
                "exit_codes": exit_codes,
                "metrics": metrics_by_range,
            },
            batch_start,
        )

    if any(v != 0 for v in exit_codes.values()):
        sys.exit(1)


if __name__ == "__main__":
    main()
