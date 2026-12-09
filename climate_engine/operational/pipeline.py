"""Operational Week-2 forecast run: provider -> Atmos37 features -> MBC + CatBoost residual.

The run returns the four fields on the authoritative 800 x 700 grid (NaN outside the
205,999-cell domain), country summaries from the authoritative country_id, and the full
provenance of every input. Verification is added only when an observed Week-2 total for the
same valid window is supplied; nothing here fits or tunes a model.
"""

import os
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import xarray as xr

from climate_engine import ncio
from climate_engine.core import ROOT, checksum
from climate_engine.forecasts import ForecastProvider
from climate_engine.models.residual import InferenceResult, ResidualMBCModel
from climate_engine.operational import climatology
from climate_engine.operational.grid import DomainGrid, country_selections, load_grid
from climate_engine.operational.settings import (
    repo_path,
    required,
    touches_protected_test,
    valid_window,
)
from climate_engine.preprocessing.hybrid7_pc17 import InputContractError
from climate_engine.provenance import code_version, configuration_checksum
from climate_engine.verification import (
    continuous_metrics,
    probabilistic,
    season_of,
    sufficient_statistics,
)

FIELDS = {
    "raw": "Raw ECMWF ensemble-mean Week-2 rainfall",
    "mbc": "MBC-corrected Week-2 rainfall",
    "residual": "Predicted residual (CHIRPS - MBC)",
    "hybrid": "Hybrid Week-2 rainfall: max(MBC + residual, 0)",
}


RAINFALL_LAYERS = ("raw", "mbc", "hybrid")
OPEN_DATA_LABEL = "ECMWF ENS (Open Data)"


def present(dataset: xr.Dataset, names=RAINFALL_LAYERS) -> list[str]:
    """The layers a forecast holds, in the given order (old packages hold all four)."""
    return [name for name in names if name in dataset.data_vars]


def primary_layer(provenance: dict[str, Any]) -> str:
    """The layer a forecast is issued from: the hybrid when it was produced, else MBC."""
    return str(provenance.get("primary_layer", "hybrid"))


def is_synthetic(provenance: dict[str, Any]) -> bool:
    return bool(
        provenance.get("synthetic", provenance.get("input_label") == "synthetic test fixture")
    )


def hybrid_blocker(model: ResidualMBCModel, cfg: dict) -> str | None:
    """Why the model's AI/ML (hybrid) layer cannot be produced yet, or None when it can."""
    if not model.needs_pressure():
        return None
    if model.pressure_steps(cfg) is None:
        # Shown to forecasters ("Waiting for ..."): the setting is
        # ecmwf.pressure.week2_steps_hours in config/operational.yaml.
        return (
            "the forecast hours at which the AI/ML model's training read the upper-air "
            "(pressure-level) fields"
        )
    return None


REALTIME_REVIEW = (
    "a reviewer to confirm that this real-time ECMWF input is compatible with the frozen "
    "model (the model was trained and tested on reforecasts; required for runs from 2025)"
)


def grid_from_config(cfg: dict) -> DomainGrid:
    path = os.getenv("ICPAC_MASK_PATH") or repo_path(required(cfg, "grid.mask_path"))
    return load_grid(path, cfg["grid"])


@dataclass
class ForecastRun:
    forecast_id: str
    dataset: xr.Dataset
    provenance: dict[str, Any]
    countries: list[dict[str, Any]]
    verification: dict[str, Any] | None = None
    notes: list[str] = field(default_factory=list)

    def summary(self) -> dict[str, Any]:
        """JSON-ready description without the gridded arrays."""
        return {
            "forecast_id": self.forecast_id,
            "provenance": self.provenance,
            "countries": self.countries,
            "verification": self.verification,
            "notes": self.notes,
        }


