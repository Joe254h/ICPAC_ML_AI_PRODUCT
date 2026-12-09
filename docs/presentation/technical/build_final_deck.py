#!/usr/bin/env python3
"""The final internship deck: the technical deck plus the slides that close the story.

    python docs/presentation/technical/build_final_deck.py \
        [--deck docs/presentation/ICPAC_Internship_Presentation_Technical.pptx] \
        [--out docs/presentation/ICPAC_Internship_Presentation_Final.pptx]

Added, in the deck's own shapes and colours:
  * every test run, in order, with its result;
  * the skill added at each step (raw -> MBC -> MBC + AI/ML), 2022-2024;
  * where the final model succeeds and where it fails (countries, seasons, rain amounts, map);
  * heavy rain: the bias by observed amount;
  * PCA and EOF, what they mean; how 245 candidate drivers became 119 inputs; what each
    group keeps (the leading loadings);
  * the service since the last update; the extremes plan; the plan for 2027.
Every number comes from the refit's 2022-2024 tables or the HPC driver tables in hpc/.
"""

from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_technical_slides as B  # noqa: E402
from build_technical_slides import GREY, HYB, INK, MBC, RAW, RED, add_table, plt  # noqa: E402
from pptx.dml.color import RGBColor  # noqa: E402
from pptx.enum.shapes import MSO_SHAPE  # noqa: E402
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN  # noqa: E402
from pptx.util import Inches, Pt  # noqa: E402

HERE = B.HERE
HPC = HERE / "hpc"
OUT_FIG = HERE / "assets_final"
TAB = B.TAB
GREEN_DARK = "0B5D33"
AMBER = "E0A526"


# ------------------------------------------------------------------ the deck
class FinalDeck(B.Deck):
    """The technical deck, with its template slides found by their content."""

    def __init__(self, path: Path):
        super().__init__(path)
        s = list(self.prs.slides)

        def find(test):
            return next(
                sl
                for sl in s
                if test([sh.text_frame.text for sh in sl.shapes if sh.has_text_frame])
            )

        self.tpl = {
            "maps": find(lambda t: "RMSE: MBC" in t),
            "amber": find(lambda t: any(x.startswith("12% lower error") for x in t)),
            "big": find(lambda t: "Jun–Sep" in t),
            "mbc": find(lambda t: any(x.startswith("Selected: monthly MBC") for x in t)),
        }
        self.layout = self.tpl["maps"].slide_layout

    def new(self, title: str, kicker: str):
        slide = self.prs.slides.add_slide(self.layout)
        for ph in list(slide.placeholders):
            ph._element.getparent().remove(ph._element)
        for sh in self.tpl["maps"].shapes:
            label = sh.has_text_frame and "06 ·" in sh.text_frame.text
            if sh.is_placeholder or label:
                c = self._clone(slide, sh)
                if sh.is_placeholder and sh.placeholder_format.type == 1:
                    self._text(c, title)
                elif label:
                    self._text(c, kicker)
        return slide

    def after(self, slide, title_prefix: str):
        self.move(slide, B.position(self, title_prefix))


def box(slide, x, y, w, h, fill, line=None):
    shp = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(x), Inches(y), Inches(w), Inches(h))
    shp.fill.solid()
    shp.fill.fore_color.rgb = RGBColor.from_string(fill)
    if line:
        shp.line.color.rgb = RGBColor.from_string(line)
        shp.line.width = Pt(0.75)
    else:
        shp.line.fill.background()
    shp.shadow.inherit = False
    return shp


def text(slide, x, y, w, h, lines, size=13, colour=INK, bold=False, align=PP_ALIGN.LEFT,
         anchor=MSO_ANCHOR.TOP):  # fmt: skip
    tb = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
    tf = tb.text_frame
    tf.word_wrap = True
    tf.vertical_anchor = anchor
    tf.margin_left = tf.margin_right = Inches(0.06)
    tf.margin_top = tf.margin_bottom = Inches(0.03)
    for i, line in enumerate(lines if isinstance(lines, list) else [lines]):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        p.alignment = align
        p.space_after = Pt(4)
        bold_line = bold
        if isinstance(line, tuple):
            line, bold_line = line
        r = p.add_run()
        r.text = line
        r.font.size = Pt(size)
        r.font.bold = bold_line
        r.font.name = "Calibri"
        r.font.color.rgb = RGBColor.from_string(colour.lstrip("#"))
    return tb


def arrow(slide, x, y, w=0.32, h=0.26, colour="9AA59F"):
    a = slide.shapes.add_shape(MSO_SHAPE.RIGHT_ARROW, Inches(x), Inches(y), Inches(w), Inches(h))
    a.fill.solid()
    a.fill.fore_color.rgb = RGBColor.from_string(colour)
    a.line.fill.background()
    a.shadow.inherit = False


# ------------------------------------------------------------------ numbers
def metrics(name: str) -> dict[str, dict[str, dict[str, float]]]:
    """{area: {model: {rmse, bias}}} from one of the refit's tables."""
    out: dict = {}
    with open(TAB / name, newline="") as f:
        for r in csv.DictReader(f):
            key = r.get("country_name") or r["dimension_1"]
            out.setdefault(key, {})[r["model"]] = {
                "rmse": float(r["rmse"]),
                "bias": float(r["bias"]),
            }
    return out


