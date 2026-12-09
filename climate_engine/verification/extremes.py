"""Did the forecast catch the heavy rain? Extreme-event scores of one verified week.

For a forecast field and the observed Week-2 total on the same cells (domain order,
cos-latitude weights), three views of heavy rain:

- fixed thresholds (50 and 100 mm in the week): the observed and forecast area above each,
  the share of the observed area the forecast caught (hit rate, POD), the share of the
  forecast area where it did not happen (false-alarm ratio), the frequency bias and the
  critical success index;
- the place's own extreme: observed above the cell's 90th percentile for the month
  (2005-2021 CHIRPS climatology, where it is at least 1 mm), with the same scores;
- the wettest 1% of the observed area: its mean observed and forecast rainfall, so the
  size of the underforecast of the peaks is plain.

Area shares are cos-latitude weighted. A threshold with no observed or no forecast cell
gives None for the scores that divide by it, never a made-up zero.
"""

from __future__ import annotations

from typing import Any

import numpy as np

THRESHOLDS_MM = (50.0, 100.0)
PEAK_SHARE = 0.01


def _share(mask: np.ndarray, weights: np.ndarray) -> float:
    return float(weights[mask].sum() / weights.sum()) if weights.sum() else 0.0


def contingency(
    forecast: np.ndarray, observed: np.ndarray, event_f: np.ndarray, event_o: np.ndarray,
    weights: np.ndarray,
) -> dict[str, Any]:  # fmt: skip
    """Area-weighted scores of one event definition over the cells both fields hold."""
    held = np.isfinite(forecast) & np.isfinite(observed)
    w = weights[held]
    f, o = event_f[held], event_o[held]
    total = float(w.sum())
    hits, misses, false = (float(w[f & o].sum()), float(w[~f & o].sum()), float(w[f & ~o].sum()))
    observed_area, forecast_area = hits + misses, hits + false

    def ratio(a: float, b: float) -> float | None:
        return round(a / b, 3) if b > 0 else None

    return {
        "observed_area_pct": round(100 * observed_area / total, 2) if total else 0.0,
        "forecast_area_pct": round(100 * forecast_area / total, 2) if total else 0.0,
        "hit_rate": ratio(hits, observed_area),
        "false_alarm_ratio": ratio(false, forecast_area),
        "frequency_bias": ratio(forecast_area, observed_area),
        "critical_success_index": ratio(hits, hits + misses + false),
    }


def peaks(forecast: np.ndarray, observed: np.ndarray, weights: np.ndarray) -> dict[str, Any]:
    """Mean observed and forecast rain over the wettest 1% of the observed area."""
    held = np.isfinite(forecast) & np.isfinite(observed)
    if not held.any():
        return {}
    o, f, w = observed[held], forecast[held], weights[held]
    order = np.argsort(-o)
    cumulative = np.cumsum(w[order]) / w.sum()
    top = order[: max(1, int(np.searchsorted(cumulative, PEAK_SHARE)) + 1)]
    observed_mm = float(np.average(o[top], weights=w[top]))
    forecast_mm = float(np.average(f[top], weights=w[top]))
    return {
        "wettest_share_pct": round(100 * PEAK_SHARE, 1),
        "observed_mm": round(observed_mm, 1),
        "forecast_mm": round(forecast_mm, 1),
        "forecast_share_of_observed_pct": round(100 * forecast_mm / observed_mm)
        if observed_mm > 0
        else None,
        "observed_max_mm": round(float(o.max()), 1),
        "forecast_max_mm": round(float(f.max()), 1),
    }


def scores(
    forecast: np.ndarray,
    observed: np.ndarray,
    weights: np.ndarray,
    p90: np.ndarray | None = None,
) -> dict[str, Any]:
    """Every extreme-event view of one forecast layer against one observation."""
    out: dict[str, Any] = {"thresholds": {}}
    with np.errstate(invalid="ignore"):
        for threshold in THRESHOLDS_MM:
            out["thresholds"][f"{threshold:g}"] = contingency(
                forecast, observed, forecast >= threshold, observed >= threshold, weights
            )
        if p90 is not None:
            local = np.isfinite(p90) & (p90 >= 1.0)
            out["above_local_p90"] = contingency(
                np.where(local, forecast, np.nan),
                np.where(local, observed, np.nan),
                forecast > p90,
                observed > p90,
                weights,
            )
    out["wettest"] = peaks(forecast, observed, weights)
    return out


def caught(summary: dict[str, Any], threshold: str = "50") -> str:
    """The week in a word: whether the forecast caught heavy rain above ``threshold`` mm."""
    t = (summary.get("thresholds") or {}).get(threshold) or {}
    if not t or (t.get("observed_area_pct") or 0) < 0.1:
        return "no heavy rain observed"
    hit = t.get("hit_rate") or 0.0
    return "caught" if hit >= 0.5 else "partly caught" if hit >= 0.2 else "missed"