def member_probabilities(
    rainfall: xr.Dataset, grid: DomainGrid, cfg: dict, model: Any, result: InferenceResult
) -> tuple[dict[str, np.ndarray], int]:
    """How many members exceed each probability threshold, per layer, (thresholds, cells).

    The raw members are moved onto the forecast's own ensemble mean (their spread is kept),
    MBC's monthly ratio is applied to each member as to the mean, and the AI/ML layer's
    correction of the mean (MBC + AI/ML minus MBC) is added to each MBC member."""
    from climate_engine.operational.ecmwf import member_totals

    members = member_totals(rainfall, grid, cfg).astype(np.float64)
    raw = np.asarray(result.raw, dtype=np.float64)
    members = np.maximum(members - members.mean(axis=0) + raw, 0.0)
    layers = {"raw": members}
    ratios = getattr(model, "mbc", None)
    if ratios is not None and result.mbc is not None:
        month = int(result.metadata["mbc_month"])
        mbc = np.stack([ratios.apply(member, month) for member in members])
        layers["mbc"] = mbc
        if result.hybrid is not None:
            shift = np.asarray(result.hybrid, dtype=np.float64) - np.asarray(result.mbc)
            layers["hybrid"] = np.maximum(mbc + shift, 0.0)
    counts = {name: probabilistic.exceedance_counts(values) for name, values in layers.items()}
    return counts, len(members)


def add_probabilities(
    dataset: xr.Dataset, counts: dict[str, np.ndarray], members: int, grid: DomainGrid
) -> xr.Dataset:
    """The members above each threshold, per layer, as int8 grids (-1 outside the domain)."""
    dims = ("threshold_mm", "latitude", "longitude")
    for layer, values in counts.items():
        grids = np.stack([grid.to_grid(row) for row in values])
        dataset[probabilistic.VARIABLE.format(layer=layer)] = (
            dims,
            np.where(np.isfinite(grids), grids, -1).astype(np.int8),
            {
                "long_name": f"{layer} members above each Week-2 threshold",
                "units": "members",
                "members": int(members),
            },
        )
    dataset = dataset.assign_coords(
        threshold_mm=np.asarray(probabilistic.THRESHOLDS_MM, dtype=np.float32)
    )
    dataset.attrs["probability_members"] = int(members)
    return dataset


def probability_tables(run: "ForecastRun", observed_cells: np.ndarray, grid: DomainGrid):
    """The week's contingency tables of each layer and threshold, when the package holds
    the member counts (forecasts made since they were added)."""
    dataset = run.dataset
    members = int(dataset.attrs.get("probability_members") or 0)
    names = {
        layer: probabilistic.VARIABLE.format(layer=layer)
        for layer in RAINFALL_LAYERS
        if probabilistic.VARIABLE.format(layer=layer) in dataset.data_vars
    }
    if not members or not names:
        return None
    thresholds = [float(t) for t in dataset["threshold_mm"].values]
    counts = {
        layer: np.stack([grid.to_cells(row) for row in dataset[name].values])
        for layer, name in names.items()
    }
    return probabilistic.tables(counts, members, observed_cells, thresholds)


def build_dataset(result: InferenceResult, grid: DomainGrid) -> xr.Dataset:
    dims = ("latitude", "longitude")
    fields = result.to_grid(grid)
    labels = dict(FIELDS)
    if result.metadata.get("hybrid_definition"):
        labels["hybrid"] = str(result.metadata["hybrid_definition"])
    data = {
        name: (dims, fields[name].astype(np.float32), {"units": "mm", "long_name": label})
        for name, label in labels.items()
        if name in fields
    }
    data["domain_mask"] = (dims, grid.mask.astype(np.int8), {"long_name": "ICPAC-11 domain"})
    return xr.Dataset(data, coords={"latitude": grid.latitude, "longitude": grid.longitude})


