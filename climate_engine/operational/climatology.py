"""The Week-2 rainfall climatology: what is normal for a cell in a forecast's month.

The artifact is built on the HPC by training/climatology/build_week2_climatology.py from the
observed CHIRPS Week-2 totals of the final refit's 2005-2021 training cases: per ICPAC-11 cell
(mask order) and initialisation month, the mean, median, 10th, 33.3rd, 66.7th and 90th
percentiles. The month is the initialisation month, as for the MBC factors.

A forecast is then compared with normal two ways:

- its amount against the climatological mean (difference in mm and percent of normal);
- its category: below normal under the lower tercile, above normal over the upper one, near
  normal between. Where the lower tercile is 0 mm or the upper one under 1 mm (the dry
  season: no rain in a third of the years) "below normal" cannot happen, so no category is
  given there, as in the 2022-2024 tercile scores.

Without the artifact the service reports both as unavailable, never synthesised.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from climate_engine.operational.grid import DomainGrid
from climate_engine.operational.settings import repo_path

log = logging.getLogger(__name__)

DEFAULT_PATH = (
    "artifacts/climatology/WEEK2_CLIMATOLOGY_CHIRPS_2005_2021_V1/"
    "week2_climatology_chirps_2005_2021.npz"
)
ARRAYS = ("mean_mmweek", "median_mmweek", "tercile_lower_mmweek", "tercile_upper_mmweek")
BELOW, NEAR, ABOVE, UNDEFINED = 0, 1, 2, -1
NAMES = {BELOW: "below normal", NEAR: "near normal", ABOVE: "above normal"}
# Percent of normal is not given where normal is under this (a few mm of rain in a dry
# month would read as several hundred percent).
PERCENT_FLOOR_MM = 1.0


@dataclass(frozen=True)
class Climatology:
    mean: np.ndarray  # (12, domain cells), mm/week
    median: np.ndarray
    lower: np.ndarray  # 33.3rd percentile
    upper: np.ndarray  # 66.7th percentile
    first_year: int
    last_year: int
    source: str
    checksum: str
    p90: np.ndarray | None = None  # 90th percentile: the place's own heavy-rain week

    @property
    def period(self) -> str:
        return f"{self.first_year}–{self.last_year}"

    def normal(self, month: int) -> np.ndarray:
        return self.mean[month - 1]

    def defined(self, month: int) -> np.ndarray:
        """Cells where all three categories can happen in this month."""
        lower, upper = self.lower[month - 1], self.upper[month - 1]
        with np.errstate(invalid="ignore"):
            return (
                np.isfinite(lower)
                & np.isfinite(upper)
                & (lower > 0)
                & (upper >= 1.0)
                & (upper > lower)
            )

    def categories(self, values: np.ndarray, month: int) -> np.ndarray:
        """Each cell's category (0 below, 1 near, 2 above normal; -1 none)."""
        lower, upper = self.lower[month - 1], self.upper[month - 1]
        out = np.full(values.shape, NEAR, np.int8)
        with np.errstate(invalid="ignore"):
            out[values < lower] = BELOW
            out[values > upper] = ABOVE
        out[~(self.defined(month) & np.isfinite(values))] = UNDEFINED
        return out

    def describe(self) -> dict[str, Any]:
        return {"source": self.source, "checksum": self.checksum, "period": self.period,
                "observations": "CHIRPS", "month_basis": "initialization"}  # fmt: skip


def configured_path(cfg: dict | None = None) -> Path | None:
    """The artifact's path (WEEK2_CLIMATOLOGY_PATH, else climatology.path, else the
    default), or None when it is not there."""
    configured = os.getenv("WEEK2_CLIMATOLOGY_PATH") or ((cfg or {}).get("climatology") or {}).get(
        "path"
    )
    path = Path(configured) if configured else repo_path(DEFAULT_PATH)
    if not path.is_absolute():
        path = repo_path(str(path))
    return path if path.is_file() else None


