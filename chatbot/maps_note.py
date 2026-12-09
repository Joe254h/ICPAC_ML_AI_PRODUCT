"""One sentence under the rainfall maps: what the three layers show for the area chosen.

The facts are the forecast's own numbers for the area (the whole region, or one country):
each layer's average Week-2 total, how much the correction changed raw ECMWF, the wettest
country and the highest local total of the issued layer. The AI service only words them;
every number it writes must be one of them and the sentence must pass the tone check,
otherwise the computed sentence is shown.
"""

from __future__ import annotations

import json
from typing import Any

from chatbot import agent
from chatbot.tone import TONE_RULES, tidy, tone_problems

MAX_WORDS = 45
NAMES = {"raw": "raw ECMWF", "mbc": "MBC", "hybrid": "MBC + AI/ML"}

SYSTEM = (
    "You are an ICPAC forecaster writing the one line under three Week-2 rainfall maps (raw "
    "ECMWF, MBC, MBC + AI/ML) for farmers, water managers and disaster officers. In ONE plain "
    "sentence of at most 40 words, say how much rain the issued forecast gives the area on "
    "average, how the correction changed raw ECMWF, and where the most rain falls. Use only "
    "the names and numbers given, written as given. Return the sentence only.\n\n" + TONE_RULES
)

_cache: dict[str, dict[str, str]] = {}


def _r(value: Any, digits: int = 1) -> float | None:
    return None if value is None else round(float(value), digits)


def facts(detail: dict[str, Any], country: str | None = None) -> dict[str, Any] | None:
    """The area's numbers; None when the forecast holds none for it."""
    interpretation = detail.get("interpretation") or {}
    issued = str(detail.get("primary_layer") or interpretation.get("primary_layer") or "mbc")
    rows = detail.get("countries") or []
    if country:
        row = next((r for r in rows if r.get("country") == country), None)
        if row is None:
            return None
        means = {k: (row.get(k) or {}).get("mean_mm") for k in NAMES}
        peak = (row.get(issued) or {}).get("max_mm")
        peak_where: str | None = country
        wettest = None
    else:
        means = dict(interpretation.get("domain_mean_mm") or {})
        held = [r for r in rows if (r.get(issued) or {}).get("mean_mm") is not None]
        top = max(held, key=lambda r: r[issued]["mean_mm"], default=None)
        high = max(held, key=lambda r: (r.get(issued) or {}).get("max_mm") or 0, default=None)
        wettest = (
            {"country": top["country"], "mean_mm": _r(top[issued]["mean_mm"])} if top else None
        )
        peak = (high.get(issued) or {}).get("max_mm") if high else None
        peak_where = high["country"] if high else None
    layers = {NAMES[k]: _r(v) for k, v in means.items() if k in NAMES and v is not None}
    if issued not in means or means.get(issued) is None:
        return None
    raw, out = means.get("raw"), means.get(issued)
    change = (
        round(100 * (float(out) / float(raw) - 1))
        if raw and out is not None and float(raw) >= 1.0
        else None
    )
    return {
        "area": country or "Eastern Africa (all eleven countries)",
        "issued_layer": NAMES[issued],
        "average_mm": layers,
        "issued_average_mm": _r(out),
        "change_from_raw_ecmwf_pct": change,
        "wettest_country": wettest,
        "highest_local_mm": _r(peak, 0),
        "highest_local_in": peak_where,
    }


def computed(f: dict[str, Any]) -> str:
    text = f"Over {f['area']} the {f['issued_layer']} forecast gives {f['issued_average_mm']:.1f} mm on average"
    raw = f["average_mm"].get("raw ECMWF")
    if raw is not None and f["issued_layer"] != "raw ECMWF":
        text += f", against {raw:.1f} mm from raw ECMWF"
    if f["wettest_country"]:
        w = f["wettest_country"]
        text += f"; the wettest country is {w['country']} ({w['mean_mm']:.1f} mm)"
    if f["highest_local_mm"] is not None:
        where = f" in {f['highest_local_in']}" if f["wettest_country"] else ""
        text += f", with up to {f['highest_local_mm']:.0f} mm locally{where}"
    return text + "."


def _known(f: dict[str, Any]) -> list[float]:
    numbers = [float(v) for v in f["average_mm"].values()]
    for key in ("issued_average_mm", "change_from_raw_ecmwf_pct", "highest_local_mm"):
        if f.get(key) is not None:
            numbers.append(float(f[key]))
    if f.get("change_from_raw_ecmwf_pct") is not None:
        numbers.append(abs(float(f["change_from_raw_ecmwf_pct"])))
    if f["wettest_country"]:
        numbers.append(float(f["wettest_country"]["mean_mm"]))
    return numbers


def problems(text: str, f: dict[str, Any]) -> list[str]:
    issues = []
    if missing := agent.unsupported_numbers(text, _known(f)):
        issues.append("numbers not in the facts: " + ", ".join(missing))
    if len(text.split()) > MAX_WORDS:
        issues.append("too long")
    if text.rstrip(".").count(". ") or "\n" in text:
        issues.append("more than one sentence")
    issues += tone_problems(text)
    return issues


def explain(
    detail: dict[str, Any], country: str | None = None, model: Any = None
) -> dict[str, str] | None:
    """{text, by}: the AI service's sentence when it passes every check, else computed.
    None when the forecast holds no numbers for the area."""
    f = facts(detail, country)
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
            except Exception:  # the computed sentence stands
                break
            text = tidy(reply.text.strip().strip('"'))
            issues = problems(text, f)
            if not issues:
                result = {"text": text, "by": getattr(model, "label", "AI")}
                break
            note = "; ".join(issues)
    _cache[key] = result
    return result