def change(m: dict, a: str, b: str) -> float:
    return 100 * (m[a]["rmse"] / m[b]["rmse"] - 1)


INTENSITY = [
    ("Observed_0to1", "0–1 mm"),
    ("Observed_1to10", "1–10"),
    ("Observed_10to25", "10–25"),
    ("Observed_25to50", "25–50"),
    ("Observed_50to100", "50–100"),
    ("Observed_ge100", "100 mm +"),
]
SEASON_NAMES = [("DJF", "Dec–Feb"), ("MAM", "Mar–May"), ("JJA", "Jun–Aug"), ("SON", "Sep–Nov")]


# ------------------------------------------------------------------ figures
def _save(fig, name: str) -> Path:
    OUT_FIG.mkdir(exist_ok=True)
    path = OUT_FIG / name
    fig.savefig(path, dpi=200, bbox_inches="tight", facecolor="white")
    plt.close(fig)
    return path


def fig_fail_succeed() -> Path:
    """AI/ML's own contribution (RMSE change against MBC) by country, season and amount."""
    country, season, amount = (metrics(n) for n in (
        "COUNTRY_METRICS_NAMED.csv", "SEASONAL_METRICS.csv", "RAINFALL_INTENSITY_METRICS.csv"))  # fmt: skip
    panels = [
        (
            "By country",
            sorted(country, key=lambda c: change(country[c], "CatBoost", "MBC")),
            country,
            None,
        ),  # fmt: skip
        ("By season", [k for k, _ in SEASON_NAMES], season, dict(SEASON_NAMES)),
        ("By observed rain in the week", [k for k, _ in INTENSITY], amount, dict(INTENSITY)),
    ]
    fig, axes = plt.subplots(1, 3, figsize=(13.4, 4.9), gridspec_kw={"width_ratios": [1.25, 1, 1]})
    for ax, (title, keys, table, names) in zip(axes, panels):
        vals = [change(table[k], "CatBoost", "MBC") for k in keys]
        raw = [change(table[k], "CatBoost", "RawECMWF") for k in keys]
        labels = [names[k] if names else k for k in keys]
        y = np.arange(len(keys))
        cols = [HYB if v < -0.05 else (RED if v > 0.05 else "#B9C2BC") for v in vals]
        ax.barh(y, vals, color=cols, height=0.62)
        ax.axvline(0, color=GREY, lw=0.8)
        ax.set_yticks(y, labels)
        ax.invert_yaxis()
        lim = max(abs(v) for v in vals) * 1.25 + 0.5
        ax.set_xlim(-lim, lim)
        for yi, v, r in zip(y, vals, raw):
            ax.text(v + (0.25 if v >= 0 else -0.25), yi, B.minus(f"{v:+.1f}%"),
                    va="center", ha="left" if v >= 0 else "right", fontsize=9.5, color=INK)  # fmt: skip
            ax.text(lim * 0.98, yi, B.minus(f"{r:+.0f}%"), va="center", ha="right",
                    fontsize=9, color=RAW)  # fmt: skip
        ax.set_title(title, loc="left", fontsize=12.5, color=INK, fontweight="bold")
        ax.set_xlabel("RMSE change against MBC (%)", fontsize=10)
        for side in ("top", "right"):
            ax.spines[side].set_visible(False)
        ax.tick_params(axis="y", length=0)
    axes[0].text(1.0, 1.01, "vs raw", transform=axes[0].transAxes, ha="right",
                 fontsize=9, color=RAW)  # fmt: skip
    fig.tight_layout(w_pad=2.2)
    return _save(fig, "fail_succeed.png")


def fig_waterfall() -> Path:
    g = metrics_global()
    raw, mbc, cat, clim = (
        g[m]["rmse"] for m in ("RawECMWF", "MBC", "CatBoost", "TrainingClimatology")
    )
    fig, ax = plt.subplots(figsize=(7.0, 4.6))
    steps = [
        ("Raw ECMWF", 0, raw, RAW),
        ("MBC removes\nthe wet bias", mbc, raw - mbc, MBC),
        ("AI/ML corrects\nthe residual", cat, mbc - cat, HYB),
        ("Issued\n(MBC + AI/ML)", 0, cat, HYB),
    ]
    for i, (name, bottom, height, colour) in enumerate(steps):
        ax.bar(i, height, bottom=bottom, color=colour, width=0.62,
               alpha=1 if i in (0, 3) else 0.85)  # fmt: skip
        top = bottom + height
        label = f"{top:.2f}" if i in (0, 3) else B.minus(f"-{height:.2f}")
        ax.text(i, top + 0.08, label, ha="center", va="bottom", fontsize=11, color=INK,
                fontweight="bold")  # fmt: skip
    ax.plot([0.31, 0.69], [raw, raw], color=GREY, lw=0.8, ls=":")
    ax.plot([1.31, 1.69], [mbc, mbc], color=GREY, lw=0.8, ls=":")
    ax.plot([2.31, 2.69], [cat, cat], color=GREY, lw=0.8, ls=":")
    ax.axhline(clim, color=GREY, lw=1, ls="--")
    ax.text(3.45, clim + 0.06, f"climatology {clim:.2f}", ha="right", va="bottom", fontsize=9,
            color=GREY)  # fmt: skip
    ax.set_xticks(range(4), [s[0] for s in steps], fontsize=10)
    ax.set_ylim(14, 18.1)
    ax.set_ylabel("RMSE, mm/week (lower is better)")
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    return _save(fig, "waterfall.png")


