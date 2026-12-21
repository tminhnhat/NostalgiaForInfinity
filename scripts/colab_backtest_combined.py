#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""NFIX8 Combined_AI backtest runner with R2 candle/code cache and result archival.

Modes:
  --prepare-code   Package strategy files + config and upload to R2 (after code edits).
  --prepare-data   Package local candles/models and upload the data bundle to R2.
  (default)        Download bundles from R2, verify coverage, run backtest, archive results.

R2 layout:
  botx8_cache/botlive_200_latest_data.tar.gz   (existing candle+model bundle)
  botx8_cache/bt_botlive_200_latest_patch.tar.gz (existing config/markets patch)
  botx8_cache/combined_code_bundle.tar.gz      (strategy code, uploaded by --prepare-code)
  botx8_cache/combined_data_manifest.json      (coverage manifest)
  botx8_cache/combined_backtests/<run_id>/...   (log, result zip, summary.json)
  botx8_cache/combined_backtests/index.json     (shared comparison index)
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

R2_DATA_KEY = os.environ.get("R2_COMBINED_DATA_KEY", "botx8_cache/combined_data_bundle.tar.gz")
R2_CODE_KEY = "botx8_cache/combined_code_bundle.tar.gz"
R2_MANIFEST_KEY = "botx8_cache/combined_data_manifest.json"
R2_RESULTS_PREFIX = "botx8_cache/combined_backtests"
R2_INDEX_KEY = f"{R2_RESULTS_PREFIX}/index.json"

DEFAULT_WORKDIR = "/content/botx8" if os.path.exists("/content") else os.getcwd()
DEFAULT_CONFIG = "configs/backtest_botlive_200_latest_config.json"
DEFAULT_STRATEGY = "NostalgiaForInfinityX8_Combined_AI"
DEFAULT_TIMERANGE = "20251209-20261209"
TIMEFRAMES = ["5m", "15m", "1h", "4h", "1d"]

STRATEGY_FILES = [
    "BinanceMMDataProvider.py",
    "NostalgiaForInfinityX8.py",
    "NostalgiaForInfinityX8_Combined.py",
    "NostalgiaForInfinityX8_Combined_AI.py",
    "NostalgiaForInfinityX8_MMLiquiditySignals.py",
    "NostalgiaForInfinityX8_ShortSignals.py",
    "scripts/patch_offline_markets.py",
    "scripts/colab_backtest_combined.py",
]
DATA_ITEMS = [
    "user_data/data/binance/futures",
    "user_data/data/binance/mm_enriched",
    "user_data/models",
    "user_data/markets_binance_futures.pkl.gz",
    "configs/botlive_200_pairs.json",
]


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
        cmd, shell=True, cwd=cwd, env=env,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1,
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
    print(f">>> exit={rc} ({time.time() - t0:.1f}s)", flush=True)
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

    try:
        __import__("talib")
        return
    except ImportError:
        pass

    if not os.path.exists("/usr/lib/libta_lib.so.0"):
        print("Installing TA-Lib C library from R2 cache...", flush=True)
        tar_path = "/tmp/talib_c.tar.gz"
        try:
            s3 = get_r2_client()
            s3.download_file(R2_BUCKET, "botx8_cache/talib_c.tar.gz", tar_path)
            if run(f"tar -xzf {tar_path} -C /") != 0:
                raise RuntimeError("extract talib_c.tar.gz failed")
            run("ldconfig")
        except Exception as e:
            print(f"R2 TA-Lib cache unavailable ({e}); compiling from source...", flush=True)
            install_cmd = (
                "wget -q http://prdownloads.sourceforge.net/ta-lib/ta-lib-0.4.0-src.tar.gz && "
                "tar -xzf ta-lib-0.4.0-src.tar.gz && cd ta-lib && "
                "./configure --prefix=/usr >/dev/null 2>&1 && make -j$(nproc) >/dev/null 2>&1 && "
                "make install >/dev/null 2>&1 && ldconfig && cd .. && "
                "rm -rf ta-lib ta-lib-0.4.0-src.tar.gz"
            )
            if run(install_cmd) != 0:
                sys.exit(1)

    print("Installing TA-Lib Python package...", flush=True)
    rc = run(f"{sys.executable} -m pip install -q TA-Lib")
    if rc != 0:
        sys.exit(rc)


