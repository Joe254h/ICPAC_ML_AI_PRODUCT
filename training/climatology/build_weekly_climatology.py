#!/usr/bin/env python3
"""The standard weekly rainfall normal: CHIRPS daily rainfall, 1991-2020, per week of the year.

Unlike build_week2_climatology.py (the observed totals of the model's 2005-2021 training
cases, per initialisation month), this normal is computed straight from CHIRPS daily
rainfall over the WMO standard period 1991-2020, years the model never trained or was
tested on, and is keyed by the forecast's own valid week:

    week k (1-52) = the 7-day totals whose first day is day 7(k-1)+1 to 7k of the year
                    (week 52 also takes days 358-366), pooled with the starts up to
                    3 days either side, for every year: about 13 x 30 = 390 totals a cell.

Per ICPAC-11 cell (the mask's C order) and week: the mean, median, 33.3rd, 66.7th and 90th
percentiles of the 7-day total (mm), stored as float16 (0.1 mm steps are plenty and keep the
file small), and the number of totals.

Two steps on the HPC:

    # 1. Download the 30 yearly global CHIRPS v2.0 daily files (about 1-1.5 GB each) and
    #    keep only the ICPAC-11 cells (a login node with internet; resumable):
    python training/climatology/build_weekly_climatology.py download

    # 2. Build the normal (about 20-40 minutes, 32 GB):
    sbatch -p parallel -c 8 --mem 32G -t 3:00:00 -o ~/weekly_normal.log --wrap \
      "cd ~/ICPAC_ML_AI_PRODUCT && python training/climatology/build_weekly_climatology.py build"

Writes OUT (default .../results/ICPAC_RETRAIN_2005_2025_V1/WEEKLY_NORMAL_CHIRPS_1991_2020_V1):
    weekly_normal_chirps_1991_2020.npz   arrays (52, 205999), basis "valid_week"
    manifest.json, SHA256SUMS.txt, and OUT.zip to upload. In the repository it goes to
    artifacts/climatology/WEEKLY_NORMAL_CHIRPS_1991_2020_V1/, where the service prefers it.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import numpy as np

S2S = Path(os.environ.get("S2S_ROOT", "/scratch/njoel/s2s_master_data"))
R = S2S / "results/ICPAC_RETRAIN_2005_2025_V1"
MASK = Path(
    os.environ.get("MASK", "/scratch/njoel/ICPAC_DATA_HUB/DOMAIN/authoritative_icpac11_mask.npz")
)
RAW = Path(
    os.environ.get("CHIRPS_DAILY_DIR", "/scratch/njoel/ICPAC_DATA_HUB/CHIRPS/V2/global_daily")
)
CELLS = Path(os.environ.get("CELLS_DIR", str(R / "CHIRPS_DAILY_ICPAC11_CELLS")))
OUT = Path(os.environ.get("OUT", str(R / "WEEKLY_NORMAL_CHIRPS_1991_2020_V1")))
NAME = "weekly_normal_chirps_1991_2020.npz"
URL = "https://data.chc.ucsb.edu/products/CHIRPS-2.0/global_daily/netcdf/p05/chirps-v2.0.{year}.days_p05.nc"
FIRST, LAST = 1991, 2020
WEEKS, POOL = 52, 3
QUANTILES = {"median_mmweek": 50.0, "tercile_lower_mmweek": 100 / 3,
             "tercile_upper_mmweek": 200 / 3, "p90_mmweek": 90.0}  # fmt: skip


def say(*a) -> None:
    print(*a, flush=True)


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def mask() -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    with np.load(MASK, allow_pickle=False) as z:
        lat = z["latitude"].astype(float)
        lon = z["longitude"].astype(float)
        cells = np.flatnonzero(z["domain_mask"].astype(bool).ravel(order="C"))
    return lat, lon, cells


def starts(week: int, days_in_year: int) -> np.ndarray:
    """The first days (0-based day of year) of the 7-day totals pooled into ``week``."""
    first = 7 * (week - 1) - POOL
    last = (7 * week - 1 if week < WEEKS else days_in_year - 1) + POOL
    return np.arange(max(first, 0), min(last, days_in_year - 7) + 1)


def weekly_stats(daily: list[np.ndarray]) -> dict[str, np.ndarray]:
    """Per-week statistics of the pooled 7-day totals over the years' daily rainfall
    (each array: days x cells, mm/day)."""
    cells = daily[0].shape[1]
    out = {
        name: np.full((WEEKS, cells), np.nan, np.float32) for name in ("mean_mmweek", *QUANTILES)
    }
    out["cases"] = np.zeros((WEEKS, cells), np.int16)
    sums = []
    for year in daily:
        c = np.concatenate(
            [np.zeros((1, cells), np.float64), np.cumsum(year, axis=0, dtype=np.float64)]
        )
        sums.append(((c[7:] - c[:-7]).astype(np.float32), year.shape[0]))
    for k in range(1, WEEKS + 1):
        totals = np.concatenate([s[starts(k, n)] for s, n in sums], axis=0)
        finite = np.isfinite(totals)
        out["cases"][k - 1] = finite.sum(axis=0)
        with np.errstate(invalid="ignore"):
            out["mean_mmweek"][k - 1] = np.nanmean(totals, axis=0)
            pct = np.nanpercentile(totals, list(QUANTILES.values()), axis=0)
        for name, row in zip(QUANTILES, pct, strict=True):
            out[name][k - 1] = row
    return out


def download() -> int:
    """Fetch each year's global file, keep the ICPAC-11 cells, and drop the global file."""
    import xarray as xr

    lat, lon, cells = mask()
    RAW.mkdir(parents=True, exist_ok=True)
    CELLS.mkdir(parents=True, exist_ok=True)
    for year in range(FIRST, LAST + 1):
        dest = CELLS / f"chirps_daily_{year}.npy"
        if dest.exists():
            say(f"{year}: held")
            continue
        src = RAW / f"chirps-v2.0.{year}.days_p05.nc"
        if not src.exists():
            say(f"{year}: downloading")
            subprocess.run(["curl", "-fL", "--retry", "5", "-C", "-", "-o", f"{src}.part",
                            URL.format(year=year)], check=True)  # fmt: skip
            Path(f"{src}.part").rename(src)
        with xr.open_dataset(src) as ds:
            field = ds["precip"].sortby("latitude").sortby("longitude").sel(latitude=slice(lat.min() - 0.01, lat.max() + 0.01),
                                     longitude=slice(lon.min() - 0.01, lon.max() + 0.01))  # fmt: skip
            grid = field.reindex(latitude=lat, longitude=lon, method="nearest", tolerance=0.01)
            values = grid.values.astype(np.float32)  # days x lat x lon
        values[values < 0] = np.nan  # CHIRPS no-data (-9999) is not rain
        days = values.reshape(values.shape[0], -1)[:, cells]
        np.save(dest, days)
        say(f"{year}: {days.shape[0]} days, {days.shape[1]:,} cells")
        if os.environ.get("KEEP_GLOBAL") != "1":
            src.unlink()
    return 0