def country_summary(
    dataset: xr.Dataset,
    grid: DomainGrid,
    clim: climatology.Climatology | None = None,
    month: int | None = None,
    layer: str | None = None,
) -> list[dict[str, Any]]:
    """Per-country statistics over the authoritative country_id (cos-latitude weighted mean).

    With the Week-2 climatology, each country's forecast (``layer``) is also compared with
    normal for its ``month`` (the climatology's row: the valid week of the year, or the
    initialisation month): its anomaly and its tercile category shares.
    Without it both are reported as unavailable, never synthesised.
    """
    weights = np.cos(np.deg2rad(grid.cell_latitude))
    compared = clim is not None and month is not None and layer in dataset.data_vars
    values_all = grid.to_cells(dataset[layer].values) if compared else None
    rows = []
    for name, selected in country_selections(grid).items():
        if not selected.any():
            continue
        row: dict[str, Any] = {"country": name, "cell_count": int(selected.sum())}
        for variable in present(dataset):
            values = grid.to_cells(dataset[variable].values)[selected].astype(np.float64)
            row[variable] = {
                "mean_mm": round(float(np.average(values, weights=weights[selected])), 3),
                "median_mm": round(float(np.median(values)), 3),
                "min_mm": round(float(values.min()), 3),
                "max_mm": round(float(values.max()), 3),
            }
        if compared:
            assert clim is not None and month is not None and values_all is not None
            row["anomaly"], row["category"] = climatology.compare(
                values_all[selected], _month_view(clim, month, selected), month,
                weights[selected], str(layer),
            )  # fmt: skip
        else:
            row["anomaly"] = {"status": "unavailable", "reason": "no climatology artifact"}
            row["category"] = {"status": "unavailable", "reason": "no tercile thresholds"}
        rows.append(row)
    return rows


def _month_view(
    clim: climatology.Climatology, month: int, selected: np.ndarray
) -> climatology.Climatology:
    """The climatology restricted to some cells (every month kept, so months still index)."""
    from dataclasses import replace

    return replace(
        clim,
        mean=clim.mean[:, selected],
        median=clim.median[:, selected],
        lower=clim.lower[:, selected],
        upper=clim.upper[:, selected],
        p90=None if clim.p90 is None else clim.p90[:, selected],
    )


def compare_with_normal(
    dataset: xr.Dataset, grid: DomainGrid, clim: climatology.Climatology, month: int, layer: str
) -> dict[str, Any]:
    """Adds the normal for the forecast's week (``month`` is the climatology's row) and the
    forecast's tercile category to ``dataset`` and returns the whole domain's comparison
    (recorded in the provenance)."""
    dims = ("latitude", "longitude")
    values = grid.to_cells(dataset[layer].values).astype(np.float64)
    weights = np.cos(np.deg2rad(grid.cell_latitude))
    anomaly, category = climatology.compare(values, clim, month, weights, layer)
    cats = clim.categories(values, month).astype(np.float32)
    cats[cats == climatology.UNDEFINED] = np.nan
    dataset["climatology_mean"] = (
        dims,
        grid.to_grid(clim.normal(month)).astype(np.float32),
        {"units": "mm", "long_name": f"Normal rainfall for the week (CHIRPS mean, {clim.period})"},
    )
    dataset["tercile_category"] = (
        dims,
        grid.to_grid(cats).astype(np.float32),
        {
            "long_name": f"Forecast category of the {layer} layer against {clim.period}",
            "flag_values": "0 1 2",
            "flag_meanings": "below_normal near_normal above_normal",
            "comment": "missing where no category can be given (dry season) or outside the domain",
        },
    )
    when = {"week": month} if clim.basis == climatology.WEEK_BASIS else {"month": month}
    return {**clim.describe(), **when, "layer": layer,
            "domain": {"anomaly": anomaly, "category": category}}  # fmt: skip


