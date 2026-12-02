#!/usr/bin/env python3
"""Run 200-pair SM8 Freqtrade backtests (Full + Pure OOS) on Google Colab High-RAM."""

import os
import subprocess
import sys
import time


R2_ENDPOINT = "https://a52481108c8613c521b7670d797d8848.r2.cloudflarestorage.com"
R2_BUCKET = "goclaw-data"
R2_KEY = "botx8_cache/bt200_bundle.tar.gz"
R2_PATCH_KEY = "botx8_cache/bt200_patch.tar.gz"
R2_ACCESS_KEY = "0da5c6eb0ad37511c20061f4217197f0"
R2_SECRET_KEY = "aeb545c076f75b051be1128efd91fe7e47bd6d042fe9577e3b19fb0bf6e218c4"

WORKDIR = "/content/botx8"
BUNDLE_PATH = "/content/bt200_bundle.tar.gz"
PATCH_PATH = "/content/bt200_patch.tar.gz"


def run(cmd, cwd=None, env=None):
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
    for line in proc.stdout:
        print(line, end="", flush=True)
    rc = proc.wait()
    dt = time.time() - t0
    print(f">>> exit={rc} ({dt:.1f}s)", flush=True)
    if rc != 0:
        sys.exit(rc)


def ensure_deps():
    need = []
    for mod, pkg in [("boto3", "boto3"), ("lightgbm", "lightgbm"), ("freqtrade", "freqtrade")]:
        try:
            __import__(mod)
        except ImportError:
            need.append(pkg)
    if need:
        print(f"Installing missing packages: {need}", flush=True)
        run(f"{sys.executable} -m pip install -q {' '.join(need)}")


def download_and_extract():
    import boto3

    os.makedirs(WORKDIR, exist_ok=True)
    s3 = boto3.client(
        "s3",
        endpoint_url=R2_ENDPOINT,
        aws_access_key_id=R2_ACCESS_KEY,
        aws_secret_access_key=R2_SECRET_KEY,
        region_name="auto",
    )
    marker = os.path.join(WORKDIR, "configs/backtest_200p_fixed_stake_config.json")
    if not os.path.exists(marker):
        print(f"Downloading s3://{R2_BUCKET}/{R2_KEY} -> {BUNDLE_PATH} ...", flush=True)
        t0 = time.time()
        s3.download_file(R2_BUCKET, R2_KEY, BUNDLE_PATH)
        print(f"Downloaded in {time.time() - t0:.1f}s", flush=True)
        run(f"tar -xzf {BUNDLE_PATH} -C {WORKDIR}")
    else:
        print("Base bundle already extracted, skipping 1.5GB download.", flush=True)

    print(f"Applying latest patch s3://{R2_BUCKET}/{R2_PATCH_KEY} ...", flush=True)
    s3.download_file(R2_BUCKET, R2_PATCH_KEY, PATCH_PATH)
    run(f"tar -xzf {PATCH_PATH} -C {WORKDIR}")


CONFIG_PATH = sys.argv[1] if len(sys.argv) > 1 else "configs/backtest_200p_compound_config.json"


def run_backtest(timerange: str, label: str):
    print(f"\n{'=' * 72}\nBACKTEST [{CONFIG_PATH}]: {label} ({timerange})\n{'=' * 72}", flush=True)
    env = os.environ.copy()
    env["FREQTRADE__STRATEGY"] = "NostalgiaForInfinityX8_SM8_Standalone"
    env["PYTHONPATH"] = WORKDIR
    cmd = (
        "freqtrade backtesting "
        f"-c {CONFIG_PATH} "
        "--strategy NostalgiaForInfinityX8_SM8_Standalone "
        "--strategy-path . "
        "--userdir user_data "
        "--timeframe 5m "
        f"--timerange {timerange} "
        "--cache none "
        "--enable-protections"
    )
    run(cmd, cwd=WORKDIR, env=env)


def main():
    run("free -h && python3 --version")
    ensure_deps()
    download_and_extract()
    run(f"{sys.executable} scripts/patch_offline_markets.py", cwd=WORKDIR)
    run_backtest("20260318-20261112", "FULL PERIOD (200p)")
    run_backtest("20260801-20261112", "PURE OOS (200p)")


if __name__ == "__main__":
    main()
