#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Google Colab CLI High-RAM Backtest Runner & Cloudflare R2 Archiver for Binance TradFi.

Usage:
  1) Upload local TradFi data + models bundle to R2 (run locally once or after updates):
       python3 scripts/colab_backtest_tradfi.py --upload-bundle
  2) Run Full + Pure OOS backtests on Google Colab High-RAM & archive results to R2:
       python3 scripts/colab_backtest_tradfi.py
  3) Run with custom config / timerange:
       python3 scripts/colab_backtest_tradfi.py --config configs/tradfi_backtest_config.json --timerange 20261001-20261204
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional

R2_ENDPOINT = os.environ.get("R2_ENDPOINT", "https://a52481108c8613c521b7670d797d8848.r2.cloudflarestorage.com")
R2_BUCKET = os.environ.get("R2_BUCKET", "goclaw-data")
R2_ACCESS_KEY = os.environ.get("R2_ACCESS_KEY", "0da5c6eb0ad37511c20061f4217197f0")
R2_SECRET_KEY = os.environ.get("R2_SECRET_KEY", "aeb545c076f75b051be1128efd91fe7e47bd6d042fe9577e3b19fb0bf6e218c4")

R2_BUNDLE_KEY = "botx8_cache/tradfi_bundle.tar.gz"
R2_RESULTS_PREFIX = "botx8_cache/tradfi_backtests"

DEFAULT_WORKDIR = "/content/botx8" if os.path.exists("/content") else os.getcwd()
BUNDLE_PATH = "/tmp/tradfi_bundle.tar.gz"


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
    for mod, pkg in [("boto3", "boto3"), ("lightgbm", "lightgbm"), ("freqtrade", "freqtrade")]:
        try:
            __import__(mod)
        except ImportError:
            need.append(pkg)
    if need:
        print(f"Installing missing packages: {need}", flush=True)
        rc = run(f"{sys.executable} -m pip install -q {' '.join(need)}")
        if rc != 0:
            sys.exit(rc)


def upload_bundle(workdir: str) -> None:
    """Package TradFi configs, strategies, models & local futures data and upload to R2."""
    ensure_deps()
    s3 = get_r2_client()
    items = [
        "BinanceMMDataProvider.py",
        "NostalgiaForInfinityX8_TradFiMMSignals.py",
        "NostalgiaForInfinityX8_TradFi_Standalone.py",
        "configs/tradfi_backtest_config.json",
        "user_data/models/tradfi_long_gatekeeper_v1.pkl",
        "user_data/models/tradfi_short_gatekeeper_v1.pkl",
        "user_data/data/binance/futures",
    ]
    existing = [p for p in items if os.path.exists(os.path.join(workdir, p))]
    cmd = f"tar -czf {BUNDLE_PATH} " + " ".join(existing)
    rc = run(cmd, cwd=workdir)
    if rc != 0:
        sys.exit(rc)
    size_mb = os.path.getsize(BUNDLE_PATH) / (1024 * 1024)
    print(f"Uploading {BUNDLE_PATH} ({size_mb:.1f} MB) -> s3://{R2_BUCKET}/{R2_BUNDLE_KEY} ...", flush=True)
    s3.upload_file(BUNDLE_PATH, R2_BUCKET, R2_BUNDLE_KEY)
    print("Upload complete.", flush=True)


def download_bundle_if_needed(workdir: str) -> None:
    """On Colab, download and extract tradfi_bundle.tar.gz from R2 if not present."""
    os.makedirs(workdir, exist_ok=True)
    marker = os.path.join(workdir, "NostalgiaForInfinityX8_TradFi_Standalone.py")
    if os.path.exists(marker) and os.path.exists(os.path.join(workdir, "user_data/data/binance/futures")):
        print("Local TradFi workspace already present; skipping R2 bundle download.", flush=True)
        return
    s3 = get_r2_client()
    print(f"Downloading s3://{R2_BUCKET}/{R2_BUNDLE_KEY} -> {BUNDLE_PATH} ...", flush=True)
    s3.download_file(R2_BUCKET, R2_BUNDLE_KEY, BUNDLE_PATH)
    rc = run(f"tar -xzf {BUNDLE_PATH} -C {workdir}")
    if rc != 0:
        sys.exit(rc)