def run_forecast(
    provider: ForecastProvider,
    cycle: str,
    model: ResidualMBCModel,
    grid: DomainGrid,
    cfg: dict,
    model_record: dict[str, Any] | None = None,
    overrides: dict[str, Any] | None = None,
    realtime_review: dict[str, Any] | None = None,
) -> ForecastRun:
    """One forecast; ``overrides`` records any configuration a caller replaced (provenance);
    ``realtime_review`` is a reviewer's recorded confirmation that this real-time input
    source is compatible with the model, for models that require one."""
    initialization = date.fromisoformat(cycle)
    rainfall = provider.load(cycle)
    status, blocker = "available", None
    if not model.produces_hybrid:
        status = "not_produced"
        blocker = "The model's policy issues MBC alone (the fallback); no AI/ML correction"
    elif (blocker := hybrid_blocker(model, cfg)) is not None:
        status = "in_progress"
    needs = model.needs_pressure() and model.produces_hybrid
    pressure = provider.load_pressure(cycle) if blocker is None and needs else None
    if blocker is None and needs and pressure is None:
        status, blocker = (
            "in_progress",
            "the upper-air (pressure-level) ECMWF fields of the "
            f"{initialization.day} {initialization:%B %Y} run",
        )
    result: InferenceResult | None = None
    checks: list[dict[str, str]] = []
    gated = model.realtime_gated(initialization)
    if blocker is None:
        try:
            features = model.build_features(rainfall, initialization, grid, cfg, pressure)
        except InputContractError as exc:
            checks = exc.checks
            status, blocker = "blocked", f"an input failed the frozen model's checks: {exc}"
        else:
            checks = features.checks
            if gated and not realtime_review:
                status, blocker = "in_progress", REALTIME_REVIEW
            else:
                result = model.run(features)
    if result is None:
        # Rainfall alone gives the raw ensemble mean and the MBC forecast; the residual
        # (AI/ML) layer is left out, never approximated.
        rain = model.build_rainfall(rainfall, initialization, grid, cfg)
        result = InferenceResult(
            raw=rain.columns["X_mean"],
            mbc=rain.columns["MBC_forecast"],
            residual=None,
            hybrid=None,
            metadata={
                "algorithm": "monthly ratio",
                "family": "MBC",
                "baseline": "raw ECMWF",
                "trees": None,
                "members": rain.members,
                "mbc_month": rain.mbc_month,
                "doy_date": rain.doy_date.isoformat(),
                "notes": rain.notes,
            },
        )
        checks = checks or rain.checks
    dataset = build_dataset(result, grid)
    probability_note = None
    try:
        counts, members = member_probabilities(rainfall, grid, cfg, model, result)
        dataset = add_probabilities(dataset, counts, members, grid)
    except Exception as exc:  # the probabilities are an addition; the forecast stands
        probability_note = f"The member probabilities could not be computed: {exc}"
    start, end = valid_window(cfg, initialization)
    record = model_record or {}
    forecast_id = f"w2-{cycle}-{uuid.uuid4().hex[:8]}"
    source = provider.metadata()
    synthetic = "fixture" in rainfall.attrs or "fixture" in (pressure.attrs if pressure else {})
    open_data = "Open Data" in str(rainfall.attrs.get("source", ""))
    products: dict[str, dict[str, Any]] = {
        "raw": {"status": "available"},
        "mbc": {"status": "available"},
        "hybrid": {"status": "available"}
        if blocker is None
        else {"status": status, "reason": blocker},
    }
    model_metadata: dict[str, Any] = {
        k: result.metadata[k] for k in ("algorithm", "family", "baseline", "trees")
    }
    model_metadata.update(
        {
            k: record[k]
            for k in ("training_period", "validation_period", "test_period")
            if k in record
        }
    )
    provenance = {
        "forecast_id": forecast_id,
        "model_id": record.get("model_id"),
        "model_name": record.get("model_name"),
        "model_version": record.get("version"),
        "model_status": record.get("status"),
        "model_checksum": record.get("checksum"),
        "mbc_artifact_checksum": record.get("artifact_checksums", {}).get("mbc"),
        "feature_schema": record.get("feature_schema", model.family),
        "feature_schema_checksum": record.get("artifact_checksums", {}).get("feature_names")
        or record.get("artifact_checksums", {}).get("feature_schema"),
        "artifact_checksums": dict(record.get("artifact_checksums", {})),
        "forecast_initialization": cycle,
        "forecast_valid_start": start.isoformat(),
        "forecast_valid_end": end.isoformat(),
        "lead": "Week-2 (Days 8-14): forecast hours 168-336",
        "generation_time": datetime.now(timezone.utc).isoformat(),
        "grid_definition": grid.definition(),
        "domain_definition": {
            "name": "ICPAC-11 authoritative evaluation domain",
            "cells": int(grid.domain_cells.size),
            "mask_sha256": grid.checksum,
        },
        "input_source": source,
        "input_label": "synthetic test fixture"
        if synthetic
        else (OPEN_DATA_LABEL if open_data else "ECMWF S2S files"),
        "synthetic": synthetic,
        "layers": result.layers,
        "primary_layer": "hybrid" if result.hybrid is not None else "mbc",
        "products": products,
        "input_attributes": {
            key: str(value)
            for key, value in rainfall.attrs.items()
            if key in {"source", "mirror", "grib_sha256", "licence"}
        },
        "software_version": {"package": "0.1.0", "git_commit": code_version()},
        "pipeline_version": cfg["version"],
        "config_checksum": configuration_checksum(),
        # The scientific settings actually used, overrides included.
        "operational_config_checksum": checksum(cfg),
        "configuration_overrides": overrides or {},
        "pressure_steps_hours": model.pressure_steps(cfg) if pressure is not None else None,
        # Every input check the model's builder ran, passed or failed, in order.
        "input_checks": checks,
        "hybrid_policy": {
            "policy": model.info["policy"],
            "definition": model.info["policy_definition"],
            "scientific_preselected_policy": model.info.get("scientific_preselected_policy"),
        }
        if "policy" in model.info
        else None,
        "realtime_gate": {
            "required": gated,
            "review": realtime_review,
        },
        "ensemble_members": result.metadata["members"],
        "mbc_month": result.metadata["mbc_month"],
        "doy_date": result.metadata["doy_date"],
        "protected_test_period": touches_protected_test(cfg, start, end),
        "model": model_metadata,
    }
    dataset.attrs.update(
        forecast_id=forecast_id,
        initialization=cycle,
        valid_start=start.isoformat(),
        valid_end=end.isoformat(),
        model_id=str(record.get("model_id")),
        input_label=provenance["input_label"],
    )
    notes = list(result.metadata["notes"])
    if probability_note:
        notes.append(probability_note)
    if status == "in_progress":
        notes.append(f"The MBC + AI/ML forecast is in progress: it is waiting for {blocker}")
    elif status == "blocked":
        notes.append(f"The MBC + AI/ML forecast was not produced: {blocker}")
    elif status == "not_produced":
        notes.append(str(blocker))
    if gated and realtime_review and result.hybrid is not None:
        notes.append(
            "Real-time ECMWF input: every automated input check passed and a reviewer "
            "confirmed compatibility; the 2022–2024 test scores describe reforecasts, not "
            "this real-time skill"
        )
    if open_data:
        notes.append(
            "ECMWF Open Data rainfall (0.25°) is averaged to the 1.5° grid the model was "
            "trained on, then interpolated to the 0.05° ICPAC grid (an operational choice)"
        )
    if synthetic:
        notes.append("Input is a synthetic test fixture: not a forecast of real weather")
    try:
        clim = climatology.for_grid(grid, cfg)
    except (OSError, ValueError) as exc:  # a wrong or damaged file: the forecast still runs
        clim = None
        notes.append(f"Not compared with normal: the climatology could not be used ({exc})")
    layer = str(provenance.get("primary_layer") or ("hybrid" if "hybrid" in dataset else "mbc"))
    if clim is not None and layer in dataset.data_vars:
        # The normal for the forecast's own valid week (standard normal), or, with the
        # earlier artifact, for its initialisation month.
        slot = clim.slot_for(initialization, start.date())
        if clim.basis == climatology.MONTH_BASIS:
            slot = int(result.metadata["mbc_month"])
        provenance["climatology"] = compare_with_normal(dataset, grid, clim, slot, layer)
        rows = country_summary(dataset, grid, clim, slot, layer)
    else:
        provenance["climatology"] = None
        rows = country_summary(dataset, grid)
    return ForecastRun(forecast_id, dataset, provenance, rows, None, notes)