def metrics_global() -> dict:
    out = {}
    with open(TAB / "GLOBAL_METRICS.csv", newline="") as f:
        for r in csv.DictReader(f):
            out[r["model"]] = {"rmse": float(r["rmse"]), "bias": float(r["bias"])}
    return out


def fig_intensity_bias() -> Path:
    amount = metrics("RAINFALL_INTENSITY_METRICS.csv")
    keys = [k for k, _ in INTENSITY]
    x = np.arange(len(keys))
    fig, ax = plt.subplots(figsize=(7.2, 4.4))
    for off, model, colour, name in ((-0.27, "RawECMWF", RAW, "Raw ECMWF"),
                                     (0, "MBC", MBC, "MBC"),
                                     (0.27, "CatBoost", HYB, "MBC + AI/ML")):  # fmt: skip
        ax.bar(x + off, [amount[k][model]["bias"] for k in keys], 0.26, color=colour, label=name)
    ax.axhline(0, color=GREY, lw=0.8)
    ax.set_xticks(x, [n for _, n in INTENSITY])
    ax.set_xlabel("Rain that fell in the week (CHIRPS), mm")
    ax.set_ylabel("Bias, mm/week (forecast − observed)")
    for k, xi in zip(keys, x):
        v = amount[k]["CatBoost"]["bias"]
        if v < -10:
            ax.text(xi + 0.27, v - 2, B.minus(f"{v:.0f}"), ha="center", va="top", fontsize=10,
                    color=INK, fontweight="bold")  # fmt: skip
    ax.set_ylim(-82, 14)
    ax.legend(frameon=False, loc="lower left", fontsize=9.5)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    return _save(fig, "intensity_bias.png")


def fig_pca() -> Path:
    """Left: what a component is (two correlated inputs, one direction). Right: G1's
    components and the variance each keeps."""
    rng = np.random.default_rng(7)
    a = rng.normal(size=400)
    q = a + 0.35 * rng.normal(size=400)
    rh = 0.85 * a + 0.45 * rng.normal(size=400)
    fig, (ax1, ax2) = plt.subplots(
        1, 2, figsize=(11.6, 4.3), gridspec_kw={"width_ratios": [1, 1.25]}
    )
    ax1.scatter(q, rh, s=8, color="#9DB8A8", alpha=0.7, lw=0)
    ax1.annotate("", xy=(2.6, 2.3), xytext=(-2.6, -2.3),
                 arrowprops=dict(arrowstyle="-|>", color=HYB, lw=2.4))  # fmt: skip
    ax1.annotate("", xy=(-0.65, 0.75), xytext=(0.65, -0.75),
                 arrowprops=dict(arrowstyle="-|>", color=MBC, lw=2.0))  # fmt: skip
    ax1.text(2.65, 2.45, "PC1: 'moist low levels'", color=HYB, fontsize=10.5, ha="right",
             va="bottom", fontweight="bold")  # fmt: skip
    ax1.text(-0.7, 0.9, "PC2", color=MBC, fontsize=10.5, ha="right", fontweight="bold")
    ax1.set_xlabel("specific humidity, 850 hPa (standardised)")
    ax1.set_ylabel("relative humidity, 700 hPa (standardised)")
    ax1.set_title("Two inputs that move together become one component", loc="left",
                  fontsize=11.5, color=INK)  # fmt: skip
    ax1.set_aspect("equal", adjustable="datalim")
    pct = []
    with open(HPC / "inputs_119.csv", newline="") as f:
        for r in csv.DictReader(f):
            if r["group"] == "G1" and r["explained_variance_pct"]:
                pct.append(float(r["explained_variance_pct"]))
    k = np.arange(1, len(pct) + 1)
    ax2.bar(k, pct, color=HYB, width=0.7)
    ax2b = ax2.twinx()
    ax2b.plot(k, np.cumsum(pct), color=INK, marker="o", ms=4, lw=1.6)
    ax2b.set_ylim(0, 100)
    ax2b.set_ylabel("kept so far (%)")
    ax2b.text(k[-1], np.cumsum(pct)[-1] + 3, f"{np.cumsum(pct)[-1]:.1f}% with {len(pct)}",
              ha="right", fontsize=10, color=INK, fontweight="bold")  # fmt: skip
    ax2.set_xticks(k)
    ax2.set_xlabel("component of G1 (71 atmospheric variables)")
    ax2.set_ylabel("variance explained (%)")
    ax2.set_title("G1: 71 variables kept as 12 components", loc="left", fontsize=11.5, color=INK)
    for axx in (ax1, ax2):
        for side in ("top", "right"):
            axx.spines[side].set_visible(False)
    ax2b.spines["top"].set_visible(False)
    fig.tight_layout(w_pad=3)
    return _save(fig, "pca_explained.png")


