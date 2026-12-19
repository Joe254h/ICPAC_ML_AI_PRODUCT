"""Operational Week-2 forecast runs: execution, product packages, countries, verification.

A run uses the operational model in use (production, else the newest candidate) unless
another registered operational model is named. Its ECMWF ensemble rainfall is downloaded
from ECMWF Open Data (``source="ecmwf_opendata"``, the default) or read from files placed in
FORECAST_INPUT_ROOT by the documented naming convention (``source="ecmwf_files"``), never
from request paths. It writes the product package under RUN_ROOT/forecasts/<forecast_id>
and records a summary in the database. Packages produced on the HPC
(scripts/run_operational.py) are registered with ``import_package``.

The MBC + AI/ML (hybrid) layer is produced only when every input of the model is
available; otherwise the run holds raw ECMWF and MBC and records why the hybrid is still
in progress.
"""

import hashlib
import io
import json
import os
import re
import threading
import time
from collections.abc import Callable
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import xarray as xr

from backend.app.db import now
from backend.app.schemas import ForecastRunRequest, PackageImportRequest, VerificationRequest
from backend.app.services import operational, retrospective
from backend.app.services.registry import ModelRegistry, status_at
from climate_engine import ncio
from climate_engine.cartography import icpac_maps as maps
from climate_engine.cartography import weekly_maps
from climate_engine.core import ROOT, checksum
from climate_engine.forecasts import ECMWFS2SForecastProvider
from climate_engine.inputs import chirps, daily_references, ecmwf_opendata
from climate_engine.operational.ecmwf import PRESSURE_INPUTS
from climate_engine.operational.pipeline import (
    OPEN_DATA_LABEL,
    RAINFALL_LAYERS,
    ForecastRun,
    check_domain,
    default_run_root,
    is_synthetic,
    load_observed,
    primary_layer,
    run_forecast,
    verify,
)
from climate_engine.operational.settings import settings
from climate_engine.products import package as packages
from climate_engine.products import weekly_bulletin as weekly
from climate_engine.products.bulletin import BulletinInputs, WordTemplateGenerator
from climate_engine.products.store import package_store
from climate_engine.provenance import file_checksum, permitted_file
from climate_engine.verification import (
    CELL_METRICS,
    CellStatistics,
    critical_correlation,
    pooled_metrics,
    season_of,
)

KIND = "forecast_run"
INPUT_KIND = "ecmwf_input"
UPPER_AIR_KIND = "ecmwf_upper_air"
CHIRPS_KIND = "chirps_week2"
#: A verified forecast scored against a further reference (ARC 2.0, RFE 2.0, GPM IMERG).
REFERENCE_KIND = "reference_comparison"
#: The observed rainfall a verified week can be mapped from: CHIRPS, the reference of
#: record, then the further references.
OBSERVED = {"chirps": "CHIRPS", **daily_references.NAMES}
#: How long one pass may spend starting further comparisons: they never hold up the
#: forecast or its CHIRPS verification, and the rest continue in the next pass.
REFERENCE_BUDGET_SECONDS = 600
MEDIA_TYPES = {
    ".json": "application/json",
    ".csv": "text/csv",
    ".nc": "application/x-netcdf",
    ".png": "image/png",
}
RUN_LOCK = threading.Lock()  # one forecast at a time: runs need about 1 GB of memory


class RunInProgress(RuntimeError):
    """Another forecast run holds the worker."""


class Unavailable(LookupError):
    """A product that cannot exist yet, with the reason (served as 404)."""


VARIANTS = ("raw", "mbc", "hybrid")
# metric -> (ICPAC map style, title); skill is the relative RMSE improvement over raw.
VERIFICATION_MAPS = {
    "bias": ("bias", "Week-2 Rainfall Bias"),
    "mae": ("mae", "Week-2 Rainfall MAE"),
    "rmse": ("rmse", "Week-2 Rainfall RMSE"),
    "correlation": ("correlation", "Temporal Correlation"),
    "skill": ("improvement", "RMSE Improvement Relative to Raw ECMWF"),
}
MAP_MIN_CASES = {**CELL_METRICS, "skill": CELL_METRICS["rmse"]}
OBSERVATION = packages.OBSERVATION_FILE
_MAP_CACHE: dict[tuple, bytes] = {}


def input_root() -> Path:
    return Path(os.getenv("FORECAST_INPUT_ROOT", str(ROOT / "data" / "forecasts"))).resolve()


def package_root() -> Path:
    return default_run_root() / "forecasts"


REALTIME_CONFIRMATION = (
    "It needs a weekly run with this model, then a reviewer's one-time confirmation on that "
    "forecast's page that the real-time ECMWF input matches the reforecasts the model was "
    "trained on. Until then, forecasts are issued from MBC."
)


def hybrid_status(model: dict[str, Any] | None = None) -> dict[str, Any]:
    """Whether new runs of the model in use (``model``, its registry record) can produce
    the MBC + AI/ML (hybrid) layer, and why not. A frozen bundle states its own upper-air
    forecast hours; other models need the configured ones."""
    if model is not None and model.get("policy") == "mbc_only":
        return {
            "status": "not_produced",
            "reason": "The model in use issues MBC alone (its fallback policy), without an "
            "AI/ML correction.",
        }
    own_steps = bool((model or {}).get("pressure_steps_hours"))
    if not own_steps and settings()["ecmwf"]["pressure"].get("week2_steps_hours") is None:
        return {
            "status": "in_progress",
            "reason": "The AI/ML model needs two inputs that have not been supplied yet: the "
            "forecast hours at which its training read the upper-air (pressure-level) fields, "
            "and those fields from the ECMWF ensemble. Until then, forecasts are issued from "
            "MBC.",
        }
    gated = bool(((model or {}).get("model_info") or {}).get("realtime_gate_from"))
    if gated and "ecmwf_opendata" not in ((model or {}).get("realtime_reviews") or {}):
        return {"status": "in_progress", "reason": REALTIME_CONFIRMATION}
    return {"status": "available", "reason": None}


def _moment(value: str) -> datetime:
    """A stored instant; one stored without a zone is UTC."""
    moment = datetime.fromisoformat(value)
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def _begun(record: dict[str, Any], now: datetime) -> bool:
    return _moment(record["valid_start"]) <= now


def _newest_weekly(
    listed: list[dict[str, Any]], now: datetime | None = None
) -> dict[str, Any] | None:
    """The forecast the website shows, in a newest-first listing: the weekly forecast of
    record for the week we are in, else the newest weekly one, else the newest."""
    now = now or datetime.now(timezone.utc)
    held = [r for r in listed if r["of_record"]]
    weekly = [r for r in held if r["weekly"]]
    current = next((r for r in weekly if _begun(r, now) and now < _moment(r["valid_end"])), None)
    return current or next(iter(weekly), held[0] if held else None)


def _note(text: str) -> str:
    """Why a week is not verified yet, for the archive (no links or internals)."""
    text = " ".join(re.sub(r"https?://\S+", "", text).split()).strip(" :;")
    return text[:200] or "the verification could not finish"


def current_record(platform) -> dict[str, Any] | None:
    """The registry record of the model forecasts use, if any is registered."""
    from backend.app.services.registry import ModelRegistry

    try:
        return ModelRegistry(platform).current()["model"]
    except KeyError:
        return None


def capabilities(model: dict[str, Any] | None = None) -> dict[str, Any]:
    """What this deployment can do, for the interface (no secrets, no paths)."""
    try:
        countries = list(operational.authoritative_grid().country_names)
    except (OSError, ValueError):
        countries = []
    return {
        "pressure_steps_configured": settings()["ecmwf"]["pressure"].get("week2_steps_hours")
        is not None,
        "hybrid": hybrid_status(model),
        "input_sources": ["ecmwf_opendata", "ecmwf_files"],
        "map_layers": list(packages.MAP_LAYERS),
        "verification_maps": {name: title for name, (_, title) in VERIFICATION_MAPS.items()},
        "countries": countries,
        "protected_test_period": "-".join(map(str, settings()["periods"]["protected_test"])),
    }


def input_files(initialization: date) -> tuple[Path, Path | None]:
    """ecmwf_s2s_tp_<date>.nc (or .zarr) and the optional ecmwf_s2s_pl_<date> file."""
    tag = initialization.isoformat()

    def find(kind: str) -> Path | None:
        for suffix in (".nc", ".zarr"):
            path = input_root() / f"ecmwf_s2s_{kind}_{tag}{suffix}"
            if path.exists():
                return path
        # A file fetched earlier on another replica: object storage keeps a copy.
        store = package_store()
        name = f"ecmwf_s2s_{kind}_{tag}.nc"
        if store is not None and (data := store.get(f"inputs/ecmwf/{name}")) is not None:
            input_root().mkdir(parents=True, exist_ok=True)
            (input_root() / name).write_bytes(data)
            return input_root() / name
        return None

    rainfall = find("tp")
    if rainfall is None:
        raise FileNotFoundError(
            f"No ECMWF S2S rainfall input for {tag}: expected ecmwf_s2s_tp_{tag}.nc in "
            "FORECAST_INPUT_ROOT (format: docs/forecast_input_format.md)"
        )
    return rainfall, find("pl")


def _week(start: date) -> str:
    """A Week-2 window in words, such as 13 to 19 October 2026."""
    end = chirps.window_days(start)[-1]
    first = f"{start.day} {start:%B}" if start.month != end.month else str(start.day)
    return f"{first} to {end.day} {end:%B %Y}"


