#!/usr/bin/env python3
"""Add a technical section to the internship deck, in the deck's own style.

    python docs/presentation/technical/build_technical_slides.py \
        [--deck docs/presentation/ICPAC_Internship_Presentation_final.pptx] \
        [--out docs/presentation/ICPAC_Internship_Presentation_Technical.pptx] \
        [--hpc /path/to/TECHNICAL_EXPORT_20261206]

Every number is computed here from the refit's 2022-2024 retrospective tables (551 matched
forecasts, the same cohort as slides 15-19); nothing is typed by hand except the monthly MBC
factor summary, which the HPC printed (extract_hybrid_technical.py, 6 Dec 2026). With --hpc,
the training-curve, SHAP and MBC-factor-map slides are added from the HPC export.

New slides are built from the deck's own shapes (title, section label, callout boxes, big
numbers, captions, slide number), so fonts and colours match. The meeting-recorder slide and
its line on the closing slide are removed.
"""

from __future__ import annotations

import argparse
import collections
import copy
import csv
import json
from pathlib import Path

import matplotlib
import numpy as np

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib import font_manager  # noqa: E402
from PIL import Image  # noqa: E402
from pptx import Presentation  # noqa: E402
from pptx.chart.data import CategoryChartData  # noqa: E402
from pptx.dml.color import RGBColor  # noqa: E402
from pptx.enum.chart import XL_CHART_TYPE, XL_LEGEND_POSITION, XL_TICK_LABEL_POSITION  # noqa: E402
from pptx.enum.shapes import MSO_SHAPE  # noqa: E402
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN  # noqa: E402
from pptx.util import Inches, Pt  # noqa: E402

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
DATA = REPO / "artifacts/verification/FINAL_REFIT_RETROSPECTIVE_2022_2024_20261027"
TAB, MAPS = DATA / "tables", DATA / "maps"
ASSETS = HERE / "assets"

# the deck's colours
RAW, MBC, HYB = "#2A78D6", "#E0802F", "#1BAF7A"
INK, GREY, GRID, RED = "#1B2A22", "#66706A", "#E3E7E4", "#C0392B"
NAMES = {"RawECMWF": "Raw ECMWF", "MBC": "MBC", "CatBoost": "MBC + AI/ML"}
COLOURS = {"RawECMWF": RAW, "MBC": MBC, "CatBoost": HYB}
MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]

# Monthly MBC factor summary printed on the HPC by extract_hybrid_technical.py (6 Dec 2026):
# month, median, p10, p90, share at cap 3, share at floor 0.2, share below 1
MBC_FACTORS = [
    ("Jan", 0.920, 0.666, 1.169, 0.0000, 0.0000, 0.8122),
    ("Feb", 0.981, 0.742, 1.266, 0.0002, 0.0000, 0.7346),
    ("Mar", 1.043, 0.737, 1.431, 0.0012, 0.0000, 0.4165),
    ("Apr", 0.926, 0.590, 1.437, 0.0062, 0.0006, 0.6706),
    ("May", 0.896, 0.569, 1.427, 0.0033, 0.0022, 0.6928),
    ("Jun", 0.761, 0.437, 1.118, 0.0004, 0.0034, 0.8376),
    ("Jul", 0.727, 0.408, 1.165, 0.0039, 0.0071, 0.8170),
    ("Aug", 0.746, 0.421, 1.197, 0.0053, 0.0079, 0.8178),
    ("Sep", 0.730, 0.414, 1.102, 0.0038, 0.0070, 0.8509),
    ("Oct", 0.762, 0.464, 1.140, 0.0002, 0.0060, 0.8320),
    ("Nov", 0.827, 0.460, 1.190, 0.0000, 0.0006, 0.8211),
    ("Dec", 0.843, 0.534, 1.032, 0.0000, 0.0000, 0.8831),
]


def setup_fonts() -> None:
    for name in ("Carlito", "Calibri"):
        if any(name in f.name for f in font_manager.fontManager.ttflist):
            plt.rcParams["font.family"] = name
            break
    plt.rcParams.update(
        {
            "axes.edgecolor": GREY,
            "axes.labelcolor": INK,
            "xtick.color": GREY,
            "ytick.color": GREY,
            "axes.titlecolor": INK,
            "font.size": 11,
        }
    )


def minus(text: str) -> str:
    """A typographic minus for negative numbers."""
    return text.replace("-", "\u2212")


def rows(name: str) -> list[dict]:
    with open(TAB / name, newline="") as f:
        return list(csv.DictReader(f))


# ------------------------------------------------------------------ statistics
def per_case():
    """Each forecast's weighted squared error and weight, by model."""
    by: dict[str, dict] = collections.defaultdict(dict)
    for r in rows("per_case_metrics.csv"):
        by[r["date"]][r["model"]] = r
    dates = sorted(by)

    def arr(model, key):
        return np.array([float(by[d][model][key]) for d in dates])

    sse = {m: arr(m, "weighted_sse") for m in ("RawECMWF", "MBC", "CatBoost")}
    return dates, sse, arr("MBC", "weighted_sum")


def stats() -> dict:
    dates, sse, w = per_case()
    rmse = {m: np.sqrt(v / w) for m, v in sse.items()}
    out = {"cases": len(dates), "dates": dates, "rmse_case": rmse}
    out["win"] = {
        ("CatBoost", "RawECMWF"): float((rmse["CatBoost"] < rmse["RawECMWF"]).mean()),
        ("MBC", "RawECMWF"): float((rmse["MBC"] < rmse["RawECMWF"]).mean()),
        ("CatBoost", "MBC"): float((rmse["CatBoost"] < rmse["MBC"]).mean()),
    }

    def g(m, sel):
        return float(np.sqrt(sse[m][sel].sum() / w[sel].sum()))

    every = np.arange(len(dates))
    out["global"] = {m: g(m, every) for m in sse}
    months = np.array([d[:7] for d in dates])
    blocks = [np.where(months == m)[0] for m in sorted(set(months))]
    rng = np.random.default_rng(20261206)
    draws = [
        np.concatenate([blocks[i] for i in rng.integers(0, len(blocks), len(blocks))])
        for _ in range(4000)
    ]
    boot = {}
    for a, b in (("MBC", "RawECMWF"), ("CatBoost", "RawECMWF"), ("CatBoost", "MBC")):
        d0 = g(a, every) - g(b, every)
        ds = [g(a, s) - g(b, s) for s in draws]
        lo, hi = np.percentile(ds, [2.5, 97.5])
        boot[(a, b)] = (d0, float(lo), float(hi))
    out["boot"], out["blocks"] = boot, len(blocks)
    refit = {r["model"]: r for r in rows("PAIRED_OLD_VS_REFIT_MONTH_BLOCK_CI.csv")}["CatBoost"]
    out["refit_vs_old"] = tuple(
        float(refit[k]) for k in ("delta_new_minus_old_rmse_mmweek", "ci95_lower", "ci95_upper")
    )
    # year x month skill
    ym = collections.defaultdict(dict)
    for r in rows("all_continuous_metrics.csv"):
        if r["group"] == "year_month":
            ym[(int(r["dimension_1"]), int(r["dimension_2"]))][r["model"]] = float(r["rmse"])
    out["ym"] = ym
    out["events"] = {
        (r["model"], float(r["threshold_mmweek"])): r for r in rows("event_contingency_scores.csv")
    }
    auc = collections.defaultdict(dict)
    for r in rows("deterministic_discrimination_roc.csv"):
        auc[float(r["event_mmweek"])][r["model"]] = float(r["auc_approx"])
    out["auc"] = auc
    return out


# ------------------------------------------------------------------ figures
def crop(name: str, box: tuple[float, float, float, float], out: str) -> Path:
    im = Image.open(MAPS / name).convert("RGB")
    w, h = im.size
    path = ASSETS / out
    im.crop((int(box[0] * w), int(box[1] * h), int(box[2] * w), int(box[3] * h))).save(path)
    return path


PANEL = {
    "tl": (0.085, 0.112, 0.525, 0.522),
    "tr": (0.582, 0.112, 1.0, 0.522),
    "bl": (0.085, 0.565, 0.525, 0.977),
    "br": (0.582, 0.565, 1.0, 0.977),
}


def fig_performance(s: dict) -> Path:
    """Roebber performance diagram: POD against success ratio, CSI contours, bias lines."""
    fig, ax = plt.subplots(figsize=(6.4, 5.6), dpi=200)
    sr, pod = np.meshgrid(np.linspace(0.01, 1, 200), np.linspace(0.01, 1, 200))
    csi = 1 / (1 / sr + 1 / pod - 1)
    cs = ax.contour(sr, pod, csi, levels=np.arange(0.1, 1, 0.1), colors=GRID, linewidths=0.8)
    ax.clabel(cs, fmt="%.1f", fontsize=7, colors=GREY)
    for b in (0.25, 0.5, 1, 1.5, 2, 4):
        x = np.linspace(0.01, 1, 50)
        ax.plot(x, b * x, ls="--", lw=0.7, color="#C9CFCB")
        xb = min(1, 1 / b) * 0.97
        ax.text(xb, b * xb, f"{b:g}", fontsize=7, color=GREY, ha="right", va="bottom")
    thresholds = [1, 10, 25, 50, 100]
    for model in ("RawECMWF", "MBC", "CatBoost"):
        pts = [s["events"][(model, float(t))] for t in thresholds]
        x = [1 - float(p["far"]) for p in pts]
        y = [float(p["pod"]) for p in pts]
        ax.plot(x, y, "-o", color=COLOURS[model], lw=1.8, ms=6, label=NAMES[model], zorder=3)
        if model == "CatBoost":
            for t, xi, yi in zip(thresholds, x, y, strict=True):
                ax.annotate(
                    f"{t} mm",
                    (xi, yi),
                    textcoords="offset points",
                    xytext=(7, -3),
                    fontsize=8,
                    color=INK,
                )
    ax.set_xlim(0, 1), ax.set_ylim(0, 1)
    ax.set_xlabel("Success ratio (1 − false alarm ratio)")
    ax.set_ylabel("Probability of detection")
    ax.legend(loc="lower left", frameon=False, fontsize=9)
    ax.text(
        0.99,
        0.02,
        "grey curves: critical success index\ndashed: frequency bias",
        ha="right",
        va="bottom",
        fontsize=7.5,
        color=GREY,
        transform=ax.transAxes,
    )
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    fig.tight_layout()
    path = ASSETS / "performance_diagram.png"
    fig.savefig(path), plt.close(fig)
    return path