def _tar_upload(workdir: str, items: List[str], tar_path: str, r2_key: str) -> None:
    s3 = get_r2_client()
    existing = [p for p in items if os.path.exists(os.path.join(workdir, p))]
    if not existing:
        raise RuntimeError(f"No matching files for {r2_key} in {workdir}")
    rc = run(f"tar -czf {tar_path} " + " ".join(existing), cwd=workdir)
    if rc != 0:
        sys.exit(rc)
    size_mb = os.path.getsize(tar_path) / (1024 * 1024)
    print(f"Uploading {tar_path} ({size_mb:.2f} MB) -> s3://{R2_BUCKET}/{r2_key} ...", flush=True)
    s3.upload_file(tar_path, R2_BUCKET, r2_key)
    print(f"Upload complete: {r2_key}", flush=True)


def prepare_code(workdir: str) -> None:
    items = list(STRATEGY_FILES)
    cfg = os.path.join(workdir, DEFAULT_CONFIG)
    if os.path.exists(cfg):
        items.append(DEFAULT_CONFIG)
    markets = "user_data/markets_binance_futures.pkl.gz"
    if os.path.exists(os.path.join(workdir, markets)):
        items.append(markets)
    _tar_upload(workdir, items, "/tmp/combined_code_bundle.tar.gz", R2_CODE_KEY)


def prepare_data(workdir: str) -> None:
    cfg_fp = os.path.join(workdir, DEFAULT_CONFIG)
    cfg = json.loads(Path(cfg_fp).read_text(encoding="utf-8"))
    pairs = list(cfg.get("exchange", {}).get("pair_whitelist", []))
    files: List[str] = []
    for pair in pairs:
        base = _base_from_pair(pair)
        for tf in TIMEFRAMES:
            rel = f"user_data/data/binance/futures/{base}_USDT_USDT-{tf}-futures.feather"
            if os.path.exists(os.path.join(workdir, rel)):
                files.append(rel)
        rel_e = f"user_data/data/binance/mm_enriched/{base}USDT.parquet"
        if os.path.exists(os.path.join(workdir, rel_e)):
            files.append(rel_e)
    files += [
        "user_data/models",
        "user_data/markets_binance_futures.pkl.gz",
        "configs/botlive_200_pairs.json",
    ]
    filelist = Path("/tmp/combined_data_files.txt")
    filelist.write_text("\n".join(files), encoding="utf-8")
    rc = run(f"tar -czf /tmp/combined_data_bundle.tar.gz -T {filelist}", cwd=workdir)
    if rc != 0:
        sys.exit(rc)
    s3 = get_r2_client()
    size_mb = os.path.getsize("/tmp/combined_data_bundle.tar.gz") / (1024 * 1024)
    print(f"Uploading data bundle ({size_mb:.1f} MB, {len(files)} files) -> {R2_DATA_KEY}", flush=True)
    s3.upload_file("/tmp/combined_data_bundle.tar.gz", R2_BUCKET, R2_DATA_KEY)
    build_manifest(workdir, DEFAULT_CONFIG, upload=True)


def _download_extract(s3, key: str, tar_path: str, workdir: str) -> None:
    print(f"Downloading s3://{R2_BUCKET}/{key} -> {tar_path} ...", flush=True)
    s3.download_file(R2_BUCKET, key, tar_path)
    rc = run(f"tar -xzf {tar_path} -C {workdir}")
    if rc != 0:
        sys.exit(rc)


def sync_bundles(workdir: str, force_code: bool = False, force_data: bool = False) -> None:
    os.makedirs(workdir, exist_ok=True)
    s3 = get_r2_client()

    data_glob = glob.glob(os.path.join(workdir, "user_data/data/binance/futures", "*-5m-futures.feather"))
    if force_data or not data_glob:
        _download_extract(s3, R2_DATA_KEY, "/tmp/combined_data_bundle.tar.gz", workdir)
    else:
        print("Candle bundle already present; skipping data download.", flush=True)

    cfg_path = os.path.join(workdir, DEFAULT_CONFIG)
    patch_path = os.path.join(workdir, "scripts", "patch_offline_markets.py")
    marker = os.path.join(workdir, "scripts", "colab_backtest_combined.py")
    if force_code or not (os.path.exists(cfg_path) and os.path.exists(patch_path) and os.path.exists(marker)):
        _download_extract(s3, R2_CODE_KEY, "/tmp/combined_code_bundle.tar.gz", workdir)
    else:
        print("Code bundle already present; skipping code download.", flush=True)