def fig_learners() -> Path:
    """RMSE of the four learners alone and of CatBoost on top of MBC (537 cases, full year;
    the deck's own comparison table)."""
    rows = [
        ("Raw ECMWF", 17.21, RAW),
        ("Random forest", 15.67, "#9AA59F"),
        ("XGBoost", 15.51, "#9AA59F"),
        ("LightGBM", 15.48, "#9AA59F"),
        ("CatBoost", 15.43, "#5E8F75"),
        ("MBC", 15.29, MBC),
        ("MBC + CatBoost", 14.99, HYB),
    ]
    fig, ax = plt.subplots(figsize=(7.0, 4.5))
    y = np.arange(len(rows))
    ax.barh(y, [r[1] for r in rows], color=[r[2] for r in rows], height=0.62)
    for yi, (_, v, _) in zip(y, rows):
        ax.text(v + 0.03, yi, f"{v:.2f}", va="center", fontsize=10.5, color=INK)
    ax.set_yticks(y, [r[0] for r in rows])
    ax.invert_yaxis()
    ax.set_xlim(14.5, 17.6)
    ax.set_xlabel("RMSE, mm/week (lower is better), 537 forecasts")
    ax.axhspan(0.5, 4.5, color="#F2F4F3", zorder=0)
    ax.text(17.55, 2.5, "learners on\ntheir own", ha="right", va="center", fontsize=9.5, color=GREY)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    ax.tick_params(axis="y", length=0)
    return _save(fig, "learners.png")


# ------------------------------------------------------------------ slides
def slide_tests(D) -> object:
    s = D.new("Every test, in the order it was run, and what it showed", "05 · TEST REGISTER")
    rows = [
        ["Test", "Data and design", "Result"],
        [
            "July benchmark",
            "2020–2021, persistence and adaptive baselines",
            "XGBoost −28.9% MAE vs raw; MBC alone −25.9%",
        ],
        [
            "Statistical calibration",
            "19 MBC variants: period, prior λ, cap",
            "Monthly, λ = 500 mm, cap 3 selected",
        ],
        [
            "16 configurations",
            "2 corrections × 2 feature sets × 4 learners, 537 cases",
            "Trees beat MBC only when built on top of it",
        ],
        [
            "Experiments E1–E2",
            "Many inputs, then 24 inputs with LOYO targets",
            "CatBoost beat LightGBM on both test periods",
        ],
        [
            "Leave-one-year-out",
            "17 years, each MBC factor fitted without its year",
            "No leakage into the residual target",
        ],
        [
            "Refit vs pre-refit",
            "Paired month-block bootstrap",
            "−0.048 mm/week [−0.105, +0.020]: no worse",
        ],
        [
            "Independent test",
            "2022–2024, 551 forecasts, 205,999 cells each",
            "RMSE −12.2% vs raw; AI/ML −1.4% beyond MBC",
        ],
        ["Uncertainty", "36 months, 4,000 resamples", "AI/ML vs MBC −0.21 [−0.33, −0.09] mm/week"],
        [
            "Rain events",
            "Contingency at 1–150 mm/week",
            "Fewer false alarms at 50 mm; 8% caught above 100 mm",
        ],
        [
            "Terciles",
            "Below/near/above normal vs 2005–2021",
            "Gain largest in Jun–Aug (0.11 → 0.15)",
        ],
        [
            "Probabilities",
            "Ensemble reliability and ROC, ≥ 25 mm",
            "ROC area 0.92; chances too high: need calibrating",
        ],
        [
            "Case study",
            "8–14 April 2024 long-rains floods",
            "Corrections raise totals, pattern right, peaks low",
        ],
        ["Live weeks", "17 weeks, Aug–Nov 2026, CHIRPS/ARC/RFE", "−9.2% RMSE vs raw [−12.8, −5.8]"],
        ["119-input study", "Linear models, 16 LOYO years", "Ridge beats MBC in 16 of 16 years"],
    ]
    add_table(s, 0.55, 1.45, 12.2, rows, [2.2, 4.8, 5.2], font=11)
    D.notes(s, "Fourteen tests in the order they were run. The independent test is 2022–2024: "
                "the refit never saw those years. Numbers: GLOBAL_METRICS.csv, "
                "paired_month_block_bootstrap.csv, event_contingency_scores.csv, earlier slides.")  # fmt: skip
    return s


def slide_why_catboost(D, path: Path) -> object:
    s = D.new("Why CatBoost, and not random forest, XGBoost or LightGBM", "04 · MODEL CHOICE")
    D.picture(s, path, 0.45, 1.45, w=6.6)
    rows = [
        ["Head to head, 24 inputs, LOYO targets", "2020–21", "2022–24 test"],
        ["MBC alone", "14.374", "15.416"],
        ["MBC + CatBoost", "14.280", "15.204"],
        ["MBC + LightGBM", "14.383", "15.238"],
    ]
    add_table(s, 7.3, 1.5, 5.55, rows, [3.15, 1.1, 1.3], font=11.5)
    D.callout(s, 7.3, 3.15, 5.55, 3.7, "Why CatBoost won", [
        "Lowest error alone and on top of MBC; beat LightGBM on both periods",
        "Symmetric trees: same question across a level, so less overfitting and fast on 205,999 cells",
        "Ordered boosting: does not learn from its own errors, which suits noisy residuals",
        "Good with defaults: each run on 647 M rows takes hours, so little tuning",
    ])  # fmt: skip
    text(s, 0.5, 6.15, 6.6, 0.75, "Honest caveat: the learners differ by under 0.25 mm/week. "
         "The big step is building on MBC (15.43 alone → 14.99 on MBC), not the choice of tree "
         "library. Random forest had a slightly lower MAE in one validation (6.94 vs 6.97).",
         size=11, colour=GREY)  # fmt: skip
    D.notes(s, "Chart: the full-year comparison of 537 forecasts (slide 'Full-year model "
               "comparison'). Table: foundational_validation_independent_comparison.csv "
               "(pre-refit, fitted 2005-2019). Random forest and XGBoost were dropped after the "
               "full-year comparison, so only LightGBM went to the head-to-head test. CatBoost "
               "settings: 300 trees, depth 6, learning rate 0.05, l2 8, RMSE loss.")  # fmt: skip
    return s


