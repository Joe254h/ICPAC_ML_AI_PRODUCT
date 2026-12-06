#!/usr/bin/env python3
"""Extra technical material for the presentation, built on the HPC from the stored results.
Read-only on every result folder; everything is written to OUT (and OUT.zip).

    python deck_extras.py inputs      # the 119 inputs by group, what each component stands for,
                                      # the scree plots (operational PCA and the driver groups)
    python deck_extras.py progress    # where the 119-input calibration study (group 2b) stands
    python deck_extras.py terciles    # tercile thresholds (2005-2021), 2022-2024 tercile hit
                                      # rates and Heidke skill, and a case-study week (heavy:
                                      # submit with sbatch, see below)
    python deck_extras.py zip         # zip OUT for upload

    sbatch -p parallel -c 32 --mem 96G -t 4:00:00 -o ~/deck_terciles.log \
        --wrap "cd ~/ICPAC_ML_AI_PRODUCT/training/technical_deck && python deck_extras.py terciles"

Terciles: for every 0.05 degree cell and initialisation month, the 33.3rd and 66.7th
percentiles of the observed CHIRPS Week-2 total over the 2005-2021 training cases (the refit
feature store; the test years are never used). Each 2022-2024 forecast and its observation are
then put in a category (below, near, above normal). Cells where the upper threshold is under
1 mm/week, or the lower one is 0 mm (no rain in a third of the years, so "below normal" cannot
happen and a dry week would count as a trivial "near normal" hit), are left out. Scores are area-weighted
(cos latitude). MBC + AI/ML is max(MBC + CatBoost residual, 0) with the final refit model.
"""

from __future__ import annotations

import csv
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