def _base_from_pair(pair: str) -> str:
    return pair.split("/")[0].strip()


def build_manifest(workdir: str, config_path: str, upload: bool = False) -> dict:
    cfg_fp = os.path.join(workdir, config_path)
    pairs: List[str] = []
    if os.path.exists(cfg_fp):
        cfg = json.loads(Path(cfg_fp).read_text(encoding="utf-8"))
        pairs = list(cfg.get("exchange", {}).get("pair_whitelist", []))
    data_dir = Path(workdir) / "user_data" / "data" / "binance" / "futures"
    entries = {}
    missing = []
    for pair in pairs:
        base = _base_from_pair(pair)
        per = {}
        for tf in TIMEFRAMES:
            fp = data_dir / f"{base}_USDT_USDT-{tf}-futures.feather"
            ok = fp.exists() and fp.stat().st_size > 1000
            per[tf] = {"ok": ok, "size": fp.stat().st_size if fp.exists() else 0}
            if not ok:
                missing.append(f"{pair}:{tf}")
        entries[pair] = per
    manifest = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "config": config_path,
        "pairs": len(pairs),
        "timeframes": TIMEFRAMES,
        "missing": missing,
        "entries": entries,
    }
    out = Path(workdir) / "user_data" / "combined_data_manifest.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    if upload:
        s3 = get_r2_client()
        s3.upload_file(str(out), R2_BUCKET, R2_MANIFEST_KEY)
        print(f"Uploaded manifest -> {R2_MANIFEST_KEY}", flush=True)
    return manifest


def verify_data(workdir: str, config_path: str) -> None:
    manifest = build_manifest(workdir, config_path, upload=True)
    if manifest["missing"]:
        preview = ", ".join(manifest["missing"][:20])
        raise RuntimeError(
            f"Candle coverage incomplete: {len(manifest['missing'])} missing pair/timeframe entries "
            f"(e.g. {preview}). Refusing to run and hit Binance."
        )
    print(f"Data coverage OK: {manifest['pairs']} pairs x {len(TIMEFRAMES)} timeframes.", flush=True)


def apply_tag_overrides(workdir: str, config_path: str, overrides: dict) -> str:
    cfg_fp = Path(workdir) / config_path
    data = json.loads(cfg_fp.read_text(encoding="utf-8"))
    root = dict(data.get("mm_liquidity_toggles", {}))
    root.update({str(k): bool(v) for k, v in overrides.items()})
    data["mm_liquidity_toggles"] = root
    nfi = dict(data.get("nfi_parameters", {}))
    nfi_t = dict(nfi.get("mm_liquidity_toggles", {}))
    nfi_t.update({str(k): bool(v) for k, v in overrides.items()})
    nfi["mm_liquidity_toggles"] = nfi_t
    data["nfi_parameters"] = nfi
    # Also mirror into root tag_toggles for the Combined_AI tag toggle layer.
    tags = dict(data.get("tag_toggles", {}))
    tags.update({str(k): bool(v) for k, v in overrides.items()})
    data["tag_toggles"] = tags
    tmp = Path("/tmp/combined_run_config.json")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    print(f"Applied tag overrides -> {tmp}: {overrides}", flush=True)
    return str(tmp)


