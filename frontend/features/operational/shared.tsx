"use client";
/** Pieces shared by the forecast pages. */
import Link from "next/link";
import { usePathname, useSearchParams } from "next/navigation";
import { useMemo } from "react";
import { Download } from "lucide-react";
import Chart from "@/components/chart";
import { useApp } from "@/components/shell";
import {
  EmptyState,
  InProgress,
  KeyValues,
  LinkButton,
  Notice,
  Status,
  Tabs,
} from "@/components/ui";
import { countrySlug } from "@/features/routes";
import {
  SERIES,
  dateTime,
  day,
  num,
  runTime,
  signed,
  validDays,
} from "@/lib/format";
import { useApi } from "@/services/hooks";
import type {
  CountryRow,
  CurrentModel,
  ForecastDetail,
  ForecastRun,
  Metrics,
  OperationalModel,
  ProductStatus,
  Variant,
  VerifiedModel,
} from "@/types/operational";

export const VARIANTS: Variant[] = ["raw", "mbc", "hybrid"];

export const LAYER_TEXT: Record<Variant, { title: string; method: string }> = {
  raw: {
    title: "Raw ECMWF",
    method:
      "The ECMWF ensemble mean of Week-2 total rainfall: 10 perturbed members, as in the reforecasts the model was trained on, accumulated between forecast hours 168 and 336, averaged to the 1.5° training grid and interpolated to the 0.05° ICPAC grid.",
  },
  mbc: {
    title: "MBC",
    method:
      "Multiplicative bias correction: the ECMWF ensemble mean times the locked 2005–2021 ratio of CHIRPS to ECMWF rainfall for the same calendar month and grid cell. On the 2022–2024 independent test it reduced RMSE by 11.2% against raw ECMWF.",
  },
  hybrid: {
    title: "MBC + AI/ML",
    method:
      "The MBC forecast plus a CatBoost correction learned from 37 predictors (ensemble rainfall and atmospheric fields at 850, 700, 500 and 200 hPa), added to MBC and kept at or above zero.",
  },
};

/** Layer descriptions of the frozen pre-refit model (Hybrid7 + 17 PCs). */
const PREREFIT_TEXT: Record<Variant, { title: string; method: string }> = {
  raw: LAYER_TEXT.raw,
  mbc: {
    title: "MBC",
    method:
      "Multiplicative bias correction: the ECMWF ensemble mean times the frozen monthly factor (prior 500, cap 3, estimated on 2005–2019) for the initialization month and grid cell. On the independent 2022–2024 reforecast test it reduced RMSE by 10.7% against raw ECMWF.",
  },
  hybrid: {
    title: "MBC + AI/ML",
    method:
      "The MBC forecast corrected by a CatBoost model (300 trees) from 24 predictors: ensemble rainfall, location, season, MBC and 17 principal components of 30 atmospheric fields at 850, 700, 500 and 200 hPa; kept at or above zero.",
  },
};

/** Layer descriptions of the final refit (the same inputs, refitted on 2005–2021). */
const REFIT_TEXT: Record<Variant, { title: string; method: string }> = {
  raw: LAYER_TEXT.raw,
  mbc: {
    title: "MBC",
    method:
      "Multiplicative bias correction: the ECMWF ensemble mean times the frozen monthly factor (prior 500, cap 3, estimated on 2005–2021) for the initialization month and grid cell. On the 2022–2024 reforecasts its RMSE was 11.0% lower than raw ECMWF (a retrospective comparison).",
  },
  hybrid: {
    title: "MBC + AI/ML",
    method:
      "The MBC forecast corrected by a CatBoost model (300 trees, refitted on 2005–2021) from 24 predictors: ensemble rainfall, location, season, MBC and 17 principal components of 30 atmospheric fields at 850, 700, 500 and 200 hPa; kept at or above zero.",
  },
};

/** Which model made a forecast's layers: the Atmos37 candidate, the pre-refit bundle or
 * the final refit (the bundle family with 2005–2021 training years). */
export type ModelKind = "atmos37" | "prerefit" | "refit";

export function modelKind(
  model?: { family?: string | null; training_period?: string | null } | null,
): ModelKind {
  if (model?.family !== "hybrid7_pc17") return "atmos37";
  return model.training_period === "2005-2019" ? "prerefit" : "refit";
}