def load_observed(path: Path, grid: DomainGrid, start: datetime, end: datetime) -> np.ndarray:
    """Observed Week-2 total (mm) on the model grid for exactly the run's valid window."""
    with ncio.open_dataset(path) as ds:
        if "precipitation_week2" not in ds:
            raise ValueError("Observation file lacks precipitation_week2")
        field = ds["precipitation_week2"].load()
        if str(field.attrs.get("units", "")).strip() != "mm":
            raise ValueError("precipitation_week2 must be in mm")
        window = (ds.attrs.get("valid_start"), ds.attrs.get("valid_end"))
        coords = (ds["latitude"].values, ds["longitude"].values)
    if window != (start.isoformat(), end.isoformat()):
        raise ValueError(f"Observation window {window} differs from the forecast window")
    if not (np.allclose(coords[0], grid.latitude) and np.allclose(coords[1], grid.longitude)):
        raise ValueError("Observations are not on the authoritative model grid")
    if field.dims != ("latitude", "longitude"):
        raise ValueError("Observations must have latitude, longitude dimensions in that order")
    values = grid.to_cells(np.asarray(field.values, dtype=np.float64))
    if np.isinf(values).any() or (values < 0).any():
        raise ValueError(
            "Observed rainfall must be nonnegative finite mm, or NaN for missing cells"
        )
    if not np.isfinite(values).any():
        raise ValueError("Observations contain no valid rainfall cells in the forecast domain")
    return values


