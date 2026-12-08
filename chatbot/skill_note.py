"""One sentence under the reliability diagram and ROC curve, saying what they show.

The facts are computed here from the probabilistic summary: ROC area, Brier skill, how
often the event happened, and whether high chances came true as often as stated. The AI
service only words them; every number in its sentence must be one of these facts and the
sentence must pass the tone check, otherwise the computed sentence below is shown.
"""

from __future__ import annotations

import json
from typing import Any

from chatbot import agent
from chatbot.tone import TONE_RULES, tidy, tone_problems

LAYER_NAMES = {"raw": "raw ECMWF", "mbc": "MBC", "hybrid": "MBC + AI/ML"}
MAX_WORDS = 45

SYSTEM = (
    "You are an ICPAC forecaster explaining a verification chart to decision-makers. "
    "Write exactly one plain sentence of at most 40 words saying what the ROC area, the "
    "Brier skill score and the reliability diagram show about the forecast's chance of "
    "a wet week. Use only the numbers given, written as given. Return the sentence only."
    "\n\n" + TONE_RULES
)

_cache: dict[str, dict[str, str]] = {}


def _pct(value: float) -> int:
    return int(round(value * 100))


def facts(summary: dict[str, Any]) -> dict[str, Any] | None:
    """What the curves say, computed; None when there is nothing to explain."""
    if not summary.get("weeks") or summary.get("auc") is None:
        return None
    bins = [b for b in summary.get("reliability") or [] if b.get("observed") is not None]
    high = [b for b in bins if b["probability"] >= 0.5 and b.get("count")]
    stated = said = None
    calibration = "unknown"
    if high:
        cells = sum(b["count"] for b in high)
        stated = _pct(sum(b["probability"] * b["count"] for b in high) / cells)
        said = _pct(sum(b["observed"] * b["count"] for b in high) / cells)
        calibration = (
            "over-confident"
            if said < stated - 10
            else "under-confident"
            if said > stated + 10
            else "reliable"
        )
    auc = round(float(summary["auc"]), 2)
    bss = summary.get("brier_skill")
    return {
        "layer": LAYER_NAMES.get(summary.get("layer", ""), summary.get("layer", "")),
        "threshold_mm": int(round(summary.get("threshold_mm", 0))),
        "weeks": int(summary["weeks"]),
        "roc_area": auc,
        "discrimination": "good" if auc >= 0.8 else "fair" if auc >= 0.7 else "weak",
        "brier_skill": None if bss is None else round(float(bss), 2),
        "observed_share_pct": None
        if summary.get("base_rate") is None
        else _pct(summary["base_rate"]),
        "high_chance_stated_pct": stated,
        "high_chance_happened_pct": said,
        "calibration": calibration,
    }


def computed(f: dict[str, Any]) -> str:
    """The sentence without the AI service."""
    better = (
        f"is better than climatology (Brier skill {f['brier_skill']:.2f})"
        if f["brier_skill"] is not None and f["brier_skill"] > 0
        else f"is not better than climatology (Brier skill {f['brier_skill']:.2f})"
        if f["brier_skill"] is not None
        else "has no Brier skill yet"
    )
    opening = "This week" if f["weeks"] == 1 else f"Over {f['weeks']} weeks"
    sentence = (
        f"{opening} the {f['layer']} chance of more than {f['threshold_mm']} mm "
        f"tells wet places from dry ones {'well' if f['discrimination'] == 'good' else 'fairly' if f['discrimination'] == 'fair' else 'weakly'} "
        f"(ROC area {f['roc_area']:.2f}) and {better}"
    )
    if f["calibration"] == "over-confident":
        sentence += (
            f", but it is over-confident: where it gave {f['high_chance_stated_pct']}% on average, "
            f"rain above the threshold came in {f['high_chance_happened_pct']}% of cells"
        )
    elif f["calibration"] == "under-confident":
        sentence += (
            f", and it is cautious: where it gave {f['high_chance_stated_pct']}% on average, "
            f"rain above the threshold came in {f['high_chance_happened_pct']}% of cells"
        )
    elif f["calibration"] == "reliable":
        sentence += ", and its high chances come true about as often as stated"
    return sentence + "."


def _known(f: dict[str, Any]) -> list[float]:
    return [float(v) for v in f.values() if isinstance(v, (int, float)) and v is not None]


def problems(text: str, f: dict[str, Any]) -> list[str]:
    issues = []
    if missing := agent.unsupported_numbers(text, _known(f)):
        issues.append("numbers not in the facts: " + ", ".join(missing))
    if len(text.split()) > MAX_WORDS:
        issues.append("longer than one short sentence")
    if text.count(". ") > 0 or text.count("\n"):
        issues.append("more than one sentence")
    issues += tone_problems(text)
    return issues


def explain(summary: dict[str, Any], model: Any = None) -> dict[str, str] | None:
    """{text, by}: the AI service's sentence when it passes every check, else the
    computed one. None when the summary holds no verified week."""
    f = facts(summary)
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
