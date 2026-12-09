"""The ICPAC weekly bulletin (templates/icpac_weekly_reference.docx): wording and maps.

The bulletin carries what the service produces, in the reference's layout and wording:
the headline, the decision-support note, the regional Total Rainfall map and bullets
("Heavy rainfall (above 200 mm) expected over ..."), a table of each member state's
rainfall, the country focus (the member state whose outlook stands out most, with why) with
its map and bullets, and a short note on the forecast's data and method.
The rainfall classes are the reference's (heavy above 200 mm, moderate 50-200 mm, light
below 50 mm in the week); where they fall is described per country from the share and
position of its cells in each class. The reference's other products (rainfall anomaly,
exceptional rainfall, temperature, heat stress) need inputs the service does not have;
they are left out until it does, and nothing is inferred for them.
"""

from __future__ import annotations

import contextvars
import io
import math
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import cache
from typing import TYPE_CHECKING, Any

import numpy as np
from matplotlib.path import Path as MplPath
from PIL import Image

from climate_engine import ncio
from climate_engine.cartography import icpac_maps as maps
from climate_engine.cartography import weekly_maps

if TYPE_CHECKING:
    from climate_engine.products.bulletin import BulletinInputs

#: v4: section figures, "in production", all observations; v5: weeks named by calendar days;
#: v6: the forecast map captioned with its scores, each observed map with what fell
FORMAT_VERSION = "icpac-weekly-v6"
_VERSIONS = ("icpac-weekly-v3", "icpac-weekly-v4", "icpac-weekly-v5", "icpac-weekly-v6")
#: The wording drafts are rendered in: a draft frozen in an earlier format is reproduced in
#: its own wording (see BulletinService._reproduce), so its checksums still match.
WORDING: contextvars.ContextVar[str] = contextvars.ContextVar("bulletin_wording", default="")


def wording_before(version: str) -> bool:
    """True while a draft frozen in a format older than ``version`` is being reproduced
    (formats before v3 count as older than all)."""
    held = WORDING.get() or FORMAT_VERSION
    rank = _VERSIONS.index(held) if held in _VERSIONS else -1
    return rank < _VERSIONS.index(version)


def earlier_wording() -> bool:
    """True while a draft frozen before format v4 is being reproduced."""
    return wording_before("icpac-weekly-v4")


MAP_STYLE = "weekly-v3"  # the map endpoint's style name; a new name busts browser caches
REGION = "the region"
# The reference's classes for the week's total rainfall (mm): name, lower, upper bound.
CLASSES = (
    ("heavy", 200.0, math.inf),
    ("moderate", 50.0, 200.0),
    ("light", 1.0, 50.0),
)
LEADS = {
    "heavy": "Heavy rainfall (above 200 mm)",
    "moderate": "Moderate rainfall (50-200 mm)",
    "light": "Light rainfall (less than 50 mm)",
}
COUNTRY_LEADS = {  # the reference's country-section leads
    "heavy": "Heavy rainfall of above 200mm",
    "moderate": "Moderate rainfall",
    "light": "Light rainfall",
}
CLASS_WORDS = {
    "heavy": "heavy rainfall (above 200 mm)",
    "moderate": "moderate rainfall (50-200 mm)",
    "light": "light rainfall (1-50 mm)",
}
MOST, PARTS = 0.6, 0.25  # share of a country's cells: "most parts", "<direction> parts"
MIN_SHARE, MIN_CELLS = 0.01, 12  # smaller patches are not described
DECISION_NOTE = (
    "Users are advised to make decisions based on the rainfall forecast together with the "
    "latest observed rainfall and local knowledge. The Total Rainfall forecast gives the amount "
    "of rain expected over the week, eight to fourteen days ahead, so that preparedness and "
    "response can be planned early across agriculture, pastoralism, disaster risk management, "
    "water resources and other climate-sensitive sectors. Rainfall varies within each area: "
    "the maps and figures describe the expected pattern, not amounts at a single place."
)
MAP_TITLES = {"rainfall": "Total Rainfall (mm) for {period}"}
LAYER_NAMES = {"hybrid": "", "mbc": " · MBC", "raw": " · raw ECMWF"}


# ---------------------------------------------------------------- dates and labels


def _window(inputs: BulletinInputs) -> tuple[datetime, datetime]:
    facts = inputs.interpretation
    return datetime.fromisoformat(facts["valid_start"]), datetime.fromisoformat(facts["valid_end"])


def period_label(valid_start: str, valid_end: str, month: str = "%B") -> str:
    """The week by its calendar days: "29 November-05 December 2026" for the seven days
    from 29 November 00 UTC to 06 December 00 UTC (``valid_end`` is that exclusive
    boundary). Drafts frozen before format v5 keep the boundary date, as the reference's
    "06-13 October 2026" did (hours 168-336 from 29 September)."""
    start, end = datetime.fromisoformat(valid_start), datetime.fromisoformat(valid_end)
    if not wording_before("icpac-weekly-v5") and end > start:
        end -= timedelta(days=1)
    if (start.year, start.month) == (end.year, end.month):
        return f"{start.day:02d}-{end.day:02d} {end.strftime(month)} {end.year}"
    first = f"{start.day:02d} {start.strftime(month)}"
    if start.year != end.year:
        first += f" {start.year}"
    return f"{first}-{end.day:02d} {end.strftime(month)} {end.year}"