def get_available_tradfi_pairs(workdir: str, config_path: str = "configs/tradfi_backtest_config.json") -> List[str]:
    sys.path.insert(0, workdir)
    from NostalgiaForInfinityX8_TradFiMMSignals import ALL_TRADIFI_BASES
    bl = set()
    cfg_fp = os.path.join(workdir, config_path)
    if os.path.exists(cfg_fp):
        bl = set(json.loads(Path(cfg_fp).read_text(encoding="utf-8")).get("exchange", {}).get("pair_blacklist", []))
    files = glob.glob(os.path.join(workdir, "user_data/data/binance/futures/*-5m-futures.feather"))
    bases = sorted({Path(f).name.split("_USDT_USDT")[0] for f in files})
    return [f"{b}/USDT:USDT" for b in bases if b in ALL_TRADIFI_BASES and f"{b}/USDT:USDT" not in bl]


def upload_backtest_artifacts_to_r2(workdir: str, run_id: str, log_file: Path, meta: dict) -> None:
    s3 = get_r2_client()
    prefix = f"{R2_RESULTS_PREFIX}/{run_id}"
    uploaded: List[str] = []

    if log_file.exists():
        key = f"{prefix}/{log_file.name}"
        s3.upload_file(str(log_file), R2_BUCKET, key)
        uploaded.append(key)

    res_dir = Path(workdir) / "user_data" / "backtest_results"
    if res_dir.exists():
        recent = sorted(res_dir.glob("backtest-result-*"), key=lambda p: p.stat().st_mtime, reverse=True)[:4]
        for fp in recent:
            if fp.is_file():
                key = f"{prefix}/{fp.name}"
                s3.upload_file(str(fp), R2_BUCKET, key)
                uploaded.append(key)

    meta["uploaded_r2_keys"] = uploaded
    meta_path = Path(workdir) / "user_data" / "backtest_results" / f"tradfi_meta_{run_id}.json"
    meta_path.parent.mkdir(parents=True, exist_ok=True)
    meta_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")
    meta_key = f"{prefix}/summary.json"
    s3.upload_file(str(meta_path), R2_BUCKET, meta_key)
    print(f"Uploaded {len(uploaded) + 1} backtest artifacts to s3://{R2_BUCKET}/{prefix}/", flush=True)


def run_backtest(workdir: str, config_path: str, timerange: str, label: str, log_file: Path) -> int:
    pairs = get_available_tradfi_pairs(workdir)
    if not pairs:
        raise RuntimeError("No local TradFi 5m futures feather files found.")
    print(f"\n{'=' * 72}\nTRADFI BACKTEST [{label}] ({timerange}) | pairs={len(pairs)}\n{'=' * 72}", flush=True)
    env = os.environ.copy()
    env["FREQTRADE__STRATEGY"] = "NostalgiaForInfinityX8_TradFi_Standalone"
    env["PYTHONPATH"] = workdir
    cmd = (
        "freqtrade backtesting "
        f"-c {config_path} "
        "--strategy NostalgiaForInfinityX8_TradFi_Standalone "
        "--strategy-path . "
        "--userdir user_data "
        "--timeframe 5m "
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
    parser.add_argument("--timerange", default=None, help="Optional single timerange override (e.g. 20261001-20261204)")
    parser.add_argument("--upload-bundle", action="store_true", help="Package local TradFi data+models and upload to R2")
    parser.add_argument("--skip-r2-upload", action="store_true", help="Skip uploading backtest results to R2")
    args = parser.parse_args()

    if args.upload_bundle:
        upload_bundle(args.workdir)
        return

    run("free -h && python3 --version")
    ensure_deps()
    download_bundle_if_needed(args.workdir)

    run_id = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    log_file = Path(args.workdir) / "user_data" / "backtest_results" / f"tradfi_backtest_{run_id}.log"

    ranges = [(args.timerange, "CUSTOM")] if args.timerange else [
        ("20251205-20261204", "FULL_365D_TRADFI"),
        ("20261001-20261204", "PURE_OOS_TRADFI"),
    ]
    exit_codes = {}
    for tr, lbl in ranges:
        rc = run_backtest(args.workdir, args.config, tr, lbl, log_file)
        exit_codes[lbl] = rc
        if rc != 0:
            break

    if not args.skip_r2_upload:
        upload_backtest_artifacts_to_r2(
            args.workdir,
            run_id,
            log_file,
            {"run_id": run_id, "config": args.config, "ranges": ranges, "exit_codes": exit_codes},
        )

    if any(v != 0 for v in exit_codes.values()):
        sys.exit(1)


if __name__ == "__main__":
    main()
