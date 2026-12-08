#!/usr/bin/env python3
"""Collect the technical record of the whole Week-2 pipeline into one folder and one zip,
for the presentation and the report. Read-only on every result folder.

    python collect_all_technical.py                 # writes OUT and OUT.zip
    OUT=/path/to/folder python collect_all_technical.py

What it gathers, by stage (each stage its own subfolder of OUT):
  01_data_pca        PCA and CCA summaries: explained variance, canonical correlations
  02_mbc_stats       statistical calibration leaderboard (19 MBC variants), MBC strategy
  03_selection       model selection 2020-2021, blend weight alpha, issue policy
  04_training        refit locks and manifests, model inventory, SLURM submission, log tails
  05_verification    2022-2024 tables and maps (latest cartography), per-case metrics
  06_probabilistic   ECMWF ensemble reliability, Brier, ROC, CRPS
  07_technical_deck  the figures and tables of extract_hybrid_technical.py
  08_scripts         the workflow scripts that produced all of the above
  feature_stores.md  layout of the training and test feature stores (for the tercile maps)
  INVENTORY.md       every result folder with its size and what was taken from it

Large binaries (.f32 feature stores, .cbm models, archives) are listed, never copied.
"""

from __future__ import annotations

import os
import shutil
import sys
import time
from pathlib import Path

import numpy as np

R = Path(
    os.environ.get("RESULTS", "/scratch/njoel/s2s_master_data/results/ICPAC_RETRAIN_2005_2025_V1")
)
OUT = Path(os.environ.get("OUT", str(R / f"TECHNICAL_EXPORT_{time.strftime('%Y%m%d')}")))
TEXT = {".csv", ".json", ".txt", ".md", ".tsv", ".yaml", ".yml"}
IMAGES = {".png", ".jpg", ".jpeg", ".svg", ".pdf"}
SCRIPTS = {".py", ".sh", ".slurm", ".sbatch"}
NEVER = {".f32", ".cbm", ".npy", ".gz", ".tar", ".zip", ".nc", ".grib", ".grib2", ".h5"}
MAX_COPY = 60 * 1024**2  # no single copied file above 60 MB
taken: dict[str, list[str]] = {}


def say(*parts):
    print(*parts, flush=True)


def size(path: Path) -> int:
    if path.is_file():
        return path.stat().st_size
    total = 0
    for root, _, files in os.walk(path):
        for name in files:
            try:
                total += (Path(root) / name).stat().st_size
            except OSError:
                pass
    return total