def valid_period(inputs: BulletinInputs, month: str = "%B") -> str:
    facts = inputs.interpretation
    return period_label(facts["valid_start"], facts["valid_end"], month)


def map_period(inputs: BulletinInputs) -> str:
    return valid_period(inputs, "%b")


#: Registry states of a model forecasts are issued with.
IN_USE = ("production", "candidate")


def scope_label(inputs: BulletinInputs) -> str:
    """The draft label in the page header (and under each map)."""
    facts = inputs.interpretation
    status = facts["model"].get("status") or "unregistered"
    if facts.get("primary_layer", "hybrid") == "mbc":
        # MBC alone: the statistical correction of the ECMWF ensemble, no AI/ML layer.
        parts = ["DRAFT - NOT APPROVED", "ECMWF ensemble + MBC"]
    else:
        parts = ["DRAFT - NOT APPROVED", "ECMWF ensemble + MBC + AI/ML"]
        # The model in use (production, or the operationally approved candidate) is the
        # one in production; only an experimental model is flagged as not in production.
        if earlier_wording():
            if status != "production":
                parts.append("candidate model, not the production model")
        else:
            parts.append(
                "in production" if status in IN_USE else "experimental model, not in production"
            )
    parts.append("forecaster review required")
    if facts["input"]["synthetic"]:
        parts.append("SYNTHETIC TEST INPUT - NOT A FORECAST OF REAL WEATHER")
    return " · ".join(parts)


# ---------------------------------------------------------------- where it rains


@dataclass(frozen=True)
class Grid:
    values: np.ndarray  # (latitude, longitude), NaN outside the domain
    latitude: np.ndarray
    longitude: np.ndarray


def primary(inputs: BulletinInputs) -> str:
    """The layer the bulletin is issued from: the hybrid when produced, else MBC."""
    return str(inputs.interpretation.get("primary_layer", "hybrid"))


def read_layer(inputs: BulletinInputs, layer: str | None = None) -> Grid:
    layer = layer or primary(inputs)
    with ncio.open_dataset(inputs.package / "forecast.nc") as dataset:
        return Grid(
            np.array(dataset[layer].values, dtype=float),
            np.array(dataset.latitude.values, dtype=float),
            np.array(dataset.longitude.values, dtype=float),
        )


def country_masks(grid: Grid) -> dict[str, np.ndarray]:
    """Cells of each country: the authoritative country ids on that grid, else polygons."""
    return dict(
        _country_masks(
            grid.latitude.tobytes(),
            grid.longitude.tobytes(),
            grid.latitude.size,
            grid.longitude.size,
        )
    )


@cache
def _country_masks(
    lat_bytes: bytes, lon_bytes: bytes, ny: int, nx: int
) -> tuple[tuple[str, np.ndarray], ...]:
    lat = np.frombuffer(lat_bytes, dtype=float)
    lon = np.frombuffer(lon_bytes, dtype=float)
    try:
        from climate_engine.operational.grid import country_selections, load_grid

        domain = load_grid(maps.DOMAIN_MASK)
        if (
            domain.mask.shape == (ny, nx)
            and np.allclose(domain.latitude, lat, atol=1e-4)
            and np.allclose(domain.longitude, lon, atol=1e-4)
        ):
            masks = []
            for name, cells in country_selections(domain).items():
                gridded = np.zeros(domain.mask.shape, dtype=bool)
                gridded[domain.mask] = cells
                masks.append((name, gridded))
            return tuple(masks)
    except (OSError, ValueError, KeyError):
        pass
    lon2, lat2 = np.meshgrid(lon, lat)
    points = np.column_stack([lon2.ravel(), lat2.ravel()])
    masks = []
    for country in maps.load_boundaries(maps.BOUNDARIES):
        inside = np.zeros(len(points), dtype=int)
        for ring in country.rings:
            inside += MplPath(ring).contains_points(points)
        masks.append((country.name, (inside % 2 == 1).reshape(ny, nx)))
    return tuple(masks)


def _bands(values: np.ndarray, reference: np.ndarray) -> list[int]:
    """Thirds of the country's extent (0 low, 1 middle, 2 high) holding a quarter of the cells."""
    low, high = np.percentile(reference, [5, 95])
    if high - low < 1e-9:
        return [1]
    band = np.digitize(values, [low + (high - low) / 3, low + 2 * (high - low) / 3])
    shares = np.bincount(band, minlength=3) / max(values.size, 1)
    return [b for b in range(3) if shares[b] >= 0.25] or [int(np.argmax(shares))]


def _side(bands: list[int], names: tuple[str, str, str]) -> str | None:
    if len(bands) == 3:
        return None
    if bands == [0, 2]:
        return f"{names[2]} and {names[0]}"
    if len(bands) == 1:
        return names[bands[0]]
    return f"central to {names[max(bands)]}" if 2 in bands else f"central to {names[0]}"


