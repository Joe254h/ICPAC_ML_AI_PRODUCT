"""Forecasts compared with normal: the Week-2 climatology (2005-2021 CHIRPS) gives each
forecast its anomaly and its below / near / above normal category."""

from pathlib import Path

import numpy as np
import xarray as xr

from backend.app.services import forecasts
from backend.tests.test_forecasts import env as env  # noqa: F401
from backend.tests.test_forecasts import fast_maps as fast_maps  # noqa: F401
from backend.tests.test_forecasts import run
from climate_engine.operational import climatology


def write(path: Path, cells: int, mean=10.0, lower=5.0, upper=15.0, last=2021) -> Path:
    shape = (12, cells)
    np.savez_compressed(
        path,
        mean_mmweek=np.full(shape, mean, np.float32),
        median_mmweek=np.full(shape, mean, np.float32),
        tercile_lower_mmweek=np.full(shape, lower, np.float32),
        tercile_upper_mmweek=np.full(shape, upper, np.float32),
        official_mask_cells=np.int64(cells),
        first_year=np.int64(2005),
        last_year=np.int64(last),
    )
    return path


def test_categories_and_the_dry_season(env, tmp_path):
    cells = env.grid.domain_cells.size
    clim = climatology.load(write(tmp_path / "c.npz", cells), env.grid)
    values = np.linspace(0, 30, cells)
    cats = clim.categories(values, 11)
    assert set(np.unique(cats)) == {0, 1, 2}
    assert (cats[values < 5] == 0).all() and (cats[values > 15] == 2).all()
    weights = np.ones(cells)
    anomaly, category = climatology.compare(np.full(cells, 15.0), clim, 11, weights, "hybrid")
    assert anomaly["normal_mm"] == 10.0 and anomaly["anomaly_mm"] == 5.0
    assert anomaly["percent_of_normal"] == 150 and category["dominant"] == "near normal"
    # Dry season: no rain in a third of the years, so no category and no percent.
    dry = climatology.load(write(tmp_path / "d.npz", cells, 0.4, 0.0, 0.5), env.grid)
    anomaly, category = climatology.compare(np.full(cells, 2.0), dry, 1, weights, "hybrid")
    assert anomaly["percent_of_normal"] is None
    assert category["dominant"] == "dry season" and category["no_category_pct"] == 100.0


def test_a_climatology_is_refused_for_another_mask_or_the_test_years(env, tmp_path):
    cells = env.grid.domain_cells.size
    for path in (write(tmp_path / "a.npz", cells + 1), write(tmp_path / "b.npz", cells, last=2023)):
        try:
            climatology.load(path, env.grid)
        except ValueError:
            continue
        raise AssertionError(f"{path.name} was accepted")


def test_a_forecast_is_compared_with_normal(env, fast_maps, tmp_path, monkeypatch):
    path = write(tmp_path / "clim.npz", env.grid.domain_cells.size)
    monkeypatch.setenv("WEEK2_CLIMATOLOGY_PATH", str(path))
    record = run(env)
    detail = env.client.get(f"/forecasts/{record['forecast_id']}").json()
    row = detail["countries"][0]
    assert row["anomaly"]["status"] == "available" and row["anomaly"]["normal_mm"] == 10.0
    assert row["category"]["status"] == "available"
    shares = row["category"]["below_pct"] + row["category"]["near_pct"]
    assert abs(shares + row["category"]["above_pct"] + row["category"]["no_category_pct"] - 100) < 1
    summary = detail["interpretation"]
    assert summary["anomaly"]["status"] == "available" and summary["anomaly"]["layer"] == "hybrid"
    assert summary["countries"][0]["category"] in ("below normal", "near normal", "above normal")
    assert "anomaly" not in detail["manifest"]["missing_dependencies"]
    with xr.open_dataset(forecasts.package_root() / record["forecast_id"] / "forecast.nc") as data:
        assert "tercile_category" in data and "climatology_mean" in data
        assert float(data["climatology_mean"].max()) == 10.0


def test_without_a_climatology_nothing_is_invented(env, fast_maps, monkeypatch, tmp_path):
    monkeypatch.setenv("WEEK2_CLIMATOLOGY_PATH", str(tmp_path / "missing.npz"))
    record = run(env)
    detail = env.client.get(f"/forecasts/{record['forecast_id']}").json()
    assert detail["countries"][0]["anomaly"]["status"] == "unavailable"
    assert detail["interpretation"]["anomaly"]["status"] == "unavailable"