def check_domain(run: ForecastRun, grid: DomainGrid) -> None:
    """A forecast is verified only on the domain it was produced on."""
    recorded = run.provenance["domain_definition"]["mask_sha256"]
    if recorded != grid.checksum:
        raise ValueError(
            f"Forecast {run.forecast_id} was produced on domain mask {recorded[:12]}, but the "
            f"platform's mask is now {grid.checksum[:12]}; verify it with its own domain"
        )


def verify(
    run: ForecastRun,
    observed_cells: np.ndarray,
    grid: DomainGrid,
    cfg: dict,
    observation: dict[str, Any] | None = None,
) -> dict:
    """MAE, RMSE, bias and spatial correlation of each rainfall layer (raw, MBC and, when
    produced, hybrid) against observations.

    Domain results carry sufficient statistics so that cases can be pooled exactly (for
    seasonal metrics) without keeping the observed fields.
    """
    check_domain(run, grid)
    forecasts = {name: grid.to_cells(run.dataset[name].values) for name in present(run.dataset)}
    domain = {
        name: {
            **continuous_metrics(values, observed_cells),
            "statistics": sufficient_statistics(values, observed_cells),
        }
        for name, values in forecasts.items()
    }
    countries = {}
    for country, selected in country_selections(grid).items():
        if selected.any():
            countries[country] = {
                name: continuous_metrics(values[selected], observed_cells[selected])
                for name, values in forecasts.items()
            }
    protected = run.provenance["protected_test_period"]
    valid_start = datetime.fromisoformat(run.provenance["forecast_valid_start"]).date()
    extra = {}
    if (tables := probability_tables(run, observed_cells, grid)) is not None:
        extra["probabilistic"] = tables
    return {
        **extra,
        "status": "available",
        "observation": observation or {},
        "season": season_of(valid_start),
        "protected_test_period": protected,
        "domain": domain,
        "countries": countries,
        "scope": "spatial metrics over one Week-2 case on the authoritative domain",
        "use": (
            "display only: independent 2022-2024 test period, never used for model selection"
            if protected
            else "monitoring"
        ),
    }


def default_run_root() -> Path:
    return Path(os.getenv("RUN_ROOT", str(ROOT / "data" / "runs")))