def slide_waterfall(D, path: Path) -> object:
    s = D.new("The skill added at each step, 2022–2024", "06 · SKILL ADDED")
    D.picture(s, path, 0.55, 1.45, w=7.0)
    g = metrics_global()
    raw, mbc, cat = (g[m]["rmse"] for m in ("RawECMWF", "MBC", "CatBoost"))
    D.big(s, 8.0, 1.5, f"{100 * (1 - cat / raw):.1f}%", "lower RMSE than raw ECMWF over 551 "
          "forecasts and 205,999 cells each", HYB, w=4.6)  # fmt: skip
    D.big(s, 8.0, 3.0, f"{100 * (1 - mbc / raw):.1f}%", "of it from MBC: the wet bias "
          "(+1.63 mm/week) is removed", "#" + "E0802F", w=4.6)  # fmt: skip
    D.callout(s, 8.0, 4.55, 4.75, 2.25, "What AI/ML adds beyond MBC", [
        B.minus(f"{100 * (1 - cat / mbc):.1f}% lower RMSE; interval excludes zero"),
        "Anomaly correlation 0.48 → 0.50",
        "Most in Jun–Aug and the drier north",
    ])  # fmt: skip
    D.notes(s, f"RMSE raw {raw:.3f}, MBC {mbc:.3f}, MBC + AI/ML {cat:.3f} mm/week "
               "(GLOBAL_METRICS.csv). Climatology is the dashed line: raw ECMWF is barely better.")  # fmt: skip
    return s


def slide_fail_succeed(D, bars: Path) -> object:
    s = D.new("Where the final model succeeds, and where it fails", "06 · SUCCESS AND FAILURE")
    D.picture(s, B.ASSETS / "skill_tr.png", 0.45, 1.45, w=3.7)
    D.caption(s, 0.45, 5.0, 3.7, "RMSE change against raw ECMWF, % (red: better)")
    D.picture(s, bars, 4.3, 1.45, w=8.65)
    text(s, 4.4, 4.75, 8.5, 0.3, "Bars: what AI/ML adds beyond MBC (green: better, red: worse). "
         "Blue numbers: the full correction against raw ECMWF.", size=10.5, colour=GREY)  # fmt: skip
    D.callout(s, 4.4, 5.15, 4.15, 1.75, "Succeeds", [
        "Sudan −10%, Djibouti, Eritrea, South Sudan",
        "Jun–Aug: −4.3% beyond MBC, −24% vs raw",
        "Moderate weeks, 10–50 mm",
    ])  # fmt: skip
    D.callout(s, 8.7, 5.15, 4.15, 1.75, "Fails", [
        "Rwanda, Burundi, Tanzania: no gain over MBC",
        "Heavy rain: 50 mm+ weeks still 21–69 mm short",
        "Desert north and E Kenya: worse than raw",
    ], kind="amber")  # fmt: skip
    D.notes(s, "Bars: RMSE of MBC + AI/ML relative to MBC, from COUNTRY_METRICS_NAMED.csv, "
               "SEASONAL_METRICS.csv and RAINFALL_INTENSITY_METRICS.csv. Map: the refit CatBoost's "
               "RMSE reduction against raw ECMWF per 0.05° cell; blue cells are worse than raw.")  # fmt: skip
    return s


def slide_extremes_bias(D, path: Path) -> object:
    s = D.new("Heavy rain: every layer still forecasts far too little", "06 · EXTREMES")
    D.picture(s, path, 0.5, 1.45, w=7.3)
    D.big(
        s,
        8.2,
        1.5,
        "−69 mm",
        "bias in weeks that got 100 mm or more; −21 mm in 50–100 mm weeks",
        RED,
        w=4.6,
    )
    D.big(s, 8.2, 3.0, "8%", "of the 100 mm+ area is forecast at 100 mm or more", RED, w=4.6)
    D.callout(s, 8.2, 4.5, 4.6, 2.35, "Why", [
        "Week-2 ensemble means smooth peaks out",
        "Squared-error training pulls towards the mean",
        "A ratio correction cannot create a peak ECMWF misses",
    ], kind="amber")  # fmt: skip
    D.notes(s, "Bias by observed class from RAINFALL_INTENSITY_METRICS.csv. Light weeks are too "
               "wet (+2.5 to +4.2 mm), heavy weeks far too dry. This is the main limit, also seen "
               "in ICPAC's cGAN.")  # fmt: skip
    return s