def load(path: str | Path, grid: DomainGrid) -> Climatology:
    from climate_engine.provenance import file_checksum

    path = Path(path)
    cells = int(grid.domain_cells.size)
    with np.load(path, allow_pickle=False) as data:
        missing = [name for name in ARRAYS if name not in data]
        if missing:
            raise ValueError(f"Climatology file lacks {missing}")
        arrays = {name: np.asarray(data[name], dtype=np.float32) for name in ARRAYS}
        if "official_mask_cells" in data and int(data["official_mask_cells"]) != cells:
            raise ValueError("Climatology was made for another domain mask")
        p90 = np.asarray(data["p90_mmweek"], dtype=np.float32) if "p90_mmweek" in data else None
        first = int(data["first_year"]) if "first_year" in data else 0
        last = int(data["last_year"]) if "last_year" in data else 0
    for name, values in arrays.items():
        if values.shape != (12, cells):
            raise ValueError(f"Climatology {name} has shape {values.shape}, not (12, {cells})")
    if last >= 2022:
        raise ValueError("Climatology reaches the 2022-2024 test years")
    return Climatology(
        arrays["mean_mmweek"],
        arrays["median_mmweek"],
        arrays["tercile_lower_mmweek"],
        arrays["tercile_upper_mmweek"],
        first,
        last,
        path.name,
        file_checksum(path),
        p90 if p90 is not None and p90.shape == (12, cells) else None,
    )


_CACHE: dict[tuple[str, float, str, int], Climatology] = {}


def for_grid(grid: DomainGrid, cfg: dict | None = None) -> Climatology | None:
    """The configured climatology for this grid, read once; None when there is none."""
    path = configured_path(cfg)
    if path is None:
        return None
    key = (str(path), path.stat().st_mtime, grid.checksum, int(grid.domain_cells.size))
    if key not in _CACHE:
        with np.load(path, allow_pickle=False) as data:  # cheap: one scalar is read
            cells = int(data["official_mask_cells"]) if "official_mask_cells" in data else None
        if cells is not None and cells != int(grid.domain_cells.size):
            log.warning("Week-2 climatology %s is for %s cells, not %s: not used",
                        path.name, cells, grid.domain_cells.size)  # fmt: skip
            return None
        _CACHE.clear()
        _CACHE[key] = load(path, grid)
    return _CACHE[key]


def compare(
    values: np.ndarray,
    clim: Climatology,
    month: int,
    weights: np.ndarray,
    layer: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """An area's forecast against normal: its anomaly and its category shares.

    ``values`` and ``weights`` are the area's cells (domain order); the area mean is
    cos-latitude weighted, as for the forecast's own country means."""
    month_index = month - 1
    normal = clim.mean[month_index]
    held = np.isfinite(normal) & np.isfinite(values)
    if not held.any():
        none = {"status": "unavailable", "reason": "no climatology for these cells"}
        return none, none
    w = weights[held]
    forecast_mm = float(np.average(values[held], weights=w))
    normal_mm = float(np.average(normal[held], weights=w))
    percent = round(100 * forecast_mm / normal_mm) if normal_mm >= PERCENT_FLOOR_MM else None
    anomaly = {
        "status": "available",
        "layer": layer,
        "month": month,
        "period": clim.period,
        "normal_mm": round(normal_mm, 3),
        "anomaly_mm": round(forecast_mm - normal_mm, 3),
        "percent_of_normal": percent,
    }
    cats = clim.categories(values, month)
    defined = cats != UNDEFINED
    total = float(weights.sum())
    shares = {
        name: round(100 * float(weights[cats == code].sum()) / total, 1)
        for code, name in ((BELOW, "below_pct"), (NEAR, "near_pct"), (ABOVE, "above_pct"))
    }
    shares["no_category_pct"] = round(100 * float(weights[~defined].sum()) / total, 1)
    if shares["no_category_pct"] >= 50:
        dominant = "often dry"
    else:
        code = max((BELOW, NEAR, ABOVE), key=lambda c: float(weights[cats == c].sum()))
        dominant = NAMES[code]
    category = {
        "status": "available",
        "layer": layer,
        "month": month,
        "period": clim.period,
        **shares,
        "dominant": dominant,
    }
    return anomaly, category
