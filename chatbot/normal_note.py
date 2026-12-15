"""One or two sentences on how a forecast compares with normal, for the forecast page.

The comparison is computed by the forecast service (climate_engine/operational/
climatology.py): the region's Week-2 total against its 2005-2021 normal, the shares of the
region below, near and above normal or often dry, and each country's category. The AI
service only words those facts; every number it writes must be one of them and the text
must pass the tone check, otherwise the computed sentence is shown.
"""

from __future__ import annotations

import json
from typing import Any

from chatbot import agent
from chatbot.tone import TONE_RULES, tidy, tone_problems

MONTHS = ("January February March April May June July August September October "
          "November December").split()  # fmt: skip
MAX_WORDS = 95

SYSTEM = (
    "You are an ICPAC forecaster telling farmers, water managers and disaster officers how "
    "next week's rainfall compares with what is normal for this time of year. Write at most "
    "three plain sentences, at most 80 words in all: say where rain is expected to be above "
    "normal, where below normal, and that the areas marked often dry usually get little or no "
    "rain in this week of the year. Name the week by its dates (forecast_week), never by a "
    "different month. When the archive facts show the forecast was too wet in most recent "
    "verified weeks, add that an above-normal signal may be overstated, with those numbers. Use only the countries and numbers given, written as given. "
    "Return the sentences only.\n\n" + TONE_RULES
)

_cache: dict[str, dict[str, str]] = {}


def archive_facts(history: dict[str, Any] | None, limit: int = 8) -> dict[str, Any]:
    """How the issued forecast did in the most recent verified weeks of the archive: how
    many weeks were too wet, and the mean bias (forecast minus CHIRPS) over the region."""
    weeks = [w for w in (history or {}).get("weeks") or []][-limit:]
    biases = []
    for week in weeks:
        bias = week.get(f"{week.get('issued_layer') or 'mbc'}_bias_mm")
        if isinstance(bias, (int, float)):
            biases.append(float(bias))
    if not biases:
        return {}
    return {
        "recent_weeks_verified": len(biases),
        "recent_weeks_too_wet": sum(b > 0.5 for b in biases),
        "recent_mean_bias_mm": round(sum(biases) / len(biases), 1),
    }