def slide_pca(D, path: Path) -> object:
    s = D.new("PCA and EOF: what they are and why the model needs them", "07 · PCA AND EOF")
    D.picture(s, path, 0.45, 1.4, w=8.45)
    D.callout(s, 9.05, 1.45, 3.85, 2.55, "PCA (principal components)", [
        "Rotates many correlated inputs into a few independent ones",
        "Each component is a weighted mix: its loadings",
        "Fitted on 2005–2021 only, then frozen",
    ])  # fmt: skip
    D.callout(s, 9.05, 4.15, 3.85, 2.7, "EOF (empirical orthogonal function)", [
        "PCA of one field over a map: a spatial pattern",
        "Its score says how strongly the pattern is present",
        "Used for SST, MSLP, Week-2 rain, past 30 days' rain",
    ], kind="amber")  # fmt: skip
    text(s, 0.5, 5.85, 8.4, 1.0, [
        "Why: 245 drivers overlap heavily (q, RH and moisture flux say the same thing). Trees "
        "trained on all of them overfit and run slowly on 647 million rows. Components keep the "
        "shared signal and drop the noise.",
        "Caution: a component compresses variance; it is not proof that a driver causes rain.",
    ], size=11.5)  # fmt: skip
    D.notes(s, "Left: synthetic illustration of two correlated inputs. Right: the real G1 "
               "components from inputs_119.csv (variance explained per component, 2005–2021).")  # fmt: skip
    return s


def slide_funnel(D) -> object:
    s = D.new("From 245 candidate drivers to 119 inputs", "07 · HOW THE INPUTS WERE CHOSEN")
    steps = [
        ("245", "drivers in the registry", "10 groups, from the literature and ICPAC practice"),
        ("208", "variables compressed", "7 groups on the HPC; 7 constant fields dropped"),
        ("65", "group components", "kept by four stopping rules, per group"),
        ("119", "inputs to test", "65 + 30 EOF scores + the 24 operational"),
    ]
    x = 0.55
    for i, (num, head, sub) in enumerate(steps):
        fill = ["EEF6F1", "D8ECDF", "B9DCC6", GREEN_DARK][i]
        dark = i == 3
        box(s, x, 1.55, 2.75, 1.85, fill)
        text(s, x + 0.1, 1.6, 2.55, 0.75, num, size=34, bold=True,
             colour="FFFFFF" if dark else "0B5D33")  # fmt: skip
        text(
            s, x + 0.1, 2.38, 2.55, 0.35, head, size=13, bold=True, colour="FFFFFF" if dark else INK
        )
        text(s, x + 0.1, 2.72, 2.55, 0.65, sub, size=10.5, colour="E8F1EC" if dark else GREY)
        if i < 3:
            arrow(s, x + 2.8, 2.35)
        x += 3.17
    rows = [
        [
            "Group",
            "Variables",
            "Kaiser",
            "Broken stick",
            "North",
            "80% var.",
            "90% var.",
            "Kept",
            "Variance kept",
        ]
    ]
    with open(HPC / "selection_criteria.csv", newline="") as f:
        for r in csv.DictReader(f):
            rows.append([r["group"], r["variables"], r["kaiser"], r["broken_stick"], r["north_N500"],
                         r["v80"], r["v90"], r["selected"], f"{r['variance_selected']}%"])  # fmt: skip
    add_table(s, 0.55, 3.65, 12.2, rows, [3.6, 1.05, 0.95, 1.2, 0.95, 1.0, 1.0, 0.9, 1.55], font=11)
    text(s, 0.55, 6.6, 12.2, 0.45, "Rule used: the components that keep 90% of the variance, "
         "capped at 12 per group (the strict rules keep 1–8, too few for trees). 245 − 208: G7 "
         "geography (fixed in time), G8 transforms (merged into G1/G3) and fields not available "
         "(NDVI, forecast OLR and MJO, Kelvin index).", size=10.5, colour=GREY)  # fmt: skip
    D.notes(s, "selection_criteria.csv from the HPC group PCA. Kaiser: eigenvalue > 1. Broken "
               "stick: components above chance. North: components whose eigenvalue errors do "
               "not overlap (N = 500). The EOF families add 6 scores each.")  # fmt: skip
    return s


