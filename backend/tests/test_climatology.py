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


def write(
    path: Path, cells: int, mean=10.0, lower=5.0, upper=15.0, last=2021, weekly=False
) -> Path:
    shape = (climatology.WEEKS if weekly else 12, cells)
    extra: dict = {"basis": np.array(climatology.WEEK_BASIS)} if weekly else {}
    np.savez_compressed(
        path,
        mean_mmweek=np.full(shape, mean, np.float32),
        median_mmweek=np.full(shape, mean, np.float32),
        tercile_lower_mmweek=np.full(shape, lower, np.float32),
        tercile_upper_mmweek=np.full(shape, upper, np.float32),
        official_mask_cells=np.int64(cells),
        first_year=np.int64(1991 if weekly else 2005),
        last_year=np.int64(last),
        **extra,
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
    assert category["dominant"] == "often dry" and category["no_category_pct"] == 100.0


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


def test_the_comparison_is_mapped_and_explained(env, fast_maps, tmp_path, monkeypatch):
    from types import SimpleNamespace

    from chatbot import normal_note

    path = write(tmp_path / "clim.npz", env.grid.domain_cells.size)
    monkeypatch.setenv("WEEK2_CLIMATOLOGY_PATH", str(path))
    record = run(env)
    forecast_id = record["forecast_id"]
    image = env.client.get(f"/forecasts/{forecast_id}/map?layer=category")
    assert image.status_code == 200 and image.content[:4] == b"\x89PNG"
    # The normal for the forecast's week, as its own map.
    normal = env.client.get(f"/forecasts/{forecast_id}/map?layer=normal")
    assert normal.status_code == 200 and normal.content[:4] == b"\x89PNG"
    note = env.client.get(f"/forecasts/{forecast_id}/normal/explanation").json()
    assert "normal of 10.0 mm" in note["text"] and note["by"] in ("computed", "Claude", "test")
    # The AI service's wording is kept only when its numbers are the facts.
    detail = env.client.get(f"/forecasts/{forecast_id}").json()
    f = normal_note.facts(detail)
    assert f is not None and f["region_normal_mm"] == 10.0

    class Model:
        label = "Claude"

        def __init__(self, text):
            self.text = text

        def respond(self, system, transcript, tools):
            return SimpleNamespace(text=self.text, calls=[], raw=None)

    normal_note._cache.clear()
    good = f"Rain is expected against a normal of {f['region_normal_mm']:.1f} mm for the region."
    assert normal_note.explain(detail, Model(good)) == {"text": good, "by": "Claude"}
    normal_note._cache.clear()
    invented = normal_note.explain(detail, Model("Expect 432 mm everywhere."))
    assert invented is not None and invented["by"] == "computed" and "432" not in invented["text"]


def test_no_map_or_explanation_without_the_climatology(env, fast_maps, tmp_path, monkeypatch):
    monkeypatch.setenv("WEEK2_CLIMATOLOGY_PATH", str(tmp_path / "missing.npz"))
    forecast_id = run(env)["forecast_id"]
    assert env.client.get(f"/forecasts/{forecast_id}/map?layer=category").status_code in (
        404,
        409,
        422,
        503,
    )
    assert env.client.get(f"/forecasts/{forecast_id}/normal/explanation").json()["text"] == ""


def test_the_standard_normal_is_for_the_forecasts_own_week(env, fast_maps, tmp_path, monkeypatch):
    from datetime import date

    cells = env.grid.domain_cells.size
    path = write(tmp_path / "weekly.npz", cells, last=2020, weekly=True)
    clim = climatology.load(path, env.grid)
    assert clim.basis == climatology.WEEK_BASIS and clim.period == "1991–2020"
    # 6-12 December is week 49 of the year whatever month the forecast was issued in.
    assert clim.slot_for(date(2026, 11, 29), date(2026, 12, 6)) == 49
    assert climatology.week_of_year(date(2026, 1, 1)) == 1
    assert climatology.week_of_year(date(2024, 12, 31)) == climatology.WEEKS
    # A 12-row file labelled weekly is refused.
    np.savez_compressed(tmp_path / "bad.npz", **{**dict(np.load(write(tmp_path / "m.npz", cells))),
                                                "basis": np.array(climatology.WEEK_BASIS)})  # fmt: skip
    try:
        climatology.load(tmp_path / "bad.npz", env.grid)
    except ValueError:
        pass
    else:
        raise AssertionError("a monthly file was read as weekly")
    monkeypatch.setenv("WEEK2_CLIMATOLOGY_PATH", str(path))
    record = run(env)
    detail = env.client.get(f"/forecasts/{record['forecast_id']}").json()
    anomaly = detail["interpretation"]["anomaly"]
    assert anomaly["basis"] == "valid_week" and anomaly["period"] == "1991–2020"
    assert 1 <= anomaly["week"] <= climatology.WEEKS and "month" not in anomaly


def test_the_weekly_normal_builder_pools_each_weeks_7_day_totals():
    import importlib.util

    from climate_engine.operational.settings import repo_path

    spec = importlib.util.spec_from_file_location(
        "weekly_normal", repo_path("training/climatology/build_weekly_climatology.py")
    )
    assert spec is not None and spec.loader is not None
    builder = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(builder)
    # Week 1 pools the totals starting on days 1-10 (index 0-9), week 52 runs to the year's end.
    assert list(builder.starts(1, 365)) == list(range(0, 10))
    assert builder.starts(52, 365)[-1] == 365 - 7
    # 1 mm every day: every 7-day total is 7 mm, in every week and percentile.
    years = [np.ones((365, 3), np.float32), np.ones((366, 3), np.float32)]
    stats = builder.weekly_stats(years)
    assert stats["mean_mmweek"].shape == (climatology.WEEKS, 3)
    assert np.allclose(stats["mean_mmweek"], 7.0) and np.allclose(stats["p90_mmweek"], 7.0)
    assert (stats["cases"][0] == 20).all()


def test_the_normal_note_checks_the_archive(env, fast_maps, tmp_path, monkeypatch):
    """The note weighs the archive: when the forecast ran too wet in most recent verified
    weeks, it says an above-normal signal may be overstated, with those numbers."""
    from chatbot import normal_note

    path = write(tmp_path / "clim.npz", env.grid.domain_cells.size)
    monkeypatch.setenv("WEEK2_CLIMATOLOGY_PATH", str(path))
    record = run(env)
    detail = env.client.get(f"/forecasts/{record['forecast_id']}").json()
    history = {
        "weeks": [{"issued_layer": "hybrid", "hybrid_bias_mm": b} for b in (3.0, 2.0, -1.0, 4.0)]
    }
    f = normal_note.facts(detail, history)
    assert f is not None and f["recent_weeks_verified"] == 4 and f["recent_weeks_too_wet"] == 3
    assert f["recent_mean_bias_mm"] == 2.0
    normal_note._cache.clear()
    text = normal_note.explain(detail, model=None, history=history)
    assert text is not None and "too wet in 3 of the last 4 verified weeks" in text["text"]
    assert normal_note.facts(detail, None) is not None  # no archive: the note still stands