def direction(
    lat: np.ndarray, lon: np.ndarray, country_lat: np.ndarray, country_lon: np.ndarray
) -> str | None:
    """Where in a country the cells lie: "northern", "central to southeastern", ..."""
    ns = _side(_bands(lat, country_lat), ("southern", "central", "northern"))
    ew = _side(_bands(lon, country_lon), ("western", "central", "eastern"))
    if ns is None or " and " in (ns or ""):
        return ew if ns is None else ns
    if ew is None or ew == "central" or " and " in ew or ew.startswith("central to"):
        return ns  # a west-east spread adds nothing to "northern"
    if ns == "central":
        return ew
    prefix = "central to " if "central to" in ns + ew else ""
    return prefix + ns.replace("central to ", "")[:-3] + ew.replace("central to ", "")


@dataclass(frozen=True)
class Area:
    country: str
    share: float
    where: str | None


def class_areas(grid: Grid, masks: dict[str, np.ndarray], low: float, high: float) -> list[Area]:
    lat2, lon2 = np.meshgrid(grid.latitude, grid.longitude, indexing="ij")
    finite = np.isfinite(grid.values)
    areas = []
    for country, mask in masks.items():
        cells = mask & finite
        total = int(cells.sum())
        if not total:
            continue
        selected = cells & (grid.values >= low) & (grid.values < high)
        count = int(selected.sum())
        share = count / total
        if count < MIN_CELLS or share < MIN_SHARE:
            continue
        where = (
            None
            if share >= MOST
            else direction(lat2[selected], lon2[selected], lat2[cells], lon2[cells])
        )
        areas.append(Area(country, share, where))
    return sorted(areas, key=lambda a: -a.share)