def human(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024:
            return f"{n:.0f} {unit}"
        n /= 1024
    return f"{n:.1f} PB"


def copy_kinds(src: Path, dest: Path, kinds: set[str], depth: int = 3) -> int:
    """Copy files of the given kinds under src (to the given depth), keeping sub-paths."""
    if not src.exists():
        say("  missing", src)
        return 0
    count = 0
    base = len(src.parts)
    for root, dirs, files in os.walk(src):
        here = Path(root)
        if len(here.parts) - base >= depth:
            dirs[:] = []
        for name in files:
            f = here / name
            ext = f.suffix.lower()
            if ext in NEVER or ext not in kinds:
                continue
            try:
                if f.stat().st_size > MAX_COPY:
                    continue
            except OSError:
                continue
            target = dest / src.name / f.relative_to(src)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(f, target)
            count += 1
    taken.setdefault(src.name, []).append(f"{count} files ({', '.join(sorted(kinds))})")
    return count


def tail_logs(src: Path, dest: Path, lines: int = 120) -> None:
    """The last lines of each Slurm log: run times, row counts and any warning."""
    if not src.exists():
        return
    out = dest / f"{src.parent.name}_logs"
    out.mkdir(parents=True, exist_ok=True)
    for f in sorted(src.glob("*.out")) + sorted(src.glob("*.err")):
        try:
            text = f.read_text(errors="replace").splitlines()
        except OSError:
            continue
        (out / f.name).write_text("\n".join(text[-lines:]) + "\n")
    taken.setdefault(src.parent.name, []).append("log tails")


def describe_npz(path: Path, writer) -> None:
    """Keys, shapes and, for small vectors, the values (explained variance and the like)."""
    try:
        with np.load(path, allow_pickle=False) as z:
            writer(f"### {path.relative_to(R)}\n")
            for key in z.files:
                a = z[key]
                line = f"- `{key}` {a.dtype} {a.shape}"
                if a.ndim <= 1 and a.size <= 40 and a.dtype.kind in "fiu":
                    line += ": " + ", ".join(f"{v:.4g}" for v in a.ravel())
                elif a.ndim == 0 or (a.dtype.kind in "US" and a.size <= 40):
                    line += f": {a.tolist()}"
                writer(line)
            writer("")
    except Exception as exc:  # a pickled or very large npz: say so and go on
        writer(f"### {path.relative_to(R)}\n- not readable here: {type(exc).__name__}: {exc}\n")


def stage(name: str) -> Path:
    path = OUT / name
    path.mkdir(parents=True, exist_ok=True)
    say(f"\n== {name}")
    return path


def main() -> int:
    if not R.is_dir():
        say("results folder not found:", R)
        return 1
    OUT.mkdir(parents=True, exist_ok=True)
    say("results:", R)
    say("export :", OUT)

    # 1 data, PCA and CCA
    d = stage("01_data_pca")
    lines: list[str] = ["# PCA and CCA summaries\n"]
    for folder in ("PCA_TRAIN_2005_2019", "STATISTICAL_PCA_2005_2021", "CCA_DIAGNOSTIC_2005_2021"):
        copy_kinds(R / folder, d, TEXT | IMAGES, depth=2)
        for npz in sorted((R / folder).glob("*.npz")):
            if npz.stat().st_size < 2 * 1024**3 and (
                "PCA" in npz.name or "moments" not in npz.name
            ):
                describe_npz(npz, lines.append)
    (d / "npz_summaries.md").write_text("\n".join(lines))
    copy_kinds(R / "FINAL_REFIT_CATBOOST_2005_2021_V1" / "pca", d, TEXT, depth=2)

    # 2 statistical calibration (MBC)
    d = stage("02_mbc_stats")
    copy_kinds(R / "FULLGRID_005_STATS_MBC_2005_2021", d, TEXT | IMAGES, depth=2)
    copy_kinds(R / "FINAL_REFIT_CATBOOST_2005_2021_V1" / "mbc", d, TEXT, depth=2)
    lines = ["# MBC factor files\n"]
    for npz in sorted((R / "CATBOOST_VALIDATION_SELECTION_20261023").glob("MBC*.npz")):
        describe_npz(npz, lines.append)
    (d / "mbc_npz_summary.md").write_text("\n".join(lines))

    # 3 model selection, blend weight and issue policy
    d = stage("03_selection")
    for folder in (
        "CATBOOST_VALIDATION_SELECTION_20261023",
        "MBC_CATBOOST_ALPHA_VALIDATION_20261023_FIXED",
        "HYBRID_POLICY_SELECTION_20261023",
        "ML_HYBRID7_PCS_LOYO_2005_2021",
        "ML_HYBRID7_PCS_FULLROWS_V1",
        "INDEPENDENT_TEST_2022_2024_FROZEN_V1",
    ):
        copy_kinds(R / folder, d, TEXT | IMAGES, depth=3)

    # 4 training and the final refit
    d = stage("04_training")
    refit = R / "FINAL_REFIT_CATBOOST_2005_2021_V1"
    for name in (
        "FINAL_REFIT_LOCK.json",
        "REFIT_SCIENTIFIC_INPUT_LOCK.json",
        "REFIT_SLURM_SUBMISSION.txt",
    ):
        if (refit / name).is_file():
            shutil.copy2(refit / name, d / name)
    for sub in ("model", "model_inventory", "features", "tsv", "deployment"):
        copy_kinds(refit / sub, d, TEXT, depth=2)
    copy_kinds(R / "model_inventory", d, TEXT, depth=2)
    copy_kinds(R / "FINAL_REFIT_EXPORT_20261027", d, TEXT, depth=3)
    tail_logs(refit / "logs", d)
    big = sorted(
        (f for f in refit.rglob("*") if f.is_file() and f.suffix.lower() in NEVER),
        key=lambda f: str(f),
    )
    (d / "large_files_not_copied.md").write_text(
        "# Large refit files (listed, not copied)\n\n"
        + "\n".join(f"- `{f.relative_to(R)}` {human(f.stat().st_size)}" for f in big)
        + "\n"
    )

    # 5 verification 2022-2024: tables, latest cartography, per-case metrics
    d = stage("05_verification")
    copy_kinds(R / "POSTREFIT_VERIFICATION_2022_2024_V1", d, TEXT | IMAGES, depth=3)
    copy_kinds(R / "INDEPENDENT_VERIFICATION_2022_2024_FROZEN_V1", d, TEXT, depth=2)

    def version(p: Path) -> int:  # ..._V6 -> 6
        tail = p.name.rsplit("_V", 1)[-1]
        return int(tail) if tail.isdigit() else 0

    presentations = sorted(R.glob("POSTREFIT_PRESENTATION_2022_2024_*"), key=version)
    if presentations:  # the newest cartography only (V1..V6 differ in map outlines)
        copy_kinds(presentations[-1], d, TEXT | IMAGES, depth=3)
    copy_kinds(
        R / "INDEPENDENT_PUBLICATION_FIGURES_TABLES_20261023_OFFICIAL_MAPS_V2",
        d,
        TEXT | IMAGES,
        depth=3,
    )
    spatial = (
        R / "INDEPENDENT_VERIFICATION_2022_2024_FROZEN_V1" / "full_domain_005_spatial_metrics.npz"
    )
    if spatial.is_file():
        lines = ["# Per-cell metrics (full_domain_005_spatial_metrics.npz)\n"]
        describe_npz(spatial, lines.append)
        (d / "spatial_metrics_keys.md").write_text("\n".join(lines))

    # 6 the raw ensemble's probabilistic skill
    d = stage("06_probabilistic")
    copy_kinds(R / "INDEPENDENT_PROBABILISTIC_ECMWF_2022_2024_V1", d, TEXT | IMAGES, depth=2)

    # 7 the technical deck's own extraction (training curve, SHAP, MBC factor maps)
    d = stage("07_technical_deck")
    deck = sorted(R.glob("TECHNICAL_DECK_*"))
    for folder in deck:
        copy_kinds(folder, d, TEXT | IMAGES, depth=3)

    # 8 the scripts that produced everything
    d = stage("08_scripts")
    for folder in ("scripts", "workflow_scripts"):
        copy_kinds(R / folder, d, SCRIPTS | TEXT, depth=3)
        copy_kinds(refit / folder, d, SCRIPTS | TEXT, depth=3)

    # the feature stores' layout, for the tercile maps (rows, columns, order)
    say("\n== feature stores")
    lines = ["# Feature stores\n"]
    for folder in (refit / "features", R / "POSTREFIT_TEST_FEATURES_2022_2024_V1"):
        if not folder.exists():
            lines.append(f"- missing: {folder}\n")
            continue
        lines.append(f"## {folder.relative_to(R)}\n")
        listing = sorted(folder.iterdir())
        lines += [f"- `{f.name}` {human(size(f))}" for f in listing[:60]]
        manifests = [f for f in listing if f.suffix == ".json"][:3]
        for f in manifests:
            text = f.read_text(errors="replace")
            lines += ["", f"### {f.name}", "```json", text[:6000], "```"]
        lines.append("")
    (OUT / "feature_stores.md").write_text("\n".join(lines))

    # inventory of every result folder
    say("\n== inventory")
    rows = ["# Result folders\n", f"Results: `{R}`\n", "| Folder | Size | Taken |", "|---|---|---|"]
    for folder in sorted(p for p in R.iterdir() if p.is_dir()):
        rows.append(
            f"| {folder.name} | {human(size(folder))} | {'; '.join(taken.get(folder.name, [])) or '-'} |"
        )
    (OUT / "INVENTORY.md").write_text("\n".join(rows) + "\n")

    total = size(OUT)
    archive = shutil.make_archive(str(OUT), "zip", root_dir=OUT.parent, base_dir=OUT.name)
    say(f"\nPASS: {OUT} ({human(total)}); zip {archive} ({human(Path(archive).stat().st_size)})")
    if Path(archive).stat().st_size > 400 * 1024**2:
        say("The zip is large: upload the folders you need, or rerun with fewer images.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
