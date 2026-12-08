#!/usr/bin/env python3
"""The Week-2 rainfall climatology the forecast service compares each forecast with.

For every 0.05 degree ICPAC-11 cell and every initialisation month, the distribution of the
observed CHIRPS Week-2 total (days 8-14 of each 2005-2021 forecast case) is summarised as
its mean, median, 10th, 33.3rd, 66.7th and 90th percentiles. The cases are those of the final
refit's training store (FINAL_REFIT_CATBOOST_2005_2021_V1/features/refit_month_MM.*), so the
climatology covers exactly the years and windows the model was trained on, and the month is
the initialisation month, as for the MBC factors. Test years (2022 on) are refused.

The two tercile thresholds are the ones the 2022-2024 tercile scores were computed with
(deck_extras.py terciles): the same store, cells and percentiles.

Run on the HPC (read-only on the store; about 10-20 minutes, 64 GB is plenty):

    sbatch -p parallel -c 16 --mem 64G -t 2:00:00 -o ~/week2_climatology.log \
        --wrap "cd ~/ICPAC_ML_AI_PRODUCT && python training/climatology/build_week2_climatology.py"

Writes OUT (default .../results/ICPAC_RETRAIN_2005_2025_V1/WEEK2_CLIMATOLOGY_CHIRPS_2005_2021_V1):
    week2_climatology_chirps_2005_2021.npz   arrays (12, 205999) in the mask's cell order
    manifest.json                            how it was made, case counts, checksums
    SHA256SUMS.txt
and OUT.zip for upload.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
import time
from pathlib import Path

import numpy as np

S2S = Path(os.environ.get("S2S_ROOT", "/scratch/njoel/s2s_master_data"))
R = S2S / "results/ICPAC_RETRAIN_2005_2025_V1"
F = Path(os.environ.get("REFIT", str(R / "FINAL_REFIT_CATBOOST_2005_2021_V1")))
MASK = Path(
    os.environ.get("MASK", "/scratch/njoel/ICPAC_DATA_HUB/DOMAIN/authoritative_icpac11_mask.npz")
)
OUT = Path(os.environ.get("OUT", str(R / "WEEK2_CLIMATOLOGY_CHIRPS_2005_2021_V1")))
NAME = "week2_climatology_chirps_2005_2021.npz"
WIDTH = 26  # target, coslat, 24 features (the refit store's row layout)
COL = {"target": 0, "lat": 4, "lon": 5}
LAST_YEAR = 2021
QUANTILES = {"p10_mmweek": 10.0, "tercile_lower_mmweek": 100 / 3,
             "tercile_upper_mmweek": 200 / 3, "p90_mmweek": 90.0}  # fmt: skip


def say(*a) -> None:
    print(*a, flush=True)


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


class Mask:
    """The authoritative grid: domain cells in C order, the order the service uses."""

    def __init__(self, path: Path):
        with np.load(path, allow_pickle=False) as z:
            self.lat = z["latitude"].astype(float)
            self.lon = z["longitude"].astype(float)
            self.mask = z["domain_mask"].astype(bool)
        self.cells = np.flatnonzero(self.mask.ravel(order="C"))
        self.position = np.full(self.mask.size, -1, np.int64)
        self.position[self.cells] = np.arange(self.cells.size)
        self.dlat, self.dlon = self.lat[1] - self.lat[0], self.lon[1] - self.lon[0]

    def index(self, lat: np.ndarray, lon: np.ndarray) -> np.ndarray:
        """Each store row's position among the domain cells (refuses rows off the grid)."""
        i = np.rint((lat - self.lat[0]) / self.dlat).astype(np.int64)
        j = np.rint((lon - self.lon[0]) / self.dlon).astype(np.int64)
        if (
            (i < 0).any()
            or (i >= self.lat.size).any()
            or (j < 0).any()
            or (j >= self.lon.size).any()
        ):
            raise SystemExit("store cells lie outside the mask grid")
        off = max(np.abs(self.lat[i] - lat).max(), np.abs(self.lon[j] - lon).max())
        if off > 0.25 * min(abs(self.dlat), abs(self.dlon)):
            raise SystemExit(f"store cells are off the mask grid by {off:.4f} degrees")
        pos = self.position[i * self.lon.size + j]
        if (pos < 0).any():
            raise SystemExit(f"{int((pos < 0).sum())} store cells are outside the ICPAC-11 domain")
        return pos