def parse_backtest_metrics(workdir: str, min_mtime: float) -> Optional[dict]:
    res_dir = Path(workdir) / "user_data" / "backtest_results"
    zips = sorted(
        [p for p in res_dir.glob("backtest-result-*.zip") if p.stat().st_mtime >= min_mtime - 2.0],
        key=lambda p: p.stat().st_mtime, reverse=True,
    )
    if not zips:
        return None
    zpath = zips[0]
    with zipfile.ZipFile(zpath) as z:
        jname = [n for n in z.namelist() if n.endswith(".json") and not n.endswith("_config.json")][0]
        data = json.loads(z.read(jname))
    s = data["strategy"][DEFAULT_STRATEGY]

    def blank():
        return {"trades": 0, "wins": 0, "pnl": 0.0}

    by_tag: Dict[str, dict] = defaultdict(blank)
    by_exit: Dict[str, dict] = defaultdict(blank)
    for t in s.get("trades", []):
        p = float(t.get("profit_abs", 0.0))
        w = 1 if p > 0 else 0
        tg = t.get("enter_tag", "unknown")
        er = str(t.get("exit_reason", "unknown")).split(" ")[0]
        for bucket, key in ((by_tag, tg), (by_exit, er)):
            bucket[key]["trades"] += 1
            bucket[key]["wins"] += w
            bucket[key]["pnl"] += p

    def norm(b):
        return {k: {"trades": v["trades"], "wins": v["wins"], "pnl": round(v["pnl"], 3)}
                for k, v in sorted(b.items())}

    return {
        "zip_file": zpath.name,
        "total_trades": int(s.get("total_trades", 0)),
        "wins": int(s.get("wins", 0)),
        "losses": int(s.get("losses", 0)),
        "winrate_pct": round(float(s.get("winrate", 0.0)) * 100.0, 2),
        "profit_abs": round(float(s.get("profit_total_abs", 0.0)), 3),
        "profit_pct": round(float(s.get("profit_total", 0.0)) * 100.0, 2),
        "max_dd_pct": round(float(s.get("max_drawdown_account", 0.0)) * 100.0, 2),
        "max_dd_abs": round(float(s.get("max_drawdown_abs", 0.0)), 3),
        "sharpe": round(float(s.get("sharpe", 0.0)), 2),
        "sortino": round(float(s.get("sortino", 0.0)), 2),
        "calmar": round(float(s.get("calmar", 0.0)), 2),
        "profit_factor": round(float(s.get("profit_factor", 0.0)), 3),
        "sqn": round(float(s.get("sqn", 0.0)), 2),
        "by_tag": norm(by_tag),
        "by_exit": norm(by_exit),
    }