GROUP_ROWS = [
    (
        "G1 Atmospheric state",
        "u, v, q, T, z, RH at 850–200 hPa, spread, shear, CAPE, MSLP",
        "PC1 low-level moisture (q850, q700, RH700); PC2 warmth and stability (T850, lapse rate, MSLP)",
    ),
    (
        "G2 Moisture transport",
        "IVT, q-fluxes, moisture-flux convergence, column water",
        "PC1 northward moisture flux (qv850, IVT v); PC2 total transport (IVT, TCW)",
    ),
    (
        "G3 Rainfall, ensemble",
        "Week-2 mean, spread, quantiles, P(≥ x mm), wet days, week 1",
        "PC1 how much rain (77% alone); PC2 chance of 50–75 mm",
    ),
    (
        "G4 Antecedent, land",
        "CHIRPS 1–30 days, anomalies, wet/dry days, soil moisture",
        "PC1 rain in the last 2–3 weeks; PC2 how unusual it was",
    ),
    (
        "G5 Ocean, indices",
        "Indian and Pacific SST boxes, DMI, Niño 3.4, RONI, OLR, MJO, SOI, QBO",
        "PC1 ENSO (Niño 3.4, Niño 4, RONI); PC2 MJO and OLR",
    ),
    (
        "G6 Regional circulation",
        "ITCZ, Congo air boundary, Somali and Turkana jets, TEJ, AEJ",
        "PC1 Lake Victoria inflow and Turkana jet; PC2 Arabian Sea inflow vs Somali jet",
    ),
    (
        "G9/10 Clouds, surface",
        "cloud water and ice, cloud cover, albedo, boundary layer",
        "PC1 ice and snow aloft (deep convection); PC2 liquid cloud at 850–700 hPa",
    ),
    (
        "EOF families (6 each)",
        "Indian and Pacific SST, MSLP, Week-2 rain, past 30 days' rain",
        "Leading spatial patterns, one score per forecast",
    ),
]


def slide_groups(D) -> object:
    s = D.new("What each group holds, and what its leading components mean", "07 · THE GROUPS")
    rows = [["Group", "Variables in it", "What the leading components picked up"]]
    rows += [list(r) for r in GROUP_ROWS]
    add_table(s, 0.55, 1.5, 12.2, rows, [2.55, 4.6, 5.05], font=13)
    text(s, 0.55, 6.55, 12.2, 0.4, "Read from the loadings (inputs_119.csv): the components are "
         "physically sensible, which is why they are worth testing.", size=10.5, colour=GREY)  # fmt: skip
    D.notes(s, "Leading loadings per group from inputs_119.csv (top_loadings). ENSO and the MJO "
               "fall out of G5 on their own; the Somali jet and Lake Victoria inflow out of G6.")  # fmt: skip
    return s


def slide_service(D) -> object:
    s = D.new("Added to the forecast service since the last update", "08 · THE SERVICE NOW")
    items = [
        (
            "Compared with normal",
            "CHIRPS Week-2 climatology 2005–2021 per cell and month: "
            "anomaly, percent of normal and below/near/above-normal maps, with a Claude explanation.",
        ),
        (
            "Did it catch the heavy rain?",
            "Each verified week: hit rate, false alarms and CSI at "
            "50 and 100 mm and above the local 90th percentile, with a plain verdict.",
        ),
        (
            "Performance since June",
            "Every verified week since 7 June 2026 as a time series "
            "against CHIRPS, ARC 2.0, RFE 2.0 and IMERG; pick the area, month or season.",
        ),
        (
            "Countries add up",
            "Each country's average, area and rain volume; the region's "
            "average is the total volume over the total area.",
        ),
        (
            "Copilot",
            "Reads the forecast archive and the heavy-rain checks, searches the web, and "
            "the forecaster chooses the Claude model.",
        ),
        (
            "Bulletin in plain words",
            '"Why this forecast differs from the ECMWF model" in '
            "four short lines instead of statistics.",
        ),
    ]
    for i, (head, body) in enumerate(items):
        col, row = i % 3, i // 3
        x, y = 0.55 + col * 4.12, 1.5 + row * 2.6
        box(s, x, y, 3.95, 2.4, "F6F8F7", line="DCE3DE")
        box(s, x, y, 0.09, 2.4, GREEN_DARK)
        text(s, x + 0.22, y + 0.15, 3.6, 0.4, head, size=14.5, bold=True, colour="0B5D33")
        text(s, x + 0.22, y + 0.65, 3.6, 1.7, body, size=14)
    D.notes(s, "All live in the web application; the climatology needs the API image updated.")
    return s


def slide_extremes_plan(D) -> object:
    s = D.new("Catching extreme rain: the plan, step by step", "09 · EXTREMES PLAN")
    steps = [
        (
            "Measure it",
            "Hit rate, false alarms and CSI at 50, 100 mm and the local 90th "
            "percentile, every week (live now); add SEDI for rare events.",
        ),
        (
            "Correct the tail",
            "Quantile mapping of the upper tail and an MBC that depends on "
            "the amount, not one ratio.",
        ),
        (
            "Train for the tail",
            "Quantile (p90) and Tweedie losses, weights on wet weeks; "
            "a separate model for 'will it pass 50 mm?'",
        ),
        (
            "Add the triggers",
            "MJO phase, moisture-flux convergence, IVT, Lake Victoria "
            "inflow, soil moisture: the 119 inputs.",
        ),
        (
            "Issue chances",
            "Calibrated probabilities of 50 and 100 mm from the ECMWF "
            "ensemble members (EMOS, censored gamma).",
        ),
        (
            "Generate detail",
            "cGAN or diffusion downscaling judged on extremes, with the "
            "calibrated tail as a constraint.",
        ),
    ]
    for i, (head, body) in enumerate(steps):
        y = 1.48 + i * 0.86
        box(s, 0.55, y, 0.62, 0.7, GREEN_DARK if i < 4 else "E0A526")
        text(s, 0.55, y, 0.62, 0.7, str(i + 1), size=20, bold=True, colour="FFFFFF",
             align=PP_ALIGN.CENTER, anchor=MSO_ANCHOR.MIDDLE)  # fmt: skip
        text(
            s,
            1.3,
            y + 0.02,
            2.4,
            0.66,
            head,
            size=14,
            bold=True,
            colour=INK,
            anchor=MSO_ANCHOR.MIDDLE,
        )
        text(s, 3.6, y + 0.02, 5.5, 0.7, body, size=12.5, anchor=MSO_ANCHOR.MIDDLE)
    D.callout(s, 9.3, 1.5, 3.55, 2.7, "Success looks like", [
        "Frequency bias near 1 at 50 mm",
        "More than 30% of 100 mm+ weeks caught",
        "No rise in false alarms",
    ])  # fmt: skip
    D.callout(s, 9.3, 4.4, 3.55, 2.45, "Tested on", [
        "April 2024 and Nov 2023 floods",
        "2022–2024 independent years",
        "Each live week, on the web page",
    ], kind="amber")  # fmt: skip
    D.notes(s, "Steps 1-4 can run on the current data; 5 needs the full ensemble members; "
               "6 builds on ICPAC's cGAN work. Today: 8% of the 100 mm+ area caught.")  # fmt: skip
    return s