def month(m: int, grid: Mask, arrays: dict[str, np.ndarray]) -> dict:
    meta_path = F / f"features/refit_month_{m:02d}.json"
    data_path = F / f"features/refit_month_{m:02d}.f32"
    meta = json.loads(meta_path.read_text())
    ranges = meta["case_ranges"]
    years = sorted({int(r["year"]) for r in ranges})
    if years[-1] > LAST_YEAR:
        raise SystemExit(f"month {m:02d}: the store holds {years[-1]}: the climatology would leak")
    per = ranges[0]["count"]
    if any(r["count"] != per for r in ranges):
        raise SystemExit(f"month {m:02d}: cases differ in cell count")
    x = np.memmap(data_path, dtype="<f4", mode="r", shape=(meta["rows"], WIDTH))
    first = np.asarray(x[:per, [COL["lat"], COL["lon"]]], dtype=float)
    end = ranges[-1]["offset"]
    if not np.allclose(
        first, np.asarray(x[end : end + per, [COL["lat"], COL["lon"]]], dtype=float)
    ):
        raise SystemExit(f"month {m:02d}: cell order differs between cases")
    pos = grid.index(first[:, 0], first[:, 1])
    obs = np.empty((len(ranges), per), np.float32)
    for c, r in enumerate(ranges):
        obs[c] = x[r["offset"] : r["offset"] + per, COL["target"]]
    if (obs < 0).any():
        raise SystemExit(f"month {m:02d}: negative observed totals in the store")
    k = m - 1
    finite = np.isfinite(obs)
    arrays["cases"][k, pos] = finite.sum(axis=0)
    arrays["mean_mmweek"][k, pos] = np.nanmean(obs, axis=0)
    arrays["median_mmweek"][k, pos] = np.nanmedian(obs, axis=0)
    pct = (np.nanpercentile if not finite.all() else np.percentile)(
        obs, list(QUANTILES.values()), axis=0
    )
    for name, row in zip(QUANTILES, pct, strict=True):
        arrays[name][k, pos] = row
    say(f"  month {m:02d}: {len(ranges)} cases ({years[0]}-{years[-1]}), {per:,} cells")
    return {
        "month": m,
        "cases": len(ranges),
        "years": [years[0], years[-1]],
        "cells": int(per),
        "store": {
            data_path.name: {"bytes": data_path.stat().st_size},
            meta_path.name: {"sha256": sha256(meta_path)},
        },  # fmt: skip
    }


def main() -> int:
    if not F.is_dir():
        raise SystemExit(f"refit store not found: {F}")
    grid = Mask(MASK)
    n = grid.cells.size
    shape = (12, n)
    arrays = {name: np.full(shape, np.nan, np.float32)
              for name in ("mean_mmweek", "median_mmweek", *QUANTILES)}  # fmt: skip
    arrays["cases"] = np.zeros(shape, np.int16)
    say(f"Week-2 CHIRPS climatology from {F}")
    months = [month(m, grid, arrays) for m in range(1, 13)]
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / NAME
    np.savez_compressed(
        path,
        **arrays,
        calendar_months=np.arange(1, 13, dtype=np.int64),
        official_mask_cells=np.int64(n),
        first_year=np.int64(min(m["years"][0] for m in months)),
        last_year=np.int64(max(m["years"][1] for m in months)),
    )
    held = np.isfinite(arrays["mean_mmweek"])
    lower, upper = arrays["tercile_lower_mmweek"], arrays["tercile_upper_mmweek"]
    defined = held & (lower > 0) & (upper >= 1.0) & (upper > lower)
    manifest = {
        "name": "Week-2 rainfall climatology, CHIRPS, 2005-2021",
        "version": "V1",
        "made": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "file": NAME,
        "sha256": sha256(path),
        "definition": (
            "Per ICPAC-11 cell (mask order) and initialisation month: statistics of the observed "
            "CHIRPS Week-2 total (days 8-14 after initialisation, mm/week) over the 2005-2021 "
            "cases of the final refit's training store. Month = initialisation month, as MBC."
        ),
        "arrays": {
            "mean_mmweek": "mean",
            "median_mmweek": "median",
            "p10_mmweek": "10th percentile",
            "tercile_lower_mmweek": "33.3rd percentile",
            "tercile_upper_mmweek": "66.7th percentile",
            "p90_mmweek": "90th percentile",
            "cases": "cases with an observation",
        },  # fmt: skip
        "tercile_rule": (
            "Categories are defined only where the lower tercile is above 0 mm and the upper "
            "one at least 1 mm (else a dry week is a trivial near-normal: dry season)"
        ),
        "cells": int(n),
        "cells_held": int(held[0].sum()),
        "tercile_defined_share_by_month": [
            round(float(defined[k].sum() / max(int(held[k].sum()), 1)), 3) for k in range(12)
        ],
        "source_store": str(F),
        "mask": {"path": str(MASK), "sha256": sha256(MASK)},
        "months": months,
    }
    (OUT / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    (OUT / "SHA256SUMS.txt").write_text(f"{manifest['sha256']}  {NAME}\n")
    archive = shutil.make_archive(str(OUT), "zip", OUT.parent, OUT.name)
    size = path.stat().st_size / 1e6
    say(f"written {path} ({size:.1f} MB), manifest.json, SHA256SUMS.txt")
    say(f"zip {archive} ({Path(archive).stat().st_size / 1e6:.1f} MB)")
    say("tercile categories defined in " + ", ".join(
        f"{k + 1:02d}: {s:.0%}" for k, s in enumerate(manifest["tercile_defined_share_by_month"])))  # fmt: skip
    say("PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