def fig_heatmap(s: dict) -> tuple[Path, dict]:
    """Skill of MBC + AI/ML against raw ECMWF, and its gain over MBC, by year and month."""
    years = sorted({y for y, _ in s["ym"]})
    skill = np.full((len(years), 12), np.nan)
    gain = np.full((len(years), 12), np.nan)
    for (y, m), v in s["ym"].items():
        if {"RawECMWF", "MBC", "CatBoost"} <= v.keys():
            skill[years.index(y), m - 1] = 100 * (1 - v["CatBoost"] / v["RawECMWF"])
            gain[years.index(y), m - 1] = v["MBC"] - v["CatBoost"]
    fig, axes = plt.subplots(2, 1, figsize=(10.6, 4.9), dpi=200)
    for ax, data, title, unit, lim in (
        (axes[0], skill, "RMSE removed against raw ECMWF, % (MBC + AI/ML)", "%", 40),
        (axes[1], gain, "Further RMSE cut by AI/ML over MBC, mm/week", "", 1.0),
    ):
        im = ax.imshow(data, cmap="RdBu_r", vmin=-lim, vmax=lim, aspect="auto")  # red = better
        ax.set_xticks(range(12), MONTHS), ax.set_yticks(range(len(years)), years)
        ax.set_title(title, loc="left", fontsize=11, fontweight="bold")
        for i in range(len(years)):
            for j in range(12):
                v = data[i, j]
                if np.isfinite(v):
                    txt = f"{v:.0f}" if unit == "%" else f"{v:+.2f}"
                    ax.text(
                        j,
                        i,
                        txt,
                        ha="center",
                        va="center",
                        fontsize=8,
                        color="white" if abs(v) > 0.6 * lim else INK,
                    )
        ax.tick_params(length=0)
        for side in ax.spines.values():
            side.set_visible(False)
        fig.colorbar(im, ax=ax, fraction=0.025, pad=0.01)
    fig.tight_layout()
    path = ASSETS / "year_month_skill.png"
    fig.savefig(path), plt.close(fig)
    return path, {"skill": skill, "gain": gain, "years": years}


def fig_weekly(s: dict) -> Path:
    import datetime as dt

    d = [dt.date.fromisoformat(x) for x in s["dates"]]
    r = s["rmse_case"]
    fig, ax = plt.subplots(figsize=(7.6, 5.5), dpi=200)
    for model in ("MBC", "CatBoost"):
        sk = 100 * (1 - r[model] / r["RawECMWF"])
        ax.plot(d, sk, ".", ms=2.5, alpha=0.35, color=COLOURS[model])
        smooth = np.convolve(sk, np.ones(15) / 15, mode="same")
        ax.plot(
            d[7:-7],
            smooth[7:-7],
            lw=2.2,
            color=COLOURS[model],
            label=f"{NAMES[model]} (15-forecast mean)",
        )
    ax.axhline(0, color=INK, lw=0.8)
    for y in (2022, 2023, 2024):  # shade June-September, where raw ECMWF is weakest
        ax.axvspan(dt.date(y, 6, 1), dt.date(y, 9, 30), color="#F2F5F3", zorder=0)
    ax.set_ylabel("RMSE removed against raw ECMWF, %")
    ax.set_ylim(-20, 50)
    ax.legend(frameon=False, loc="upper left", fontsize=9)
    ax.text(
        0.99,
        0.97,
        "shaded: June–September",
        transform=ax.transAxes,
        ha="right",
        va="top",
        fontsize=8,
        color=GREY,
    )
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    fig.tight_layout()
    path = ASSETS / "weekly_skill.png"
    fig.savefig(path), plt.close(fig)
    return path


def fig_forest(s: dict) -> Path:
    items = [
        ("MBC minus raw ECMWF", *s["boot"][("MBC", "RawECMWF")], MBC),
        ("MBC + AI/ML minus raw ECMWF", *s["boot"][("CatBoost", "RawECMWF")], HYB),
        ("MBC + AI/ML minus MBC", *s["boot"][("CatBoost", "MBC")], HYB),
        ("Refit minus pre-refit (MBC + AI/ML)", *s["refit_vs_old"], GREY),
    ]
    fig, ax = plt.subplots(figsize=(7.4, 5.3), dpi=200)
    for i, (label, d0, lo, hi, colour) in enumerate(reversed(items)):
        ax.plot([lo, hi], [i, i], color=colour, lw=3, solid_capstyle="round")
        ax.plot(d0, i, "o", color=colour, ms=9, mec="white", mew=1.5)
        ax.text(
            max(hi, 0) + 0.08,
            i,
            minus(f"{d0:+.2f}  [{lo:+.2f}, {hi:+.2f}]"),
            va="center",
            fontsize=9,
            color=INK,
        )
    ax.set_yticks(range(len(items)), [i[0] for i in reversed(items)])
    ax.axvline(0, color=INK, lw=0.9)
    ax.set_xlim(-2.8, 1.25)
    ax.set_xlabel("Change in RMSE, mm/week (left of zero = better)")
    for side in ("top", "right", "left"):
        ax.spines[side].set_visible(False)
    ax.tick_params(axis="y", length=0)
    fig.tight_layout()
    path = ASSETS / "bootstrap_forest.png"
    fig.savefig(path), plt.close(fig)
    return path


# ------------------------------------------------------------------ slide building
class Deck:
    def __init__(self, path: Path):
        self.prs = Presentation(str(path))
        s = self.prs.slides
        self.tpl = {
            "maps": s[15],
            "amber": s[14],
            "big": s[17],
            "mbc": s[5],
        }  # slides 16, 15, 18, 6
        self.layout = s[15].slide_layout

    @staticmethod
    def _find(slide, test):
        return next(sh for sh in slide.shapes if test(sh))

    def _clone(self, slide, shape):
        el = copy.deepcopy(shape._element)
        slide.shapes._spTree.append(el)
        return slide.shapes[-1]

    @staticmethod
    def _text(shape, lines, size=None, bold=None, colour=None):
        tf = shape.text_frame
        paras = tf.paragraphs
        tpl = copy.deepcopy(paras[0]._p)
        for p in paras[1:]:
            p._p.getparent().remove(p._p)
        first = True
        for line in lines if isinstance(lines, list) else [lines]:
            if first:
                p = paras[0]
                first = False
            else:
                el = copy.deepcopy(tpl)
                tf._txBody.append(el)
                p = tf.paragraphs[-1]
            runs = p.runs
            for extra in runs[1:]:
                extra._r.getparent().remove(extra._r)
            run = runs[0] if runs else p.add_run()
            run.text = line
            if size:
                run.font.size = Pt(size)
            if bold is not None:
                run.font.bold = bold
            if colour:
                run.font.color.rgb = RGBColor.from_string(colour.lstrip("#"))

    def new(self, title: str, kicker: str):
        slide = self.prs.slides.add_slide(self.layout)
        for ph in list(slide.placeholders):
            ph._element.getparent().remove(ph._element)
        src = self.tpl["maps"]
        for sh in src.shapes:  # title, section label, slide number
            if sh.is_placeholder or (sh.has_text_frame and sh.text_frame.text.startswith("06 ·")):
                c = self._clone(slide, sh)
                if sh.is_placeholder and sh.placeholder_format.type == 1:  # title
                    self._text(c, title)
                elif not sh.is_placeholder:
                    self._text(c, kicker)
        return slide

    def callout(self, slide, x, y, w, h, head, lines, kind="green"):
        if kind == "green":  # the box under slide 16's maps (its captions sit above 4.8 in)
            parts = [
                sh
                for sh in self.tpl["maps"].shapes
                if not sh.is_placeholder and sh.shape_type in (1, 17) and sh.top >= Inches(4.8)
            ]
        else:  # the amber box on slide 15
            parts = [
                sh
                for sh in self.tpl["amber"].shapes
                if not sh.is_placeholder
                and sh.shape_type in (1, 17)
                and sh.top >= Inches(4.1)
                and sh.left >= Inches(7.4)
            ]
        body, bar, fill, htext, btext = self._callout_parts(parts)
        for sh, (dx, dy, ww, hh) in (
            (body, (0, 0, w, h)),
            (bar, (0, 0, w, 0.44)),
            (fill, (0, 0.24, w, 0.20)),
            (htext, (0.16, 0, w - 0.32, 0.44)),
            (btext, (0.16, 0.56, w - 0.32, h - 0.66)),
        ):
            c = self._clone(slide, sh)
            c.left, c.top, c.width, c.height = (
                Inches(x + dx),
                Inches(y + dy),
                Inches(ww),
                Inches(hh),
            )
            if sh is htext:
                self._text(c, head)
            elif sh is btext:
                self._text(c, lines)

    @staticmethod
    def _callout_parts(parts):
        shapes = [p for p in parts if p.shape_type == 1]
        texts = [p for p in parts if p.shape_type == 17]
        body = max(shapes, key=lambda s: s.height)
        rest = sorted((s for s in shapes if s is not body), key=lambda s: s.top)
        htext = min(texts, key=lambda s: s.top)
        btext = max(texts, key=lambda s: s.top)
        return body, rest[0], rest[1], htext, btext

    def caption(self, slide, x, y, w, text):
        src = self._find(
            self.tpl["maps"], lambda s: s.has_text_frame and s.text_frame.text == "RMSE: MBC"
        )
        c = self._clone(slide, src)
        c.left, c.top, c.width = Inches(x), Inches(y), Inches(w)
        self._text(c, text)

    def big(self, slide, x, y, number, caption, colour, w=None):
        num = self._find(
            self.tpl["big"], lambda s: s.has_text_frame and s.text_frame.text == "Jun–Sep"
        )
        cap = self._find(
            self.tpl["big"],
            lambda s: s.has_text_frame and s.text_frame.text.startswith("raw ECMWF is worse"),
        )
        a, b = self._clone(slide, num), self._clone(slide, cap)
        a.left, a.top, b.left, b.top = Inches(x), Inches(y), Inches(x), Inches(y + 0.84)
        self._text(a, number, colour=colour)
        self._text(b, caption)
        if w:
            b.width = Inches(w)

    @staticmethod
    def picture(slide, path, x, y, w=None, h=None):
        return slide.shapes.add_picture(
            str(path), Inches(x), Inches(y), Inches(w) if w else None, Inches(h) if h else None
        )

    def notes(self, slide, text):
        ns = slide.notes_slide
        if ns.notes_text_frame is None:  # this deck's notes master has no body: copy slide 16's
            body = next(
                sh
                for sh in self.tpl["maps"].notes_slide.placeholders
                if sh.placeholder_format.type == 2
            )
            ns.shapes._spTree.append(copy.deepcopy(body._element))
        tf = ns.notes_text_frame
        tf.text = text

    def move(self, slide, after_index: int):
        """Put slide right after the slide now at after_index (1-based)."""
        lst = self.prs.slides._sldIdLst
        ids = list(lst)
        el = next(i for i in ids if self.prs.slides.get(int(i.get("id"))) is slide)
        lst.remove(el)
        lst.insert(after_index, el)

    def delete(self, slide):
        lst = self.prs.slides._sldIdLst
        el = next(i for i in lst if self.prs.slides.get(int(i.get("id"))) is slide)
        rid = el.get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id")
        self.prs.part.drop_rel(rid)
        lst.remove(el)