class ForecastService:
    def __init__(self, platform):
        self.platform = platform
        self.repo = platform.repo

    # ------------------------------------------------------------------ runs

    def model_record(self, model_id: str | None) -> dict[str, Any]:
        record = (
            ModelRegistry(self.platform).current()["model"]
            if model_id is None
            else self.repo.get("model", model_id)
        )
        if not operational.is_operational(record):
            raise ValueError(f"{record['model_id']} is a demonstration model on the synthetic grid")
        if record["status"] not in {"production", "candidate", "experimental"}:
            raise ValueError(f"{record['model_id']} is {record['status']} and cannot forecast")
        if os.getenv("RELEASE_MODE", "evaluation") == "production":
            if record["status"] != "production":
                raise ValueError("Production releases can only run the production model")
            ModelRegistry(self.platform)._check_production_gate(record)
        return record

    # ------------------------------------------------------------------ ECMWF input

    def fetch_ecmwf(self, initialization: date | None, actor: str) -> dict[str, Any]:
        """Download the Week-2 ensemble rainfall of one 00 UTC run (the newest published
        by default) from ECMWF Open Data into FORECAST_INPUT_ROOT."""
        initialization = initialization or ecmwf_opendata.latest_initialization()
        target = input_root() / ecmwf_opendata.file_name(initialization)
        source_settings = ecmwf_opendata.settings()
        contract = checksum(
            {
                "request": ecmwf_opendata.request(initialization),
                "source": {key: source_settings[key] for key in ("model", "resolution", "area")},
            }
        )
        try:
            cached = self.repo.get(INPUT_KIND, f"ecmwf-{initialization.isoformat()}")
        except KeyError:
            cached = None
        if (
            cached
            and cached.get("input_contract") == contract
            and target.is_file()
            and cached.get("data_sha256") == file_checksum(target)
        ):
            return cached
        result = ecmwf_opendata.fetch(initialization, input_root())
        store = package_store()
        if store is not None:
            store.put(f"inputs/ecmwf/{result.path.name}", result.path.read_bytes())
        record = {
            **result.record(),
            "source": "ecmwf_opendata",
            "fetched_at": now(),
            "fetched_by": actor,
            "bytes": result.path.stat().st_size,
            "data_sha256": file_checksum(result.path),
            "input_contract": contract,
        }
        saved = self.repo.save(INPUT_KIND, record, f"ecmwf-{initialization.isoformat()}")
        self.repo.audit("ecmwf_fetched", actor, saved["id"], {"mirror": result.mirror})
        return saved

    def ecmwf_inputs(self) -> list[dict[str, Any]]:
        return sorted(self.repo.list(INPUT_KIND), key=lambda r: r["initialization"], reverse=True)

    def fetch_upper_air(
        self, initialization: date, actor: str, steps: list[int], progress=None
    ) -> dict[str, Any]:
        """Download, check and keep the upper-air predictors of one 00 UTC run: q, u, v,
        t and gh at the model's seven training leads, the same perturbed members, averaged
        to the 1.5 degree grid of the training forecasts."""
        target = input_root() / ecmwf_opendata.file_name(initialization, "pl")
        source_settings = ecmwf_opendata.settings()
        contract = checksum(
            {
                "steps": [int(h) for h in steps],
                "members": ecmwf_opendata.member_numbers(),
                "degrees": 1.5,
                "source": {key: source_settings[key] for key in ("model", "resolution", "area")},
            }
        )
        key = f"ecmwf-pl-{initialization.isoformat()}"
        try:
            cached = self.repo.get(UPPER_AIR_KIND, key)
        except KeyError:
            cached = None
        if (
            cached
            and cached.get("input_contract") == contract
            and target.is_file()
            and cached.get("data_sha256") == file_checksum(target)
        ):
            return cached
        result = ecmwf_opendata.fetch_pressure(initialization, input_root(), steps, 1.5, progress)
        store = package_store()
        if store is not None:
            store.put(f"inputs/ecmwf/{result.path.name}", result.path.read_bytes())
        record = {
            **result.record(),
            "source": "ecmwf_opendata",
            "fetched_at": now(),
            "fetched_by": actor,
            "bytes": result.path.stat().st_size,
            "data_sha256": file_checksum(result.path),
            "input_contract": contract,
            "variables": {name: list(levels) for name, levels in PRESSURE_INPUTS.items()},
        }
        saved = self.repo.save(UPPER_AIR_KIND, record, key)
        self.repo.audit("ecmwf_upper_air_fetched", actor, saved["id"], {"mirror": result.mirror})
        return saved

    def upper_air_inputs(self) -> list[dict[str, Any]]:
        return sorted(
            self.repo.list(UPPER_AIR_KIND), key=lambda r: r["initialization"], reverse=True
        )

    def run(
        self, body: ForecastRunRequest, upper_air: bool = False, progress=None
    ) -> dict[str, Any]:
        """One forecast run. ``upper_air`` (background operations only) also downloads the
        model's upper-air predictors from ECMWF Open Data when they are not held yet."""
        if not RUN_LOCK.acquire(blocking=False):
            raise RunInProgress("Another forecast run is in progress; retry when it finishes")
        try:
            initialization = body.initialization
            if body.source == "ecmwf_opendata":
                initialization = initialization or ecmwf_opendata.latest_initialization()
                try:
                    input_files(initialization)
                except FileNotFoundError:
                    self.fetch_ecmwf(initialization, body.actor)
            elif initialization is None:
                raise ValueError("Name the initialization date of the ECMWF files to use")
            record = self.model_record(body.model_id)
            model = operational.OperationalModel(record).load()
            grid = operational.authoritative_grid()
            cfg = settings()
            steps = model.pressure_steps(cfg)
            wanted = upper_air and body.source == "ecmwf_opendata" and model.produces_hybrid
            if (
                wanted
                and model.needs_pressure()
                and steps
                and input_files(initialization)[1] is None
            ):
                try:
                    self.fetch_upper_air(initialization, body.actor, list(steps), progress)
                except ecmwf_opendata.ECMWFDataUnavailable as exc:
                    # The run goes ahead with raw and MBC; the AI/ML layer waits for them.
                    self.repo.audit(
                        "ecmwf_upper_air_unavailable",
                        body.actor,
                        initialization.isoformat(),
                        {"error": str(exc)[:300]},
                    )
            rainfall, pressure = input_files(initialization)
            provider = ECMWFS2SForecastProvider(rainfall, pressure, cfg)
            review = (record.get("realtime_reviews") or {}).get(body.source)
            run = run_forecast(
                provider,
                initialization.isoformat(),
                model,
                grid,
                cfg,
                record,
                realtime_review=review,
            )
            directory = packages.write_package(run, package_root(), grid, record)
            self._publish(directory)
            return self._save(run, record, body.actor, "run")
        finally:
            RUN_LOCK.release()

    def import_package(self, body: PackageImportRequest) -> dict[str, Any]:
        """Register a package produced on the HPC by the same registered model."""
        try:
            self.repo.get(KIND, body.forecast_id)
        except KeyError:
            pass
        else:
            raise ValueError(f"Forecast {body.forecast_id} is already registered")
        # load_run checks the manifest checksums and that the directory, manifest,
        # provenance and NetCDF all name this forecast.
        run = packages.load_run(self.directory(body.forecast_id))
        p = run.provenance
        record = self.repo.get("model", str(p["model_id"]))
        if not operational.is_operational(record):
            raise ValueError("Packages must come from a registered operational model")
        # Every pinned artifact (model, metrics, MBC, feature names, matrix manifest and
        # domain) must be the registered one, and the domain the platform's own.
        if (
            p.get("artifact_checksums") != record["artifact_checksums"]
            or p["model_checksum"] != record["checksum"]
            or p["domain_definition"]["mask_sha256"] != record["artifact_checksums"]["domain"]
        ):
            raise ValueError(
                "The package was produced by artifacts that differ from the registered model"
            )
        check_domain(run, operational.authoritative_grid())
        # The status printed on the maps must be the one the registry held for the model
        # when the package was generated.
        held = status_at(record, str(p["generation_time"]))
        if p["model_status"] != held:
            raise ValueError(
                f"The package labels {p['model_id']} {p['model_status']}, but the registry had "
                f"it {held} when the package was generated; rerun scripts/run_operational.py "
                "with the right --model-status"
            )
        return self._save(run, record, body.actor, "import")

    def _save(
        self, run: ForecastRun, record: dict[str, Any], actor: str, origin: str
    ) -> dict[str, Any]:
        p = run.provenance
        summary = {
            "forecast_id": run.forecast_id,
            "status": "complete",
            "origin": origin,
            "initialization": p["forecast_initialization"],
            "valid_start": p["forecast_valid_start"],
            "valid_end": p["forecast_valid_end"],
            "lead": p["lead"],
            "generation_time": p["generation_time"],
            "model_id": p["model_id"],
            "model_version": p["model_version"],
            "model_status": p["model_status"],
            "method": packages.method_label(p),
            "baseline": p["model"].get("baseline"),
            "family": p["model"].get("family"),
            "algorithm": p["model"].get("algorithm"),
            "input_label": p["input_label"],
            "synthetic": is_synthetic(p),
            "primary_layer": primary_layer(p),
            "layers": p.get("layers", list(packages.MAP_LAYERS)),
            "products": p.get("products", {}),
            "input_source": "ecmwf_opendata"
            if p["input_label"] == OPEN_DATA_LABEL
            else ("synthetic" if is_synthetic(p) else "ecmwf_files"),
            "input_checks": p.get("input_checks") or [],
            "hybrid_policy": p.get("hybrid_policy"),
            "realtime_gate_required": bool((p.get("realtime_gate") or {}).get("required")),
            "realtime_reviewed": bool((p.get("realtime_gate") or {}).get("review")),
            "protected_test_period": p["protected_test_period"],
            "verification_status": (run.verification or packages.NO_VERIFICATION)["status"],
            "created_at": now(),
            "created_by": actor,
            "notes": run.notes,
        }
        saved = self.repo.save(KIND, summary, run.forecast_id)
        self.repo.audit(
            f"forecast_{origin}",
            actor,
            run.forecast_id,
            {"model_id": p["model_id"], "input": p["input_label"]},
        )
        return saved

    # ------------------------------------------------------------------ reading

    @staticmethod
    def _publish(directory: Path) -> None:
        """Copy a published or updated package to object storage, when one is configured."""
        store = package_store()
        if store is not None:
            store.upload(directory)

    def directory(self, forecast_id: str) -> Path:
        directory = package_root() / forecast_id
        if not directory.is_dir():
            store = package_store()
            if store is not None and store.fetch(forecast_id, package_root()):
                return directory
            raise FileNotFoundError(
                f"Package {forecast_id} is not in RUN_ROOT/forecasts; the storage may not be "
                "persistent or shared with the worker that produced it"
            )
        return directory

    def runs(self) -> list[dict[str, Any]]:
        """Forecasts from real ECMWF input, newest first. Runs on synthetic test input (the
        retired demonstration) and forecasts set aside when the archive was started again
        are kept in the database but never listed."""
        return sorted(
            (
                r
                for r in self.repo.list(KIND)
                if not r.get("synthetic") and not r.get("set_aside_at")
            ),
            key=lambda r: (r["initialization"], r["generation_time"]),
            reverse=True,
        )

    def set_aside(self, actor: str) -> int:
        """Take every forecast out of the archive, to start it again. Each stays in the
        database with its package, so a bulletin that cites one still opens, but it is no
        longer listed, verified, scored or offered as the latest. Returns how many."""
        held = self.runs()
        for record in held:
            self.repo.save(
                KIND,
                {**record, "set_aside_at": now(), "set_aside_by": actor},
                record["forecast_id"],
            )
        if held:
            self.repo.audit("forecasts_set_aside", actor, "archive", {"count": len(held)})
        return len(held)

    def listing(self) -> list[dict[str, Any]]:
        """Every forecast, newest first, each marked ``of_record`` if it is its ECMWF run's
        forecast of record: the newest one made by the model in use, else the newest. The
        others (a run forecast again by an earlier model, or before a confirmation) are
        earlier versions of the same week, kept for the record. ``weekly`` marks the weekly
        forecasts (Sunday runs) and ``latest`` the one the website shows (``latest_id``)."""
        now = datetime.now(timezone.utc)
        runs = self.runs()
        # A week that has not begun is held back while one that has begun is there: the
        # website shows this week's forecast (made from the Sunday run a week before).
        runs = [r for r in runs if _begun(r, now)] or runs
        model_id = (current_record(self.platform) or {}).get("model_id")
        chosen: dict[str, dict[str, Any]] = {}
        for record in runs:
            day = record["initialization"][:10]
            held = chosen.get(day)
            if held is None or (
                held.get("model_id") != model_id and record.get("model_id") == model_id
            ):
                chosen[day] = record
        of_record = {id(r) for r in chosen.values()}
        listed = [
            {
                **r,
                "of_record": id(r) in of_record,
                "weekly": ecmwf_opendata.is_weekly(date.fromisoformat(r["initialization"][:10])),
            }
            for r in runs
        ]
        newest = _newest_weekly(listed, now)
        # The further references each week was compared with (shown while CHIRPS is not).
        checked: dict[str, list[str]] = {}
        for comparison in self.repo.list(REFERENCE_KIND):
            if comparison.get("status") == "available":
                checked.setdefault(comparison["forecast_id"], []).append(comparison["source"])
        return [
            {
                **r,
                "latest": r is newest,
                "checked_against": [
                    daily_references.NAMES[source]
                    for source in daily_references.REFERENCES
                    if source in checked.get(r["forecast_id"], [])
                ],
            }
            for r in listed
        ]

    def upcoming(self) -> list[dict[str, Any]]:
        """The weekly forecasts made for a week that has not begun (held back from the
        listing), soonest first: what the website shows from that week's Sunday."""
        now = datetime.now(timezone.utc)
        runs = self.runs()
        if not any(_begun(r, now) for r in runs):
            return []
        weeks: dict[str, dict[str, Any]] = {}
        for record in runs:  # newest first: each week's newest forecast
            if not _begun(record, now) and ecmwf_opendata.is_weekly(
                date.fromisoformat(record["initialization"][:10])
            ):
                weeks.setdefault(record["valid_start"][:10], record)
        return [
            {
                key: record[key]
                for key in ("forecast_id", "initialization", "valid_start", "valid_end")
            }
            for record in sorted(weeks.values(), key=lambda r: r["valid_start"])
        ]

    def latest_id(self) -> str:
        """This week's forecast: the weekly forecast (of record) whose week we are in, else
        the newest weekly one. A forecast of another day's run is the latest only while no
        Sunday run has been forecast."""
        newest = _newest_weekly(self.listing())
        if newest is None:
            raise KeyError("no operational forecast run yet")
        return newest["forecast_id"]

    def latest(self) -> dict[str, Any]:
        return self.get(self.latest_id())

    def _path(self, forecast_id: str, name: str) -> Path:
        """A package file, served only while it matches the checksum in the manifest."""
        self.repo.get(KIND, forecast_id)
        directory = self.directory(forecast_id)
        manifest = packages.read_manifest(directory)
        if name == "manifest.json":
            if manifest.get("package_version") != packages.PACKAGE_VERSION:
                raise ValueError(f"Package {forecast_id} has an unknown manifest version")
            return directory / name
        expected = manifest.get("files", {}).get(name)
        path = packages.file_path(directory, name, manifest)
        if expected is None or not path.is_file() or file_checksum(path) != expected:
            raise ValueError(
                f"Package {forecast_id}: {name} does not match its manifest; the package "
                "was changed after publication"
            )
        return path

    def _read(self, forecast_id: str, name: str) -> Any:
        return json.loads(self._path(forecast_id, name).read_text(encoding="utf-8"))

    def get(self, forecast_id: str) -> dict[str, Any]:
        record = self.repo.get(KIND, forecast_id)
        directory = self.directory(forecast_id)
        problems = packages.check_package(directory)
        if problems:
            raise ValueError(f"Package {forecast_id} failed its integrity checks: {problems}")
        base = f"/forecasts/{forecast_id}"
        manifest = packages.read_manifest(directory)
        layers = packages.manifest_layers(manifest)
        provenance = self._read(forecast_id, "provenance.json")
        return {
            **record,
            "layers": layers,
            "primary_layer": primary_layer(provenance),
            "products": provenance.get("products", {}),
            "manifest": manifest,
            "provenance": provenance,
            "model": self._read(forecast_id, "model.json"),
            "countries": self._read(forecast_id, "countries.json"),
            "verification": self._read(forecast_id, "verification.json"),
            "interpretation": self._read(forecast_id, "interpretation_inputs.json"),
            "typical_error": retrospective.summary(
                record.get("model_id") or provenance.get("model_id"),
                provenance,
                int(str(record["initialization"])[5:7]),
            ),
            "map_style": weekly.MAP_STYLE,
            "bulletin_generator": WordTemplateGenerator().status(),
            "maps": {
                layer: f"{base}/map?layer={layer}"
                + (f"&style={weekly.MAP_STYLE}" if layer != "residual" else "")
                for layer in packages.MAP_LAYERS
                if layer in layers
            },
            "files": {
                name: f"{base}/package/{name}"
                for name in ("manifest.json", *packages.package_files(layers))
            },
            "overlays": {
                layer: f"{base}/overlay?layer={layer}&v=3"
                for layer in ("hybrid", "mbc", "raw")
                if layer in layers
            },
            "overlay_bounds": self._overlay_bounds(),
            # The colour classes the maps and overlays are drawn in, for the legends.
            "rain_classes": weekly_maps.rainfall_classes(),
        }

    @staticmethod
    def _overlay_bounds() -> list[float]:
        from climate_engine.cartography import overlay

        grid = operational.authoritative_grid()
        return overlay.bounds(grid.latitude, grid.longitude)

    def countries(self, forecast_id: str) -> list[dict[str, Any]]:
        return self._read(forecast_id, "countries.json")

    def verification(self, forecast_id: str) -> dict[str, Any]:
        return self._read(forecast_id, "verification.json")

    def file(self, forecast_id: str, name: str) -> tuple[bytes, str]:
        """A package file by its stable name (no other paths are served)."""
        if name not in {"manifest.json", *packages.FILES}:
            self.repo.get(KIND, forecast_id)
            raise KeyError(name)
        manifest = packages.read_manifest(self.directory(forecast_id))
        if name != "manifest.json" and name not in manifest.get("files", {}):
            raise Unavailable(f"Forecast {forecast_id} has no {name}")
        path = self._path(forecast_id, name)
        return path.read_bytes(), MEDIA_TYPES[path.suffix]

    def map_png(
        self, forecast_id: str, layer: str, style: str | None = None, country: str | None = None
    ) -> bytes:
        """Rainfall layers in the weekly bulletin's layout by default; the residual, and any
        layer with style="package", as the image frozen in the package; "category", the
        forecast compared with normal."""
        if layer in ("category", "normal"):
            return self.category_png(forecast_id, country, layer)
        if layer not in packages.MAP_LAYERS:
            raise ValueError(f"Map layers: {', '.join(packages.MAP_LAYERS)}")
        self.repo.get(KIND, forecast_id)
        manifest = packages.read_manifest(self.directory(forecast_id))
        if layer not in packages.manifest_layers(manifest):
            raise Unavailable(
                f"Forecast {forecast_id} has no {layer} layer: the MBC + AI/ML forecast is "
                "in progress"
            )
        style = style or ("package" if layer == "residual" else weekly.MAP_STYLE)
        if style == "package":
            if country is not None:
                raise ValueError("Country views use the weekly bulletin style")
            return self.file(forecast_id, f"maps/{layer}.png")[0]
        if layer == "residual":
            raise ValueError("The weekly bulletin style covers the rainfall layers only")
        if country is not None and country not in {
            c.name for c in maps.load_boundaries(maps.BOUNDARIES)
        }:
            raise ValueError(f"Unknown map country: {country}")
        inputs = BulletinInputs.from_package(self.directory(forecast_id))
        cache = package_root().parent / "map-previews" / forecast_id
        cache.mkdir(parents=True, exist_ok=True)
        path = cache / f"icpac-{weekly.MAP_STYLE}-{layer}-{country or 'region'}.png"
        if not path.exists():
            from uuid import uuid4

            partial = path.with_name(f".{path.name}.{uuid4().hex}.partial")
            try:
                partial.write_bytes(weekly.rainfall_png(inputs, layer, country))
                partial.replace(path)
            finally:
                partial.unlink(missing_ok=True)
        return path.read_bytes()

    def category_png(
        self, forecast_id: str, country: str | None = None, layer: str = "category"
    ) -> bytes:
        """The forecast against its climatology ("category"), or the normal itself for the
        forecast's week ("normal"), as a map (cached)."""
        self.repo.get(KIND, forecast_id)
        if country is not None and country not in {
            c.name for c in maps.load_boundaries(maps.BOUNDARIES)
        }:
            raise ValueError(f"Unknown map country: {country}")
        inputs = BulletinInputs.from_package(self.directory(forecast_id))
        cache = package_root().parent / "map-previews" / forecast_id
        cache.mkdir(parents=True, exist_ok=True)
        path = cache / f"icpac-{layer}-v1-{country or 'region'}.png"
        if not path.exists():
            try:
                draw = weekly.normal_png if layer == "normal" else weekly.category_png
                png = draw(inputs, country)
            except ValueError as exc:
                raise Unavailable(str(exc)) from None
            path.write_bytes(png)
        return path.read_bytes()

    def overlay_png(self, forecast_id: str, layer: str) -> bytes:
        """A rainfall layer as a transparent Web Mercator overlay for the interactive map."""
        from climate_engine.cartography import overlay

        if layer not in {"raw", "mbc", "hybrid"}:
            raise ValueError("Overlay layers: raw, mbc, hybrid")
        self.repo.get(KIND, forecast_id)
        directory = self.directory(forecast_id)
        if layer not in packages.manifest_layers(packages.read_manifest(directory)):
            raise Unavailable(f"Forecast {forecast_id} has no {layer} layer")
        cache = package_root().parent / "map-previews" / forecast_id / f"overlay-v3-{layer}.png"
        if not cache.exists():
            cache.parent.mkdir(parents=True, exist_ok=True)
            with ncio.open_dataset(self._path(forecast_id, "forecast.nc")) as data:
                values = data[layer].values.astype(np.float64)
                latitude, longitude = data.latitude.values, data.longitude.values
            partial = cache.with_name(f".{cache.name}.partial")
            partial.write_bytes(overlay.mercator_png(values, latitude, longitude))
            partial.replace(cache)
        return cache.read_bytes()

    def observed_png(self, forecast_id: str, source: str) -> bytes:
        """What fell in a forecast's week, from CHIRPS (once verified) or a further reference
        it was compared with (ARC 2.0, RFE 2.0, GPM IMERG), as a map in the forecast map's
        style and colour scale, to be shown beside it."""
        from climate_engine.cartography import weekly_maps

        if source not in OBSERVED:
            raise ValueError(f"Observed rainfall sources: {', '.join(OBSERVED)}")
        record = self.repo.get(KIND, forecast_id)
        if source == "chirps" and record.get("verification_status") != "available":
            raise Unavailable("This week has not been verified against CHIRPS yet")
        cache = package_root().parent / "map-previews" / forecast_id / f"observed-v1-{source}.png"
        if not cache.exists():
            grid = operational.authoritative_grid()
            values = self._observed(forecast_id, record, source, grid)
            period = weekly.period_label(record["valid_start"], record["valid_end"], "%b")
            png = weekly_maps.render(
                f"Observed Rainfall (mm) for {period} · {OBSERVED[source]}",
                maps.Field(source, values, grid.latitude, grid.longitude),
                note=f"Observed: {OBSERVED[source]}",
            )
            cache.parent.mkdir(parents=True, exist_ok=True)
            partial = cache.with_name(f".{cache.name}.partial")
            partial.write_bytes(png)
            partial.replace(cache)
        return cache.read_bytes()

    def _observed(
        self, forecast_id: str, record: dict[str, Any], source: str, grid: Any
    ) -> np.ndarray:
        """The week's observed total (mm) on the forecast grid."""
        start = datetime.fromisoformat(record["valid_start"]).date()
        if source == "chirps":
            name = chirps.file_name(start)
            path = self.data_root() / "chirps" / name
            if not path.exists():  # a restarted replica: the copy kept in the store
                store = package_store()
                held = store.get(f"inputs/chirps/{name}") if store is not None else None
                if held is None:
                    raise Unavailable("The CHIRPS week of this forecast is no longer held")
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(held)
            with ncio.open_dataset(path) as data:
                return np.array(data["precipitation_week2"].values, dtype=float)
        try:
            compared = self.repo.get(REFERENCE_KIND, f"{forecast_id}-{source}")
        except KeyError:
            compared = {}
        if compared.get("status") != "available":
            raise Unavailable(f"{OBSERVED[source]} has not been compared for this week yet")
        if snapshot := compared.get("observation"):
            path = self.data_root() / "reference_weeks" / snapshot["file"]
            key = f"inputs/reference_weeks/{snapshot['file']}"
            payload = path.read_bytes() if path.exists() else None
            if payload is None:
                store = package_store()
                payload = store.get(key) if store is not None else None
            if payload is None or hashlib.sha256(payload).hexdigest() != snapshot["sha256"]:
                raise Unavailable(f"The frozen {OBSERVED[source]} observation failed its checks")
            with ncio.open_dataset(io.BytesIO(payload), engine="scipy") as dataset:
                return np.array(dataset["precipitation_week2"].values, dtype=float)
        # Legacy comparisons have no frozen grid; the original daily cache is still
        # supported. New comparisons always hold their scored observation in Blob too.
        total, _ = daily_references.days_total(
            source, chirps.window_days(start), self.data_root() / source / "daily"
        )
        return np.asarray(daily_references.on_grid(total, grid), dtype=float)

    def _freeze_reference(
        self, forecast_id: str, source: str, values: np.ndarray, grid: Any
    ) -> dict:
        field = xr.Dataset(
            {"precipitation_week2": (("latitude", "longitude"), values, {"units": "mm"})},
            coords={"latitude": grid.latitude, "longitude": grid.longitude},
            attrs={"forecast_id": forecast_id, "source": source},
        )
        payload = bytes(ncio.to_netcdf(field, engine="scipy"))
        digest = hashlib.sha256(payload).hexdigest()
        name = f"{forecast_id}-{source}-{digest}.nc"
        store = package_store()
        if store is not None:
            store.put(f"inputs/reference_weeks/{name}", payload)
        path = self.data_root() / "reference_weeks" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)
        return {"file": name, "sha256": digest}

    def bulletin(self, forecast_id: str) -> dict[str, Any]:
        self.repo.get(KIND, forecast_id)
        directory = self.directory(forecast_id)
        problems = packages.check_package(directory)
        if problems:
            raise ValueError(f"Package {forecast_id} failed its integrity checks: {problems}")
        inputs = self.bulletin_inputs(forecast_id)
        base = f"/forecasts/{forecast_id}/package"
        sections = weekly.sections(inputs)
        for section in sections:
            if section.get("map_layer"):
                section["map"] = (
                    f"/forecasts/{forecast_id}/map?layer={section['map_layer']}"
                    f"&style={weekly.MAP_STYLE}"
                )
                if section.get("map_country"):
                    section["map"] += f"&country={section['map_country']}"
            if section.get("chart") == "correction":
                section["figures"] = [
                    {"caption": "", "src": f"/forecasts/{forecast_id}/bulletin/correction.png"}
                ]
            elif section.get("figures"):
                section["figures"] = [
                    {
                        "caption": figure["caption"],
                        "src": (
                            f"/forecasts/{figure['forecast_id']}/map?layer={figure['layer']}"
                            f"&style={weekly.MAP_STYLE}"
                            if figure["kind"] == "forecast"
                            else f"/forecasts/{figure['forecast_id']}/observed/map"
                            f"?source={figure['source']}"
                        ),
                    }
                    for figure in section["figures"]
                ]
        return {
            "forecast_id": forecast_id,
            "generator": WordTemplateGenerator().status(),
            "sections": sections,
            "title": "Weekly Forecast for " + weekly.valid_period(inputs),
            "export": f"/forecasts/{forecast_id}/bulletin/export",
            "inputs": {
                "interpretation": f"{base}/interpretation_inputs.json",
                "countries": f"{base}/countries.csv",
                "maps": {layer: f"{base}/maps/{layer}.png" for layer in inputs.maps},
            },
        }

    def previous_verification(self, forecast_id: str) -> dict[str, Any] | None:
        """How the latest verified week before this forecast's week was forecast: its period,
        the issued layer and the verification's regional and country metrics; None when no
        earlier week is verified (or its package cannot be read)."""
        record = self.repo.get(KIND, forecast_id)
        start = str(record.get("valid_start", ""))
        earlier = [
            r
            for r in self.runs()
            if r.get("verification_status") == "available"
            and r["forecast_id"] != forecast_id
            and str(r.get("valid_end", "")) <= start
        ]
        for candidate in sorted(earlier, key=lambda r: str(r["valid_end"]), reverse=True)[:3]:
            try:
                verification = self._read(candidate["forecast_id"], "verification.json")
                provenance = self._read(candidate["forecast_id"], "provenance.json")
            except (KeyError, ValueError, OSError):
                continue  # a package that is not on this host: try the week before
            domain = verification.get("domain") or {}
            layer = primary_layer(provenance)
            if layer not in domain:
                layer = next((name for name in ("hybrid", "mbc", "raw") if name in domain), "")
            if not layer:
                continue
            references = [
                {
                    "name": held.get("name") or held.get("source"),
                    "source": held.get("source"),
                    "domain": held["domain"],
                }
                for held in self.references(candidate["forecast_id"])
                if held.get("status") == "available" and held.get("domain")
            ]
            return {
                "forecast_id": candidate["forecast_id"],
                "references": references,
                "valid_start": str(candidate["valid_start"]),
                "valid_end": str(candidate["valid_end"]),
                "layer": layer,
                "observed": "CHIRPS",
                "observed_source": "chirps",
                "domain": domain,
                "countries": verification.get("countries") or {},
            }
        return self._previous_by_reference(forecast_id, start)

    def _previous_by_reference(self, forecast_id: str, start: str) -> dict[str, Any] | None:
        """While no earlier week is verified against CHIRPS (its server refusing this host,
        say), the latest ended week scored by another observation, in observed_by's order
        (ARC 2.0, RFE 2.0, GPM IMERG); the other datasets that scored it come with it."""
        ended = [
            r
            for r in self.runs()
            if r["forecast_id"] != forecast_id and str(r.get("valid_end", "")) <= start
        ]
        for candidate in sorted(ended, key=lambda r: str(r["valid_end"]), reverse=True)[:3]:
            scored = [
                held
                for held in self.references(candidate["forecast_id"])
                if held.get("status") == "available" and held.get("domain")
            ]
            if not scored:
                continue
            observed, others = scored[0], scored[1:]
            domain = observed["domain"]
            try:
                layer = primary_layer(self._read(candidate["forecast_id"], "provenance.json"))
            except (KeyError, ValueError, OSError):
                layer = ""
            if layer not in domain:
                layer = next((name for name in ("hybrid", "mbc", "raw") if name in domain), "")
            if not layer:
                continue
            return {
                "forecast_id": candidate["forecast_id"],
                "references": [
                    {
                        "name": held.get("name") or held.get("source"),
                        "source": held.get("source"),
                        "domain": held["domain"],
                    }
                    for held in others
                ],
                "valid_start": str(candidate["valid_start"]),
                "valid_end": str(candidate["valid_end"]),
                "layer": layer,
                "observed": observed.get("name") or observed.get("source"),
                "observed_source": observed.get("source"),
                "domain": domain,
                "countries": observed.get("countries") or {},
            }
        return None

    def bulletin_inputs(self, forecast_id: str) -> BulletinInputs:
        """The package's bulletin inputs with the previous verified week attached."""
        from dataclasses import replace

        inputs = BulletinInputs.from_package(self.directory(forecast_id))
        return replace(inputs, previous=self.previous_verification(forecast_id))

    def export_bulletin(self, forecast_id: str) -> bytes:
        self.repo.get(KIND, forecast_id)
        inputs = self.bulletin_inputs(forecast_id)
        return WordTemplateGenerator().render_bytes(
            inputs, figures=self.bulletin_figures(inputs.previous)
        )

    def correction_chart(self, forecast_id: str) -> bytes:
        """The bar chart of what the correction changed in this forecast's week."""
        self.repo.get(KIND, forecast_id)
        chart = weekly.correction_chart(BulletinInputs.from_package(self.directory(forecast_id)))
        if chart is None:
            raise Unavailable("This forecast has no country means before and after correction")
        return chart

    def bulletin_figures(
        self, previous: dict[str, Any] | None
    ) -> dict[str, list[tuple[str, bytes]]]:
        """The maps of "How Last Week's Forecast Did": last week's issued forecast and each
        observation that scored it, captioned with their scores. A map that cannot be drawn
        here (an observation no longer held) is left out."""
        held = []
        for figure in weekly.last_week_figures(previous):
            try:
                png = (
                    self.map_png(figure["forecast_id"], figure["layer"])
                    if figure["kind"] == "forecast"
                    else self.observed_png(figure["forecast_id"], figure["source"])
                )
            except (Unavailable, KeyError, ValueError, OSError):
                continue
            held.append((figure["caption"], png))
        return {"last_week": held} if held else {}

    # ------------------------------------------------------------------ verification

    def verify(self, forecast_id: str, body: VerificationRequest) -> dict[str, Any]:
        record = self.repo.get(KIND, forecast_id)
        if record.get("verification_status") == "available":
            raise ValueError("This forecast is already verified; verification is recorded once")
        directory = self.directory(forecast_id)
        data_root = Path(os.getenv("DATA_ROOT", str(ROOT / "data" / "observations")))
        path = permitted_file(str(data_root / body.observation), "DATA_ROOT", "data/observations")
        run = packages.load_run(directory)
        grid = operational.authoritative_grid()
        check_domain(run, grid)
        start = datetime.fromisoformat(run.provenance["forecast_valid_start"])
        end = datetime.fromisoformat(run.provenance["forecast_valid_end"])
        observed = load_observed(path, grid, start, end)
        source = {"file": path.name, "sha256": file_checksum(path)}
        result = verify(run, observed, grid, settings(), source)
        result.update(verified_by=body.actor, verified_at=now())
        field = xr.Dataset(
            {
                "precipitation_week2": (
                    ("latitude", "longitude"),
                    grid.to_grid(observed).astype(np.float32),
                    {"units": "mm", "long_name": "Observed Week-2 total"},
                )
            },
            coords={"latitude": grid.latitude, "longitude": grid.longitude},
            attrs={**source, "valid_start": start.isoformat(), "valid_end": end.isoformat()},
        )
        if run.verification is None:
            try:
                packages.add_verification(directory, result, field)
            except ValueError:
                # Another worker may have committed the immutable revision meanwhile.
                committed = packages.load_run(directory).verification
                if committed is None:
                    raise
                run.verification = committed
        if run.verification is not None:
            if run.verification.get("observation", {}).get("sha256") != source["sha256"]:
                raise ValueError("Verification is recorded once; retry with the same observation")
            result = run.verification
        self._publish(directory)
        record.update(
            verification_status="available",
            season=result["season"],
            verified_at=result.get("verified_at", now()),
            verified_by=result.get("verified_by", body.actor),
        )
        record.pop("verification_note", None)
        self.repo.save_with_audit(
            KIND,
            record,
            forecast_id,
            "forecast_verified",
            record["verified_by"],
            {"observation": path.name},
        )
        return result

    def data_root(self) -> Path:
        return Path(os.getenv("DATA_ROOT", str(ROOT / "data" / "observations")))

    def verify_with_chirps(
        self, forecast_id: str, actor: str, server: chirps.Server | None = None
    ) -> dict[str, Any]:
        """Download CHIRPS for the forecast's seven valid days (days already held are
        reused) and verify the forecast."""
        record = self.repo.get(KIND, forecast_id)
        if record.get("verification_status") == "available":
            raise ValueError(f"Forecast {forecast_id} is already verified")
        directory = self.directory(forecast_id)
        committed = packages.load_run(directory).verification
        if committed is not None:
            # An earlier pass recorded it in the package and stopped before the database
            # (a restart): that verification is the record, whatever CHIRPS holds now.
            self._publish(directory)
            record.update(
                verification_status="available",
                season=committed["season"],
                verified_at=committed.get("verified_at", now()),
                verified_by=committed.get("verified_by", actor),
            )
            record.pop("verification_note", None)
            self.repo.save_with_audit(
                KIND,
                record,
                forecast_id,
                "forecast_verified",
                record["verified_by"],
                {"observation": committed.get("observation", {}).get("file", "")},
            )
            return committed
        start = datetime.fromisoformat(record["valid_start"]).date()
        if not chirps.window_complete(start):
            raise Unavailable(
                f"The Week-2 window {start.isoformat()} to "
                f"{chirps.window_days(start)[-1].isoformat()} has not ended long enough ago "
                "for CHIRPS to cover it"
            )
        grid = operational.authoritative_grid()
        folder = self.data_root() / "chirps"
        week = chirps.week_total(start, grid, server or chirps.Server(), store=folder)
        folder.mkdir(parents=True, exist_ok=True)
        name = chirps.file_name(start)
        partial = folder / f".{name}.partial"
        ncio.to_netcdf(chirps.to_dataset(week, grid), partial)
        partial.replace(folder / name)
        store = package_store()
        if store is not None:
            store.put(f"inputs/chirps/{name}", (folder / name).read_bytes())
        self.repo.save(
            CHIRPS_KIND,
            {**week.record(), "file": name, "fetched_at": now(), "fetched_by": actor},
            f"chirps-{start.isoformat()}",
        )
        return self.verify(
            forecast_id, VerificationRequest(observation=f"chirps/{name}", actor=actor)
        )

    def verify_due(
        self,
        actor: str,
        progress: Callable[[str], None] | None = None,
        compare: bool = True,
    ) -> dict[str, Any]:
        """Verify every unverified forecast whose window CHIRPS should now cover, then
        (``compare``) compare recent verified forecasts with the further references.
        ``progress`` hears each step, so a slow download shows where the pass is."""
        say = progress or (lambda _text: None)
        verified, waiting, failed = [], [], []
        server = chirps.Server()  # one set of directory listings for the whole pass
        for record in self.runs():
            if record.get("verification_status") == "available":
                continue
            start = datetime.fromisoformat(record["valid_start"]).date()
            if not chirps.window_complete(start):
                waiting.append(record["forecast_id"])
                continue
            say(f"Downloading CHIRPS for {_week(start)} and verifying its forecast")
            try:
                self.verify_with_chirps(record["forecast_id"], actor, server)
                verified.append(record["forecast_id"])
                continue
            except (chirps.CHIRPSUnavailable, Unavailable) as exc:
                waiting.append(f"{record['forecast_id']}: {exc}")
                reason = str(exc)
            except Exception as exc:  # recorded for the forecaster, then the next one
                failed.append(f"{record['forecast_id']}: {type(exc).__name__}: {exc}")
                reason = f"{type(exc).__name__}: {exc}"
            # The week shows why it is not verified yet, and when it was last tried.
            self.repo.save(
                KIND,
                {**record, "verification_note": _note(reason), "verification_tried_at": now()},
                record["forecast_id"],
            )
        compared = self.compare_due(actor, progress) if compare else 0
        from backend.app.services.external import ExternalForecasts

        try:  # other models' uploaded forecasts whose week is now observed
            uploads = ExternalForecasts(self.platform).verify_due()
        except Exception:
            uploads = 0
        return {
            "verified": verified,
            "waiting": waiting,
            "failed": failed,
            "compared": compared,
            "uploads_verified": uploads,
        }

    def compare_due(self, actor: str, progress: Callable[[str], None] | None = None) -> int:
        """Compare every forecast of record whose week has ended (verified, or waiting for
        CHIRPS) with ARC 2.0, RFE 2.0 and GPM IMERG, weeks no observation has scored first,
        for at most REFERENCE_BUDGET_SECONDS; the rest continue in the next pass. Returns the
        number of comparisons held."""
        say = progress or (lambda _text: None)
        compared = 0
        ended = [
            r
            for r in self.listing()
            if r["of_record"]
            and (
                r.get("verification_status") == "available"
                or chirps.window_complete(datetime.fromisoformat(r["valid_start"]).date())
            )
        ]
        # A week no observation has scored yet goes first (CHIRPS could not be read for it);
        # newest first within each group.
        ended.sort(
            key=lambda r: bool(r["checked_against"]) or r.get("verification_status") == "available"
        )
        began = time.monotonic()
        for record in ended:
            held = self.references(record["forecast_id"])
            if len(held) == len(daily_references.REFERENCES) and all(
                c["status"] == "available" for c in held
            ):
                compared += len(held)
                continue
            if time.monotonic() - began > REFERENCE_BUDGET_SECONDS:
                say("The other comparisons continue in the next pass")
                break
            start = datetime.fromisoformat(record["valid_start"]).date()
            say(f"Comparing the forecast for {_week(start)} with ARC 2.0, RFE 2.0 and GPM IMERG")
            try:
                compared += sum(
                    c["status"] == "available"
                    for c in self.compare_references(record["forecast_id"], actor)
                )
            except Exception:  # the further comparisons never hold up verification
                continue
        return compared

    def extremes(self, forecast_id: str, country: str | None = None) -> dict[str, Any]:
        """Did the week's forecast catch the heavy rain? Extreme-event scores of each layer
        against the week's CHIRPS total (climate_engine.verification.extremes), for the
        region or one country, with the issued layer's verdict and, for the region, each
        member state's heavy-rain area. Cached beside the package's maps."""
        from climate_engine.operational import climatology
        from climate_engine.operational.grid import country_selections
        from climate_engine.verification import extremes

        record = self.repo.get(KIND, forecast_id)
        if record.get("verification_status") != "available":
            raise Unavailable(f"Forecast {forecast_id} is not verified against CHIRPS yet")
        grid = operational.authoritative_grid()
        selections = country_selections(grid)
        if country is not None and country not in selections:
            raise ValueError(f"Unknown country: {country}")
        cache = package_root().parent / "map-previews" / forecast_id
        cache.mkdir(parents=True, exist_ok=True)
        path = cache / f"extremes-v1-{(country or 'region').lower().replace(' ', '-')}.json"
        if path.is_file():
            return json.loads(path.read_text())
        provenance = self._read(forecast_id, "provenance.json")
        issued = str(provenance.get("primary_layer") or "mbc")
        with ncio.open_dataset(self._path(forecast_id, "observation.nc")) as obs:
            observed = grid.to_cells(np.asarray(obs["precipitation_week2"].values, float))
        with ncio.open_dataset(self._path(forecast_id, "forecast.nc")) as data:
            fields = {
                layer: grid.to_cells(np.asarray(data[layer].values, float))
                for layer in RAINFALL_LAYERS
                if layer in data
            }
        weights = np.cos(np.deg2rad(grid.cell_latitude))
        selected = selections[country] if country else np.ones(weights.shape, bool)
        month = int(provenance.get("mbc_month") or 0)
        clim = climatology.for_grid(grid)
        p90 = clim.p90[month - 1] if clim is not None and clim.p90 is not None and month else None
        layers = {
            layer: extremes.scores(
                values[selected],
                observed[selected],
                weights[selected],
                None if p90 is None else p90[selected],
            )
            for layer, values in fields.items()
        }
        result: dict[str, Any] = {
            "forecast_id": forecast_id,
            "valid_start": record.get("valid_start"),
            "valid_end": record.get("valid_end"),
            "area": country or "Greater Horn of Africa",
            "issued_layer": issued,
            "observed_by": "CHIRPS",
            "verdict_50mm": extremes.caught(layers.get(issued, {}), "50"),
            "verdict_100mm": extremes.caught(layers.get(issued, {}), "100"),
            "layers": layers,
            "local_p90": p90 is not None,
        }
        if country is None and issued in fields:
            heavy = []
            for name, cells in selections.items():
                if not cells.any():
                    continue
                t = extremes.contingency(
                    fields[issued][cells],
                    observed[cells],
                    fields[issued][cells] >= 50,
                    observed[cells] >= 50,
                    weights[cells],
                )
                if t["observed_area_pct"] >= 1 or t["forecast_area_pct"] >= 1:
                    heavy.append({"country": name, **t})
            result["countries_50mm"] = sorted(heavy, key=lambda r: -r["observed_area_pct"])
        path.write_text(json.dumps(result))
        return result

    def history(self, country: str | None = None) -> dict[str, Any]:
        """Every verified week, oldest first, for the region or one country: the issued
        forecast and the observed mean (CHIRPS), the issued and raw layers' error, bias and
        correlation, the other estimates' observed means (region only) and whether the
        heavy rain (50 mm in the week) was caught."""
        weeks = []
        for week in reversed(self.verified_weeks()):
            fid = week["forecast_id"]
            issued = str(week.get("primary_layer") or "mbc")
            scope: dict[str, Any] = week.get("chirps") or {}
            if country:
                try:
                    scope = (self.verification(fid).get("countries") or {}).get(country) or {}
                except (KeyError, ValueError, FileNotFoundError, Unavailable):
                    scope = {}
            entry: dict[str, Any] = {
                "forecast_id": fid,
                "valid_start": week.get("valid_start"),
                "valid_end": week.get("valid_end"),
                "issued_layer": issued,
            }
            for layer in (issued, "raw"):
                m = scope.get(layer) or {}
                if m:
                    entry[f"{layer}_forecast_mean_mm"] = _round(m.get("forecast_mean"))
                    entry[f"{layer}_rmse_mm"] = _round(m.get("rmse"))
                    entry[f"{layer}_bias_mm"] = _round(m.get("bias"))
                    entry[f"{layer}_correlation"] = _round(m.get("correlation"), 3)
                    entry["chirps_observed_mean_mm"] = _round(m.get("observed_mean"))
            if not country:
                for ref in week.get("references") or []:
                    held: dict[str, Any] = next(iter((ref.get("domain") or {}).values()), {})
                    if held.get("observed_mean") is not None:
                        entry[f"{ref['source']}_observed_mean_mm"] = _round(held["observed_mean"])
            if week.get("chirps"):
                try:
                    ex = self.extremes(fid, country)
                    t = ex["layers"].get(issued, {}).get("thresholds", {}).get("50", {})
                    entry["heavy_rain_50mm"] = ex["verdict_50mm"]
                    entry["heavy_rain_observed_area_pct"] = t.get("observed_area_pct")
                    entry["heavy_rain_caught_pct"] = (
                        None if t.get("hit_rate") is None else round(100 * t["hit_rate"])
                    )
                except (KeyError, ValueError, FileNotFoundError, OSError, Unavailable):
                    pass
            weeks.append(entry)
        return {"area": country or "Greater Horn of Africa", "weeks": weeks}

    def verified_weeks(
        self, limit: int = 52, forecast_id: str | None = None
    ) -> list[dict[str, Any]]:
        """Every verified week, newest first (each Sunday run's forecast of record; another
        day's run only while no Sunday run is verified): the
        scores of each layer against CHIRPS (MAE, RMSE, bias, Pearson r, over the domain's
        cells), and against ARC 2.0, RFE 2.0 and GPM IMERG where they were compared. A week
        CHIRPS could not be read for is verified by the others; ``best`` is the observation
        of record for the week: CHIRPS, else ARC 2.0, else RFE 2.0, else GPM IMERG."""
        weeks: list[dict[str, Any]] = []
        scored = [
            r
            for r in self.listing()
            if r["of_record"]
            and (r.get("verification_status") == "available" or r["checked_against"])
        ]
        # One forecast per week: the Sunday runs' forecasts, once there are any; another
        # day's run overlaps them and would count the same days twice. ``forecast_id``
        # asks for that one forecast's week, whichever day's run it is.
        sundays = [r for r in scored if r["weekly"]]
        if forecast_id is not None:
            scored = sundays = [r for r in scored if r["forecast_id"] == forecast_id]
        for record in sundays or scored:
            verification: dict[str, Any] = {}
            if record.get("verification_status") == "available":
                try:
                    verification = self.verification(record["forecast_id"])
                except (KeyError, ValueError, FileNotFoundError, Unavailable):
                    continue  # a package that fails its checks is not scored
            held_references = self.references(record["forecast_id"])
            references = [
                {
                    "source": c["source"],
                    "name": c["name"],
                    "status": c["status"],
                    "domain": c.get("domain") or {},
                }
                for c in held_references
            ]
            probability_tables = {
                source: tables
                for source, tables in [
                    ("chirps", verification.get("probabilistic")),
                    *[(c["source"], c.get("probabilistic")) for c in held_references],
                ]
                if tables
            }
            observed = [
                {"source": "chirps", "name": "CHIRPS", "domain": verification.get("domain")},
                *references,
            ]
            best = next((o for o in observed if o["domain"]), None)
            if best is None:
                continue
            weeks.append(
                {
                    "forecast_id": record["forecast_id"],
                    "initialization": record["initialization"],
                    "valid_start": record["valid_start"],
                    "valid_end": record["valid_end"],
                    "model_id": record.get("model_id"),
                    "method": record.get("method"),
                    "primary_layer": record.get("primary_layer"),
                    "season": verification.get("season")
                    or season_of(datetime.fromisoformat(record["valid_start"]).date()),
                    "chirps": verification.get("domain") or {},
                    "references": references,
                    "sources": [o["name"] for o in observed if o["domain"]],
                    "best": {k: best[k] for k in ("source", "name", "domain")},
                    "probabilistic": probability_tables,
                }
            )
            if len(weeks) == limit:
                break
        return weeks

    def verification_summary(self, source: str = "best") -> dict[str, Any]:
        """The verified weeks' regional means and mean scores of each layer, with 95%
        intervals from resampling the weeks, against one observation (``best``: each week's
        observation of record, CHIRPS, else ARC 2.0, else RFE 2.0)."""
        from climate_engine.verification import probabilistic

        weeks = []
        for week in self.verified_weeks():
            if source == "best":
                domain, name = week["best"]["domain"], week["best"]["name"]
            elif source == "chirps":
                domain, name = week["chirps"], "CHIRPS"
            else:
                held = next((r for r in week["references"] if r["source"] == source), None)
                domain, name = (held or {}).get("domain") or {}, (held or {}).get("name", "")
            if domain:
                weeks.append((week, domain, name))
        weeks.reverse()  # oldest first, for the series
        layers: dict[str, Any] = {}
        for layer in RAINFALL_LAYERS:
            scored = [d[layer] for _, d, _ in weeks if layer in d]
            if not scored:
                continue
            layers[layer] = {
                key: probabilistic.mean_interval([m.get(key) for m in scored])
                for key in ("rmse", "mae", "bias", "correlation", "forecast_mean", "observed_mean")
            }
            if layer != "raw":
                paired = [(d[layer], d["raw"]) for _, d, _ in weeks if layer in d and "raw" in d]
                layers[layer]["rmse_change_vs_raw"] = probabilistic.change_interval(
                    [f.get("rmse") for f, _ in paired], [r.get("rmse") for _, r in paired]
                )
        series = [
            {
                "forecast_id": week["forecast_id"],
                "valid_start": week["valid_start"],
                "valid_end": week["valid_end"],
                "observed_by": name,
                "observed_mean": next(
                    (d[layer]["observed_mean"] for layer in RAINFALL_LAYERS if layer in d), None
                ),
                "forecast_mean": {
                    layer: d[layer]["forecast_mean"] for layer in d if layer in RAINFALL_LAYERS
                },
            }
            for week, d, name in weeks
        ]
        return {"source": source, "weeks": len(weeks), "layers": layers, "series": series}

    def probabilistic_summary(
        self,
        layer: str | None = None,
        threshold: float = 25.0,
        source: str = "best",
        forecast_id: str | None = None,
    ) -> dict[str, Any]:
        """Reliability, ROC, AUC and Brier skill of the chance that the week's rainfall
        exceeds ``threshold`` mm, pooled over the verified weeks that hold member
        probabilities, with 95% intervals from resampling the weeks (or for one forecast's
        week, ``forecast_id``). Without ``layer``, the best layer the weeks hold: MBC +
        AI/ML, else MBC, else raw ECMWF."""
        from climate_engine.verification import probabilistic

        order = ["chirps", *daily_references.REFERENCES]
        key = f"{float(threshold):g}"
        weeks = self.verified_weeks(forecast_id=forecast_id)
        held_layers = {
            name
            for week in weeks
            for tables in (week.get("probabilistic") or {}).values()
            for name in (tables.get("tables") or {})
        }
        available = [name for name in ("hybrid", "mbc", "raw") if name in held_layers]
        layer = layer or (available[0] if available else "hybrid")
        picked: list[list[list[int]]] = []
        used: dict[str, int] = {}
        members = 0
        for week in weeks:
            held = week.get("probabilistic") or {}
            for name in order if source == "best" else [source]:
                tables: dict[str, Any] = held.get(name) or {}
                week_table = (tables.get("tables") or {}).get(layer, {}).get(key)
                if week_table:
                    members = members or int(tables["members"])
                    if int(tables["members"]) == members:
                        picked.append(week_table)
                        label = OBSERVED.get(name, name)
                        used[label] = used.get(label, 0) + 1
                    break
        result = probabilistic.summary(picked, members) if members else {"weeks": 0}
        return {
            **result,
            "layer": layer,
            "layers_available": available,
            "threshold_mm": float(threshold),
            "source": source,
            "observed_by": used,
            "thresholds_mm": list(probabilistic.THRESHOLDS_MM),
        }

    def references(self, forecast_id: str) -> list[dict[str, Any]]:
        """A forecast's comparisons with the further references, in their order."""
        self.repo.get(KIND, forecast_id)
        held = {}
        for source in daily_references.REFERENCES:
            try:
                record = self.repo.get(REFERENCE_KIND, f"{forecast_id}-{source}")
                held[source] = {**record, "source": record.get("source") or source}
            except KeyError:
                continue
        return [held[s] for s in daily_references.REFERENCES if s in held]

    def compare_references(self, forecast_id: str, actor: str) -> list[dict[str, Any]]:
        """Score a forecast whose week has ended against each further reference whose seven
        days are published: the same metrics as its CHIRPS verification, recorded apart
        from it (CHIRPS stays the reference of record). A week CHIRPS cannot be read for yet
        is checked against them meanwhile. A comparison is made once; a reference not
        published yet, or not configured, is recorded with why and tried again later."""
        record = self.repo.get(KIND, forecast_id)
        start = datetime.fromisoformat(record["valid_start"]).date()
        if record.get("verification_status") != "available" and not chirps.window_complete(start):
            raise ValueError("A forecast is compared once its week has ended")
        days = chirps.window_days(start)
        grid = operational.authoritative_grid()
        run: ForecastRun | None = None
        results = []
        for source in daily_references.REFERENCES:
            key = f"{forecast_id}-{source}"
            try:
                held = self.repo.get(REFERENCE_KIND, key)
                if held["status"] == "available":
                    results.append(held)
                    continue
            except KeyError:
                pass
            name = daily_references.NAMES[source]
            base = {"forecast_id": forecast_id, "source": source, "name": name}
            comparison: dict[str, Any]
            if not daily_references.window_published(source, days):
                comparison = {**base, "status": "waiting", "reason": f"{name} lags a few days"}
            else:
                try:
                    total, origin = daily_references.days_total(
                        source, days, self.data_root() / source / "daily"
                    )
                except (daily_references.ReferenceUnavailable, ValueError) as exc:
                    comparison = {**base, "status": "unavailable", "reason": str(exc)}
                else:
                    run = run or packages.load_run(self.directory(forecast_id))
                    observed_grid = np.asarray(daily_references.on_grid(total, grid), dtype=float)
                    observed = grid.to_cells(observed_grid)
                    result = verify(run, observed, grid, settings(), {"source": name, **origin})
                    snapshot = self._freeze_reference(forecast_id, source, observed_grid, grid)
                    comparison = {
                        **base,
                        "status": "available",
                        "domain": result["domain"],
                        "countries": result.get("countries") or {},
                        "season": result["season"],
                        "licence": daily_references.settings(source)["licence"],
                        "observation": snapshot,
                        "origin": origin,
                    }
                    if result.get("probabilistic"):
                        comparison["probabilistic"] = result["probabilistic"]
            comparison.update(checked_at=now(), checked_by=actor)
            self.repo.save(REFERENCE_KIND, comparison, key)
            results.append(comparison)
        return results

    def chirps_inputs(self) -> list[dict[str, Any]]:
        return sorted(self.repo.list(CHIRPS_KIND), key=lambda r: r["valid_start"], reverse=True)

    def observed_by(self, record: dict[str, Any]) -> str | None:
        """The observation that scored a forecast: CHIRPS, else (while CHIRPS cannot be
        read) ARC 2.0, else RFE 2.0; None while none has."""
        if record.get("verification_status") == "available":
            return "chirps"
        for source in daily_references.REFERENCES:
            try:
                compared = self.repo.get(REFERENCE_KIND, f"{record['forecast_id']}-{source}")
            except KeyError:
                continue
            if compared.get("status") == "available" and compared.get("domain"):
                return source
        return None

    def verified(
        self, model_id: str | None, include_protected: bool, variant: str | None = None
    ) -> tuple[str, list[dict[str, Any]], int]:
        """Verified forecasts of one model (the model in use by default) that hold
        ``variant`` (any layer by default), each with ``observed_by`` (CHIRPS, else ARC 2.0
        or RFE 2.0), and how many protected-period forecasts were left out. Once Sunday
        runs are verified, other days' runs (overlapping their weeks) are left out."""
        model_id = model_id or ModelRegistry(self.platform).current()["model"]["model_id"]
        records, skipped = [], 0
        seen = set()
        for record in self.runs():
            if record["model_id"] != model_id:
                continue
            # The newest forecast of this model and initialization is the record.
            # An older scored version must not silently stand in for its replacement.
            initialization = record["initialization"][:10]
            if initialization in seen:
                continue
            seen.add(initialization)
            if variant is not None and variant not in record.get("layers", VARIANTS):
                continue
            source = self.observed_by(record)
            if source is None:
                continue
            if record["protected_test_period"] and not include_protected:
                skipped += 1
                continue
            records.append({**record, "observed_by": source})
        sundays = [
            r
            for r in records
            if ecmwf_opendata.is_weekly(date.fromisoformat(r["initialization"][:10]))
        ]
        return model_id, sundays or records, skipped

    def verified_models(self, include_protected: bool) -> list[dict[str, Any]]:
        """Each model with verified forecasts and how many, so a page can say that the
        model now in use has none yet and show an earlier model's scores, by name."""
        counts = {
            model_id: len(self.verified(model_id, include_protected)[1])
            for model_id in {r["model_id"] for r in self.runs()}
        }
        names = {
            m["model_id"]: m.get("model_name") or "An earlier model"
            for m in self.repo.list("model")
            if operational.is_operational(m)
        }
        return [
            {
                "model_id": model_id,
                "model_name": names.get(model_id, "An earlier model"),
                "cases": n,
            }
            for model_id, n in counts.items()
            if n
        ]

    def seasonal(self, model_id: str | None = None, include_protected: bool = False) -> dict:
        """Metrics pooled over every verified forecast of each season (valid-window start).

        Only one model's forecasts are pooled. Forecasts valid in the protected 2022-2024
        test period are left out unless asked for, and then labelled display only: they
        never feed model selection.
        """
        model_id, records, skipped = self.verified(model_id, include_protected)
        pooled: dict[str, dict[str, list[dict[str, float]]]] = {}
        for record in records:
            result = (
                self._read(record["forecast_id"], "verification.json")
                if record["observed_by"] == "chirps"
                else self.repo.get(
                    REFERENCE_KIND, f"{record['forecast_id']}-{record['observed_by']}"
                )
            )
            for variant, metrics in result["domain"].items():
                pooled.setdefault(result["season"], {}).setdefault(variant, []).append(
                    metrics["statistics"]
                )
        return {
            "model_id": model_id,
            "seasons": {
                season: {variant: pooled_metrics(stats) for variant, stats in variants.items()}
                for season, variants in pooled.items()
            },
            "forecasts": [record["forecast_id"] for record in records],
            "observations": {r["forecast_id"]: OBSERVED[r["observed_by"]] for r in records},
            "excluded_protected_period": skipped,
            "models": self.verified_models(include_protected),
            "scope": "cell-based metrics pooled over the verified forecasts of each season",
            "use": "display only" if include_protected else "monitoring",
        }

    def verification_maps(
        self, model_id: str | None = None, include_protected: bool = False
    ) -> dict[str, Any]:
        """Which gridded verification metrics have enough verified forecasts behind them."""
        model_id, records, skipped = self.verified(model_id, include_protected)
        cases = len(records)
        counts = {
            variant: sum(variant in r.get("layers", VARIANTS) for r in records)
            for variant in VARIANTS
        }
        return {
            "model_id": model_id,
            "cases": cases,
            "cases_by_variant": counts,
            "observations": {r["forecast_id"]: OBSERVED[r["observed_by"]] for r in records},
            "default_variant": "hybrid" if counts["hybrid"] else "mbc",
            "forecasts": [record["forecast_id"] for record in records],
            "excluded_protected_period": skipped,
            "models": self.verified_models(include_protected),
            "metrics": {
                name: {
                    "title": title,
                    "min_cases": MAP_MIN_CASES[name],
                    "available": cases >= MAP_MIN_CASES[name],
                }
                for name, (_, title) in VERIFICATION_MAPS.items()
            },
            "variants": [v for v in VARIANTS if counts[v]] or ["raw", "mbc"],
            # The smallest correlation that differs from chance with this many weeks.
            "correlation_threshold": critical_correlation(cases),
        }

    def verification_map(
        self,
        metric: str,
        variant: str | None = None,
        model_id: str | None = None,
        include_protected: bool = False,
    ) -> bytes:
        """A gridded metric over one model's verified forecasts, in the ICPAC map standard."""
        if metric not in VERIFICATION_MAPS:
            raise ValueError(f"Verification maps: {', '.join(VERIFICATION_MAPS)}")
        if variant is None:
            variant = self.verification_maps(model_id, include_protected)["default_variant"]
        if variant not in VARIANTS or (metric == "skill" and variant == "raw"):
            raise ValueError("Variants: raw, mbc, hybrid (skill compares mbc or hybrid with raw)")
        model_id, records, skipped = self.verified(model_id, include_protected, variant)
        if len(records) < MAP_MIN_CASES[metric]:
            raise Unavailable(
                f"{VERIFICATION_MAPS[metric][1]} needs {MAP_MIN_CASES[metric]} verified "
                f"forecasts of the model; {len(records)} available"
            )
        key = (
            metric,
            variant,
            model_id,
            include_protected,
            tuple(
                (
                    r["forecast_id"],
                    r["observed_by"],
                    packages.read_manifest(self.directory(r["forecast_id"]))["files"].get(
                        "verification.json"
                    ),
                    json.dumps(
                        self.repo.get(REFERENCE_KIND, f"{r['forecast_id']}-{r['observed_by']}")
                        if r["observed_by"] != "chirps"
                        else {},
                        sort_keys=True,
                    ),
                )
                for r in records
            ),
        )
        if key not in _MAP_CACHE:
            _MAP_CACHE[key] = self._render_verification_map(
                metric, variant, model_id, records, skipped, include_protected
            )
            while len(_MAP_CACHE) > 32:
                _MAP_CACHE.pop(next(iter(_MAP_CACHE)))
        return _MAP_CACHE[key]

    def _render_verification_map(
        self,
        metric: str,
        variant: str,
        model_id: str,
        records: list[dict[str, Any]],
        skipped: int,
        include_protected: bool,
    ) -> bytes:
        grid = operational.authoritative_grid()
        stats = {name: CellStatistics(grid.shape) for name in {variant, "raw"}}
        method = ""
        for record in records:
            run = packages.load_run(self.directory(record["forecast_id"]))
            check_domain(run, grid)
            method = packages.method_label(run.provenance)
            if record["observed_by"] == "chirps":  # the verification's own copy
                with ncio.open_dataset(self._path(record["forecast_id"], OBSERVATION)) as obs:
                    observed = obs["precipitation_week2"].values.astype(np.float64)
            else:
                observed = self._observed(
                    record["forecast_id"], record, record["observed_by"], grid
                )
            for name, collected in stats.items():
                collected.add(run.dataset[name].values, observed)
        style, title = VERIFICATION_MAPS[metric]
        if metric == "skill":
            values = 1.0 - stats[variant].metric("rmse") / stats["raw"].metric("rmse")
        else:
            values = stats[variant].metric(metric)
        label = {"raw": "RAW ECMWF", "mbc": "MBC", "hybrid": method}[variant]
        weeks = len(records)
        by: dict[str, int] = {}
        for record in records:
            name = OBSERVED[record["observed_by"]]
            by[name] = by.get(name, 0) + 1
        counted = f"{weeks} verified {'week' if weeks == 1 else 'weeks'}"
        lines = [
            f"{counted} against {next(iter(by))}"
            if len(by) == 1
            else f"{counted}: " + ", ".join(f"{name} {n}" for name, n in by.items())
        ]
        if metric == "correlation" and (r := critical_correlation(weeks)) is not None:
            # Few weeks make r noisy; white cells had no rain to correlate.
            lines.append(
                f"Only r above {r:.2f} differs from chance | white: no rain in these weeks"
            )
        if include_protected:
            lines.append("Includes 2022-2024 (display only)")
        note = "\n".join(lines)
        figure = maps.Figure(
            f"verification_{metric}_{variant}",
            [
                maps.Layer(
                    f"{label} | {title}",
                    maps.Field(metric, values, grid.latitude, grid.longitude),
                    style,
                )
            ],
            note=note,
        )
        return maps.render_png(figure, maps.Canvas(mask=grid))


def _round(value: Any, digits: int = 2) -> Any:
    return round(float(value), digits) if isinstance(value, (int, float)) else value