const TEXTS: Record<
  ModelKind,
  Record<Variant, { title: string; method: string }>
> = { atmos37: LAYER_TEXT, prerefit: PREREFIT_TEXT, refit: REFIT_TEXT };

/** How each layer of a forecast was made, for the model that produced it. */
export function layerText(
  kind: ModelKind,
): Record<Variant, { title: string; method: string }> {
  return TEXTS[kind];
}

/** The family of the model that issued a forecast. A run issued from MBC alone records
 * "MBC" as its own method, so the registered model's family comes first. */
export function familyOf(
  detail: Pick<ForecastRun, "family"> & { model?: { family?: string } },
): string | undefined {
  return detail.model?.family ?? detail.family;
}

/** The kind of model that issued a forecast. */
export function kindOf(
  detail: Pick<ForecastRun, "family"> & {
    model?: { family?: string; training_period?: string };
  },
): ModelKind {
  return modelKind({
    family: familyOf(detail),
    training_period: detail.model?.training_period,
  });
}

/** The model forecasts use now, when another model issued this forecast (a reviewer or
 * a recorded decision activated it since). */
export function laterModel(
  detail: Pick<ForecastRun, "model_id">,
  current?: CurrentModel,
): OperationalModel | null {
  const model = current?.model;
  return model && model.model_id !== detail.model_id ? model : null;
}

/** Says that a forecast came from the earlier model and the next run uses the new one. */
export function EarlierModelNotice({ detail }: { detail: ForecastDetail }) {
  const { current } = useApp();
  const now = laterModel(detail, current.data);
  if (!now) return null;
  return (
    <Notice title="Issued by the earlier model.">
      This forecast was issued on {day(detail.generation_time)} by{" "}
      {detail.model?.model_name ?? "the model in use then"}. Forecasts are now
      made by {now.model_name ?? "the model a reviewer activated"}: the next
      weekly run issues one with it, including its MBC + AI/ML layer.{" "}
      <Link href="/data/runs">Run the weekly cycle now</Link>
    </Notice>
  );
}

/** Which model's verified forecasts pooled scores use. Scores of different models are never
 * mixed: the model in use by default, another with verified weeks on request; when the
 * model in use has none yet, the page says so and offers the earlier model's. */
export function ModelScope({
  shown,
  models,
  onChoose,
}: {
  /** The model whose scores are shown. */
  shown: string;
  models?: VerifiedModel[];
  onChoose: (modelId: string | null) => void;
}) {
  const { current } = useApp();
  const inUse = current.data?.model;
  const list = [...(models ?? [])];
  if (inUse && !list.some((m) => m.model_id === inUse.model_id))
    list.unshift({
      model_id: inUse.model_id,
      model_name: inUse.model_name ?? "The model in use",
      cases: 0,
    });
  const name = (id: string) =>
    list.find((m) => m.model_id === id)?.model_name ?? "this model";
  const cases = (id: string) => list.find((m) => m.model_id === id)?.cases ?? 0;
  const earlier = list.filter((m) => m.model_id !== inUse?.model_id && m.cases);
  return (
    <>
      {list.length > 1 && (
        <Tabs
          label="Model"
          value={shown}
          onChange={(id) => onChoose(id === inUse?.model_id ? null : id)}
          options={list.map((m) => ({
            value: m.model_id,
            label: `${m.model_name} · ${m.cases} verified`,
          }))}
        />
      )}
      {inUse && shown === inUse.model_id && !cases(shown) && earlier[0] && (
        <Notice title="No verified week for the model in use yet.">
          {name(shown)} is verified once CHIRPS covers the week of its first
          forecast; its last four weeks can also be forecast and verified now.
          The verified weeks so far come from {earlier[0].model_name}:{" "}
          <button
            type="button"
            className="link-button"
            onClick={() => onChoose(earlier[0].model_id)}
          >
            show its scores ({earlier[0].cases} weeks)
          </button>
          .
        </Notice>
      )}
      {inUse && shown !== inUse.model_id && (
        <Notice title={`Scores of ${name(shown)}.`}>
          These weeks were forecast by {name(shown)}, before{" "}
          {inUse.model_name ?? "the model in use"} was activated; they say
          nothing about the model in use.
        </Notice>
      )}
    </>
  );
}