def chart_mbc(slide, x, y, w, h):
    data = CategoryChartData()
    data.categories = [m[0] for m in MBC_FACTORS]
    data.add_series("Median factor", [m[1] for m in MBC_FACTORS])
    data.add_series("10th percentile", [m[2] for m in MBC_FACTORS])
    data.add_series("90th percentile", [m[3] for m in MBC_FACTORS])
    data.add_series("No correction (1.0)", [1.0] * 12)
    gf = slide.shapes.add_chart(
        XL_CHART_TYPE.LINE_MARKERS, Inches(x), Inches(y), Inches(w), Inches(h), data
    )
    ch = gf.chart
    ch.has_legend, ch.legend.position, ch.legend.include_in_layout = (
        True,
        XL_LEGEND_POSITION.BOTTOM,
        False,
    )
    ch.legend.font.size = Pt(11)
    ch.has_title = True
    ch.chart_title.text_frame.text = (
        "Monthly MBC factor across the 205,999 cells (below 1 = ECMWF too wet)"
    )
    ch.chart_title.text_frame.paragraphs[0].runs[0].font.size = Pt(12)
    ch.chart_title.text_frame.paragraphs[0].runs[0].font.bold = False
    va = ch.value_axis
    va.minimum_scale, va.maximum_scale, va.major_unit = 0.3, 1.5, 0.2
    va.tick_labels.font.size = Pt(10)
    va.major_gridlines.format.line.color.rgb = RGBColor.from_string("E3E7E4")
    ch.category_axis.tick_labels.font.size = Pt(10)
    styles = [
        ("0B5D33", 2.75, False),
        ("9AA39E", 1.25, False),
        ("9AA39E", 1.25, False),
        ("C0392B", 1.25, True),
    ]
    for series, (colour, width, dashed) in zip(ch.plots[0].series, styles, strict=True):
        line = series.format.line
        line.color.rgb, line.width = RGBColor.from_string(colour), Pt(width)
        if dashed:
            from pptx.enum.dml import MSO_LINE_DASH_STYLE

            line.dash_style = MSO_LINE_DASH_STYLE.DASH
            series.marker.style = None
            from pptx.enum.chart import XL_MARKER_STYLE

            series.marker.style = XL_MARKER_STYLE.NONE
        else:
            series.marker.format.fill.solid()
            series.marker.format.fill.fore_color.rgb = RGBColor.from_string(colour)
            series.marker.format.line.color.rgb = RGBColor.from_string(colour)
        series.smooth = False