def upload_artifacts(workdir: str, run_id: str, log_file: Path, meta: dict, min_mtime: float) -> None:
    s3 = get_r2_client()
    prefix = f"{R2_RESULTS_PREFIX}/{run_id}"
    uploaded = []
    if log_file.exists():
        key = f"{prefix}/{log_file.name}"
        s3.upload_file(str(log_file), R2_BUCKET, key)
        uploaded.append(key)
    res_dir = Path(workdir) / "user_data" / "backtest_results"
    if res_dir.exists():
        recent = sorted(
            [p for p in res_dir.glob("backtest-result-*") if p.is_file() and p.stat().st_mtime >= min_mtime - 2.0],
            key=lambda p: p.stat().st_mtime, reverse=True,
        )
        for fp in recent:
            key = f"{prefix}/{fp.name}"
            s3.upload_file(str(fp), R2_BUCKET, key)
            uploaded.append(key)
    meta["uploaded_r2_keys"] = uploaded
    meta_path = Path(workdir) / "user_data" / "backtest_results" / f"combined_meta_{run_id}.json"
    meta_path.parent.mkdir(parents=True, exist_ok=True)
    meta_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")
    s3.upload_file(str(meta_path), R2_BUCKET, f"{prefix}/summary.json")

    index = []
    try:
        obj = s3.get_object(Bucket=R2_BUCKET, Key=R2_INDEX_KEY)
        index = json.loads(obj["Body"].read().decode("utf-8"))
        if not isinstance(index, list):
            index = []
    except Exception:
        index = []
    index = [e for e in index if e.get("run_id") != run_id]
    index.append({
        "run_id": run_id,
        "label": meta.get("label", ""),
        "tag_overrides": meta.get("tag_overrides", {}),
        "r2_prefix": prefix,
        "metrics": meta.get("metrics", {}),
    })
    s3.put_object(Bucket=R2_BUCKET, Key=R2_INDEX_KEY,
                  Body=json.dumps(index, indent=2).encode("utf-8"), ContentType="application/json")
    print(f"Archived {len(uploaded) + 1} artifacts + index -> {prefix}/", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Combined_AI Colab backtest + R2 cache/archive")
    parser.add_argument("--workdir", default=DEFAULT_WORKDIR)
    parser.add_argument("--config", default=DEFAULT_CONFIG)
    parser.add_argument("--label", default=os.environ.get("COMBINED_LABEL", "combined_run"))
    parser.add_argument("--timerange", default=os.environ.get("COMBINED_TIMERANGE", DEFAULT_TIMERANGE))
    parser.add_argument("--tag-overrides", default=os.environ.get("COMBINED_TAG_OVERRIDES"),
                        help="JSON dict, e.g. '{\"801\": true, \"872\": true}'")
    parser.add_argument("--prepare-code", action="store_true")
    parser.add_argument("--prepare-data", action="store_true")
    parser.add_argument("--sync-data", action="store_true", default=os.environ.get("COMBINED_SYNC_DATA", "1") == "1")
    parser.add_argument("--sync-code", action="store_true", default=os.environ.get("COMBINED_SYNC_CODE", "1") == "1")
    parser.add_argument("--force-data", action="store_true", default=os.environ.get("COMBINED_FORCE_DATA", "0") == "1")
    parser.add_argument("--force-code", action="store_true", default=os.environ.get("COMBINED_FORCE_CODE", "0") == "1")
    parser.add_argument("--skip-r2-upload", action="store_true")
    parser.add_argument("--skip-verify", action="store_true")
    args, _unknown = parser.parse_known_args()

    if args.prepare_code:
        prepare_code(args.workdir)
        return
    if args.prepare_data:
        prepare_data(args.workdir)
        return

    ensure_deps()
    sync_bundles(args.workdir, force_code=(args.force_code or args.sync_code), force_data=args.force_data)

    patch_script = os.path.join(args.workdir, "scripts", "patch_offline_markets.py")
    if os.path.exists(patch_script):
        rc = run(f"{sys.executable} {patch_script}", cwd=args.workdir)
        if rc != 0:
            sys.exit(rc)

    if not args.skip_verify:
        verify_data(args.workdir, args.config)

    run_config = args.config
    overrides = {}
    if args.tag_overrides:
        overrides = json.loads(args.tag_overrides)
        run_config = apply_tag_overrides(args.workdir, args.config, overrides)

    run_id = f"{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}_{args.label}"
    log_file = Path(args.workdir) / "user_data" / "backtest_results" / f"combined_backtest_{run_id}.log"

    env = os.environ.copy()
    env["FREQTRADE__STRATEGY"] = DEFAULT_STRATEGY
    env["PYTHONPATH"] = args.workdir
    cmd = (
        "freqtrade backtesting "
        f"-c {run_config} "
        f"--strategy {DEFAULT_STRATEGY} "
        "--strategy-path . "
        "--userdir user_data "
        "--timeframe 5m "
        f"--timerange {args.timerange} "
        "--cache none "
        "--enable-protections "
        "--export trades"
    )
    t_start = time.time()
    rc = run(cmd, cwd=args.workdir, env=env, log_file=log_file)
    metrics = parse_backtest_metrics(args.workdir, t_start) if rc == 0 else None
    if metrics:
        print(
            f"SUMMARY [{args.label}]: {metrics['total_trades']} trades | WR {metrics['winrate_pct']}% | "
            f"PnL {metrics['profit_abs']:+.3f} | PF {metrics['profit_factor']} | SQN {metrics['sqn']} | "
            f"DD {metrics['max_dd_pct']}%",
            flush=True,
        )
        for tag in (
            "801_MM_AI", "802_MM_AI", "803_MM_AI", "813_MM_ABS_L", "872_MM_BLOWOFF_S",
            "881_MM_POS_L", "882_MM_RS_L", "891_MM_POS_S", "892_MM_RS_S",
        ):
            m = metrics["by_tag"].get(tag)
            if m:
                print(f"TAG {tag}: {m['trades']} trades | {m['wins']}W | PnL {m['pnl']:+.3f}", flush=True)
    if not args.skip_r2_upload:
        upload_artifacts(args.workdir, run_id, log_file, {
            "run_id": run_id,
            "label": args.label,
            "config": args.config,
            "timerange": args.timerange,
            "tag_overrides": overrides,
            "metrics": metrics or {},
        }, t_start)
    if rc != 0:
        sys.exit(rc)


if __name__ == "__main__":
    main()