/** The forecast named in the URL (?id=), else the latest one. */
export function useForecast(id?: string) {
  return useApi<ForecastDetail>(id ? "/forecasts/" + id : "/forecasts/latest");
}

export function layersOf(run: Pick<ForecastRun, "layers">): Variant[] {
  const layers = run.layers ?? ["hybrid", "mbc", "raw"];
  return VARIANTS.filter((v) => layers.includes(v));
}

export function primaryOf(run: Pick<ForecastRun, "primary_layer">): Variant {
  return run.primary_layer ?? "hybrid";
}

/** Each ECMWF run's forecast of record, newest first (an older service marks none: then
 * every forecast is kept). */
export function ofRecord(runs: ForecastRun[]): ForecastRun[] {
  return runs.filter((run) => run.of_record !== false);
}

/** A weekly forecast (a Sunday's ECMWF run); older services do not mark it. */
export function isWeekly(run: Pick<ForecastRun, "weekly" | "initialization">) {
  return run.weekly ?? new Date(run.initialization).getUTCDay() === 0;
}

/** The forecast the website shows: the latest weekly one, else the newest. */
export function latestOf(runs: ForecastRun[]): ForecastRun | undefined {
  const held = ofRecord(runs).filter((r) => !r.synthetic);
  return held.find((r) => r.latest) ?? held.find(isWeekly) ?? held[0];
}

/** CHIRPS covers a week about two days after it ends. */
export const CHIRPS_LAG_DAYS = 2;

/** When CHIRPS should cover a forecast's week. */
export function chirpsFrom(run: Pick<ForecastRun, "valid_end">): Date {
  return new Date(Date.parse(run.valid_end) + CHIRPS_LAG_DAYS * 86_400_000);
}

/** The observations that scored a forecast's week: CHIRPS (the reference) first, then
 * ARC 2.0, RFE 2.0 and GPM IMERG. */
export function observedBy(
  run: Pick<ForecastRun, "verification_status" | "checked_against">,
): string[] {
  return [
    ...(run.verification_status === "available" ? ["CHIRPS"] : []),
    ...(run.checked_against ?? []),
  ];
}

/** A forecast's verification: by CHIRPS, ARC 2.0 and RFE 2.0, whichever have observed its
 * week (CHIRPS first; the others when it cannot be read); waiting for them; or, once they
 * should cover the week, not verified yet, with the reason and when it was last tried. */
export function VerificationState({
  run,
}: {
  run: Pick<
    ForecastRun,
    | "verification_status"
    | "valid_end"
    | "verification_note"
    | "verification_tried_at"
    | "checked_against"
  >;
}) {
  const sources = observedBy(run);
  const due = chirpsFrom(run);
  const ready = due.getTime() <= Date.now();
  if (sources.length)
    return (
      <>
        <Status tone="ok">Verified · {sources.join(", ")}</Status>
        {!sources.includes("CHIRPS") && (
          <span className="muted-line">
            {ready
              ? `CHIRPS not read yet${run.verification_note ? `: ${run.verification_note}` : ""}. Tried every 3 hours.`
              : `CHIRPS from ${day(due.toISOString())}.`}
          </span>
        )}
      </>
    );
  if (!ready)
    return (
      <>
        <Status tone="progress">Awaiting observations</Status>
        <span className="muted-line">
          CHIRPS, ARC 2.0 and RFE 2.0 from {day(due.toISOString())}
        </span>
      </>
    );
  return (
    <>
      <Status tone="bad">Not verified yet</Status>
      <span className="muted-line">
        {run.verification_note
          ? `${run.verification_note}. `
          : "Not tried yet since the observations covered it. "}
        {run.verification_tried_at
          ? `Tried ${dateTime(run.verification_tried_at)}; CHIRPS, ARC 2.0 and RFE 2.0 are tried again every 3 hours.`
          : "Tried every 3 hours."}
      </span>
    </>
  );
}

/** Whether today (in East Africa) falls in a forecast's week. */
export function coversToday(
  run: Pick<ForecastRun, "valid_start" | "valid_end">,
  now = new Date(),
): boolean {
  return (
    new Date(run.valid_start).getTime() <= now.getTime() &&
    now.getTime() < new Date(run.valid_end).getTime()
  );
}