def build(deck_in: Path, deck_out: Path, hpc: Path | None) -> list[str]:
    ASSETS.mkdir(parents=True, exist_ok=True)
    setup_fonts()
    s = stats()
    D = Deck(deck_in)
    original = list(D.prs.slides)
    log: list[str] = []
    g = s["global"]
    log.append(
        f"global RMSE raw {g['RawECMWF']:.3f}, MBC {g['MBC']:.3f}, AI/ML {g['CatBoost']:.3f} "
        f"({s['cases']} forecasts)"
    )

    # --- after slide 6: what MBC does
    jjas = [m for m in MBC_FACTORS if m[0] in ("Jun", "Jul", "Aug", "Sep", "Oct")]
    jjas_med = float(np.mean([m[1] for m in jjas]))
    s1 = D.new(
        "MBC lowers ECMWF rainfall most from June to October",
        "03 · WHAT MBC DOES",
    )
    chart_mbc(s1, 0.6, 1.35, 7.4, 5.4)
    D.big(
        s1,
        8.3,
        1.4,
        f"×{jjas_med:.2f}",
        "median factor June to October: ECMWF's Week-2 rain is "
        f"about {100 * (1 - jjas_med):.0f}% too high in the rainy season",
        "#E0802F",
    )
    below = [m[6] for m in MBC_FACTORS if m[0] not in ("Mar",)]
    D.big(
        s1,
        8.3,
        3.2,
        f"{100 * min(below):.0f}–{100 * max(below):.0f}%",
        "of cells get a factor below 1 in every month but March (42%), when ECMWF is too dry",
        "#0B5D33",
    )
    D.big(
        s1,
        8.3,
        5.0,
        "< 1%",
        "of cells hit the cap (3) or the floor (0.2): the prior (λ = 500 mm) keeps "
        "factors moderate",
        "#1BAF7A",
    )
    D.notes(
        s1,
        "[1:00] The monthly factor R multiplies the ECMWF ensemble mean in each cell. Below 1 means "
        "ECMWF is too wet there. Median, 10th and 90th percentile across all 205,999 cells, from "
        "extract_hybrid_technical.py on the HPC (6 Dec 2026, MBC_monthly_prior500_cap3, 2005-2021 factors "
        "used for inference). March is the exception: ECMWF is too dry at the start of the long rains.",
    )
    D.move(s1, 6)

    # --- after slide 17: maps, consistency, months, events, uncertainty
    after = 17 + 1  # slide 17 has moved down by one
    m01 = [
        crop("01_MEAN_RAINFALL_CHIRPS_RAW_MBC_REFIT.png", PANEL[k], f"mean_{k}.png")
        for k in ("tl", "tr", "bl", "br")
    ]
    s2 = D.new(
        "Corrected forecasts recover the observed rainfall pattern", "06 · MEAN RAINFALL, 2022–2024"
    )
    for i, (p, cap) in enumerate(
        zip(m01, ("Observed (CHIRPS)", "Raw ECMWF", "MBC", "MBC + AI/ML"), strict=True)
    ):
        D.picture(s2, p, 0.6 + 3.06 * i, 1.4, w=2.9)
        D.caption(s2, 0.6 + 3.06 * i, 4.32, 2.9, cap)
    D.callout(
        s2,
        0.6,
        4.85,
        12.15,
        2.0,
        "What the maps show",
        [
            "Raw ECMWF is smooth and too wet over the Ethiopian highlands and the Lake Victoria basin; "
            "it misses the dry Rift Valley and the wet spots of southern Tanzania.",
            "MBC restores the observed pattern at 0.05°; the AI/ML layer keeps it and trims the remaining wet bias.",
        ],
    )
    D.notes(
        s2,
        "[1:00] Mean Week-2 rainfall over the 551 forecasts of 2022-2024, mm/week, same colour scale. "
        "Source: FINAL_REFIT_RETROSPECTIVE_2022_2024_20261027/maps/01_MEAN_RAINFALL_CHIRPS_RAW_MBC_REFIT.png.",
    )

    k07 = [
        crop("07_SPATIAL_SKILL_RELATIVE_RAW_PERCENT.png", PANEL[k], f"skill_{k}.png")
        for k in ("tl", "tr")
    ]
    k06 = crop("06_ADDED_VALUE_BEYOND_REFIT_MBC.png", PANEL["tl"], "beyond_mbc.png")
    s3 = D.new("Skill maps: where the correction removes the most error", "06 · SKILL MAPS")
    for i, (p, cap) in enumerate(
        zip(
            (*k07, k06),
            (
                "MBC: % of raw RMSE removed",
                "MBC + AI/ML: % of raw RMSE removed",
                "AI/ML beyond MBC, mm/week",
            ),
            strict=True,
        )
    ):
        D.picture(s3, p, 0.6 + 4.1 * i, 1.35, h=3.7)
        D.caption(s3, 0.6 + 4.1 * i, 5.1, 3.85, cap)
    D.callout(
        s3,
        0.6,
        5.5,
        12.15,
        1.4,
        "Red = better than raw ECMWF",
        [
            "Over 30% of the error removed across South Sudan, Sudan's rain belt, the Ethiopian highlands and "
            "the Red Sea coast; AI/ML widens that area. Blue: the desert north, parts of Kenya and Somalia.",
            "Right: the AI/ML gain over MBC is small (under 1 mm/week) but positive across most of the region.",
        ],
    )
    D.notes(
        s3,
        "[1:00] Skill = 1 - RMSE(model)/RMSE(raw) per 0.05° cell, 2022-2024, colour scale capped at "
        "±30%. Right: RMSE(MBC) - RMSE(MBC + AI/ML), mm/week. Sources: maps/07_SPATIAL_SKILL_RELATIVE_RAW_"
        "PERCENT.png and maps/06_ADDED_VALUE_BEYOND_REFIT_MBC.png of the refit retrospective.",
    )

    w = s["win"]
    s4 = D.new(
        f"MBC + AI/ML beats raw ECMWF in {100 * w[('CatBoost', 'RawECMWF')]:.0f}% of weeks",
        "06 · WEEK BY WEEK",
    )
    D.picture(s4, fig_weekly(s), 0.6, 1.35, h=5.5)
    D.big(
        s4,
        8.6,
        1.4,
        f"{100 * w[('CatBoost', 'RawECMWF')]:.0f}%",
        f"of the {s['cases']} forecasts: MBC + AI/ML has a lower RMSE than raw ECMWF",
        HYB,
    )
    D.big(
        s4,
        8.6,
        3.2,
        f"{100 * w[('MBC', 'RawECMWF')]:.0f}%",
        "of forecasts: MBC alone beats raw ECMWF",
        MBC,
    )
    D.big(
        s4,
        8.6,
        5.0,
        f"{100 * w[('CatBoost', 'MBC')]:.0f}%",
        "of forecasts: the AI/ML layer improves on MBC",
        "#0B5D33",
    )
    D.notes(
        s4,
        "[1:00] Each dot is one forecast (domain RMSE, cos-latitude weighted); lines are 15-forecast "
        "means. Computed here from tables/per_case_metrics.csv of the refit retrospective (551 forecasts).",
    )

    hp, hm = fig_heatmap(s)
    pos = int(np.nansum(hm["gain"] > 0))
    tot = int(np.isfinite(hm["gain"]).sum())
    s5 = D.new(
        f"Month by month: AI/ML improves on MBC in {pos} of {tot} months", "06 · WHEN IT HELPS"
    )
    D.picture(s5, hp, 0.6, 1.3, w=12.1)
    D.notes(
        s5,
        "[1:00] Top: percentage of raw ECMWF's RMSE removed by MBC + AI/ML, per calendar month of each "
        "year (red = better, as on the maps). Bottom: RMSE(MBC) - RMSE(MBC + AI/ML), mm/week. Computed here from the "
        "year_month rows of tables/all_continuous_metrics.csv.",
    )

    ev = s["events"]
    s6 = D.new("Rain events: fewer false alarms, but heavy rain is still missed", "06 · EVENTS")
    D.picture(s6, fig_performance(s), 0.6, 1.3, h=5.6)
    r50, c50 = ev[("RawECMWF", 50.0)], ev[("CatBoost", 50.0)]
    c100 = ev[("CatBoost", 100.0)]
    D.callout(
        s6,
        7.3,
        1.4,
        5.45,
        2.9,
        "Reading the diagram",
        [
            "Top right is perfect. Each line runs from light (1 mm) to heavy (100 mm) weeks.",
            f"At 50 mm the correction cuts over-forecasting (bias {float(r50['frequency_bias']):.2f} → "
            f"{float(c50['frequency_bias']):.2f}) and false alarms (success ratio {1 - float(r50['far']):.2f} → "
            f"{1 - float(c50['far']):.2f}).",
            f"At 100 mm it detects only {100 * float(c100['pod']):.0f}% of events: heavy rain needs probabilities.",
        ],
    )
    a = s["auc"]
    D.callout(
        s6,
        7.3,
        4.5,
        5.45,
        2.35,
        "Telling wet from dry weeks (ROC area)",
        [
            f"{t:g} mm: raw {a[t]['RawECMWF']:.3f} · MBC {a[t]['MBC']:.3f} · MBC + AI/ML {a[t]['CatBoost']:.3f}"
            for t in (10.0, 50.0, 100.0)
        ],
        kind="amber",
    )
    D.notes(
        s6,
        "[1:15] Performance diagram (Roebber 2009): probability of detection against success ratio; "
        "grey curves are critical success index, dashed lines frequency bias. Sources: tables/event_"
        "contingency_scores.csv and deterministic_discrimination_roc.csv of the refit retrospective.",
    )

    b = s["boot"]
    s7 = D.new("How sure are we? The gains hold when the months are resampled", "06 · UNCERTAINTY")
    D.picture(s7, fig_forest(s), 0.6, 1.35, h=5.5)
    D.callout(
        s7,
        8.9,
        1.4,
        3.85,
        4.1,
        "Paired month-block bootstrap",
        [
            f"{s['blocks']} calendar months resampled 4,000 times; forecasts in the same month stay together.",
            minus(
                f"AI/ML over MBC: {b[('CatBoost', 'MBC')][0]:+.2f} mm/week, 95% interval "
                f"{b[('CatBoost', 'MBC')][1]:+.2f} to {b[('CatBoost', 'MBC')][2]:+.2f}: excludes zero."
            ),
            "Refit against pre-refit: no worse, within noise.",
            "Retrospective: 2022–2024 also guided the policy choice.",
        ],
    )
    D.notes(
        s7,
        "[1:00] Dots are the RMSE differences over all 551 forecasts, bars 95% intervals. The first "
        "three rows are computed here from tables/per_case_metrics.csv (block = calendar month, 4,000 "
        "resamples, seed 20261206); the refit row is tables/PAIRED_OLD_VS_REFIT_MONTH_BLOCK_CI.csv.",
    )

    for k, sl in enumerate((s2, s3, s4, s5, s6, s7)):
        D.move(sl, after + k)

    log.append(
        "bootstrap "
        + "; ".join(f"{a}-{c}: {v[0]:+.3f} [{v[1]:+.3f},{v[2]:+.3f}]" for (a, c), v in b.items())
    )
    log.append("wins " + ", ".join(f"{a}>{c} {100 * v:.1f}%" for (a, c), v in w.items()))
    hpc = hpc or (HERE / "hpc")
    if (hpc / "02_shap_importance.png").is_file():
        log += hpc_section(D, hpc)
    log += claude_section(D)
    log += talk_slides(D, hpc)
    # --- remove the meeting recorder, last: python-pptx names a new slide after the
    # slide count, so deleting earlier would give two slides the same file name
    D.delete(original[26])
    closing = original[29]
    for sh in closing.shapes:
        if sh.has_text_frame:
            for p in list(sh.text_frame.paragraphs):
                if "Meeting assistant" in p.text:
                    p._p.getparent().remove(p._p)
    D.delete(_find_slide(D, "Acknowledgements"))  # left out of the talk at the presenter's request
    # no presenter footer on any slide (it sits on the content layout), nor on the closing slide
    for layout in D.prs.slide_layouts:
        for sh in list(layout.shapes):
            if sh.has_text_frame and "AI/ML for Week-2 rainfall in Eastern Africa" in sh.text_frame.text:
                sh._element.getparent().remove(sh._element)
    for sl in D.prs.slides:
        for sh in list(sl.shapes):
            if sh.has_text_frame and sh.text_frame.text.strip().startswith("Sangura Joel Nyongesa · ICPAC"):
                sh._element.getparent().remove(sh._element)
    # QR code of the forecast platform on the closing slide (assets/qr_platform.png, made with segno)
    qr = HERE / "assets" / "qr_platform.png"
    if qr.is_file():
        last = _find_slide(D, "Thank you")
        D.picture(last, qr, 9.75, 1.6, w=2.7)
        D.caption(last, 9.45, 4.4, 3.3, "Scan to open the forecast platform")
        for sh in last.shapes:  # the written link goes to the forecasts page, as the QR code does
            if sh.has_text_frame:
                for para in sh.text_frame.paragraphs:
                    for run in para.runs:
                        if run.text.strip() == "icpac-ml-ai-product-three.vercel.app":
                            run.text = "icpac-ml-ai-product-three.vercel.app/forecasts"
                            run.hyperlink.address = PLATFORM_URL
    log.append(f"slides now {len(D.prs.slides)}")
    times = arrange_talk(D)
    log.append(f"talk: {len(times)} slides, the rest in the appendix")
    # speaker notes go to their own document (build_notes_docx.js), not into the deck
    notes = export_notes(D)
    for n in notes:  # the talk's own timing; appendix slides are for questions
        n["time"] = times.get(n["slide"], "")
    NOTES_JSON.write_text(json.dumps(notes, indent=1, ensure_ascii=False))
    log.append(
        f"speaker notes of {sum(1 for n in notes if n['notes'])} slides -> {NOTES_JSON.name}; cleared"
    )
    D.prs.save(str(deck_out))
    return log


NOTES_JSON = HERE / "speaker_notes.json"
PLATFORM_URL = "https://icpac-ml-ai-product-three.vercel.app/forecasts"


def export_notes(D) -> list[dict]:
    """Every slide's speaker notes, in the final order, then removed from the slides."""
    import re

    out = []
    for i, sl in enumerate(D.prs.slides, 1):
        title = next((sh.text_frame.text for sh in sl.shapes
                      if sh.is_placeholder and sh.placeholder_format.type == 1), "")  # fmt: skip
        kicker = next((sh.text_frame.text for sh in sl.shapes if not sh.is_placeholder and sh.has_text_frame
                       and sh.top < Inches(0.4) and sh.text_frame.text.strip()), "")  # fmt: skip
        text, minutes = "", ""
        if sl.has_notes_slide and sl.notes_slide.notes_text_frame is not None:
            text = sl.notes_slide.notes_text_frame.text.strip()
            m = re.match(r"\[(\d+:\d+)\]\s*", text)
            if m:
                minutes, text = m.group(1), text[m.end() :]
            sl.notes_slide.notes_text_frame.text = ""
        if not title:  # title and closing slides keep their text in other boxes
            title = next((sh.text_frame.text.split("\n")[0] for sh in sl.shapes if sh.has_text_frame
                          and len(sh.text_frame.text) > 20), "")  # fmt: skip
        out.append({"slide": i, "title": title.replace("\n", " ").strip(), "section": kicker.strip(),
                    "time": minutes, "notes": text})  # fmt: skip
    return out