def build() -> int:
    lat, lon, cells = mask()
    daily = []
    for year in range(FIRST, LAST + 1):
        path = CELLS / f"chirps_daily_{year}.npy"
        if not path.exists():
            raise SystemExit(f"{path} missing: run the download step first")
        days = np.load(path, mmap_mode="r")
        expected = 366 if year % 4 == 0 and (year % 100 or year % 400 == 0) else 365
        if days.shape != (expected, cells.size):
            raise SystemExit(f"{path.name}: shape {days.shape}, not ({expected}, {cells.size})")
        daily.append(np.asarray(days))
    say(f"weekly normal from {len(daily)} years, {cells.size:,} cells")
    stats = weekly_stats(daily)
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / NAME
    np.savez_compressed(
        path,
        **{
            name: np.round(values, 1).astype(np.float16)
            for name, values in stats.items()
            if name != "cases"
        },  # fmt: skip
        cases=stats["cases"],
        weeks=np.arange(1, WEEKS + 1, dtype=np.int64),
        basis=np.array("valid_week"),
        official_mask_cells=np.int64(cells.size),
        first_year=np.int64(FIRST),
        last_year=np.int64(LAST),
    )
    lower, upper = stats["tercile_lower_mmweek"], stats["tercile_upper_mmweek"]
    defined = np.isfinite(lower) & (lower > 0) & (upper >= 1.0) & (upper > lower)
    manifest = {
        "name": "Weekly rainfall normal, CHIRPS daily, 1991-2020",
        "version": "V1",
        "made": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "file": NAME,
        "sha256": sha256(path),
        "definition": (
            "Per ICPAC-11 cell (mask order) and week of the year (1-52, the forecast's valid "
            "week): statistics of the CHIRPS v2.0 7-day rainfall total starting in that week "
            f"(starts pooled {POOL} days either side), every year {FIRST}-{LAST}. Independent "
            "of the model's training (2005-2021) and test (2022-2024) cases."
        ),
        "basis": "valid_week",
        "source": URL.format(year="YYYY"),
        "cells": int(cells.size),
        "tercile_defined_share_by_week": [round(float(defined[k].mean()), 3) for k in range(WEEKS)],
        "mask": {"path": str(MASK), "sha256": sha256(MASK)},
        "years": [FIRST, LAST],
    }
    (OUT / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    (OUT / "SHA256SUMS.txt").write_text(f"{manifest['sha256']}  {NAME}\n")
    shutil.make_archive(str(OUT), "zip", OUT.parent, OUT.name)
    say(f"written {path} ({path.stat().st_size / 1e6:.1f} MB) and {OUT}.zip")
    return 0


if __name__ == "__main__":
    step = sys.argv[1] if len(sys.argv) > 1 else ""
    if step not in ("download", "build"):
        raise SystemExit("usage: build_weekly_climatology.py download|build")
    sys.exit(download() if step == "download" else build())