def join(items: list[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def place_phrase(areas: list[Area], single_country: bool = False) -> str:
    """'most parts of South Sudan, northern parts of Ethiopia and isolated areas in ...'"""
    most = [a.country for a in areas if a.share >= MOST]
    partial = [
        f"{a.where} parts of {a.country}" if a.where else f"parts of {a.country}"
        for a in areas
        if PARTS <= a.share < MOST
    ]
    isolated = [
        f"{a.where} {a.country}" if a.where else a.country for a in areas if a.share < PARTS
    ]
    pieces = []
    if most:
        pieces.append("most parts of " + join(most))
    pieces += partial
    if isolated:
        both = "both " if len(isolated) == 2 and not single_country else ""
        pieces.append("isolated areas in " + both + join(isolated))
    return join(pieces)


@dataclass(frozen=True)
class Focus:
    country: str
    rainfall_class: str
    share: float  # of the country's cells in that class
    region_share: float  # of all the region's cells
    why: str


def _percent(share: float) -> str:
    return f"{share * 100:.0f}%" if share >= 0.01 else "under 1%"


def country_focus(grid: Grid, masks: dict[str, np.ndarray]) -> Focus | None:
    """The member state whose outlook stands out most this week.

    The heaviest rainfall class present over a meaningful area decides (heavy, then
    moderate, then light); among the countries with that class, the one where it covers
    the largest share of the country is the focus. The reason is written out.
    """
    finite = np.isfinite(grid.values)
    region = np.zeros(grid.values.shape, dtype=bool)
    for mask in masks.values():
        region |= mask & finite
    region_total = max(int(region.sum()), 1)
    for name, low, high in CLASSES:
        inside = finite & (grid.values >= low) & (grid.values < high)
        shares = {}
        for country, mask in masks.items():
            cells = mask & finite
            total, count = int(cells.sum()), int((cells & inside).sum())
            if total and count >= MIN_CELLS and count / total >= MIN_SHARE:
                shares[country] = count / total
        if not shares:
            continue
        country = max(sorted(shares), key=lambda c: shares[c])
        region_share = int((region & inside).sum()) / region_total
        others = len(shares) - 1
        why = (
            f"{country} is this week's country focus: {_percent(shares[country])} of its area "
            f"is expected to receive {CLASS_WORDS[name]}, "
            + (
                f"the largest share of the {others + 1} member states where it occurs"
                if others
                else "the only member state where it occurs over a wide area"
            )
            + f" (across the region: {_percent(region_share)})."
        )
        return Focus(country, name, shares[country], region_share, why)
    return None


def rainfall_bullets(
    grid: Grid, masks: dict[str, np.ndarray], leads: dict[str, str], where: str = REGION
) -> list[tuple[str, str]]:
    bullets = []
    for name, low, high in CLASSES:
        areas = class_areas(grid, masks, low, high)
        if areas:
            text = " expected over " + place_phrase(areas, single_country=len(masks) == 1) + "."
        else:
            text = f" not expected over {where}."
        bullets.append((leads[name], text))
    return bullets


# ---------------------------------------------------------------- sections


def _paragraphs(items: list[tuple[str, str]]) -> dict[str, list[str]]:
    return {"text": [lead + rest for lead, rest in items], "leads": [lead for lead, _ in items]}


def _day(value: str | datetime) -> str:
    day = datetime.fromisoformat(value) if isinstance(value, str) else value
    return f"{day.day} {day:%B %Y}"


def country_rows(inputs: BulletinInputs) -> list[dict[str, Any]]:
    """Each member state's Week-2 rainfall (issued layer), wettest first."""
    rows = []
    for row in inputs.interpretation.get("countries", []):
        mean = row.get("forecast_mean_mm")
        if mean is None:
            continue
        rows.append(
            {
                "country": row["country"],
                "mean_mm": round(float(mean), 1),
                "median_mm": round(float(row.get("forecast_median_mm") or 0.0), 1),
                "max_mm": round(float(row.get("forecast_max_mm") or 0.0), 1),
            }
        )
    return sorted(rows, key=lambda r: (-r["mean_mm"], r["country"]))


def about_lines(inputs: BulletinInputs) -> list[tuple[str, str]]:
    """Where the forecast comes from, for the bulletin's last section."""
    facts = inputs.interpretation
    start, end = _window(inputs)
    last_day = end - timedelta(days=1)  # the window ends at 00 UTC of the next day
    run = _day(facts["initialization"]) if facts.get("initialization") else ""
    method = facts.get("method", {})
    lines = [
        (
            "Forecast:",
            f" total rainfall from {_day(start)} to {_day(last_day)} (days 8 to 14), from the "
            "ECMWF ensemble" + (f" of {run}, 00 UTC" if run else "") + ".",
        ),
        (
            "Method:",
            " the ensemble-mean rainfall corrected for ECMWF's known biases, cell by cell, "
            "with ICPAC's multiplicative bias correction (MBC), on a 0.05 degree (about 5 km) "
            "grid."
            if method.get("label") == "MBC"
            else f" {method.get('description') or method.get('label', 'the issued forecast')}.",
        ),
        (
            "Verification:",
            " each week is compared with CHIRPS observed rainfall once the week has passed."
            if earlier_wording()
            else " each week is compared with observed rainfall (CHIRPS, ARC 2.0, RFE 2.0 and"
            " GPM IMERG) once the week has passed.",
        ),
        (
            "Issued by:",
            " the IGAD Climate Prediction and Applications Centre (ICPAC), www.icpac.net.",
        ),
    ]
    if facts.get("input", {}).get("synthetic"):
        lines.insert(0, ("Test only:", " synthetic input, not a forecast of real weather."))
    return lines


LAYER_WORDS = {"raw": "raw ECMWF", "mbc": "MBC", "hybrid": "MBC + AI/ML"}


def _signed(value: float) -> str:
    return f"{value:+.1f}".replace("+0.0", "0.0").replace("-0.0", "0.0")


def last_week_lines(inputs: BulletinInputs) -> list[tuple[str, str]]:
    """How the latest verified week's forecast compared with observed rainfall: the regional
    means, RMSE, mean error (bias) and correlation of the issued layer, the gain over raw
    ECMWF, and the member states it matched best and least well."""
    previous = inputs.previous
    if not previous:
        return []
    layer = previous["layer"]
    metrics = previous["domain"].get(layer)
    if not metrics:
        return []
    period = period_label(previous["valid_start"], previous["valid_end"])
    observed = previous.get("observed", "CHIRPS")
    lines = [
        (
            f"Week of {period}:",
            f" the {LAYER_WORDS.get(layer, layer)} forecast gave a regional mean of "
            f"{metrics['forecast_mean']:.1f} mm; {observed} observed "
            f"{metrics['observed_mean']:.1f} mm.",
        )
    ]
    error = (
        f" RMSE {metrics['rmse']:.1f} mm, mean error {_signed(metrics['bias'])} mm"
        + (
            f", correlation {metrics['correlation']:.2f}"
            if metrics.get("correlation") is not None
            else ""
        )
        + "."
    )
    raw = previous["domain"].get("raw")
    if raw and layer != "raw" and raw.get("rmse"):
        change = (1 - metrics["rmse"] / raw["rmse"]) * 100
        error += f" Raw ECMWF: RMSE {raw['rmse']:.1f} mm, so the correction " + (
            f"cut the error by {change:.0f}%." if change >= 0.5 else "did not reduce it."
        )
    lines.append(("Error:", error))
    others = [
        f"{held['name']} RMSE {held['domain'][layer]['rmse']:.1f} mm (observed "
        f"{held['domain'][layer]['observed_mean']:.1f} mm)"
        for held in previous.get("references") or []
        if (held.get("domain") or {}).get(layer, {}).get("rmse") is not None
    ]
    if others:
        lines.append(("Other observations:", " " + "; ".join(others) + "."))
    countries = {
        name: by_layer[layer]
        for name, by_layer in (previous.get("countries") or {}).items()
        if by_layer.get(layer) and by_layer[layer].get("rmse") is not None
    }
    if len(countries) >= 2:
        best = min(countries, key=lambda c: countries[c]["rmse"])
        worst = max(countries, key=lambda c: countries[c]["rmse"])
        lines.append(
            (
                "By country:",
                f" closest in {best} (RMSE {countries[best]['rmse']:.1f} mm), largest error "
                f"in {worst} (RMSE {countries[worst]['rmse']:.1f} mm).",
            )
        )
    return lines


def _scores(metrics: dict[str, Any]) -> str:
    text = f"RMSE {metrics['rmse']:.1f} mm"
    if metrics.get("mae") is not None:
        text += f" · MAE {metrics['mae']:.1f} mm"
    return text


def _missed(metrics: dict[str, Any]) -> str:
    """The forecast's scores in words: its average miss, then RMSE."""
    text = f"RMSE {metrics['rmse']:.1f} mm"
    if metrics.get("mae") is not None:
        text = f"off by {metrics['mae']:.1f} mm on average (MAE) · " + text
    return text


def _wettest(previous: dict[str, Any], layer: str) -> str:
    """The member state where the most rain was observed, from the per-country scores."""
    observed = {
        name: by_layer[layer]["observed_mean"]
        for name, by_layer in (previous.get("countries") or {}).items()
        if (by_layer.get(layer) or {}).get("observed_mean") is not None
    }
    if not observed:
        return ""
    name = max(observed, key=lambda c: observed[c])
    return f" · wettest {name} ({observed[name]:.1f} mm)"


def _gap(scored: dict[str, Any], forecast_mean: float | None) -> str:
    """How much more or less fell than was forecast, over the region."""
    forecast_mean = scored.get("forecast_mean", forecast_mean)
    if forecast_mean is None:
        return ""
    gap = forecast_mean - scored["observed_mean"]
    if abs(gap) < 0.05:
        return " · as much as forecast"
    return f" · {abs(gap):.1f} mm {'less' if gap > 0 else 'more'} than forecast"


def last_week_figures(previous: dict[str, Any] | None) -> list[dict[str, Any]]:
    """The maps of the last verified week: its issued forecast, captioned with its scores
    against the observation of record, then each observation that scored it, captioned with
    its observed mean and the forecast's scores against it."""
    if not previous:
        return []
    layer = str(previous.get("layer") or "")
    metrics = (previous.get("domain") or {}).get(layer)
    if not layer or not metrics or not previous.get("forecast_id"):
        return []
    observed = previous.get("observed", "CHIRPS")
    words = LAYER_WORDS.get(layer, layer)
    figures = [
        {
            "kind": "forecast",
            "forecast_id": previous["forecast_id"],
            "layer": layer,
            "caption": (
                f"Forecast · {words} · {_scores(metrics)} (against {observed})"
                if wording_before("icpac-weekly-v5")
                else f"Forecast · {words} · "
                + (
                    f"mean {metrics['forecast_mean']:.1f} mm · "
                    if metrics.get("forecast_mean") is not None
                    else ""
                )
                + (_scores(metrics) if wording_before("icpac-weekly-v6") else _missed(metrics))
            ),
        }
    ]
    sources = [(previous.get("observed_source") or "chirps", observed, metrics)] + [
        (held.get("source"), held.get("name"), (held.get("domain") or {}).get(layer))
        for held in previous.get("references") or []
    ]
    for source, name, scored in sources:
        if not source or not scored or scored.get("rmse") is None:
            continue
        figures.append(
            {
                "kind": "observed",
                "forecast_id": previous["forecast_id"],
                "source": source,
                "caption": (
                    f"Observed · {name} · mean {scored['observed_mean']:.1f} mm · {_scores(scored)}"
                    if wording_before("icpac-weekly-v6")
                    else f"Observed · {name} · mean {scored['observed_mean']:.1f} mm"
                    + (_wettest(previous, layer) if source == "chirps" else "")
                    + _gap(scored, metrics.get("forecast_mean"))
                ),
            }
        )
    return figures


def correction_rows(inputs: BulletinInputs) -> list[dict[str, Any]]:
    """Each member state's mean rainfall before and after the correction (raw, MBC and the
    issued layer), wettest raw first."""
    rows = []
    for row in inputs.interpretation.get("countries", []):
        raw, issued = row.get("raw_mean_mm"), row.get("forecast_mean_mm")
        if raw is None or issued is None:
            continue
        ml = row.get("hybrid_minus_mbc_mean_mm")
        mbc = issued - ml if (primary(inputs) == "hybrid" and ml is not None) else None
        rows.append({"country": row["country"], "raw": raw, "mbc": mbc, "issued": issued})
    return sorted(rows, key=lambda r: -r["raw"])


def correction_chart(inputs: BulletinInputs) -> bytes | None:
    """What the correction changed, as a bar chart of the member states' mean rainfall:
    raw ECMWF, MBC and the issued forecast side by side."""
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure

    rows = correction_rows(inputs)
    if not rows:
        return None
    layer = primary(inputs)
    series = [("raw", "ECMWF model (uncorrected)", "#2A78D6")]
    if any(r["mbc"] is not None for r in rows):
        series.append(("mbc", "After the monthly correction", "#E0802F"))
    series.append(("issued", f"This forecast ({LAYER_WORDS.get(layer, layer)})", "#1BAF7A"))
    figure = Figure(figsize=(8.0, 4.6), dpi=150)
    FigureCanvasAgg(figure)
    axes = figure.add_subplot(111)
    width = 0.8 / len(series)
    names = [r["country"] for r in rows]
    for i, (key, label, color) in enumerate(series):
        values = [r[key] if r[key] is not None else np.nan for r in rows]
        positions = [j + (i - (len(series) - 1) / 2) * width for j in range(len(rows))]
        axes.bar(positions, values, width, label=label, color=color)
    axes.set_xticks(range(len(rows)))
    axes.set_xticklabels(names, rotation=35, ha="right", fontsize=9)
    axes.set_ylabel("Mean Week-2 rainfall (mm)", fontsize=9)
    axes.set_title(
        f"This forecast compared with the ECMWF model, {map_period(inputs)}", fontsize=11
    )
    axes.spines[["top", "right"]].set_visible(False)
    axes.grid(axis="y", color="#DDDDDD", linewidth=0.6)
    axes.set_axisbelow(True)
    axes.legend(frameon=False, fontsize=9)
    figure.tight_layout()
    output = io.BytesIO()
    figure.savefig(output, format="png", facecolor="white")
    return output.getvalue()


def correction_lines(inputs: BulletinInputs) -> list[tuple[str, str]]:
    """Why the issued forecast differs from the ECMWF model, in plain words: which way the
    model usually errs at this time of year (from the MBC step, which corrects exactly that
    2005-2021 error), the region's total before and after, the member states it changed
    most, how much the AI/ML step added, and which figures to use."""
    facts = inputs.interpretation
    layer = primary(inputs)
    means = facts.get("domain_mean_mm") or {}
    raw, issued, mbc = means.get("raw"), means.get(layer), means.get("mbc")
    if raw is None or issued is None:
        return []
    base = mbc if mbc is not None else issued
    if abs(base - raw) < 0.05 * max(raw, 1.0):
        habit = (
            "In past years (2005–2021) the ECMWF model's Week-2 rain was about right at this "
            "time of year"
        )
    else:
        habit = (
            f"In past years (2005–2021) the ECMWF model forecast "
            f"{'more' if base < raw else 'less'} Week-2 rain than fell at this time of year, "
            f"so this forecast {'lowers' if base < raw else 'raises'} it"
        )
    change = (
        f"{abs(issued - raw) / raw * 100:.0f}% {'less' if issued < raw else 'more'}"
        if raw
        else f"{issued - raw:+.1f} mm"
    )
    lines = [
        (
            "Why it differs:",
            f" {habit}. Across the region the week's average goes from {raw:.1f} mm "
            f"(ECMWF model) to {issued:.1f} mm (this forecast), {change}.",
        )
    ]
    rows = [r for r in facts.get("countries", []) if r.get("raw_mean_mm") is not None]
    moved = sorted(rows, key=lambda r: -abs(r["forecast_mean_mm"] - r["raw_mean_mm"]))[:3]
    changes = [
        f"{r['country']} {r['raw_mean_mm']:.1f} → {r['forecast_mean_mm']:.1f} mm"
        for r in moved
        if abs(r["forecast_mean_mm"] - r["raw_mean_mm"]) >= 0.5
    ]
    if changes:
        lines.append(
            ("Largest changes:", " " + "; ".join(changes) + " (ECMWF model → this forecast).")
        )
    if layer == "hybrid":
        ml = [r for r in rows if r.get("hybrid_minus_mbc_mean_mm") is not None]
        if ml:
            top = max(ml, key=lambda r: abs(r["hybrid_minus_mbc_mean_mm"]))
            step = top["hybrid_minus_mbc_mean_mm"]
            size = "small" if abs(step) < 5 else "notable"
            lines.append(
                (
                    "Machine-learning step:",
                    f" after the monthly correction, it made {size} changes; the largest is "
                    f"{abs(step):.1f} mm {'less' if step < 0 else 'more'} in {top['country']}.",
                )
            )
    lines.append(
        (
            "Which to use:",
            " the corrected figures of this bulletin; the ECMWF model's are shown only to "
            "explain the change.",
        )
    )
    return lines


def chance_lines(inputs: BulletinInputs, masks: dict[str, np.ndarray]) -> list[tuple[str, str]]:
    """Where most ensemble members agree on heavier rain: the share of each member state's
    area where at least half of the members exceed 25 and 50 mm in the week. Forecasts made
    before the members' counts were kept have none."""
    layer = primary(inputs)
    with ncio.open_dataset(inputs.package / "forecast.nc") as dataset:
        name = f"members_above_{layer}"
        if name not in dataset:
            return []
        counts = np.asarray(dataset[name].values)
        thresholds = [float(t) for t in dataset["threshold_mm"].values]
        members = int(dataset.attrs.get("probability_members") or dataset[name].attrs["members"])
        weights = np.broadcast_to(
            np.cos(np.deg2rad(dataset["latitude"].values))[:, None], counts.shape[1:]
        )
    if members < 2:
        return []
    likely = counts * 2 >= members  # at least half of the members
    lines = []
    covered = False
    for country, mask in masks.items():
        shares = {}
        for threshold in (25.0, 50.0):
            if threshold not in thresholds:
                continue
            index = thresholds.index(threshold)
            selected = mask & (counts[index] >= 0) & (counts[index] <= members)
            if not selected.any():
                continue
            covered = True
            shares[threshold] = float(
                np.average(likely[index][selected], weights=weights[selected]) * 100
            )
        if shares.get(25.0, 0.0) >= 5:
            above_50 = shares.get(50.0, 0.0)
            lines.append(
                (
                    f"{country}:",
                    f" above 25 mm over {shares[25.0]:.0f}% of its area"
                    + (f", above 50 mm over {above_50:.0f}%" if above_50 >= 1 else "")
                    + ".",
                )
            )
    lines.sort(key=lambda line: -float(line[1].split(" over ")[1].split("%")[0]))
    if not covered:
        return []
    if not lines:
        return [
            (
                "Region:",
                f" in no member state do at least half of the {members} members give more "
                "than 25 mm over 5% of its area.",
            )
        ]
    return [
        (
            "How to read:",
            f" where at least half of the {members} ensemble members agree; a single "
            "best estimate (the maps) can hide this spread. Area shares use latitude weights "
            "over cells with member counts; this agreement is uncalibrated.",
        ),
        *lines[:6],
    ]


def sections(inputs: BulletinInputs) -> list[dict[str, Any]]:
    grid = read_layer(inputs)
    masks = country_masks(grid)
    regional = rainfall_bullets(grid, masks, LEADS)
    focus = country_focus(grid, masks)
    focus_bullets = (
        rainfall_bullets(grid, {focus.country: masks[focus.country]}, COUNTRY_LEADS, focus.country)
        if focus
        else []
    )
    # The headline repeats the most significant rainfall statement of the week.
    headline = next(
        (b for b in regional if " not expected" not in b[1]),
        ("Rainfall", " is not expected over the region."),
    )
    rows = country_rows(inputs)
    result: list[dict[str, Any]] = [
        {"key": "headline", "title": "Headline", **_paragraphs([headline])},
        {
            "key": "decision_support",
            "title": "Decision-Support Note",
            **_paragraphs([("Decision-Support Note:", " " + DECISION_NOTE)]),
        },
        {
            "key": "rainfall",
            "title": "Total Rainfall",
            **_paragraphs(regional),
            "map_layer": primary(inputs),
        },
    ]
    if rows:
        result.append(
            {
                "key": "countries",
                "title": "Rainfall by Country",
                **_paragraphs(
                    [
                        (
                            f"{r['country']}:",
                            f" mean {r['mean_mm']:.1f} mm, median {r['median_mm']:.1f} mm, "
                            f"highest {r['max_mm']:.1f} mm.",
                        )
                        for r in rows
                    ]
                ),
                "rows": rows,
            }
        )
    if focus:
        result.append(
            {
                "key": "focus",
                "title": f"Country Focus: {focus.country}",
                "country": focus.country,
                "why": focus.why,
                **_paragraphs(focus_bullets),
                "map_layer": primary(inputs),
                "map_country": focus.country,
            }
        )
    # Two sections a deterministic, bias-corrected forecast needs: what the correction did,
    # and how far the ensemble agrees (the first step towards probabilities).
    if correction := correction_lines(inputs):
        result.append(
            {
                "key": "correction",
                "title": "Why This Forecast Differs from the ECMWF Model",
                "extra": True,
                **_paragraphs(correction),
                "chart": "correction",
            }
        )
    if last_week := last_week_lines(inputs):
        result.append(
            {
                "key": "last_week",
                "title": "How Last Week's Forecast Did",
                "extra": True,
                **_paragraphs(last_week),
                "figures": last_week_figures(inputs.previous),
            }
        )
    if chances := chance_lines(inputs, masks):
        result.append(
            {
                "key": "chances",
                "title": "Where the Ensemble Agrees on Heavier Rain",
                "extra": True,
                **_paragraphs(chances),
            }
        )
    result.append(
        {"key": "about", "title": "About this Forecast", **_paragraphs(about_lines(inputs))}
    )
    return result


# ---------------------------------------------------------------- maps


METHOD_NOTES = {"MBC": "ECMWF ensemble + MBC", "RAW": "ECMWF ensemble, raw"}


def map_label(
    model_id: str,
    status: str | None,
    synthetic: bool,
    forecast_id: str,
    method: str | None = None,
    model_name: str | None = None,
    version: str | None = None,
) -> str:
    """The one-line note under a map: what it shows, in words, with the model's name and
    version. The review state and the forecast's record belong to the bulletin and the
    service, not to the picture."""
    parts = []
    if synthetic:
        parts.append("SYNTHETIC TEST INPUT - NOT REAL WEATHER")
    note = METHOD_NOTES.get((method or "").upper())
    if note is None:
        role = " (experimental model)" if status not in IN_USE else ""
        if earlier_wording():
            role = "" if status == "production" else " (candidate model)"
            if status == "experimental":
                role = " (experimental model)"
        named = f"{model_name} {version}".strip() if model_name else "MBC + AI/ML"
        note = f"ECMWF ensemble + {named}{role}"
    parts.append(note)
    return " · ".join(parts)


def map_note(inputs: BulletinInputs, method: str | None = None) -> str:
    facts = inputs.interpretation
    return map_label(
        facts["model"]["model_id"],
        facts["model"].get("status"),
        facts["input"]["synthetic"],
        inputs.forecast_id,
        method,
        facts["model"].get("model_name"),
        facts["model"].get("version"),
    )


def rainfall_map(
    field: maps.Field,
    valid_start: str,
    valid_end: str,
    layer: str,
    note: str,
    country: str | None = None,
    primary: bool = False,
) -> bytes:
    """A Week-2 rainfall layer (raw, MBC or hybrid) as a reference-style map; the layer the
    forecast is issued from carries the plain template title."""
    if layer not in LAYER_NAMES:
        raise ValueError("Weekly rainfall maps support hybrid, mbc and raw")
    period = period_label(valid_start, valid_end, "%b")
    title = MAP_TITLES["rainfall"].format(period=period) + ("" if primary else LAYER_NAMES[layer])
    return weekly_maps.render(title, field, country=country, note=note)


def rainfall_png(
    inputs: BulletinInputs,
    layer: str | None = None,
    country: str | None = None,
    note: str | None = None,
) -> bytes:
    """A rainfall layer as a reference-style map; ``note`` replaces the line under it (the
    bulletin's maps have none, as in the reference)."""
    layer = layer or primary(inputs)
    if layer not in LAYER_NAMES:
        raise ValueError("Weekly rainfall maps support hybrid, mbc and raw")
    if layer not in inputs.interpretation.get("layers", LAYER_NAMES):
        raise ValueError(f"This forecast has no {layer} layer")
    grid = read_layer(inputs, layer)
    field = maps.Field(layer, grid.values, grid.latitude, grid.longitude)
    is_primary = layer == primary(inputs)
    method = inputs.interpretation["method"]["label"] if is_primary else layer.upper()
    facts = inputs.interpretation
    return rainfall_map(
        field,
        facts["valid_start"],
        facts["valid_end"],
        layer,
        map_note(inputs, method) if note is None else note,
        country,
        primary=is_primary,
    )


def category_png(inputs: BulletinInputs, country: str | None = None) -> bytes:
    """The forecast compared with normal: below, near or above normal for the 2005-2021
    climatology of the initialisation month, and "often dry" where no category can be
    given. Raises ValueError when the forecast was made without the climatology."""
    with ncio.open_dataset(inputs.package / "forecast.nc") as dataset:
        if "tercile_category" not in dataset or "climatology_mean" not in dataset:
            raise ValueError("This forecast was made without the Week-2 climatology")
        category = np.array(dataset["tercile_category"].values, dtype=float)
        normal = np.array(dataset["climatology_mean"].values, dtype=float)
        latitude = np.array(dataset.latitude.values, dtype=float)
        longitude = np.array(dataset.longitude.values, dtype=float)
    values = np.where(np.isfinite(category), category, np.where(np.isfinite(normal), 3.0, np.nan))
    facts = inputs.interpretation
    period = period_label(facts["valid_start"], facts["valid_end"], "%b")
    return weekly_maps.render(
        f"Week-2 rainfall compared with normal, {period}",
        maps.Field("category", values, latitude, longitude),
        scale=weekly_maps.CATEGORY,
        country=country,
        note=map_note(inputs, facts["method"]["label"]),
    )


def normal_png(inputs: BulletinInputs, country: str | None = None) -> bytes:
    """What is normal for the forecast's week: the CHIRPS mean Week-2 total of the
    climatology the forecast was compared with, on the forecast's colour scale. Raises
    ValueError when the forecast was made without the climatology."""
    with ncio.open_dataset(inputs.package / "forecast.nc") as dataset:
        if "climatology_mean" not in dataset:
            raise ValueError("This forecast was made without the Week-2 climatology")
        normal = np.array(dataset["climatology_mean"].values, dtype=float)
        latitude = np.array(dataset.latitude.values, dtype=float)
        longitude = np.array(dataset.longitude.values, dtype=float)
    facts = inputs.interpretation
    period = period_label(facts["valid_start"], facts["valid_end"], "%b")
    years = (facts.get("anomaly") or {}).get("period") or "CHIRPS"
    return weekly_maps.render(
        f"Normal rainfall (mm) for {period}",
        maps.Field("normal", normal, latitude, longitude),
        country=country,
        note=f"CHIRPS mean, {years}",
    )


def fit_reference_figure(source: bytes, generated: bytes, image_format: str = "PNG") -> bytes:
    """Pad a generated map to the reference picture's aspect ratio, keeping its resolution,
    so it fills the reference's unchanged Word figure box."""
    with Image.open(io.BytesIO(source)) as original, Image.open(io.BytesIO(generated)) as image:
        aspect = original.width / original.height
        width, height = image.size
        if abs(width / height - aspect) < 1e-3:
            canvas = image.convert("RGB")
        else:
            size = (
                (width, round(width / aspect))
                if width / height > aspect
                else (round(height * aspect), height)
            )
            canvas = Image.new("RGB", size, "white")
            canvas.paste(image.convert("RGB"), ((size[0] - width) // 2, (size[1] - height) // 2))
        output = io.BytesIO()
        canvas.save(output, format=image_format)
        return output.getvalue()