# ------------------------------------------------------------------ HPC material (6 Dec 2026)
# The 2a linear leave-one-year-out report printed on the HPC (group2a_linear.py, job 4199):
# method, RMSE 2006-2021 (mm/week, 1-in-64 cell sample), change against MBC
LINEAR_119 = [
    ("Ridge, 119 inputs, by country", 13.794, -0.171),
    ("Elastic net, 119", 13.859, -0.107),
    ("Lasso, 119", 13.861, -0.105),
    ("Ridge, 119", 13.861, -0.104),
    ("Least squares, 119", 13.863, -0.103),
    ("Principal-component regression, 119", 13.863, -0.103),
    ("Ridge, 119, by season", 13.871, -0.094),
    ("Ridge, 24 operational inputs", 13.924, -0.042),
    ("Persistence (antecedent rain)", 13.944, -0.021),
]
INPUT_GROUPS = [  # group, inputs, raw variables compressed, what it holds (group_pca.py)
    (
        "Operational (live model)",
        "24",
        "-",
        "ECMWF rain mean and spread, MBC, place, season, 17 upper-air PCs",
    ),
    (
        "G1 Atmospheric state and dynamics",
        "12",
        "71",
        "u, v, q, t, z, RH at 850-200 hPa and their spread, shear, CAPE",
    ),
    (
        "G2 Moisture transport and budgets",
        "12",
        "26",
        "IVT, moisture-flux convergence, q advection, column water",
    ),
    (
        "G3 Rainfall and ensemble statistics",
        "5",
        "43",
        "ensemble rain quantiles, P(rain > x), wet days, week 1",
    ),
    (
        "G4 Antecedent rainfall and land",
        "7",
        "19",
        "CHIRPS 1-30 day totals, wet/dry days, API, soil moisture",
    ),
    (
        "G5 Ocean and climate indices",
        "10",
        "20",
        "Indian Ocean and Pacific SST boxes, DMI, Nino 3.4, MJO (RMM), SOI, QBO",
    ),
    (
        "G6 Regional circulation",
        "12",
        "16",
        "ITCZ, Somali and Turkana jets, TEJ, AEJ, Mascarene high",
    ),
    (
        "G9/10 Clouds and surface",
        "7",
        "13",
        "cloud cover, cloud water and ice, albedo, boundary layer",
    ),
    (
        "EOF patterns (6 each)",
        "30",
        "-",
        "Indian and Pacific SST, MSLP, Week-2 rain, previous 30 days' rain",
    ),
]


def add_table(slide, x, y, w, rows, widths, font=12, header_fill="0B5D33"):
    shape = slide.shapes.add_table(len(rows), len(rows[0]), Inches(x), Inches(y), Inches(w),
                                   Inches(0.36 * len(rows)))  # fmt: skip
    tbl = shape.table
    for j, wd in enumerate(widths):
        tbl.columns[j].width = Inches(wd)
    for i, row in enumerate(rows):
        for j, value in enumerate(row):
            cell = tbl.cell(i, j)
            cell.text = str(value)
            cell.fill.solid()
            cell.fill.fore_color.rgb = RGBColor.from_string(
                header_fill if i == 0 else ("EEF6F1" if i % 2 == 0 else "FFFFFF")
            )
            for para in cell.text_frame.paragraphs:
                for run in para.runs:
                    run.font.size = Pt(font)
                    run.font.bold = i == 0 or (j == 0 and font >= 12)
                    run.font.color.rgb = RGBColor.from_string("FFFFFF" if i == 0 else "1B2A22")
            cell.margin_top = cell.margin_bottom = Inches(0.04)
    return shape


def position(D, prefix: str) -> int:
    """1-based position of the slide whose title starts with prefix."""
    for i, sl in enumerate(D.prs.slides, 1):
        for sh in sl.shapes:
            if (
                sh.is_placeholder
                and sh.placeholder_format.type == 1
                and sh.text_frame.text.startswith(prefix)
            ):
                return i
    raise KeyError(prefix)


# ------------------------------------------------------------------ the 20-minute talk
#: The talk, in order: a title prefix (or a phrase in the slide's text) and its time. Every
#: other slide goes to the appendix, for questions.
TALK = [
    ("ICPAC INTERNSHIP RESEARCH", "0:15"),
    ("Internship objectives", "1:00"),
    ("Literature review", "0:50"),
    ("Data, the Week-2 target", "0:50"),
    ("17 components keep 95.4%", "0:45"),
    ("Statistical calibration methods", "0:50"),
    ("MBC lowers ECMWF rainfall most", "0:50"),
    ("Four tree-based models", "0:50"),
    ("The machine-learning workflow", "0:55"),
    ("Full-year model comparison", "0:50"),
    ("Training and explanation", "1:00"),
    ("Leave-one-year-out (LOYO)", "0:55"),
    ("12% lower error", "1:00"),
    ("Skill maps", "0:50"),
    ("Error by country", "0:50", "06 · BY COUNTRY"),
    ("When the correction helps", "0:50"),
    ("Rain events and uncertainty", "1:00"),
    ("Where the model helps most", "0:50"),
    ("Below, near or above normal", "0:45"),
    ("Case study: 8", "0:50"),
    ("Probabilities from the ensemble", "0:50"),
    ("Why add drivers", "0:50"),
    ("The 119 candidate inputs", "0:45"),
    ("First results with the 119 inputs", "0:50"),
    ("The weekly MBC + AI/ML service", "0:40"),
    ("The Copilot: Claude reasons", "1:00"),
    ("Downscaling and fine-tuning", "0:45"),
    ("Conclusions", "1:30"),
    ("\u201cAll models are wrong", "0:10"),
]


def _slide_text(sl) -> str:
    return "\n".join(sh.text_frame.text for sh in sl.shapes if sh.has_text_frame)


def _find_slide(D, prefix: str):
    for sl in D.prs.slides:
        title = next((sh.text_frame.text for sh in sl.shapes
                      if sh.is_placeholder and sh.placeholder_format.type == 1), "")  # fmt: skip
        if title.startswith(prefix):
            return sl
    for sl in D.prs.slides:
        if any(line.startswith(prefix) for line in _slide_text(sl).split("\n")):
            return sl
    raise KeyError(prefix)


def arrange_talk(D) -> dict[int, str]:
    """Put the talk's slides first, in TALK order, and mark the rest as appendix. Returns
    the talk's times by slide number."""
    talk = [(_find_slide(D, entry[0]), entry[1]) for entry in TALK]
    for (sl, _), entry in zip(talk, TALK):
        if len(entry) > 2:  # a slide built for the appendix, now in the talk
            box = _kicker_box(sl)
            if box is not None:
                set_text(box, entry[2])
    lst = D.prs.slides._sldIdLst
    pairs = [(D.prs.slides.get(int(el.get("id"))), el) for el in lst]
    el_of = {id(sl.part): el for sl, el in pairs}
    chosen = {id(sl.part) for sl, _ in talk}
    rest = [(sl, el) for sl, el in pairs if id(sl.part) not in chosen]
    rest = [p for p in rest if not _kicker(p[0]).startswith("APPENDIX")] + [
        p for p in rest if _kicker(p[0]).startswith("APPENDIX")
    ]
    for el in list(lst):
        lst.remove(el)
    for sl, _ in talk:
        lst.append(el_of[id(sl.part)])
    for sl, el in rest:
        lst.append(el)
        box = _kicker_box(sl)
        if box is not None and not box.text_frame.text.startswith("APPENDIX"):
            set_text(box, "APPENDIX · " + box.text_frame.text)
    return {i: t for i, (_, t) in enumerate(talk, 1)}


def _kicker_box(sl):
    return next((sh for sh in sl.shapes if not sh.is_placeholder and sh.has_text_frame
                 and sh.top < Inches(0.4) and sh.text_frame.text.strip()), None)  # fmt: skip


def _kicker(sl) -> str:
    box = _kicker_box(sl)
    return box.text_frame.text if box is not None else ""


