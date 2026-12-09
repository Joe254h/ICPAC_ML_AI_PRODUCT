"""Did last week's forecast catch the heavy rain? One or two sentences for the forecast page.

The facts are the extreme-event scores the forecast service computes for a verified week
(ForecastService.extremes): the area that got 50 and 100 mm or more, the share of it the
forecast caught, its false alarms, how wet the wettest 1% of the area was against the
forecast, and the member states with heavy rain. The AI service only words them; every
number it writes must be one of them and the text must pass the tone check, otherwise the
computed sentences are shown.
"""

from __future__ import annotations

import json
from typing import Any

from chatbot import agent
from chatbot.tone import TONE_RULES, tidy, tone_problems

MAX_WORDS = 70
SYSTEM = (
    "You are an ICPAC forecaster reviewing last week's Week-2 rainfall forecast with "
    "colleagues. In at most two plain sentences (60 words), say whether the forecast caught "
    "the heavy rain (50 mm or more in the week): where it fell, how much of it the forecast "
    "caught, and whether the wettest places got far more than forecast. Be frank when it "
    "was missed. Use only the countries and numbers given, written as given. Return the "
    "sentences only.\n\n" + TONE_RULES
)
_cache: dict[str, dict[str, str]] = {}


def facts(ex: dict[str, Any]) -> dict[str, Any] | None:
    issued = ex.get("issued_layer")
    layer = (ex.get("layers") or {}).get(issued) or {}
    t50 = (layer.get("thresholds") or {}).get("50") or {}
    t100 = (layer.get("thresholds") or {}).get("100") or {}
    peaks = layer.get("wettest") or {}
    if not t50:
        return None

    def pct(value: float | None) -> int | None:
        return None if value is None else round(100 * value)

    countries = [
        {
            "country": c["country"],
            "observed_heavy_area_pct": round(c["observed_area_pct"]),
            "caught_pct": pct(c.get("hit_rate")),
        }
        for c in (ex.get("countries_50mm") or [])
        if c.get("observed_area_pct", 0) >= 1
    ][:4]
    return {
        "week": f"{str(ex.get('valid_start'))[:10]} to {str(ex.get('valid_end'))[:10]}",
        "verdict_50mm": ex.get("verdict_50mm"),
        "observed_50mm_area_pct": round(t50.get("observed_area_pct") or 0, 1),
        "forecast_50mm_area_pct": round(t50.get("forecast_area_pct") or 0, 1),
        "caught_50mm_pct": pct(t50.get("hit_rate")),
        "false_alarm_50mm_pct": pct(t50.get("false_alarm_ratio")),
        "observed_100mm_area_pct": round(t100.get("observed_area_pct") or 0, 1),
        "caught_100mm_pct": pct(t100.get("hit_rate")),
        "wettest_observed_mm": peaks.get("observed_mm"),
        "wettest_forecast_mm": peaks.get("forecast_mm"),
        "wettest_forecast_share_pct": peaks.get("forecast_share_of_observed_pct"),
        "observed_max_mm": peaks.get("observed_max_mm"),
        "forecast_max_mm": peaks.get("forecast_max_mm"),
        "countries_with_heavy_rain": countries,
    }


def computed(f: dict[str, Any]) -> str:
    if f["observed_50mm_area_pct"] < 0.1:
        first = (
            f"No part of the region got 50 mm or more that week; the forecast had "
            f"{f['forecast_50mm_area_pct']}% of the region above 50 mm"
        )
    else:
        caught = (
            f"caught {f['caught_50mm_pct']}% of it"
            if f["caught_50mm_pct"] is not None
            else "did not forecast it"
        )
        where = ", ".join(c["country"] for c in f["countries_with_heavy_rain"][:3])
        first = (
            f"Heavy rain of 50 mm or more fell over {f['observed_50mm_area_pct']}% of the "
            f"region{f' (mostly {where})' if where else ''}, and the forecast {caught}"
        )
    second = ""
    if f.get("wettest_observed_mm") and f.get("wettest_forecast_mm") is not None:
        second = (
            f" In the wettest places {f['wettest_observed_mm']} mm fell on average against "
            f"{f['wettest_forecast_mm']} mm forecast"
        )
    return first + "." + (second + "." if second else "")


def _known(f: dict[str, Any]) -> list[float]:
    numbers = [float(v) for v in f.values() if isinstance(v, (int, float)) and v is not None]
    for c in f["countries_with_heavy_rain"]:
        numbers += [float(v) for v in c.values() if isinstance(v, (int, float))]
    numbers += [50.0, 100.0, 1.0]
    for part in str(f["week"]).replace(" to ", "-").split("-"):
        if part.isdigit():
            numbers.append(float(part))
    return numbers


def problems(text: str, f: dict[str, Any]) -> list[str]:
    issues = []
    if missing := agent.unsupported_numbers(text, _known(f)):
        issues.append("numbers not in the facts: " + ", ".join(missing))
    if len(text.split()) > MAX_WORDS:
        issues.append("too long")
    if text.count(". ") > 1 or "\n" in text:
        issues.append("more than two sentences")
    return issues + tone_problems(text)


def explain(ex: dict[str, Any], model: Any = None) -> dict[str, str] | None:
    f = facts(ex)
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