for _k in ("OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "OMP_NUM_THREADS"):
    os.environ.setdefault(_k, str(os.cpu_count() or 8))
import numpy as np  # noqa: E402

S2S = Path(os.environ.get("S2S_ROOT", "/scratch/njoel/s2s_master_data"))
R = S2S / "results/ICPAC_RETRAIN_2005_2025_V1"
F = R / "FINAL_REFIT_CATBOOST_2005_2021_V1"
TEST = R / "POSTREFIT_TEST_FEATURES_2022_2024_V1"
EXP = S2S / "experiments/ICPAC_WEEK2_DRIVERS_245_V1"
MASK = Path(
    os.environ.get("MASK", "/scratch/njoel/ICPAC_DATA_HUB/DOMAIN/authoritative_icpac11_mask.npz")
)
OUT = Path(os.environ.get("OUT", str(R / f"TECHNICAL_DECK_EXTRAS_{time.strftime('%Y%m%d')}")))
MODEL = F / "model/CatBoost_MBC_LOYO_FINAL_REFIT_2005_2021.cbm"
WIDTH = 26  # target, coslat, 24 features
COL = {"target": 0, "w": 1, "raw": 2, "lat": 4, "lon": 5, "mbc": 8}
GROUP_NAMES = {
    "BASE": "Operational inputs (the 24 of the live model)",
    "G1": "Atmospheric state and dynamics",
    "G2": "Moisture transport and budgets",
    "G3": "Rainfall and ensemble statistics",
    "G4": "Antecedent rainfall and land surface",
    "G5": "Ocean and climate indices",
    "G6": "Regional circulation mechanisms",
    "G910": "Cloud microphysics and cloud/surface diagnostics",
    "SST_INDIAN": "Indian Ocean SST pattern (EOF)",
    "SST_PACIFIC": "Pacific SST pattern (EOF)",
    "MSLP": "Mean sea-level pressure pattern (EOF)",
    "TP_WEEK2": "Week-2 forecast rainfall pattern (EOF)",
    "CHIRPS_PRIOR30": "Previous 30 days' observed rainfall pattern (EOF)",
}
BASE_DESC = {
    "X_mean_mmweek": "ECMWF ensemble-mean Week-2 rainfall",
    "X_spread_mmweek": "ECMWF ensemble spread",
    "latitude_deg": "latitude",
    "longitude_deg": "longitude",
    "doy_sin": "season (sine of day of year)",
    "doy_cos": "season (cosine of day of year)",
    "MBC_forecast_mmweek": "MBC-corrected rainfall",
}
INK, QUIET, GRID = "#1B2A22", "#66706A", "#E3E7E4"
RAIN = [  # the ICPAC bulletin's rainfall classes, mm/week
    (0, 1, "#d8d8d8"), (1, 10, "#ffa500"), (10, 30, "#ffff00"), (30, 50, "#caff70"),
    (50, 100, "#00ff00"), (100, 200, "#66cd00"), (200, 1e9, "#228b22"),
]  # fmt: skip
TERCILE = ["#B5651D", "#E8E8E2", "#1B8A5A"]  # below, near, above normal


def say(*a):
    print(*a, flush=True)


def plt_():
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    plt.rcParams.update({"font.size": 10, "axes.edgecolor": QUIET, "axes.labelcolor": INK,
                         "xtick.color": QUIET, "ytick.color": QUIET})  # fmt: skip
    return plt


# ------------------------------------------------------------------ 1 inputs and scree
def find_columns() -> tuple[list[str], Path]:
    """The column list of the full-mask driver table (truth, coslat, then the 119 inputs)."""
    for folder in (EXP / "features_full", EXP / "features"):
        for meta in sorted(folder.glob("*.json")):
            try:
                d = json.loads(meta.read_text())
            except (OSError, ValueError):
                continue
            cols = d.get("columns")
            if isinstance(cols, list) and cols[:2] == ["truth", "coslat"]:
                return cols, meta
    raise SystemExit(f"no driver-table metadata with a column list under {EXP}")


def group_of(name: str) -> str:
    if name in BASE_DESC or name.startswith("atmospheric_PC"):
        return "BASE"
    for g in ("G910", "G1", "G2", "G3", "G4", "G5", "G6"):
        if name.startswith(g + "_"):
            return g
    for g in ("SST_INDIAN", "SST_PACIFIC", "MSLP", "TP_WEEK2", "CHIRPS_PRIOR30"):
        if name.startswith(g):
            return g
    return "other"


def group_pca(g: str):
    p = EXP / "groups" / g / f"{g}_PCA_2005_2021.npz"
    if not p.is_file():
        return None
    with np.load(p, allow_pickle=False) as z:
        return {k: z[k] for k in z.files}


def inputs() -> None:
    out = OUT / "inputs"
    out.mkdir(parents=True, exist_ok=True)
    cols, meta = find_columns()
    feats = cols[2:]
    say(f"driver table: {meta} ({len(feats)} inputs)")
    pcas = {g: group_pca(g) for g in ("G1", "G2", "G3", "G4", "G5", "G6", "G910")}
    rows, members = [], []
    for i, name in enumerate(feats, 1):
        g = group_of(name)
        desc, ev, top = BASE_DESC.get(name, ""), "", ""
        z = pcas.get(g)
        if name.startswith("atmospheric_PC"):
            desc = f"component {int(name[-2:])} of the 30 operational upper-air summaries"
        if z is not None and "_PC" in name:
            k = int(name.rsplit("_PC", 1)[1]) - 1
            comps, fn = z["components"], [str(x) for x in z["feature_names"]]
            if k < comps.shape[0]:
                ev = f"{100 * float(z['explained_variance_ratio'][k]):.1f}"
                order = np.argsort(-np.abs(comps[k]))[:4]
                top = "; ".join(f"{fn[j]} ({comps[k][j]:+.2f})" for j in order)
                desc = f"component {k + 1} of {GROUP_NAMES[g].lower()}"
        if "_PC" in name and not desc and g in GROUP_NAMES:
            desc = f"component {int(name.rsplit('_PC', 1)[1])} of {GROUP_NAMES[g].lower()}"
        if "_EOF" in name and not desc:
            desc = f"pattern {name.rsplit('_EOF', 1)[1].lstrip('_')} of {GROUP_NAMES.get(g, g)}"
        rows.append({"index": i, "input": name, "group": g, "group_name": GROUP_NAMES.get(g, g),
                     "meaning": desc, "explained_variance_pct": ev, "top_loadings": top})  # fmt: skip
    for g, z in pcas.items():
        if z is None:
            continue
        for v in (str(x) for x in z["feature_names"]):
            members.append(
                {"group": g, "group_name": GROUP_NAMES[g], "variable": v, "status": "kept"}
            )
        for v in (str(x) for x in z.get("dropped_features", [])):
            members.append(
                {"group": g, "group_name": GROUP_NAMES[g], "variable": v, "status": "dropped"}
            )
    write_csv(out / "inputs_119.csv", rows)
    write_csv(out / "group_members.csv", members)
    counts: dict[str, int] = {}
    for r in rows:
        counts[r["group"]] = counts.get(r["group"], 0) + 1
    summary = [{"group": g, "group_name": GROUP_NAMES.get(g, g), "inputs": n,
                "variables_compressed": sum(1 for m in members if m["group"] == g and m["status"] == "kept")}
               for g, n in counts.items()]  # fmt: skip
    write_csv(out / "inputs_by_group.csv", summary)
    for s in summary:
        say(
            f"  {s['group']:15s} {s['inputs']:3d} inputs  ({s['variables_compressed']} variables compressed)"
        )
    # the scree plots made by pca_figures.py, and its selection table
    figs = EXP / "figures" / "pca"
    if figs.is_dir():
        dest = out / "pca_figures"
        dest.mkdir(exist_ok=True)
        for f in sorted(figs.glob("*")):
            if f.suffix.lower() in (".png", ".csv", ".tex"):
                shutil.copy2(f, dest / f.name)
        say(f"  copied {len(list(dest.iterdir()))} files from {figs}")
    else:
        say(f"  no {figs}: run training/predictors/drivers_v1/pca_figures.py first")
    operational_scree(out)


def operational_scree(out: Path) -> None:
    """Scree of the operational PCA: 30 upper-air summaries -> 17 components."""
    files = sorted((F / "pca").glob("*.npz"))
    if not files:
        say("  no operational PCA file under", F / "pca")
        return
    with np.load(files[0], allow_pickle=False) as z:
        keys = z.files
        say(f"  operational PCA {files[0].name}: keys {keys}")
        ratio = None
        for k in ("explained_variance_ratio", "explained_ratio", "evr"):
            if k in keys:
                ratio = np.asarray(z[k], dtype=float)
        if ratio is None:
            for k in ("explained_variance", "eigenvalues", "singular_values"):
                if k in keys:
                    v = np.asarray(z[k], dtype=float) ** (2 if k == "singular_values" else 1)
                    ratio = v / v.sum()
        if ratio is None:
            say("  no explained variance in the operational PCA file; scree skipped")
            return
    ratio = ratio.ravel()
    if ratio.sum() > 1.001:  # stored as raw variances: express as shares of the total
        ratio = ratio / ratio.sum()
    n = 17
    np.savetxt(out / "operational_pca_explained_variance.csv", ratio, fmt="%.6f",
               header="explained variance ratio of each component, in order", comments="")  # fmt: skip
    plt = plt_()
    fig, (a, b) = plt.subplots(1, 2, figsize=(10, 3.8), dpi=200)
    k = np.arange(1, len(ratio) + 1)
    a.bar(k, 100 * ratio, color=["#1B8A5A" if i <= n else "#C9CFCB" for i in k])
    a.set_xlabel("Component"), a.set_ylabel("Variance explained, %")
    a.set_title("Each component", loc="left", fontsize=10)
    b.plot(k, 100 * np.cumsum(ratio), "-o", color="#1B8A5A", ms=3)
    b.axvline(n, color=INK, lw=0.8, ls="--")
    b.text(n + 0.4, 100 * np.cumsum(ratio)[n - 1] - 8,
           f"17 kept: {100 * np.cumsum(ratio)[n - 1]:.1f}%", fontsize=9)  # fmt: skip
    b.set_xlabel("Number of components"), b.set_ylabel("Cumulative variance, %")
    b.set_title("Cumulative", loc="left", fontsize=10)
    for ax in (a, b):
        ax.spines[["top", "right"]].set_visible(False)
    fig.tight_layout()
    fig.savefig(out / "operational_pca_scree.png"), plt.close(fig)
    say(
        f"  operational scree: 17 components keep {100 * np.cumsum(ratio)[n - 1]:.1f}% of the variance"
    )


def write_csv(path: Path, rows: list[dict]) -> None:
    if not rows:
        return
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader(), w.writerows(rows)


# ------------------------------------------------------------------ 2 progress of group 2b
def progress() -> None:
    out = OUT / "progress"
    out.mkdir(parents=True, exist_ok=True)
    work = EXP / "calibration"
    root = next((p for p in (work / "group2b_full", work / "group2b_quarter") if p.is_dir()), None)
    status: dict = {"checked": time.strftime("%Y-%m-%d %H:%M"), "root": str(root)}
    try:
        q = subprocess.run(["squeue", "-u", os.environ.get("USER", ""), "-o", "%.12i %.10P %.14j %.9T %.11M %R"],
                           capture_output=True, text=True, timeout=60).stdout  # fmt: skip
    except (OSError, subprocess.SubprocessError):
        q = "squeue not available"
    (out / "squeue.txt").write_text(q)
    say(q)
    if root is None:
        say("no group 2b folder under", work)
        (out / "progress.json").write_text(json.dumps(status, indent=1))
        return
    studies = ["catboost_A", "catboost_B", "lightgbm_A", "lightgbm_B", "xgboost_A", "xgboost_B",
               "rf_B", "svr_B", "mlp_B"]  # fmt: skip
    table = []
    try:
        import optuna
        from optuna.storages import JournalStorage
        from optuna.storages.journal import JournalFileBackend

        optuna.logging.set_verbosity(optuna.logging.WARNING)
    except ImportError:
        optuna = None
    for s in studies:
        row: dict = {"study": s, "trials_done": "", "best_rmse": "", "fits_done": 0}
        log = root / "optuna" / f"{s}.log"
        if optuna and log.is_file():
            try:
                st = optuna.load_study(
                    study_name=s, storage=JournalStorage(JournalFileBackend(str(log)))
                )
                done = [t for t in st.trials if t.state.name == "COMPLETE"]
                row["trials_done"] = len(done)
                row["trials_running"] = sum(t.state.name == "RUNNING" for t in st.trials)
                row["best_rmse"] = f"{min(t.value for t in done):.4f}" if done else ""
            except Exception as exc:  # a study name differs: report and go on
                row["trials_done"] = f"unreadable ({type(exc).__name__})"
        row["fits_done"] = len(list((root / "curves").glob(f"{s}_*.json")))
        row["of_fits"] = 17
        table.append(row)
        say(
            f"  {s:12s} trials {row['trials_done']!s:>4}  best {row['best_rmse']!s:>8}  fits {row['fits_done']}/17"
        )
    write_csv(out / "studies.csv", table)
    for name in ("BENCH.json", "SAMPLE_METRICS.csv", "FULL_METRICS.csv"):
        if (root / name).is_file():
            shutil.copy2(root / name, out / name)
            say("  copied", name)
    status["pred_months"] = (
        sorted(p.name for p in (root / "pred").glob("*")) if (root / "pred").is_dir() else []
    )
    status["studies"] = table
    lin = work / "group2a_full" / "linear_loyo"
    if lin.is_dir():
        for f in lin.glob("*.csv"):
            shutil.copy2(f, out / f"linear_loyo_{f.name}")
        status["linear_loyo_files"] = sorted(p.name for p in lin.iterdir())
    (out / "progress.json").write_text(json.dumps(status, indent=1, default=str))


# ------------------------------------------------------------------ 3 terciles and case study
class Grid:
    def __init__(self):
        with np.load(MASK, allow_pickle=False) as z:
            self.lat, self.lon = z["latitude"].astype(float), z["longitude"].astype(float)
            self.mask, self.country = z["domain_mask"].astype(bool), z["country_id"]
            self.names = [str(x) for x in z["country_names"]]
        self.dlat, self.dlon = self.lat[1] - self.lat[0], self.lon[1] - self.lon[0]

    def key(self, lat, lon) -> np.ndarray:
        i = np.rint((lat - self.lat[0]) / self.dlat).astype(np.int64)
        j = np.rint((lon - self.lon[0]) / self.dlon).astype(np.int64)
        if (
            (i < 0).any()
            or (i >= self.lat.size).any()
            or (j < 0).any()
            or (j >= self.lon.size).any()
        ):
            raise RuntimeError("cell coordinates outside the mask grid")
        err = max(np.abs(self.lat[i] - lat).max(), np.abs(self.lon[j] - lon).max())
        if err > 0.25 * min(abs(self.dlat), abs(self.dlon)):
            raise RuntimeError(
                f"cell coordinates do not sit on the mask grid (off by {err:.4f} deg)"
            )
        return i * self.lon.size + j


def store(path: Path, rows: int) -> np.ndarray:
    return np.memmap(path, dtype="<f4", mode="r", shape=(rows, WIDTH))


def thresholds(grid: Grid) -> tuple[np.ndarray, np.ndarray]:
    """Per month, the 33.3rd and 66.7th percentiles of observed Week-2 rain, 2005-2021."""
    cache = OUT / "terciles" / "tercile_thresholds_2005_2021.npz"
    if cache.is_file():
        with np.load(cache) as z:
            return z["t1"], z["t2"]
    ncell = grid.lat.size * grid.lon.size
    t1 = np.full((12, ncell), np.nan, np.float32)
    t2 = np.full((12, ncell), np.nan, np.float32)
    for m in range(1, 13):
        meta = json.loads((F / f"features/refit_month_{m:02d}.json").read_text())
        n, ranges = meta["rows"], meta["case_ranges"]
        x = store(F / f"features/refit_month_{m:02d}.f32", n)
        per = ranges[0]["count"]
        if any(r["count"] != per for r in ranges):
            raise RuntimeError(f"month {m}: cases differ in cell count")
        first = np.asarray(x[:per, [COL["lat"], COL["lon"]]], dtype=float)
        last = np.asarray(
            x[ranges[-1]["offset"] : ranges[-1]["offset"] + per, [COL["lat"], COL["lon"]]],
            dtype=float,
        )
        if not np.allclose(first, last):
            raise RuntimeError(f"month {m}: cell order differs between cases")
        keys = grid.key(first[:, 0], first[:, 1])
        obs = np.empty((len(ranges), per), np.float32)
        for c, r in enumerate(ranges):
            obs[c] = x[r["offset"] : r["offset"] + per, COL["target"]]
        q = np.nanpercentile(obs, [100 / 3, 200 / 3], axis=0)
        t1[m - 1, keys], t2[m - 1, keys] = q[0], q[1]
        years = sorted({r["year"] for r in ranges})
        say(f"  month {m:02d}: {len(ranges)} cases ({years[0]}-{years[-1]}), {per:,} cells")
        if years[-1] >= 2022:
            raise RuntimeError("the training store holds test years: terciles would leak")
    cache.parent.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(cache, t1=t1, t2=t2, latitude=grid.lat, longitude=grid.lon)
    return t1, t2


def category(x, a, b):
    c = np.ones(x.shape, np.int8)
    c[x < a], c[x > b] = 0, 2
    return c


def terciles(case: str | None) -> None:
    from catboost import CatBoostRegressor

    out = OUT / "terciles"
    out.mkdir(parents=True, exist_ok=True)
    grid = Grid()
    say("== tercile thresholds from 2005-2021")
    t1, t2 = thresholds(grid)
    model = CatBoostRegressor()
    model.load_model(str(MODEL))
    models = ("raw", "mbc", "aiml")
    ncell = grid.lat.size * grid.lon.size
    hits = {m: np.zeros(ncell, np.float32) for m in models}
    count = np.zeros(ncell, np.float32)
    table = {m: np.zeros((3, 3)) for m in models}  # [forecast, observed], area-weighted
    season = {}
    seasons = {12: "DJF", 1: "DJF", 2: "DJF", 3: "MAM", 4: "MAM", 5: "MAM", 6: "JJA", 7: "JJA",
               8: "JJA", 9: "SON", 10: "SON", 11: "SON"}  # fmt: skip
    kenya_tz = [i + 1 for i, n in enumerate(grid.names) if n in ("Kenya", "Tanzania")]
    candidates = []
    manifest = json.loads((TEST / "INDEPENDENT_TEST_STORE_MANIFEST.json").read_text())
    say("== 2022-2024 forecasts")
    for shard in manifest["shards"]:
        meta = json.loads((TEST / shard["meta_file"]).read_text())
        x = store(TEST / shard["data_file"], meta["rows"])
        m = shard["month"]
        for r in meta["case_ranges"]:
            block = np.asarray(x[r["offset"] : r["offset"] + r["count"]])
            keys = grid.key(block[:, COL["lat"]].astype(float), block[:, COL["lon"]].astype(float))
            a, b = t1[m - 1, keys], t2[m - 1, keys]
            ok = np.isfinite(a) & np.isfinite(b) & (b >= 1.0) & (b > a) & (a > 0)
            w = block[:, COL["w"]].astype(float)
            obs = block[:, COL["target"]]
            fc = {"raw": block[:, COL["raw"]], "mbc": block[:, COL["mbc"]]}
            fc["aiml"] = np.maximum(
                block[:, COL["mbc"]] + model.predict(block[:, 2:], thread_count=-1), 0
            )
            co = category(obs, a, b)
            count[keys[ok]] += 1
            s = seasons[m]
            season.setdefault(s, {mm: np.zeros((3, 3)) for mm in models})
            for mm in models:
                cf = category(fc[mm], a, b)
                hit = (cf == co) & ok
                hits[mm][keys[hit]] += 1
                np.add.at(table[mm], (cf[ok], co[ok]), w[ok])
                np.add.at(season[s][mm], (cf[ok], co[ok]), w[ok])
            cid = grid.country.ravel()[keys]
            sel = np.isin(cid, kenya_tz)
            candidates.append(
                (r["date"], float(np.average(obs[sel], weights=w[sel])) if sel.any() else 0.0)
            )
        say(f"  {shard['year']}-{m:02d}: {len(meta['case_ranges'])} cases")
    scores = []
    for mm in models:
        scores.append({"model": mm, "season": "all", **heidke(table[mm])})
        for s in ("DJF", "MAM", "JJA", "SON"):
            if s in season:
                scores.append({"model": mm, "season": s, **heidke(season[s][mm])})
    write_csv(out / "tercile_scores.csv", scores)
    for row in scores:
        if row["season"] == "all":
            say(
                f"  {row['model']:5s} proportion correct {row['proportion_correct']:.3f}  HSS {row['hss']:.3f}"
            )
    rate = {mm: np.where(count > 0, hits[mm] / np.maximum(count, 1), np.nan) for mm in models}
    np.savez_compressed(out / "tercile_hit_rate_maps.npz", count=count, latitude=grid.lat,
                        longitude=grid.lon, **{f"hit_rate_{mm}": rate[mm] for mm in models})  # fmt: skip
    plot_hit_rates(grid, rate, scores, out)
    # the case study: given, else the wettest April-May 2024 forecast over Kenya and Tanzania
    spring = [c for c in candidates if c[0] >= "2024-04-01" and c[0] <= "2024-05-31"]
    ranked = sorted(spring or candidates, key=lambda c: -c[1])
    write_csv(
        out / "case_candidates.csv",
        [{"date": d, "kenya_tanzania_observed_mm": f"{v:.2f}"} for d, v in ranked[:15]],
    )
    chosen = case or ranked[0][0]
    say(f"== case study {chosen} (wettest candidates: {', '.join(d for d, _ in ranked[:5])})")
    case_study(chosen, grid, t1, t2, model, out)


def heidke(t: np.ndarray) -> dict:
    n = t.sum()
    pc = np.trace(t) / n
    pe = float((t.sum(1) * t.sum(0)).sum() / n**2)
    return {"proportion_correct": round(float(pc), 4), "expected_by_chance": round(pe, 4),
            "hss": round(float((pc - pe) / (1 - pe)), 4), "weight": round(float(n), 1)}  # fmt: skip


def borders(ax, grid: Grid):
    c = grid.country.astype(float)
    c[~grid.mask] = np.nan
    ax.contour(grid.lon, grid.lat, c, levels=np.arange(0.5, len(grid.names) + 1), colors="#3a3a3a",
               linewidths=0.4)  # fmt: skip
    ax.contour(
        grid.lon, grid.lat, grid.mask.astype(float), levels=[0.5], colors="#3a3a3a", linewidths=0.6
    )


def to_grid(grid: Grid, values: np.ndarray) -> np.ndarray:
    a = values.reshape(grid.lat.size, grid.lon.size).astype(float)
    a[~grid.mask] = np.nan
    return a


def plot_hit_rates(grid: Grid, rate: dict, scores: list, out: Path) -> None:
    from matplotlib.colors import TwoSlopeNorm

    plt = plt_()
    fig, axes = plt.subplots(1, 3, figsize=(13, 5.2), dpi=200)
    labels = {"raw": "Raw ECMWF", "mbc": "MBC", "aiml": "MBC + AI/ML"}
    hss = {r["model"]: r["hss"] for r in scores if r["season"] == "all"}
    norm = TwoSlopeNorm(vmin=0.1, vcenter=1 / 3, vmax=0.8)
    for ax, mm in zip(axes, ("raw", "mbc", "aiml"), strict=True):
        im = ax.pcolormesh(
            grid.lon, grid.lat, to_grid(grid, rate[mm]), cmap="RdBu_r", norm=norm, shading="auto"
        )
        borders(ax, grid)
        ax.set_title(f"{labels[mm]}: Heidke skill {hss[mm]:.2f}", loc="left", fontsize=11)
        ax.set_aspect("equal"), ax.set_xticks([]), ax.set_yticks([])
        for s in ax.spines.values():
            s.set_visible(False)
    cb = fig.colorbar(im, ax=axes, fraction=0.025, pad=0.01)
    cb.set_label("Share of forecasts in the right tercile (chance = 0.33)")
    fig.savefig(out / "tercile_hit_rate_maps.png", bbox_inches="tight"), plt.close(fig)


def case_study(date: str, grid: Grid, t1, t2, model, out: Path) -> None:
    from matplotlib.colors import BoundaryNorm, ListedColormap

    manifest = json.loads((TEST / "INDEPENDENT_TEST_STORE_MANIFEST.json").read_text())
    for shard in manifest["shards"]:
        meta = json.loads((TEST / shard["meta_file"]).read_text())
        r = next((c for c in meta["case_ranges"] if c["date"] == date), None)
        if r:
            break
    else:
        raise SystemExit(f"case {date} is not in the 2022-2024 test store")
    x = store(TEST / shard["data_file"], meta["rows"])
    block = np.asarray(x[r["offset"] : r["offset"] + r["count"]])
    keys = grid.key(block[:, COL["lat"]].astype(float), block[:, COL["lon"]].astype(float))
    m = shard["month"]
    ncell = grid.lat.size * grid.lon.size
    fields = {"Observed (CHIRPS)": block[:, COL["target"]], "Raw ECMWF": block[:, COL["raw"]],
              "MBC": block[:, COL["mbc"]],
              "MBC + AI/ML": np.maximum(block[:, COL["mbc"]] + model.predict(block[:, 2:], thread_count=-1), 0)}  # fmt: skip
    a, b = t1[m - 1, keys], t2[m - 1, keys]
    ok = np.isfinite(a) & (b >= 1.0) & (b > a) & (a > 0)
    plt = plt_()
    bounds = [lo for lo, _, _ in RAIN] + [400]
    cmap_r, norm_r = ListedColormap([c for _, _, c in RAIN]), BoundaryNorm(bounds, len(RAIN))
    cmap_t, norm_t = ListedColormap(TERCILE), BoundaryNorm([-0.5, 0.5, 1.5, 2.5], 3)
    fig, axes = plt.subplots(2, 4, figsize=(15, 8.6), dpi=200)
    saved = {}
    for col, (name, v) in enumerate(fields.items()):
        amount = np.full(ncell, np.nan)
        amount[keys] = v
        cat = np.full(ncell, np.nan)
        cat[keys[ok]] = category(v, a, b)[ok]
        saved[name] = amount
        top, bot = axes[0, col], axes[1, col]
        im1 = top.pcolormesh(
            grid.lon, grid.lat, to_grid(grid, amount), cmap=cmap_r, norm=norm_r, shading="auto"
        )
        im2 = bot.pcolormesh(
            grid.lon, grid.lat, to_grid(grid, cat), cmap=cmap_t, norm=norm_t, shading="auto"
        )
        for ax in (top, bot):
            borders(ax, grid)
            ax.set_aspect("equal"), ax.set_xticks([]), ax.set_yticks([])
            for s in ax.spines.values():
                s.set_visible(False)
        top.set_title(name, fontsize=12, color=INK)
    end = meta["case_ranges"][meta["case_ranges"].index(r)].get("valid_end", "")
    fig.suptitle(f"Forecast from {date} (Week-2 window ending {end}): amount (top) and tercile (bottom)",
                 x=0.01, ha="left", fontsize=12)  # fmt: skip
    c1 = fig.colorbar(im1, ax=axes[0, :], fraction=0.02, pad=0.01, ticks=bounds[:-1])
    c1.set_label("mm/week (ICPAC classes)")
    c2 = fig.colorbar(im2, ax=axes[1, :], fraction=0.02, pad=0.01, ticks=[0, 1, 2])
    c2.ax.set_yticklabels(["Below normal", "Near normal", "Above normal"])
    fig.savefig(out / f"case_study_{date}.png", bbox_inches="tight"), plt.close(fig)
    np.savez_compressed(out / f"case_study_{date}.npz", latitude=grid.lat, longitude=grid.lon,
                        **{k.split(" (")[0].replace(" + ", "_").replace(" ", "_"): v for k, v in saved.items()})  # fmt: skip
    say(f"  case study map: case_study_{date}.png")


# ------------------------------------------------------------------ zip
def zip_out() -> None:
    archive = shutil.make_archive(str(OUT), "zip", root_dir=OUT.parent, base_dir=OUT.name)
    say(f"zip {archive} ({Path(archive).stat().st_size / 1024**2:.0f} MB)")


def main() -> int:
    if len(sys.argv) < 2 or sys.argv[1] not in ("inputs", "progress", "terciles", "zip", "light"):
        say(__doc__)
        return 1
    OUT.mkdir(parents=True, exist_ok=True)
    say("output:", OUT)
    what = sys.argv[1]
    if what in ("inputs", "light"):
        inputs()
    if what in ("progress", "light"):
        progress()
    if what == "terciles":
        terciles(sys.argv[2] if len(sys.argv) > 2 else None)
    if what in ("zip", "light"):
        zip_out()
    say("PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