export function methodName(run: Pick<ForecastRun, "primary_layer">): string {
  return primaryOf(run) === "mbc"
    ? "ECMWF ensemble + MBC"
    : "MBC + AI/ML hybrid";
}

export function NoForecast() {
  // A link to a week that is no longer held (the service's disk was emptied, or the week
  // was taken out of the archive): say so, and open the latest forecast instead.
  const search = useSearchParams();
  const pathname = usePathname();
  if (search.get("id"))
    return (
      <EmptyState
        title="This forecast is no longer held"
        action={
          <LinkButton href={pathname} variant="green">
            Open the latest forecast
          </LinkButton>
        }
      >
        <p style={{ margin: 0 }}>
          The link points to a week the service no longer keeps. The latest
          forecast and the past weeks are listed in the forecast archive.
        </p>
      </EmptyState>
    );
  return (
    <EmptyState
      title="No forecast has been issued yet"
      action={
        <LinkButton href="/data/runs" variant="amber">
          Run the weekly forecast
        </LinkButton>
      }
    >
      <p style={{ margin: 0 }}>
        The first forecast appears here once the latest ECMWF ensemble has been
        downloaded and processed. Operations runs both steps in one go.
      </p>
    </EmptyState>
  );
}

/** A model's registry status in words. */
export function modelState(status?: string | null): string {
  if (status === "production") return "production model";
  if (status === "candidate") return "candidate model, under evaluation";
  return status ? `${status} model` : "registered model";
}

export function forecastFacts(detail: ForecastRun): string[] {
  return [
    `Valid ${validDays(detail.valid_start, detail.valid_end)}`,
    `ECMWF run ${runTime(detail.initialization)}`,
    methodName(detail),
  ];
}

/** Why a layer is not in a forecast, in words. */
export function productReason(product?: ProductStatus): string {
  if (!product?.reason) return "Its inputs are not available yet.";
  if (product.status === "blocked") return `Not produced: ${product.reason}.`;
  if (product.status === "not_produced") return `${product.reason}.`;
  return `Waiting for ${product.reason}.`;
}

export function ProductStatusList({ detail }: { detail: ForecastDetail }) {
  const products = detail.products ?? {};
  const text = layerText(kindOf(detail));
  return (
    <div className="grid-3">
      {VARIANTS.map((variant) => {
        const state =
          products[variant]?.status ??
          (layersOf(detail).includes(variant) ? "available" : "in_progress");
        return state === "available" ? (
          <div
            key={variant}
            className="pending-card"
            style={{ borderStyle: "solid", background: "#fff" }}
          >
            <Status tone="ok">Available</Status>
            <h3>{text[variant].title}</h3>
            <p>{text[variant].method}</p>
          </div>
        ) : (
          <InProgress key={variant} title={text[variant].title}>
            {productReason(products[variant])}
          </InProgress>
        );
      })}
    </div>
  );
}

export function ForecastFacts({ detail }: { detail: ForecastDetail }) {
  const p = detail.provenance;
  return (
    <KeyValues
      items={[
        ["ECMWF run", runTime(detail.initialization)],
        [
          "Valid period",
          `${validDays(detail.valid_start, detail.valid_end)} (days 8–14)`,
        ],
        ["Lead time", "Week-2: forecast hours 168–336"],
        ["Issued from", methodName(detail)],
        ["Ensemble", `${p.ensemble_members} perturbed members`],
        ["Input", detail.input_label],
        [
          "Model",
          `${detail.model?.model_name ?? "Registered model"} (${modelState(detail.model_status)})`,
        ],
        ["Issued", dateTime(detail.generation_time)],
      ]}
    />
  );
}

/** A bulletin-style map image of a layer (optionally one country). */
export function mapUrl(
  detail: ForecastDetail,
  layer: string,
  country?: string,
) {
  const path =
    detail.maps?.[layer] ??
    `/forecasts/${detail.forecast_id}/map?layer=${layer}`;
  return (
    "/api" + path + (country ? `&country=${encodeURIComponent(country)}` : "")
  );
}