def slide_next_year(D) -> object:
    s = D.new("Plan for 2027", "09 · NEXT YEAR")
    quarters = [
        ("Jan–Mar", "Close the science", ["Score 9 learners with 24 vs 119 inputs (LOYO)",
                                          "Group ablation against MBC", "Technical report"]),
        ("Apr–Jun", "Extremes and the long rains", ["Tail-aware models (steps 2–4)",
                                                    "Calibrated 50/100 mm chances",
                                                    "Live test in MAM 2027"]),
        ("Jul–Sep", "AI weather models", ["AIFS ENS and GenCast Week-2 as inputs",
                                          "cGAN / diffusion to 0.05°", "Kiremt test, JJAS 2027"]),
        ("Oct–Dec", "Refit and hand over", ["Refit on 2005–2025", "OND short-rains test",
                                            "Training, approval, ICPAC hosting"]),
    ]  # fmt: skip
    box(s, 0.55, 2.28, 12.2, 0.06, "B9C2BC")
    for i, (when, head, lines) in enumerate(quarters):
        x = 0.55 + i * 3.1
        dot = s.shapes.add_shape(
            MSO_SHAPE.OVAL, Inches(x + 0.02), Inches(2.13), Inches(0.36), Inches(0.36)
        )
        dot.fill.solid()
        dot.fill.fore_color.rgb = RGBColor.from_string(GREEN_DARK if i % 2 == 0 else AMBER)
        dot.line.fill.background()
        text(s, x, 1.5, 2.9, 0.5, when, size=16, bold=True, colour="0B5D33")
        text(s, x, 2.65, 2.9, 0.5, head, size=14.5, bold=True)
        text(s, x, 3.2, 2.9, 1.8, ["• " + ln for ln in lines], size=13.5)
    D.callout(s, 0.55, 5.15, 12.2, 1.7, "Every step keeps the rule of this year", [
        "Nothing replaces MBC + AI/ML until it beats it on the same frozen 2022–2024 test and on live weeks, "
        "and extremes are judged with hit rate and false alarms, not RMSE alone.",
    ])  # fmt: skip
    D.notes(s, "A proposed plan, to agree with the supervisor and ICPAC's operations team.")
    return s


# ------------------------------------------------------------------ build
def build(deck_in: Path, deck_out: Path) -> list[str]:
    B.setup_fonts()
    D = FinalDeck(deck_in)
    figs = {
        "bars": fig_fail_succeed(),
        "water": fig_waterfall(),
        "bias": fig_intensity_bias(),
        "pca": fig_pca(),
        "learners": fig_learners(),
    }
    log = []
    plan = [
        (lambda: slide_why_catboost(D, figs["learners"]), "Full-year model comparison"),
        (lambda: slide_tests(D), "Leave-one-year-out (LOYO)"),
        (lambda: slide_waterfall(D, figs["water"]), "12% lower error"),
        (lambda: slide_fail_succeed(D, figs["bars"]), "Where the model helps most"),
        (lambda: slide_extremes_bias(D, figs["bias"]), "Where the final model succeeds"),
        (lambda: slide_pca(D, figs["pca"]), "Why add drivers"),
        (lambda: slide_funnel(D), "PCA and EOF"),
        (lambda: slide_groups(D), "From 245 candidate drivers"),
        (lambda: slide_service(D), "The Copilot: Claude reasons"),
        (lambda: slide_extremes_plan(D), "Downscaling and fine-tuning"),
        (lambda: slide_next_year(D), "Catching extreme rain"),
    ]
    for make, after in plan:
        s = make()
        D.after(s, after)
        log.append(f"added after '{after}'")
    D.prs.save(str(deck_out))
    return log


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--deck", type=Path,
                    default=B.REPO / "docs/presentation/ICPAC_Internship_Presentation_Technical.pptx")  # fmt: skip
    ap.add_argument("--out", type=Path,
                    default=B.REPO / "docs/presentation/ICPAC_Internship_Presentation_Final.pptx")  # fmt: skip
    a = ap.parse_args()
    for line in build(a.deck, a.out):
        print(line)
    print("written", a.out)


if __name__ == "__main__":
    main()