def talk_slides(D, H: Path) -> list[str]:
    """Four slides that put two related figures, or four boxes, side by side for the
    20-minute talk; the slides they combine stay in the appendix."""
    A = HERE / "assets"
    # training and SHAP
    t = D.new("Training and explanation: what CatBoost learned", "04 · TRAINING AND SHAP")
    D.picture(t, H / "01_learning_curve.png", 0.6, 1.6, w=6.0)
    D.picture(t, H / "02_shap_importance.png", 7.82, 1.3, h=3.8)
    D.callout(t, 0.6, 5.25, 6.0, 1.6, "Training", [
        "300 trees on all 647 million rows of 2005-2021: 15.6 hours, 187 s per tree.",
        "Training error 13.86 to 13.42 mm/week and still falling: held-out years decide, not this curve.",
    ])  # fmt: skip
    D.callout(t, 6.85, 5.25, 5.9, 1.6, "What SHAP shows", [
        "Leading inputs: upper-air pattern 1, ensemble spread, the MBC value, pattern 4, latitude.",
        "A small, targeted correction: spread 2.3 mm/week against a 13.8 mm/week error.",
    ], kind="amber")  # fmt: skip
    D.notes(t, "Left: the training curve of the operational CatBoost, 300 trees fitted on every 0.05 "
            "degree cell of 3,148 forecasts. Error still falls at 300 trees, but whether more trees help is "
            "decided on held-out years, not on training error. Right: SHAP splits each correction into "
            "the share of every input, in mm/week. Upper-air pattern 1, the ensemble spread and the MBC "
            "value lead; the correction is small (sd 2.3) next to the error (sd 13.8), so CatBoost nudges "
            "MBC rather than rewriting it. SHAP explains the model, not the atmosphere. HPC export, 6 Dec "
            "2026.")  # fmt: skip

    # week by week and month by month
    w = D.new("When the correction helps: week by week and month by month", "06 · WHEN IT HELPS")
    D.picture(w, A / "weekly_skill.png", 0.6, 1.35, w=6.0)
    D.picture(w, A / "year_month_skill.png", 6.85, 1.35, w=5.9)
    D.callout(w, 6.85, 4.3, 5.9, 2.0, "Reading the two charts", [
        "MBC + AI/ML beats raw ECMWF in 89% of weeks; MBC alone in 87%.",
        "The largest gains come every June to September, when raw ECMWF is worse than climatology.",
        "AI/ML improves on MBC in 31 of 36 months (67% of weeks).",
    ])  # fmt: skip
    D.notes(w, "Left: share of raw ECMWF's error removed, forecast by forecast (dots) and as a "
            "15-forecast mean (lines); June to September shaded. Right, top: % of raw RMSE removed by "
            "MBC + AI/ML for each month of 2022-2024; bottom: the further cut by AI/ML over MBC, red where "
            "AI/ML helps. The gain is seasonal and repeats each year; AI/ML adds most in the rainy season "
            "of the north.")  # fmt: skip

    # events and uncertainty
    e = D.new("Rain events and uncertainty: fewer false alarms, gains that hold", "06 · EVENTS AND UNCERTAINTY")
    D.picture(e, A / "performance_diagram.png", 1.5, 1.3, h=3.75)
    D.picture(e, A / "bootstrap_forest.png", 7.18, 1.3, h=3.75)
    D.callout(e, 0.6, 5.2, 6.0, 1.65, "Rain events (performance diagram)", [
        "At 50 mm/week: frequency bias 1.04 to 0.65, success ratio 0.46 to 0.66.",
        "Wet and dry weeks told apart well: ROC area 0.94-0.95. Above 100 mm: only 8% detected.",
    ])  # fmt: skip
    D.callout(e, 6.85, 5.2, 5.9, 1.65, "Month-block bootstrap (36 months, 4,000 resamples)", [
        "MBC + AI/ML minus raw: -2.11 mm/week [-2.60, -1.65].",
        "MBC + AI/ML minus MBC: -0.21 [-0.33, -0.09]: small, but it excludes zero.",
    ], kind="amber")  # fmt: skip
    D.notes(e, "Left: top right is perfect; each line goes from light (1 mm) to heavy (100 mm) weeks. "
            "The correction cuts over-forecasting and false alarms at 50 mm, but heavy rain is still "
            "missed: that needs probabilities. Right: resampling whole calendar months keeps the weeks of "
            "a month together, so the intervals are honest; both gains hold, and the refit is no worse than "
            "the pre-refit model (-0.05, interval -0.11 to +0.02).")  # fmt: skip

    # the Copilot and Claude, in one slide
    c = D.new("The Copilot: Claude reasons, the tools give the numbers", "08 · THE COPILOT AND CLAUDE")
    steps = [
        ("2A78D6", "Question", "12 languages; files or images", False),
        ("0F8A43", "Forecast read first", "for rainfall questions", False),
        ("0B5D33", "Claude calls tools", "up to 6 rounds, 18 tools", False),
        ("E9A818", "Figure check", "every mm and % in the tool results", True),
        ("1BAF7A", "Answer", "with maps and sources", False),
    ]  # fmt: skip
    bw, gap = 2.06, 0.36
    for i, (fill, head, sub, dark) in enumerate(steps):
        x = 0.6 + i * (bw + gap)
        flow_box(c, x, 1.35, bw, 1.0, fill, head, sub, dark)
        if i < len(steps) - 1:
            flow_arrow(c, x + bw + 0.05, 1.73)
    boxes = [
        ("What Claude does", ["Chooses the tools a question needs.",
                              "Reads forecast, observations and verification together.",
                              "Writes like a forecaster, in 12 languages."], "green"),
        ("What the code decides", ["Numbers come only from the tools.",
                                   "Read-only: no forecasts, approvals or publishing.",
                                   "The model is a setting; it can be swapped."], "amber"),
        ("What it brings", ["Bulletin drafts from the forecast, revised on request.",
                            "Answers for member states in their languages.",
                            "Compares another centre's forecast with ICPAC's."], "green"),
        ("Trust", ["Every figure checked; one retry, then fixed sentences.",
                   "Each answer records the tools it used.",
                   "A forecaster approves every bulletin."], "amber"),
    ]  # fmt: skip
    for i, (head, lines, kind) in enumerate(boxes):
        D.callout(c, 0.6 + i * 3.08, 2.65, 2.92, 3.15, head, lines, kind=kind)
    D.caption(c, 0.6, 6.0, 12.15, "Claude through Anthropic's Messages API with tool use. If the figure "
              "check fails twice, Claude declines or the service is down, the Copilot answers with checked, "
              "fixed sentences.")  # fmt: skip
    D.notes(c, "The Copilot is an agent built on Claude through Anthropic's Messages API with tool use. "
            "Claude decides which of the service's tools it needs and calls them; the tools are the "
            "service's own code and data, so Claude never computes the forecast. Before an answer is shown, "
            "the code checks that every rainfall amount and percentage appears in what the tools returned; "
            "one retry, then the Copilot falls back to fixed sentences. Claude brings understanding, "
            "reasoning and language; the service keeps the numbers and the decisions. Details and the full "
            "tool list are in the appendix.")  # fmt: skip
    return ["20-minute talk: 4 combined slides (training and SHAP, when it helps, events and "
            "uncertainty, the Copilot and Claude)"]


def flow_box(slide, x, y, w, h, fill, head, sub, dark_text=False):
    """A coloured step box: a bold heading and one line under it."""
    box = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(x), Inches(y), Inches(w), Inches(h))
    box.fill.solid()
    box.fill.fore_color.rgb = RGBColor.from_string(fill)
    box.line.fill.background()
    box.shadow.inherit = False
    tf = box.text_frame
    tf.word_wrap = True
    tf.vertical_anchor = MSO_ANCHOR.MIDDLE
    for side in ("margin_left", "margin_right"):
        setattr(tf, side, Inches(0.1))
    colour = RGBColor.from_string("1B2A22" if dark_text else "FFFFFF")
    for i, (text, size, bold) in enumerate(((head, 13, True), (sub, 10.5, False))):
        para = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        para.alignment = PP_ALIGN.CENTER
        run = para.add_run()
        run.text = text
        run.font.size, run.font.bold, run.font.color.rgb = Pt(size), bold, colour
        if i:
            para.space_before = Pt(4)
    return box


def flow_arrow(slide, x, y):
    arrow = slide.shapes.add_shape(MSO_SHAPE.RIGHT_ARROW, Inches(x), Inches(y), Inches(0.26), Inches(0.24))
    arrow.fill.solid()
    arrow.fill.fore_color.rgb = RGBColor.from_string("9AA19B")
    arrow.line.fill.background()
    arrow.shadow.inherit = False


def set_text(shape, text):
    """Replace a text box's words, keeping its first run's formatting."""
    paras = shape.text_frame.paragraphs
    for extra in paras[1:]:
        extra._p.getparent().remove(extra._p)
    runs = paras[0].runs
    for extra in runs[1:]:
        extra._r.getparent().remove(extra._r)
    runs[0].text = text


def claude_section(D) -> list[str]:
    """How the Copilot uses Claude, and what it brings: two slides after the Copilot slide.
    Also brings the original slides up to date (the Copilot runs on Claude, not Groq)."""
    first = D.prs.slides[0]
    for sh in first.shapes:
        if sh.has_text_frame and sh.text_frame.text.startswith("ICPAC INTERNSHIP RESEARCH"):
            set_text(sh, "ICPAC INTERNSHIP RESEARCH · DECEMBER 2026")
    copilot = D.prs.slides[position(D, "The Forecaster Copilot") - 1]
    for sh in copilot.shapes:
        if not sh.has_text_frame:
            continue
        if sh.text_frame.text == "18 read-only tools the agent calls":
            set_text(sh, "18 tools the agent calls (17 read-only)")
        elif sh.text_frame.text == "Language model (agent)":
            set_text(sh, "Claude (agent)")
        elif "Groq" in sh.text_frame.text:
            for para in sh.text_frame.paragraphs:
                if "Groq" in para.text:
                    for extra in para.runs[1:]:
                        extra._r.getparent().remove(extra._r)
                    para.runs[0].text = "Runs on Claude (Anthropic); other models can be swapped in"

    a = D.new("How the Copilot works: Claude reasons, the tools give the numbers",
              "08 · THE COPILOT, INSIDE")  # fmt: skip
    steps = [
        ("2A78D6", "1 · Question", "Any of 12 languages; a file or image may be attached", False),
        ("0F8A43", "2 · Forecast read first", "Rain questions get this week's forecast up front", False),
        ("0B5D33", "3 · Claude plans, calls tools", "Up to 6 rounds: 17 read-only tools, 1 draft tool", False),
        ("E9A818", "4 · Figure check", "Every mm and % must be in the tool results; one retry", True),
        ("1BAF7A", "5 · Answer", "With maps, sources and the list of tools used", False),
    ]  # fmt: skip
    w, gap = 2.06, 0.36
    for i, (fill, head, sub, dark) in enumerate(steps):
        x = 0.6 + i * (w + gap)
        flow_box(a, x, 1.4, w, 1.35, fill, head, sub, dark)
        if i < len(steps) - 1:
            flow_arrow(a, x + w + 0.05, 1.955)
    D.caption(
        a,
        0.6,
        2.85,
        11.8,
        "If the figure check fails twice, Claude declines, or the service is unreachable, the Copilot "
        "answers with checked, fixed sentences instead.",
    )
    D.callout(
        a,
        0.6,
        3.45,
        5.95,
        3.4,
        "What Claude does",
        [
            "Works out what the question needs and which tools give it.",
            "Reads the forecast, observed rainfall and verification together.",
            "Writes like a forecaster: where rain falls, why, and what it means for farming, water "
            "and preparedness.",
            "Translates answers and bulletins; reads uploaded files and images.",
            "Drafts bulletin wording when a forecaster asks.",
        ],
    )
    D.callout(
        a,
        6.8,
        3.45,
        5.95,
        3.4,
        "What the code decides, not Claude",
        [
            "Numbers come only from the service's tools: a figure no tool returned blocks the answer.",
            "Read-only: it cannot run a forecast, approve or publish.",
            "A bulletin draft keeps its layout, every figure and a plain tone, or the computed draft stands.",
            "The forecaster reviews and approves before anything is sent.",
            "The model is a setting: Claude by default, others can replace it.",
        ],
        kind="amber",
    )
    D.notes(
        a,
        "[1:15] The Copilot is an agent built on Claude through Anthropic's Messages API with tool use. "
        "A question comes in; for rainfall questions the service reads this week's forecast first so "
        "Claude can answer in one step. Claude then decides which of the tools it needs (forecast, "
        "country, verification, seasonal skill, bulletin, monitoring, maps, references and web search) "
        "and calls them, up to six rounds. The tools are the service's own code and data: Claude never "
        "computes the forecast. Before the answer is shown, the code checks that every rainfall amount "
        "and percentage in it appears in what the tools returned; if not, Claude is told which figures "
        "and gets one chance to rewrite; a second failure blocks the answer and the Copilot falls back "
        "to fixed sentences. The division of labour is the point: Claude brings understanding, "
        "reasoning and language; the service keeps the numbers and the decisions. chatbot/agent.py.",
    )
    D.move(a, position(D, "The Forecaster Copilot"))

    b = D.new("What Claude brings to the forecast service", "08 · THE COPILOT, VALUE")
    D.callout(
        b,
        0.6,
        1.4,
        3.95,
        3.1,
        "For forecasters",
        [
            "A first bulletin draft from the forecast: headline, decision note, rainfall and country focus.",
            "Changes on request (shorter, stress one country) as a new draft version.",
            "Verification, skill and season questions answered from the service's own scores.",
        ],
    )
    D.callout(
        b,
        4.7,
        1.4,
        3.95,
        3.1,
        "For member states and users",
        [
            "Answers in English, Kiswahili, Amharic, Somali, Arabic, French, Tigrinya, Afaan Oromo, "
            "Kinyarwanda, Kirundi, Luganda and Shona.",
            "Plain climate language, with maps and sources.",
            "Compares another centre's uploaded forecast with ICPAC's.",
        ],
    )
    D.callout(
        b,
        8.8,
        1.4,
        3.95,
        3.1,
        "Trust, by design",
        [
            "No invented numbers: figures are checked against the tool results.",
            "Each answer records the tools it used.",
            "A person approves every bulletin; fixed sentences if Claude is unavailable.",
        ],
        kind="amber",
    )
    D.big(b, 0.8, 4.85, "12", "languages for answers and bulletins, including Kiswahili, Amharic, Somali and "
          "Tigrinya", "#0B5D33", w=3.7)  # fmt: skip
    D.big(b, 4.9, 4.85, "18", "tools Claude can call: 17 read-only, 1 that drafts a bulletin", "#1BAF7A",
          w=3.7)  # fmt: skip
    D.big(b, 9.0, 4.85, "100%", "of rainfall figures in forecast answers checked against the tool results",
          "#E0802F", w=3.7)  # fmt: skip
    D.notes(
        b,
        "[1:00] What it adds. For forecasters, time: Claude turns the computed bulletin into readable "
        "climate language, section by section; a section is kept only if it has the same paragraphs, every "
        "number is a forecast figure, it is no longer than before and it passes the tone check; otherwise "
        "the computed draft stands (chatbot/bulletin_writer.py, chatbot/tone.py). For users, reach: the "
        "forecast explained in twelve languages. For ICPAC, trust: the language model never supplies a "
        "number, and nothing is released without a forecaster. The provider is a setting, so ICPAC can "
        "change model or self-host without changing the service.",
    )
    D.move(b, position(D, "How the Copilot works"))
    return ["Claude section: 2 slides after the Copilot; slide 1 date and slide 38 provider updated"]