/** A country against normal in words: "Above normal, 150% of normal (12.3 mm)". */
export function normalText(row: CountryRow): string {
  const a = row.anomaly;
  const c = row.category;
  if (a?.status !== "available") return "—";
  const label = c?.dominant
    ? c.dominant.charAt(0).toUpperCase() + c.dominant.slice(1)
    : "";
  const amount =
    a.percent_of_normal != null
      ? `${a.percent_of_normal}% of normal`
      : `normal ${num(a.normal_mm)} mm`;
  return label ? `${label}, ${amount}` : amount;
}

export function CountryTable({
  rows,
  layers,
  forecastId,
}: {
  rows: CountryRow[];
  layers: Variant[];
  forecastId: string;
}) {
  const main = layers.includes("hybrid") ? "hybrid" : "mbc";
  const normal = rows.some((r) => r.anomaly?.status === "available");
  return (
    <div className="table-wrap">
      <table className="data">
        <thead>
          <tr>
            <th>Country</th>
            {layers.map((layer) => (
              <th key={layer} className="num">
                {SERIES[layer].label} average
              </th>
            ))}
            <th className="num">Median</th>
            <th className="num">Min</th>
            <th className="num">Max</th>
            {normal && <th>Compared with normal</th>}
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => {
            const stats = row[main];
            return (
              <tr key={row.country}>
                <td className="strong">
                  <Link
                    href={`/countries/${countrySlug(row.country)}?id=${encodeURIComponent(forecastId)}`}
                  >
                    {row.country}
                  </Link>
                </td>
                {layers.map((layer) => (
                  <td
                    key={layer}
                    className={layer === main ? "num strong" : "num"}
                  >
                    {num(row[layer]?.mean_mm)}
                  </td>
                ))}
                <td className="num">{num(stats?.median_mm)}</td>
                <td className="num">{num(stats?.min_mm)}</td>
                <td className="num">{num(stats?.max_mm)}</td>
                {normal && <td>{normalText(row)}</td>}
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

const COLOURS: Record<Variant, string> = {
  raw: "#2a78d6",
  mbc: "#e0802f",
  hybrid: "#1baf7a",
};

export function CountryChart({
  rows,
  layers,
}: {
  rows: CountryRow[];
  layers: Variant[];
}) {
  const option = useMemo(() => {
    const main = layers.includes("hybrid") ? "hybrid" : "mbc";
    const sorted = [...rows].sort(
      (a, b) => (a[main]?.mean_mm ?? 0) - (b[main]?.mean_mm ?? 0),
    );
    return {
      textStyle: { fontFamily: "Open Sans, Arial, sans-serif" },
      grid: { left: 96, right: 28, top: 40, bottom: 30 },
      legend: {
        top: 0,
        left: 0,
        itemWidth: 12,
        itemHeight: 12,
        icon: "roundRect",
        textStyle: { color: "#474c51" },
      },
      tooltip: {
        trigger: "axis" as const,
        axisPointer: { type: "shadow" as const },
        valueFormatter: (value: unknown) => num(Number(value)) + " mm",
      },
      xAxis: {
        type: "value" as const,
        name: "mm / week",
        nameTextStyle: { color: "#7d848b" },
        axisLabel: { color: "#7d848b" },
        splitLine: { lineStyle: { color: "#e4e8eb" } },
      },
      yAxis: {
        type: "category" as const,
        data: sorted.map((row) => row.country),
        axisLabel: { color: "#212529", fontWeight: 600 },
        axisTick: { show: false },
        axisLine: { lineStyle: { color: "#cfd6db" } },
      },
      series: layers.map((key) => ({
        name: SERIES[key].label,
        type: "bar" as const,
        barMaxWidth: 10,
        barGap: "30%",
        itemStyle: { color: COLOURS[key], borderRadius: [0, 4, 4, 0] },
        data: sorted.map((row) => row[key]?.mean_mm ?? null),
      })),
    };
  }, [rows, layers]);
  return (
    <Chart
      option={option}
      height={Math.max(340, rows.length * 38 + 80)}
      label="Country mean Week-2 rainfall by forecast layer (values in the table)"
    />
  );
}

export function MetricsTable({
  metrics,
}: {
  metrics: Partial<Record<Variant, Metrics>>;
}) {
  return (
    <div className="table-wrap">
      <table className="data">
        <thead>
          <tr>
            <th>Forecast</th>
            <th className="num">MAE</th>
            <th className="num">RMSE</th>
            <th className="num">Bias</th>
            <th className="num">Pearson r</th>
            <th className="num">Cells</th>
          </tr>
        </thead>
        <tbody>
          {VARIANTS.filter((v) => metrics[v]).map((variant) => {
            const m = metrics[variant] as Metrics;
            return (
              <tr key={variant}>
                <td className="strong">
                  <span
                    style={{
                      display: "inline-flex",
                      alignItems: "center",
                      gap: 8,
                    }}
                  >
                    <span
                      style={{
                        width: 10,
                        height: 10,
                        borderRadius: 3,
                        background: COLOURS[variant],
                      }}
                    />
                    {SERIES[variant].label}
                  </span>
                </td>
                <td className="num">{num(m.mae, 2)} mm</td>
                <td className="num">{num(m.rmse, 2)} mm</td>
                <td className="num">{signed(m.bias, 2)} mm</td>
                <td className="num">{num(m.correlation, 3)}</td>
                <td className="num" style={{ color: "var(--muted)" }}>
                  {m.sample_count.toLocaleString("en-GB")}
                  {m.cases ? ` · ${m.cases} forecasts` : ""}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

export function VerificationSummary({ detail }: { detail: ForecastDetail }) {
  const verification = detail.verification;
  if (verification.status === "available" && verification.domain)
    return (
      <>
        <p style={{ marginTop: 0 }}>Against CHIRPS, this week only.</p>
        <MetricsTable metrics={verification.domain} />
      </>
    );
  return (
    <Notice title="Not verified yet.">
      Verified automatically about two days after{" "}
      {validDays(detail.valid_start, detail.valid_end)} ends.
    </Notice>
  );
}

const FILES: [string, string, string][] = [
  ["forecast.nc", "Gridded forecast", "NetCDF, every layer on the 0.05° grid"],
  ["countries.csv", "Country statistics", "Spreadsheet of the country figures"],
  ["maps/mbc.png", "Map: MBC", "Image"],
  ["maps/hybrid.png", "Map: MBC + AI/ML", "Image"],
  ["maps/raw.png", "Map: raw ECMWF", "Image"],
];

export function Downloads({ detail }: { detail: ForecastDetail }) {
  const available = new Set(Object.keys(detail.files ?? {}));
  return (
    <ul className="download-list">
      {FILES.filter(([name]) => available.has(name)).map(
        ([name, label, kind]) => (
          <li key={name}>
            <a href={`/api/forecasts/${detail.forecast_id}/package/${name}`}>
              <span>
                <strong>{label}</strong>
                <small>{kind}</small>
              </span>
              <Download size={17} aria-hidden />
            </a>
          </li>
        ),
      )}
    </ul>
  );
}

const MONTHS = [
  "January",
  "February",
  "March",
  "April",
  "May",
  "June",
  "July",
  "August",
  "September",
  "October",
  "November",
  "December",
];

/** How the forecast was made, in words. */
export function ProvenanceList({ detail }: { detail: ForecastDetail }) {
  const p = detail.provenance;
  return (
    <KeyValues
      items={[
        [
          "Grid",
          `${p.grid_definition.shape.join(" × ")} cells at 0.05° (about 5 km)`,
        ],
        [
          "Area",
          `${p.domain_definition.cells.toLocaleString("en-GB")} land cells over the eleven member states`,
        ],
        [
          "Ensemble",
          `${p.ensemble_members} perturbed members of the ECMWF ensemble`,
        ],
        [
          "Bias correction",
          detail.family === "hybrid7_pc17"
            ? `Frozen factors for ${MONTHS[(p.mbc_month ?? 1) - 1]} (prior 500, cap 3), from ${(detail.model?.training_period ?? "2005-2019").replace("-", "–")} CHIRPS and ECMWF reforecasts`
            : `Ratios for ${MONTHS[(p.mbc_month ?? 1) - 1]}, from 2005–2021 CHIRPS and ECMWF rainfall`,
        ],
        ["Input", detail.input_label],
      ]}
    />
  );
}