def facts(detail: dict[str, Any], history: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """The comparison as facts, with the archive's recent record; None when the forecast
    was made without the climatology."""
    interpretation = detail.get("interpretation") or {}
    anomaly = interpretation.get("anomaly") or {}
    category = interpretation.get("category") or {}
    if anomaly.get("status") != "available" or category.get("status") != "available":
        return None
    groups: dict[str, list[str]] = {"above normal": [], "below normal": [], "near normal": []}
    countries = []
    for row in detail.get("countries") or []:
        a, c = row.get("anomaly") or {}, row.get("category") or {}
        if a.get("status") != "available":
            continue
        dominant = c.get("dominant")
        if dominant in groups:
            groups[dominant].append(row["country"])
        countries.append({"country": row["country"], "category": dominant,
                          "percent_of_normal": a.get("percent_of_normal")})  # fmt: skip
    normal = float(anomaly["normal_mm"])
    month = int(anomaly.get("month") or 0)
    week = _week(detail)
    return {
        "normal_period": anomaly.get("period"),
        # The week the forecast is for; the normal is that week's, or (earlier climatology)
        # that of the month the forecast was issued in.
        "forecast_week": week,
        "normal_for": (
            f"the week of {week}"
            if anomaly.get("basis") == "valid_week" or not 1 <= month <= 12
            else f"forecasts issued in {MONTHS[month - 1]}"
        ),
        "region_forecast_mm": round(normal + float(anomaly["anomaly_mm"]), 1),
        "region_normal_mm": round(normal, 1),
        "region_percent_of_normal": anomaly.get("percent_of_normal"),
        "region_above_normal_pct": round(float(category.get("above_pct") or 0)),
        "region_near_normal_pct": round(float(category.get("near_pct") or 0)),
        "region_below_normal_pct": round(float(category.get("below_pct") or 0)),
        "region_often_dry_pct": round(float(category.get("no_category_pct") or 0)),
        "countries_above_normal": groups["above normal"],
        "countries_below_normal": groups["below normal"],
        "countries_near_normal": groups["near normal"],
        "countries": countries,
        **archive_facts(history),
    }


def _list(names: list[str]) -> str:
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def _week(detail: dict[str, Any]) -> str | None:
    """'6–12 December' from the forecast's valid dates."""
    from datetime import date

    try:
        start = date.fromisoformat(str(detail.get("valid_start"))[:10])
        end = date.fromisoformat(str(detail.get("valid_end"))[:10])
    except ValueError:
        return None
    if start.month == end.month:
        return f"{start.day}–{end.day} {MONTHS[end.month - 1]}"
    return f"{start.day} {MONTHS[start.month - 1]} – {end.day} {MONTHS[end.month - 1]}"


def computed(f: dict[str, Any]) -> str:
    """The sentences without the AI service."""
    first = (
        f"Across the region about {f['region_forecast_mm']:.1f} mm is expected over the week, "
        f"against a {f['normal_period']} normal of {f['region_normal_mm']:.1f} mm"
    )
    if f["region_percent_of_normal"] is not None:
        first += f" ({f['region_percent_of_normal']}% of normal)"
    parts = []
    if f["countries_above_normal"]:
        parts.append(f"above normal in {_list(f['countries_above_normal'])}")
    if f["countries_below_normal"]:
        parts.append(f"below normal in {_list(f['countries_below_normal'])}")
    if f["countries_near_normal"]:
        parts.append(f"near normal in {_list(f['countries_near_normal'])}")
    second = ("Rain is mostly " + "; ".join(parts) + ". ") if parts else ""
    text = (
        f"{first}. {second}{f['region_often_dry_pct']}% of the region is often dry at this "
        "time of year and gets no category."
    )
    n, wet = f.get("recent_weeks_verified"), f.get("recent_weeks_too_wet")
    if n and wet is not None and wet > n / 2:
        text += (
            f" The forecast was too wet in {wet} of the last {n} verified weeks "
            f"(by {f['recent_mean_bias_mm']:.1f} mm on average), so above-normal may be "
            "overstated."
        )
    return text


def _known(f: dict[str, Any]) -> list[float]:
    numbers = [float(v) for v in f.values() if isinstance(v, (int, float)) and v is not None]
    numbers += [float(c["percent_of_normal"]) for c in f["countries"]
                if c.get("percent_of_normal") is not None]  # fmt: skip
    numbers += [float(y) for y in str(f.get("normal_period") or "").replace("–", "-").split("-")
                if y.isdigit()]  # fmt: skip
    return numbers


def problems(text: str, f: dict[str, Any]) -> list[str]:
    issues = []
    if missing := agent.unsupported_numbers(text, _known(f)):
        issues.append("numbers not in the facts: " + ", ".join(missing))
    if len(text.split()) > MAX_WORDS:
        issues.append("too long")
    if text.count(". ") > 2 or "\n" in text:
        issues.append("more than three sentences")
    issues += tone_problems(text)
    return issues


def explain(
    detail: dict[str, Any], model: Any = None, history: dict[str, Any] | None = None
) -> dict[str, str] | None:
    """{text, by}: the AI service's sentences when they pass every check, else computed.
    None when the forecast was not compared with normal."""
    f = facts(detail, history)
    if f is None:
        return None
    key = json.dumps(f, sort_keys=True)
    if key in _cache:
        return _cache[key]
    result = {"text": computed(f), "by": "computed"}
    model = model or agent.chat_model()
    if model is not None:
        note = ""
        for _attempt in range(2):
            prompt = "Facts: " + json.dumps(f) + (f"\n\nFix: {note}" if note else "")
            try:
                reply = model.respond(SYSTEM, [{"role": "user", "text": prompt}], [])
            except Exception:  # the computed sentences stand
                break
            text = tidy(reply.text.strip().strip('"'))
            issues = problems(text, f)
            if not issues:
                result = {"text": text, "by": getattr(model, "label", "AI")}
                break
            note = "; ".join(issues)
    _cache[key] = result
    return result