def hpc_section(D, H: Path) -> list[str]:
    log = []
    with open(H / "tercile_scores.csv", newline="") as f:
        terc = {(r["model"], r["season"]): float(r["hss"]) for r in csv.DictReader(f)}

    # 02 features: the operational PCA scree
    a = D.new("17 components keep 95.4% of the upper-air variance", "02 · FEATURES")
    D.picture(a, H / "operational_pca_scree.png", 1.43, 1.25, w=10.5)
    D.callout(
        a,
        0.6,
        5.35,
        12.15,
        1.55,
        "The 24 inputs, and why compress",
        [
            "Rainfall (ECMWF mean, spread, MBC value), place (latitude, longitude), season (2) and 17 upper-air "
            "components from 30 summaries (15 diagnostics, mean and spread).",
            "The summaries are strongly correlated; 17 components keep 95.4% of their variance, fitted on "
            "2005-2021 and frozen for live forecasts.",
        ],
    )
    D.notes(
        a,
        "[0:45] Scree of ATMOS30_PCA_REFIT_2005_2021.npz (the refit's PCA): explained variance per "
        "component and cumulative; 17 kept. From deck_extras.py inputs on the HPC, 6 Dec 2026.",
    )
    D.move(a, position(D, "Feature preparation"))

    # 03 what MBC does: the twelve factor maps
    b = D.new("Where MBC corrects ECMWF, month by month", "03 · WHAT MBC DOES")
    D.picture(b, H / "04_mbc_factor_maps.png", 0.6, 1.3, h=5.65)
    D.callout(
        b,
        7.0,
        1.4,
        5.75,
        2.3,
        "Reading the maps",
        [
            "Each cell's ECMWF Week-2 rain is multiplied by its factor for the month the forecast starts.",
            "Blue (below 1): ECMWF too wet, rain is cut. Red (above 1): ECMWF too dry, rain is raised.",
        ],
    )
    D.callout(
        b,
        7.0,
        3.9,
        5.75,
        2.95,
        "What stands out",
        [
            "June to October: blue over most of the region, the wettest part of ECMWF's bias.",
            "March to May: red over Ethiopia, Kenya and Somalia, where ECMWF is too dry early in the long rains.",
            "Factors stay between 0.2 and 3: the prior (500 mm) keeps them moderate.",
        ],
        kind="amber",
    )
    D.notes(
        b,
        "[1:00] 04_mbc_factor_maps.png from extract_hybrid_technical.py (HPC, 6 Dec 2026): the "
        "2005-2021 monthly factors used for inference, MBC_monthly_prior500_cap3. Log colour scale.",
    )
    D.move(b, position(D, "MBC lowers ECMWF rainfall"))

    # 04 training and what the model learned
    c = D.new("Training on 647 million rows: 300 trees in 15.6 hours", "04 · TRAINING")
    D.picture(c, H / "01_learning_curve.png", 0.6, 1.35, w=7.6)
    D.big(
        c,
        8.6,
        1.4,
        "15.6 h",
        "to fit 300 trees on the full grid, 2005-2021 (187 s per tree)",
        "#0B5D33",
    )
    D.big(
        c,
        8.6,
        3.2,
        "647 M",
        "training rows: every 0.05° cell of 3,148 forecasts, no subsampling",
        HYB,
    )
    D.callout(
        c,
        0.6,
        5.55,
        12.15,
        1.35,
        "Reading the curve",
        [
            "Training error falls from 13.86 to 13.42 mm/week and is still falling at 300 trees. Whether more trees "
            "help must be tested on held-out years: training error alone cannot say.",
        ],
    )
    D.notes(
        c,
        "[0:50] learn_error.tsv of the final refit (FINAL_REFIT_CATBOOST_2005_2021_V1/logs); fit time "
        "from time_left.tsv: 15.58 h, 187 s per tree. Rows: FULL_REFIT_FEATURE_STORE_MANIFEST.json.",
    )
    D.move(c, position(D, "Later comparison favoured"))  # before section 05 (LOYO)

    d = D.new("What the model learned: SHAP values", "04 · EXPLAINING THE MODEL")
    D.picture(d, H / "02_shap_importance.png", 0.6, 1.3, h=5.65)
    D.callout(
        d,
        6.9,
        1.4,
        5.85,
        2.75,
        "How to read SHAP",
        [
            "SHAP splits each correction into the share from every input, in mm/week; the shares add up exactly "
            "to the model's correction.",
            "Bar = the average size of an input's share. Longer bar: the model leans on it more.",
        ],
    )
    D.callout(
        d,
        6.9,
        4.35,
        5.85,
        2.5,
        "What it says",
        [
            "Upper-air pattern 1, the ensemble spread and the MBC value lead (about 0.7-0.9 mm/week each).",
            "Small, targeted corrections: spread 2.3 mm/week against 13.8 for the error MBC leaves.",
            "It explains the model, not the atmosphere.",
        ],
        kind="amber",
    )
    D.notes(
        d,
        "[1:00] Mean |SHAP| of the refit CatBoost on 300,000 sampled training rows (25,000 per month); "
        "expected value -0.024 mm/week; correction sd 2.28 vs residual sd 13.85, correlation 0.28. "
        "From extract_hybrid_technical.py (HPC, 6 Dec 2026). SHAP: Lundberg and Lee (2017).",
    )
    D.move(d, position(D, "Training on 647 million rows"))

    # 06 verification: terciles and a case study
    e = D.new("Below, near or above normal: the correction adds categorical skill", "06 · TERCILES")
    D.picture(e, H / "tercile_hit_rate_maps.png", 1.4, 1.3, h=3.85)
    rows = [["Heidke skill (0 = chance)", "All", "DJF", "MAM", "JJA", "SON"]]
    for key, name in (("raw", "Raw ECMWF"), ("mbc", "MBC"), ("aiml", "MBC + AI/ML")):
        rows.append(
            [name] + [f"{terc[(key, sn)]:.2f}" for sn in ("all", "DJF", "MAM", "JJA", "SON")]
        )
    add_table(e, 0.6, 5.3, 6.6, rows, [2.4, 0.84, 0.84, 0.84, 0.84, 0.84])
    D.callout(
        e,
        7.5,
        5.25,
        5.25,
        1.65,
        "Reading it",
        [
            f"Most of the gain is MBC's; JJA, the hardest season, gains most ({terc[('raw', 'JJA')]:.2f} "
            f"to {terc[('aiml', 'JJA')]:.2f}).",
            "White: dry cells where 'below normal' means 0 mm, left out.",
        ],
        kind="amber",
    )
    D.notes(
        e,
        "[1:00] Terciles per 0.05° cell and start month from 2005-2021 CHIRPS (refit store); 2022-2024 "
        "forecasts and observations categorised; Heidke skill corrects for chance. Cells whose lower tercile is 0 mm are left out (about 45% of "
        "the cell-weeks, mostly the dry north and northern Kenya): there a dry week would count as a free "
        "near-normal hit. deck_extras.py terciles, HPC 7 Dec 2026.",
    )
    D.move(e, position(D, "How sure are we?"))

    f2 = D.new("Case study: 8–14 April 2024, during the long-rains floods", "06 · CASE STUDY")
    D.picture(f2, H / "case_study_2024-04-01.png", 0.6, 1.3, w=9.0)
    D.callout(
        f2,
        9.85,
        1.4,
        2.9,
        5.45,
        "What it shows",
        [
            "Observed: 50-100 mm over Tanzania, Kenya and the Lake Victoria basin.",
            "Raw ECMWF stays mostly under 30 mm there.",
            "MBC and AI/ML raise those totals and match the tercile pattern: above normal in the south, below in "
            "South Sudan and Ethiopia.",
            "The heaviest totals are still too low.",
        ],
    )
    D.notes(
        f2,
        "[1:00] Forecast started 1 April 2024 (Week-2 = 8-14 April), the wettest April-May 2024 start "
        "over Kenya and Tanzania in the test store. Top: amounts in ICPAC's classes; bottom: terciles. "
        "deck_extras.py terciles, HPC 7 Dec 2026.",
    )
    D.move(f2, position(D, "Below, near or above normal"))

    # 07 drivers: the 119 inputs and the first results
    g = D.new("The 119 candidate inputs, in nine groups", "07 · CLIMATE DRIVERS")
    rows = [["Group", "Inputs", "Compressed from", "What it holds"]] + [
        list(r) for r in INPUT_GROUPS
    ]
    rows.append(["Total", "119", "208 variables", "65 group components + 30 EOF patterns + the 24"])
    add_table(g, 0.6, 1.35, 12.15, rows, [3.4, 0.9, 1.6, 6.25], font=11)
    D.notes(
        g,
        "[1:00] Column list of the full-mask driver table (features_full/FEATURE_TABLE_MANIFEST.json); "
        "counts from deck_extras.py inputs (HPC, 6 Dec 2026); group contents from group_pca.py. Each group is "
        "reduced by PCA fitted on 2005-2021; the number kept follows Kaiser, broken stick, North and "
        "variance criteria (appendix).",
    )
    D.move(g, position(D, "Why add drivers"))

    h = D.new(
        "First results with the 119 inputs: every linear model beats MBC", "07 · 119-INPUT STUDY"
    )
    data = CategoryChartData()
    data.categories = [r[0] for r in reversed(LINEAR_119)]
    data.add_series("RMSE change against MBC, mm/week", [r[2] for r in reversed(LINEAR_119)])
    gf = h.shapes.add_chart(XL_CHART_TYPE.BAR_CLUSTERED, Inches(0.6), Inches(1.35), Inches(7.6),
                            Inches(5.5), data)  # fmt: skip
    ch = gf.chart
    ch.has_legend = False
    ch.has_title = True
    ch.chart_title.text_frame.text = "RMSE change against MBC, mm/week (left = better), 2006-2021"
    ch.chart_title.text_frame.paragraphs[0].runs[0].font.size = Pt(12)
    ch.chart_title.text_frame.paragraphs[0].runs[0].font.bold = False
    ch.value_axis.tick_labels.font.size = Pt(10)
    ch.category_axis.tick_labels.font.size = Pt(11)
    ch.category_axis.tick_label_position = XL_TICK_LABEL_POSITION.LOW  # names left of the bars
    ch.value_axis.minimum_scale, ch.value_axis.maximum_scale = -0.24, 0.0  # room for the labels
    ch.value_axis.major_gridlines.format.line.color.rgb = RGBColor.from_string("E3E7E4")
    pl = ch.plots[0]
    pl.has_data_labels = True
    pl.data_labels.number_format, pl.data_labels.number_format_is_linked = "+0.000;-0.000", False
    pl.data_labels.font.size = Pt(10)
    for k, point in enumerate(pl.series[0].points):
        name = list(reversed(LINEAR_119))[k][0]
        point.format.fill.solid()
        point.format.fill.fore_color.rgb = RGBColor.from_string(
            "0B5D33" if "by country" in name else ("1BAF7A" if "119" in name else "9AA39E")
        )
    D.big(
        h,
        8.6,
        1.4,
        "16 of 16",
        "years: the best model (ridge, 119 inputs, by country) beats MBC",
        "#0B5D33",
    )
    D.big(h, 8.6, 3.2, "−0.17 vs −0.04", "mm/week: 119 inputs against the 24 operational ones", HYB)
    D.callout(
        h,
        8.6,
        5.0,
        4.15,
        1.85,
        "Machine learning, next",
        [
            "9 learners, 24 vs 119 inputs, 17-year leave-one-year-out: resubmitted after a fix; results pending.",
        ],
        kind="amber",
    )
    D.notes(
        h,
        "[1:00] Group 2a linear models refitted leave-one-year-out (17 folds) on the 1-in-64 cell sample, "
        "RMSE 2006-2021 against MBC 13.966 mm/week (group2a_linear.py, HPC job 4199, LINEAR_METRICS.csv). "
        "Lasso keeps the operational inputs plus G1 components 4 and 8 in every fold. Sample metrics: not "
        "comparable with the 2022-2024 full-grid numbers.",
    )
    D.move(h, position(D, "The 119 candidate inputs"))

    # appendix: SHAP dependence and how many components each group keeps
    i = D.new("How the leading inputs change the correction (SHAP dependence)", "APPENDIX")
    D.picture(i, H / "03_shap_dependence.png", 0.6, 1.3, w=9.0)
    D.callout(
        i,
        9.85,
        1.4,
        2.9,
        5.45,
        "Reading it",
        [
            "Each dot is one cell-week: the input's value and its share of the correction.",
            "High ensemble spread or a high MBC value: the model lowers the rain.",
            "Upper-air pattern 1 above about 1: it adds rain.",
        ],
    )
    D.notes(
        i,
        "SHAP dependence of the six leading inputs, 300,000 sampled training rows "
        "(extract_hybrid_technical.py, HPC 6 Dec 2026).",
    )
    with open(H / "selection_criteria.csv", newline="") as fh:
        crit = list(csv.DictReader(fh))
    j = D.new("Driver groups: how many components each keeps", "APPENDIX")
    rows = [["Group", "Variables", "Kaiser", "Broken stick", "90% var.", "Kept", "Variance kept"]]
    for r in crit:
        rows.append([r["group"], r["variables"], r["kaiser"], r["broken_stick"], r["v90"], r["selected"],
                     f"{float(r['variance_selected']):.1f}%"])  # fmt: skip
    add_table(j, 0.6, 1.35, 12.1, rows, [4.6, 1.2, 1.1, 1.4, 1.2, 1.0, 1.6], font=11)
    D.picture(j, H / "G1_scree.png", 0.6, 4.35, h=2.6)
    D.caption(
        j,
        8.1,
        5.2,
        4.6,
        "Example: G1 scree, with sampling error (North), the Kaiser line, the broken stick and the 12 components kept",
    )
    D.notes(
        j,
        "selection_criteria.csv and the scree plots of pca_figures.py (ICPAC_WEEK2_DRIVERS_245_V1/"
        "figures/pca), copied by deck_extras.py inputs.",
    )
    # conclusions, against the internship brief, before the acknowledgements
    c = D.new("Conclusions: what the internship showed", "CONCLUSIONS")
    D.callout(
        c,
        0.6,
        1.35,
        7.4,
        3.45,
        "Against the internship brief",
        [
            "Data: a reproducible Week-2 dataset at 0.05° (ECMWF reforecasts 2005-2024, CHIRPS; "
            "647 million rows) on the ICPAC HPC.",
            "Models: machine learning works best on top of the dynamical model. Trees alone do not beat "
            "MBC; CatBoost on MBC's remaining error does, in 31 of 36 months.",
            "Drivers: upper-air patterns, ensemble spread and the MBC value drive today's model; ocean, MJO "
            "and soil-moisture inputs add skill (119 inputs beat MBC in every year).",
            f"Skill: RMSE 17.27 to 15.16 mm/week; tercile Heidke skill {terc[('raw', 'all')]:.2f} to "
            f"{terc[('aiml', 'all')]:.2f}; fewer false alarms at 50 mm.",
            "Service: weekly forecasts, a reviewed bulletin and a 12-language Copilot, verified live.",
        ],
    )
    D.callout(
        c,
        0.6,
        5.0,
        7.4,
        1.55,
        "Still to solve",
        [
            "Heavy rain: 8% of weeks above 100 mm detected. Probabilities need calibrating.",
            "The AI/ML gain over MBC is real in testing but too small to show in 17 live weeks.",
        ],
        kind="amber",
    )
    D.big(c, 8.5, 1.4, "12%", "lower error than raw ECMWF, 2022-2024 (551 forecasts never used in training)",
          "#0B5D33")  # fmt: skip
    D.big(c, 8.5, 3.2, "9%", "lower error than raw ECMWF in 17 live weeks, Aug-Nov 2026 (95% CI 6-13%)",
          "#1BAF7A")  # fmt: skip
    D.big(c, 8.5, 5.0, "16 of 16", "years in which the 119-input model beats MBC: the next gain is the drivers",
          "#E0802F")  # fmt: skip
    D.notes(
        c,
        "[1:30] Answer the brief point by point. AI and ML do improve ECMWF's Week-2 rainfall over Eastern "
        "Africa: 12% lower RMSE in the 2022-2024 test and about 9% live. Most of it comes from correcting "
        "the dynamical model's bias (MBC, 11 points); CatBoost adds a smaller but consistent step (-0.21 "
        "mm/week, 95% CI -0.33 to -0.09). The method is the lesson: complement the dynamical model, do not "
        "replace it. Be plain about the limits: heavy rain and probabilities. The next gains are the new "
        "climate drivers (machine-learning run on 119 inputs now on the HPC), probabilistic models and AI "
        "weather models as inputs. Recommendation: keep MBC + AI/ML operational with MBC as fallback and "
        "verify live for a full year.",
    )
    D.move(c, position(D, "Acknowledgements") - 1)
    log.append("HPC section: 11 slides (9 in the talk, 2 in the appendix)")
    return log


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--deck",
        type=Path,
        default=REPO / "docs/presentation/ICPAC_Internship_Presentation_final.pptx",
    )
    ap.add_argument(
        "--out",
        type=Path,
        default=REPO / "docs/presentation/ICPAC_Internship_Presentation_Technical.pptx",
    )
    ap.add_argument("--hpc", type=Path)
    a = ap.parse_args()
    for line in build(a.deck, a.out, a.hpc):
        print(line)
    print("written", a.out)


if __name__ == "__main__":
    main()
