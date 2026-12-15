"use client";
/** Verification over the weeks: the regional mean rainfall forecast and observed, the mean
 * scores with 95% confidence intervals, and the ensemble's reliability diagram and ROC
 * curve. The intervals resample whole weeks, so they widen honestly when weeks are few. */
import { useMemo, useState } from "react";
import type * as echarts from "echarts";
import Chart from "@/components/chart";
import { Card, Disclosure, Notice, Skeleton, Tabs } from "@/components/ui";
import { SERIES, day, num, signed } from "@/lib/format";
import { useApi } from "@/services/hooks";
import { COUNTRIES } from "@/features/routes";
import type {
  Metrics,
  VerifiedWeek,
  MeanInterval,
  ProbabilisticSummary,
  Variant,
  VerificationSummary,
} from "@/types/operational";

const LAYERS: Variant[] = ["raw", "mbc", "hybrid"];
/** The layers' colours (dark mode steps them through the chart theme). */
const COLOURS: Record<Variant, string> = {
  raw: "#2a78d6",
  mbc: "#e0802f",
  hybrid: "#1baf7a",
};
/** Text, axis and grid colours the chart theme maps for the dark page. */
const INK = "#212529";
const AXIS = "#7d848b";
const GRID = "#e4e8eb";
const SOURCES = [
  {
    value: "best",
    label: "Best available (CHIRPS, ARC 2.0, RFE 2.0, GPM IMERG)",
  },
  { value: "chirps", label: "CHIRPS" },
  { value: "arc2", label: "ARC 2.0" },
  { value: "rfe2", label: "RFE 2.0" },
  { value: "imerg", label: "GPM IMERG" },
];

function withInterval(
  value: MeanInterval | undefined,
  digits: number,
  unit = "",
  sign = false,
) {
  if (!value || value.mean == null) return "—";
  const show = (v: number) => (sign ? signed(v, digits) : num(v, digits));
  const main = `${show(value.mean)}${unit}`;
  return value.interval
    ? `${main} (${show(value.interval[0])} to ${show(value.interval[1])})`
    : main;
}

function percent(value: number | null | undefined, digits = 1) {
  return value == null ? "—" : `${signed(value * 100, digits)}%`;
}

function SourcePicker({
  value,
  onChange,
}: {
  value: string;
  onChange: (value: string) => void;
}) {
  return (
    <label className="field">
      Observed rainfall
      <select value={value} onChange={(e) => onChange(e.target.value)}>
        {SOURCES.map((s) => (
          <option key={s.value} value={s.value}>
            {s.label}
          </option>
        ))}
      </select>
    </label>
  );
}

const baseOption = {
  textStyle: { fontFamily: "Open Sans, Arial, sans-serif" },
  legend: {
    top: 0,
    left: 0,
    itemWidth: 14,
    itemHeight: 8,
    textStyle: { color: "#474c51" },
  },
};

/** Weekly area means of the region (all member states): observed, and each layer. */
function RegionalMeans({ summary }: { summary: VerificationSummary }) {
  const option = useMemo(() => {
    const weeks = summary.series.map((w) => day(w.valid_start));
    const layers = LAYERS.filter((l) =>
      summary.series.some((w) => w.forecast_mean[l] != null),
    );
    return {
      ...baseOption,
      grid: { left: 52, right: 20, top: 62, bottom: 34 },
      tooltip: {
        trigger: "axis" as const,
        valueFormatter: (value: unknown) =>
          value == null ? "—" : `${num(Number(value))} mm`,
      },
      xAxis: {
        type: "category" as const,
        data: weeks,
        axisLabel: { color: AXIS },
        axisLine: { lineStyle: { color: "#cfd6db" } },
        axisTick: { show: false },
      },
      yAxis: {
        type: "value" as const,
        name: "mm / week",
        nameTextStyle: { color: AXIS },
        axisLabel: { color: AXIS },
        splitLine: { lineStyle: { color: GRID } },
      },
      series: [
        {
          name: "Observed",
          type: "line" as const,
          data: summary.series.map((w) => w.observed_mean),
          lineStyle: { width: 2, color: INK, type: "dashed" as const },
          itemStyle: { color: INK },
          symbolSize: 8,
        },
        ...layers.map((l) => ({
          name: SERIES[l].label,
          type: "line" as const,
          data: summary.series.map((w) => w.forecast_mean[l] ?? null),
          lineStyle: { width: 2, color: COLOURS[l] },
          itemStyle: { color: COLOURS[l] },
          symbolSize: 8,
        })),
      ],
    };
  }, [summary]);
  return (
    <Chart
      option={option}
      height={300}
      label="Regional mean Week-2 rainfall per verified week, observed and forecast (values in the table below)"
    />
  );
}

/** The regional means and the mean scores of each layer, with 95% intervals. */
export function SkillSummary() {
  const [source, setSource] = useState("best");
  const summary = useApi<VerificationSummary>(
    `/verification/summary?source=${source}`,
  );
  if (summary.status === 404) return null; // an older service
  const data = summary.data;
  return (
    <Disclosure
      title="Regional mean and scores, with 95% confidence intervals"
      subtitle="Forecast and observed area means; mean scores per layer (bootstrap over weeks)"
    >
      <div className="evidence-controls">
        <SourcePicker value={source} onChange={setSource} />
      </div>
      {summary.loading && !data && <Skeleton height={300} />}
      {data && data.weeks === 0 && (
        <p style={{ margin: 0, color: "var(--muted)" }}>
          No week has been verified against this observation yet.
        </p>
      )}
      {data && data.weeks > 0 && (
        <>
          <RegionalMeans summary={data} />
          <div className="table-wrap" style={{ marginTop: 18 }}>
            <table className="data">
              <thead>
                <tr>
                  <th>Forecast layer</th>
                  <th className="num">Regional mean (mm)</th>
                  <th className="num">Observed mean (mm)</th>
                  <th className="num">RMSE (mm)</th>
                  <th className="num">MAE (mm)</th>
                  <th className="num">Bias (mm)</th>
                  <th className="num">Pearson r</th>
                  <th className="num">RMSE against raw ECMWF</th>
                </tr>
              </thead>
              <tbody>
                {LAYERS.filter((l) => data.layers[l]).map((l) => {
                  const s = data.layers[l]!;
                  const change = s.rmse_change_vs_raw;
                  return (
                    <tr key={l}>
                      <td className="strong">{SERIES[l].label}</td>
                      <td className="num">
                        {withInterval(s.forecast_mean, 1)}
                      </td>
                      <td className="num">
                        {withInterval(s.observed_mean, 1)}
                      </td>
                      <td className="num">{withInterval(s.rmse, 2)}</td>
                      <td className="num">{withInterval(s.mae, 2)}</td>
                      <td className="num">
                        {withInterval(s.bias, 2, "", true)}
                      </td>
                      <td className="num">{withInterval(s.correlation, 3)}</td>
                      <td className="num">
                        {l === "raw" || !change || change.change == null
                          ? "—"
                          : change.interval
                            ? `${percent(change.change)} (${percent(change.interval[0])} to ${percent(change.interval[1])})`
                            : percent(change.change)}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
          <p className="muted-line" style={{ maxWidth: "none" }}>
            {data.weeks} week{data.weeks === 1 ? "" : "s"}; 95% interval in
            brackets. RMSE change below zero: better than raw ECMWF.
          </p>
          <details style={{ marginTop: 10 }}>
            <summary>The weekly regional means</summary>
            <div className="table-wrap">
              <table className="data">
                <thead>
                  <tr>
                    <th>Week starting</th>
                    <th>Observed by</th>
                    <th className="num">Observed (mm)</th>
                    {LAYERS.map((l) => (
                      <th key={l} className="num">
                        {SERIES[l].label} (mm)
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {data.series.map((w) => (
                    <tr key={w.forecast_id}>
                      <td>{day(w.valid_start)}</td>
                      <td>{w.observed_by}</td>
                      <td className="num">{num(w.observed_mean)}</td>
                      {LAYERS.map((l) => (
                        <td key={l} className="num">
                          {num(w.forecast_mean[l])}
                        </td>
                      ))}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </details>
        </>
      )}
    </Disclosure>
  );
}

/** Vertical 95% interval bars drawn at (x, low, high) points. */
function intervalBars(
  name: string,
  data: [number, number, number][],
  colour: string,
): echarts.CustomSeriesOption {
  return {
    name,
    type: "custom",
    data,
    encode: { x: 0, y: [1, 2] },
    z: 1,
    itemStyle: { color: colour },
    tooltip: { show: false },
    renderItem: (_params, api) => {
      const x = Number(api.value(0));
      const low = api.coord([x, Number(api.value(1))]);
      const high = api.coord([x, Number(api.value(2))]);
      const style = { stroke: colour, lineWidth: 1.5, opacity: 0.7 };
      return {
        type: "group",
        children: [
          {
            type: "line",
            shape: { x1: low[0], y1: low[1], x2: high[0], y2: high[1] },
            style,
          },
          {
            type: "line",
            shape: { x1: low[0] - 4, y1: low[1], x2: low[0] + 4, y2: low[1] },
            style,
          },
          {
            type: "line",
            shape: {
              x1: high[0] - 4,
              y1: high[1],
              x2: high[0] + 4,
              y2: high[1],
            },
            style,
          },
        ],
      };
    },
  };
}

/** A tooltip on the forecast's own points; the reference lines and bars name themselves. */
function pointTooltip(describe: (x: number, y: number) => string) {
  return {
    trigger: "item" as const,
    formatter: (params: unknown) => {
      const item = params as { seriesName?: string; value?: unknown };
      const value = Array.isArray(item.value) ? item.value.map(Number) : [];
      return item.seriesName === "Forecast" && value.length >= 2
        ? describe(value[0], value[1])
        : (item.seriesName ?? "");
    },
  };
}

function unitAxis(name: string) {
  return {
    type: "value" as const,
    min: 0,
    max: 1,
    name,
    nameLocation: "middle" as const,
    nameGap: 30,
    nameTextStyle: { color: AXIS },
    axisLabel: { color: AXIS },
    splitLine: { lineStyle: { color: GRID } },
  };
}

export function Reliability({ data }: { data: ProbabilisticSummary }) {
  const colour = COLOURS[data.layer];
  const option = useMemo(() => {
    const rows = (data.reliability ?? []).filter((r) => r.count > 0);
    return {
      ...baseOption,
      grid: { left: 52, right: 20, top: 40, bottom: 48 },
      tooltip: pointTooltip(
        (x, y) =>
          `Forecast ${num(x * 100, 0)}%: happened ${num(y * 100, 0)}% of the time`,
      ),
      xAxis: unitAxis("Forecast probability"),
      yAxis: unitAxis("Observed frequency"),
      series: [
        {
          name: "Perfect reliability",
          type: "line" as const,
          data: [
            [0, 0],
            [1, 1],
          ],
          symbol: "none",
          lineStyle: { color: AXIS, type: "dashed" as const, width: 1 },
          itemStyle: { color: AXIS },
        },
        intervalBars(
          "95% interval",
          rows
            .filter((r) => r.interval)
            .map(
              (r) =>
                [r.probability, r.interval![0], r.interval![1]] as [
                  number,
                  number,
                  number,
                ],
            ),
          colour,
        ),
        {
          name: "Forecast",
          type: "line" as const,
          data: rows
            .filter((r) => r.observed != null)
            .map((r) => [r.probability, r.observed]),
          lineStyle: { color: colour, width: 2 },
          itemStyle: { color: colour },
          symbolSize: 8,
          z: 3,
        },
      ],
    };
  }, [data, colour]);
  return (
    <Chart
      option={option}
      height={320}
      label="Reliability diagram: forecast probability against observed frequency, with 95% intervals"
    />
  );
}

/** The Brier score in its three parts (Murphy): climatology's score (uncertainty), less
 * what the chances separate (resolution), plus how far they are from what happened
 * (reliability). The skill score is (resolution − reliability) ÷ uncertainty. */
function BrierParts({ data }: { data: ProbabilisticSummary }) {
  const parts = data.brier_parts;
  const option = useMemo(() => {
    if (!parts) return null;
    const rows: [string, number, string][] = [
      ["Climatology's score", parts.uncertainty, "#9aa59f"],
      ["− Resolution (wet told from dry)", -parts.resolution, COLOURS.hybrid],
      ["+ Reliability (chances off)", parts.reliability, "#c0392b"],
      [
        "= Brier score",
        data.brier ?? parts.uncertainty - parts.resolution + parts.reliability,
        INK,
      ],
    ];
    return {
      ...baseOption,
      legend: { show: false },
      grid: { left: 210, right: 40, top: 10, bottom: 26 },
      tooltip: {
        trigger: "axis" as const,
        valueFormatter: (value: unknown) => num(Math.abs(Number(value)), 3),
      },
      xAxis: {
        type: "value" as const,
        axisLabel: { color: AXIS },
        splitLine: { lineStyle: { color: GRID } },
      },
      yAxis: {
        type: "category" as const,
        inverse: true,
        data: rows.map((r) => r[0]),
        axisLabel: { color: INK },
        axisTick: { show: false },
      },
      series: [
        {
          type: "bar" as const,
          barMaxWidth: 22,
          data: rows.map(([, v, c]) => ({ value: v, itemStyle: { color: c } })),
          label: {
            show: true,
            position: "right" as const,
            formatter: (p: { value?: unknown }) =>
              num(Math.abs(Number(p.value)), 3),
          },
        },
      ],
    };
  }, [parts, data.brier]);
  if (!option) return null;
  return (
    <Chart
      option={option}
      height={170}
      label="The Brier score in three parts: climatology's score, resolution and reliability"
    />
  );
}

function Sharpness({ data }: { data: ProbabilisticSummary }) {
  const colour = COLOURS[data.layer];
  const option = useMemo(() => {
    const rows = data.reliability ?? [];
    const total = rows.reduce((a, r) => a + r.count, 0) || 1;
    return {
      ...baseOption,
      legend: { show: false },
      grid: { left: 52, right: 20, top: 16, bottom: 30 },
      tooltip: {
        trigger: "axis" as const,
        valueFormatter: (value: unknown) =>
          `${num(Number(value) * 100, 1)}% of cells`,
      },
      xAxis: {
        type: "category" as const,
        data: rows.map((r) => `${num(r.probability * 100, 0)}%`),
        axisLabel: { color: AXIS },
        axisTick: { show: false },
        axisLine: { lineStyle: { color: "#cfd6db" } },
      },
      yAxis: {
        type: "value" as const,
        axisLabel: {
          color: AXIS,
          formatter: (v: number) => `${num(v * 100, 0)}%`,
        },
        splitLine: { lineStyle: { color: GRID } },
      },
      series: [
        {
          name: "Share of cells",
          type: "bar" as const,
          data: rows.map((r) => r.count / total),
          barMaxWidth: 18,
          itemStyle: { color: colour, borderRadius: [4, 4, 0, 0] },
        },
      ],
    };
  }, [data, colour]);
  return (
    <Chart
      option={option}
      height={150}
      label="How often each probability was forecast"
    />
  );
}

export function Roc({ data }: { data: ProbabilisticSummary }) {
  const colour = COLOURS[data.layer];
  const option = useMemo(() => {
    const points = (data.roc ?? []).filter(
      (p) => p.false_alarm_rate != null && p.hit_rate != null,
    );
    const curve = [
      [0, 0],
      ...[...points]
        .sort((a, b) => a.false_alarm_rate! - b.false_alarm_rate!)
        .map((p) => [p.false_alarm_rate!, p.hit_rate!]),
      [1, 1],
    ];
    return {
      ...baseOption,
      grid: { left: 52, right: 20, top: 40, bottom: 48 },
      tooltip: pointTooltip(
        (x, y) =>
          `Hit rate ${num(y * 100, 0)}%, false alarms ${num(x * 100, 0)}%`,
      ),
      xAxis: unitAxis("False alarm rate"),
      yAxis: unitAxis("Hit rate"),
      series: [
        {
          name: "No skill",
          type: "line" as const,
          data: [
            [0, 0],
            [1, 1],
          ],
          symbol: "none",
          lineStyle: { color: AXIS, type: "dashed" as const, width: 1 },
          itemStyle: { color: AXIS },
        },
        intervalBars(
          "95% interval of the hit rate",
          points
            .filter((p) => p.hit_rate_interval)
            .map(
              (p) =>
                [
                  p.false_alarm_rate!,
                  p.hit_rate_interval![0],
                  p.hit_rate_interval![1],
                ] as [number, number, number],
            ),
          colour,
        ),
        {
          name: "Forecast",
          type: "line" as const,
          data: curve,
          lineStyle: { color: colour, width: 2 },
          itemStyle: { color: colour },
          symbolSize: 8,
          z: 3,
        },
      ],
    };
  }, [data, colour]);
  return (
    <Chart
      option={option}
      height={320}
      label="ROC curve: hit rate against false alarm rate, with 95% intervals of the hit rate"
    />
  );
}

export function Stat({
  label,
  value,
  interval,
  hint,
}: {
  label: string;
  value: string;
  interval?: string;
  hint: string;
}) {
  return (
    <div className="stat">
      <div className="label">{label}</div>
      <div className="value" style={{ fontSize: 22 }}>
        {value}
      </div>
      <div className="hint">
        {interval ? `95% interval ${interval}. ` : ""}
        {hint}
      </div>
    </div>
  );
}

function range(interval: [number, number] | null | undefined, digits: number) {
  return interval
    ? `${num(interval[0], digits)} to ${num(interval[1], digits)}`
    : undefined;
}

/** The sentence computed from the scores, as the service computes it: shown until (or
 * when) the AI service's wording is not available. */
export function curvesSentence(data: ProbabilisticSummary): string | null {
  if (!data.weeks || data.auc == null) return null;
  const pct = (v: number) => Math.round(v * 100);
  const high = (data.reliability ?? []).filter(
    (b) => b.observed != null && b.probability >= 0.5 && b.count,
  );
  const auc = data.auc;
  const how = auc >= 0.8 ? "well" : auc >= 0.7 ? "fairly" : "weakly";
  const bss = data.brier_skill;
  const better =
    bss == null
      ? "has no Brier skill yet"
      : `is ${bss > 0 ? "" : "not "}better than climatology (Brier skill ${num(bss, 2)})`;
  let text =
    `${data.weeks === 1 ? "This week" : `Over ${data.weeks} weeks`} the ${SERIES[data.layer].label} ` +
    `chance of more than ${num(data.threshold_mm, 0)} mm tells wet places from dry ones ${how} ` +
    `(ROC area ${num(auc, 2)}) and ${better}`;
  if (high.length) {
    const cells = high.reduce((a, b) => a + b.count, 0);
    const stated = pct(
      high.reduce((a, b) => a + b.probability * b.count, 0) / cells,
    );
    const happened = pct(
      high.reduce((a, b) => a + (b.observed ?? 0) * b.count, 0) / cells,
    );
    if (happened < stated - 10 || happened > stated + 10)
      text +=
        `, ${happened < stated ? "but it is over-confident" : "and it is cautious"}: ` +
        `where it gave ${stated}% on average, rain above the threshold came in ${happened}% of cells`;
    else text += ", and its high chances come true about as often as stated";
  }
  return text + ".";
}

/** One sentence on what the two curves show: worded by the AI service from computed
 * scores, every number checked by the service, else computed here. */
export function CurvesNote({
  path,
  data,
}: {
  path: string;
  data: ProbabilisticSummary;
}) {
  const note = useApi<{ text: string; by: string }>(path);
  const text = note.data?.text || (note.loading ? null : curvesSentence(data));
  if (!text) return null;
  return (
    <p className="curves-note" style={{ maxWidth: "none", marginTop: 12 }}>
      <strong>What the curves say:</strong> {text}
    </p>
  );
}

/** Reliability diagram and ROC curve of the chance that the week's rainfall exceeds a
 * threshold, from how many of the ensemble's members exceed it. */
export function ProbabilisticVerification() {
  // No layer picked yet: the service answers for the best one the weeks hold.
  const [picked, setPicked] = useState<Variant | null>(null);
  const [threshold, setThreshold] = useState(25);
  const [source, setSource] = useState("best");
  const result = useApi<ProbabilisticSummary>(
    `/verification/probabilistic?${picked ? `layer=${picked}&` : ""}threshold=${threshold}&source=${source}`,
  );
  if (result.status === 404) return null; // an older service
  const data = result.data;
  const thresholds = data?.thresholds_mm ?? [10, 25, 50];
  const by = Object.entries(data?.observed_by ?? {})
    .map(([name, weeks]) => `${name} (${weeks})`)
    .join(", ");
  return (
    <Disclosure
      title="Reliability and ROC: the chance of a wet week"
      subtitle="Chance = share of members above the threshold"
    >
      <div className="evidence-controls">
        <label className="field">
          Rainfall above
          <select
            value={threshold}
            onChange={(e) => setThreshold(Number(e.target.value))}
          >
            {thresholds.map((t) => (
              <option key={t} value={t}>
                {num(t, 0)} mm in the week
              </option>
            ))}
          </select>
        </label>
        <label className="field">
          Forecast layer
          <select
            value={picked ?? result.data?.layer ?? "hybrid"}
            onChange={(e) => setPicked(e.target.value as Variant)}
          >
            {LAYERS.map((v) => (
              <option key={v} value={v}>
                {SERIES[v].label}
              </option>
            ))}
          </select>
        </label>
        <SourcePicker value={source} onChange={setSource} />
      </div>
      {result.loading && !data && <Skeleton height={320} />}
      {data && data.weeks === 0 && (
        <Notice title="No verified week holds member probabilities yet.">
          Press Start again on the Forecast archive to forecast the last 12
          weeks with them.
        </Notice>
      )}
      {data && data.weeks > 0 && (
        <>
          <div className="stats" style={{ marginBottom: 18 }}>
            <Stat
              label="ROC area"
              value={num(data.auc, 2)}
              interval={range(data.auc_interval, 2)}
              hint="1 is perfect, 0.5 no skill"
            />
            <Stat
              label="Brier score"
              value={num(data.brier, 3)}
              interval={range(data.brier_interval, 3)}
              hint="Average squared error of the chances: 0 is perfect"
            />
            <Stat
              label="Brier skill score"
              value={num(data.brier_skill, 2)}
              interval={range(data.brier_skill_interval, 2)}
              hint="Against climatology's chances: above 0 is better, 1 perfect"
            />
            <Stat
              label="Observed frequency"
              value={
                data.base_rate == null
                  ? "—"
                  : `${num(data.base_rate * 100, 0)}%`
              }
              hint={`Share of cells above ${num(threshold, 0)} mm`}
            />
            <Stat
              label="Weeks"
              value={String(data.weeks)}
              hint={`${data.members} members; observed by ${by}`}
            />
          </div>
          {data.weeks < 3 && (
            <p className="muted-line" style={{ maxWidth: "none" }}>
              The 95% intervals need at least three verified weeks.
            </p>
          )}
          <div className="grid-2">
            <div>
              <h4 style={{ margin: "0 0 4px" }}>
                Reliability diagram · Brier score {num(data.brier, 3)} (skill{" "}
                {num(data.brier_skill, 2)})
              </h4>
              <Reliability data={data} />
              <p className="muted-line" style={{ maxWidth: "none" }}>
                How often each chance was given (sharpness):
              </p>
              <Sharpness data={data} />
            </div>
            <div>
              <h4 style={{ margin: "0 0 4px" }}>
                ROC curve · area {num(data.auc, 2)}
              </h4>
              <Roc data={data} />
            </div>
          </div>
          {data.brier_parts && (
            <div style={{ marginTop: 14 }}>
              <h4 style={{ margin: "0 0 4px" }}>
                Where the Brier score comes from
              </h4>
              <BrierParts data={data} />
              <p
                className="formula"
                style={{ margin: "10px 0 6px", fontSize: 15 }}
              >
                Brier score = (1/N) Σ (p − o)², where p is the forecast chance
                (share of members above the threshold) and o is 1 if the rain
                passed it, else 0. Brier skill score = 1 − Brier ÷ climatology's
                score, with climatology's score = ō × (1 − ō) for the observed
                frequency ō.
              </p>
              <p className="muted-line" style={{ maxWidth: "none" }}>
                The Brier score is a single number, not a curve: the average of
                (chance − what happened)² over every cell and week. It starts
                from what always forecasting the usual frequency would score,
                drops by how well the chances tell wet cells from dry ones, and
                rises by how far the chances are from what actually happened
                (the gap from the diagonal in the reliability diagram).
              </p>
            </div>
          )}
          <CurvesNote
            data={data}
            path={`/verification/probabilistic/explanation?${picked ? `layer=${picked}&` : ""}threshold=${threshold}&source=${source}`}
          />
          <details style={{ marginTop: 10 }}>
            <summary>The numbers behind the curves</summary>
            <div className="table-wrap">
              <table className="data">
                <thead>
                  <tr>
                    <th className="num">Forecast probability</th>
                    <th className="num">Cells</th>
                    <th className="num">Observed frequency (95% interval)</th>
                  </tr>
                </thead>
                <tbody>
                  {(data.reliability ?? []).map((r) => (
                    <tr key={r.probability}>
                      <td className="num">{num(r.probability * 100, 0)}%</td>
                      <td className="num">{r.count.toLocaleString("en-GB")}</td>
                      <td className="num">
                        {r.observed == null
                          ? "—"
                          : `${num(r.observed * 100, 1)}%${r.interval ? ` (${num(r.interval[0] * 100, 1)} to ${num(r.interval[1] * 100, 1)})` : ""}`}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </details>
        </>
      )}
    </Disclosure>
  );
}

/** The four observation estimates the service compares each week with. */
const OBSERVERS = [
  { source: "chirps", name: "CHIRPS", colour: INK, dash: "solid" },
  { source: "arc2", name: "ARC 2.0", colour: "#8a5a2b", dash: "dashed" },
  { source: "rfe2", name: "RFE 2.0", colour: "#7d848b", dash: "dashed" },
  { source: "imerg", name: "GPM IMERG", colour: "#6f4aa8", dash: "dotted" },
] as const;
type Observer = (typeof OBSERVERS)[number]["source"];

/** A week's scores of each layer against one estimate (CHIRPS, or a compared one). */
export function scoresAgainst(
  week: VerifiedWeek,
  source: Observer,
): Partial<Record<Variant, Metrics>> {
  if (source === "chirps") return week.chirps ?? {};
  return week.references?.find((r) => r.source === source)?.domain ?? {};
}

export type MonitoredWeek = {
  forecast_id: string;
  valid_start: string;
  layer: Variant;
  forecast: number | null;
  observed: Partial<Record<Observer, number>>;
  scores: Partial<Record<Observer, Partial<Record<Variant, Metrics>>>>;
};

/** Each verified week, oldest first: the issued forecast (the region's mean), each
 * estimate's observed mean, and the layers' scores against each estimate. */
export function monitoredWeeks(weeks: VerifiedWeek[]): MonitoredWeek[] {
  return [...weeks]
    .sort((a, b) => a.valid_start.localeCompare(b.valid_start))
    .map((week) => {
      const scores: MonitoredWeek["scores"] = {};
      const observed: MonitoredWeek["observed"] = {};
      for (const o of OBSERVERS) {
        const domain = scoresAgainst(week, o.source);
        if (Object.keys(domain).length) {
          scores[o.source] = domain;
          const any = Object.values(domain).find(
            (m) => m?.observed_mean != null,
          );
          if (any) observed[o.source] = any.observed_mean;
        }
      }
      const layer: Variant =
        week.primary_layer ??
        (Object.values(scores).some((d) => d?.hybrid) ? "hybrid" : "mbc");
      const held = Object.values(scores).find((d) => d?.[layer]);
      return {
        forecast_id: week.forecast_id,
        valid_start: week.valid_start,
        layer,
        forecast: held?.[layer]?.forecast_mean ?? null,
        observed,
        scores,
      };
    });
}

/** East Africa's rainfall seasons, by the months they cover. */
export const SEASONS = [
  { key: "MAM", months: [3, 4, 5], name: "March–May (long rains, Gu, Belg)" },
  {
    key: "JJAS",
    months: [6, 7, 8, 9],
    name: "June–September (Kiremt, summer rains)",
  },
  {
    key: "OND",
    months: [10, 11, 12],
    name: "October–December (short rains, Deyr, Vuli)",
  },
  {
    key: "DJF",
    months: [12, 1, 2],
    name: "December–February (Bega; wet season in Tanzania and Burundi)",
  },
] as const;

const MONTH_NAMES = [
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

/** The season-year a date's month falls in (December counts towards the next DJF). */
function seasonYear(key: string, year: number, month: number): number {
  return key === "DJF" && month === 12 ? year + 1 : year;
}

/** The periods the weeks can be narrowed to: every week, each season and each month held. */
export function periodOptions(
  starts: string[],
): { value: string; label: string }[] {
  const months = new Set<string>();
  const seasons = new Set<string>();
  for (const start of starts) {
    const year = Number(start.slice(0, 4));
    const month = Number(start.slice(5, 7));
    months.add(start.slice(0, 7));
    for (const s of SEASONS)
      if ((s.months as readonly number[]).includes(month))
        seasons.add(`${s.key}:${seasonYear(s.key, year, month)}`);
  }
  const seasonOptions = SEASONS.flatMap((s) =>
    [...seasons]
      .filter((v) => v.startsWith(`${s.key}:`))
      .sort()
      .map((v) => ({
        value: `s:${v}`,
        label: `${s.key} ${v.split(":")[1]}: ${s.name}`,
      })),
  );
  const monthOptions = [...months].sort().map((ym) => ({
    value: `m:${ym}`,
    label: `${MONTH_NAMES[Number(ym.slice(5, 7)) - 1]} ${ym.slice(0, 4)}`,
  }));
  return [
    { value: "all", label: "Every week" },
    ...seasonOptions,
    ...monthOptions,
  ];
}

/** Whether a week starting on ``start`` belongs to the period chosen. */
export function inPeriod(start: string, period: string): boolean {
  if (period === "all") return true;
  if (period.startsWith("m:")) return start.startsWith(period.slice(2));
  const [key, y] = period.slice(2).split(":");
  const season = SEASONS.find((s) => s.key === key);
  const month = Number(start.slice(5, 7));
  if (!season || !(season.months as readonly number[]).includes(month))
    return false;
  return seasonYear(key, Number(start.slice(0, 4)), month) === Number(y);
}

export type HistoryWeek = {
  forecast_id: string;
  valid_start: string;
  issued_layer?: string;
  chirps_observed_mean_mm?: number | null;
  heavy_rain_observed_area_pct?: number | null;
  heavy_rain_caught_pct?: number | null;
  [key: string]: unknown;
};

/** One country's verified weeks (from the history endpoint) in the same shape as the
 * region's: the issued and raw layers against CHIRPS. */
export function countryWeeks(history: HistoryWeek[]): MonitoredWeek[] {
  return history.map((h) => {
    const issued = (h.issued_layer as Variant) || "mbc";
    const layers: Partial<Record<Variant, Metrics>> = {};
    for (const layer of [issued, "raw"] as Variant[]) {
      const f = h[`${layer}_forecast_mean_mm`];
      if (typeof f !== "number") continue;
      layers[layer] = {
        mae: Number.NaN,
        rmse: h[`${layer}_rmse_mm`] as number,
        bias: h[`${layer}_bias_mm`] as number,
        correlation: (h[`${layer}_correlation`] as number | null) ?? null,
        sample_count: 0,
        forecast_mean: f,
        observed_mean: h.chirps_observed_mean_mm as number,
      };
    }
    const observed: MonitoredWeek["observed"] = {};
    if (typeof h.chirps_observed_mean_mm === "number")
      observed.chirps = h.chirps_observed_mean_mm;
    return {
      forecast_id: h.forecast_id,
      valid_start: h.valid_start,
      layer: issued,
      forecast: layers[issued]?.forecast_mean ?? null,
      observed,
      scores: Object.keys(layers).length ? { chirps: layers } : {},
    };
  });
}

/** Too wet, about right or too dry against CHIRPS (else the first estimate held): about
 * right within 20% of the observed amount, or 1 mm where little fell. */
export function verdict(week: MonitoredWeek): {
  word: "Too wet" | "About right" | "Too dry" | "—";
  against?: string;
} {
  const held = OBSERVERS.find((o) => week.observed[o.source] != null);
  if (!held || week.forecast == null) return { word: "—" };
  const observed = week.observed[held.source] as number;
  const gap = week.forecast - observed;
  if (Math.abs(gap) <= Math.max(1, 0.2 * observed))
    return { word: "About right", against: held.name };
  return { word: gap > 0 ? "Too wet" : "Too dry", against: held.name };
}

type View = "rainfall" | "rmse" | "bias" | "correlation" | "heavy";
const VIEWS: { value: View; label: string; axis: string; help: string }[] = [
  {
    value: "rainfall",
    label: "Rainfall",
    axis: "mm / week",
    help: "Week-2 rainfall (the area mean): the issued forecast beside the four estimates of what fell.",
  },
  {
    value: "rmse",
    label: "Error (RMSE)",
    axis: "mm / week",
    help: "Typical size of the miss in one place, each week: lower is better.",
  },
  {
    value: "bias",
    label: "Too wet or too dry",
    axis: "mm / week",
    help: "Forecast minus observed, averaged over the region: above 0 too wet, below 0 too dry.",
  },
  {
    value: "correlation",
    label: "Rain in the right places",
    axis: "r",
    help: "Correlation between the forecast and observed maps: 1 perfect, 0 no relation.",
  },
  {
    value: "heavy",
    label: "Heavy rain caught",
    axis: "%",
    help: "Each week: the share of the region that got 50 mm or more (CHIRPS), and the share of that area the forecast also gave 50 mm or more.",
  },
];

/** The model against what fell, week by week since the archive began (a time series):
 * the rainfall itself, then each layer's error, bias and pattern correlation against
 * the estimate chosen (CHIRPS, ARC 2.0, RFE 2.0 or GPM IMERG). */
export function ForecastVsObserved() {
  const result = useApi<VerifiedWeek[]>("/verification/weeks");
  const [view, setView] = useState<View>("rainfall");
  const [area, setArea] = useState<string>("region");
  const [period, setPeriod] = useState<string>("all");
  const country = area === "region" ? null : area;
  const history = useApi<{ weeks: HistoryWeek[] }>(
    view === "heavy" || country
      ? `/verification/history${country ? `?country=${encodeURIComponent(country)}` : ""}`
      : null,
  );
  const [source, setSource] = useState<Observer>("chirps");
  const all = useMemo(
    () =>
      country
        ? countryWeeks(history.data?.weeks ?? [])
        : monitoredWeeks(result.data ?? []),
    [country, history.data, result.data],
  );
  const periods = useMemo(
    () => periodOptions(all.map((w) => w.valid_start)),
    [all],
  );
  const chosen = periods.some((p) => p.value === period) ? period : "all";
  const weeks = useMemo(
    () => all.filter((w) => inPeriod(w.valid_start, chosen)),
    [all, chosen],
  );
  const shownSource: Observer = country ? "chirps" : source;
  const option = useMemo(() => {
    const heavy = new Map(
      (history.data?.weeks ?? []).map((w) => [w.forecast_id, w]),
    );
    const scored = view !== "rainfall" && view !== "heavy";
    const series =
      view === "heavy"
        ? [
            {
              name: "Area that got 50 mm or more",
              type: "bar" as const,
              data: weeks.map(
                (w) =>
                  heavy.get(w.forecast_id)?.heavy_rain_observed_area_pct ??
                  null,
              ),
              itemStyle: { color: "#9db8d9" },
            },
            {
              name: "Share of it the forecast caught",
              type: "line" as const,
              connectNulls: false,
              data: weeks.map(
                (w) => heavy.get(w.forecast_id)?.heavy_rain_caught_pct ?? null,
              ),
              lineStyle: { width: 3, color: COLOURS.hybrid },
              itemStyle: { color: COLOURS.hybrid },
              symbolSize: 8,
            },
          ]
        : scored
          ? LAYERS.filter((l) =>
              weeks.some((w) => w.scores[shownSource]?.[l]),
            ).map((l) => ({
              name: SERIES[l].label,
              type: "line" as const,
              connectNulls: false,
              data: weeks.map((w) => {
                const m = w.scores[shownSource]?.[l];
                return m
                  ? (m[view as "rmse" | "bias" | "correlation"] ?? null)
                  : null;
              }),
              lineStyle: { width: l === "hybrid" ? 3 : 2, color: COLOURS[l] },
              itemStyle: { color: COLOURS[l] },
              symbolSize: 7,
            }))
          : [
              {
                name: "This forecast",
                type: "line" as const,
                connectNulls: false,
                data: weeks.map((w) => w.forecast),
                lineStyle: { width: 3, color: COLOURS.hybrid },
                itemStyle: { color: COLOURS.hybrid },
                symbolSize: 8,
              },
              ...OBSERVERS.map((o) => ({
                name: o.name,
                type: "line" as const,
                connectNulls: false,
                data: weeks.map((w) => w.observed[o.source] ?? null),
                lineStyle: { width: 2, color: o.colour, type: o.dash },
                itemStyle: { color: o.colour },
                symbolSize: 6,
              })),
            ];
    return {
      ...baseOption,
      grid: { left: 52, right: 20, top: 62, bottom: 34 },
      tooltip: {
        trigger: "axis" as const,
        valueFormatter: (value: unknown) =>
          value == null
            ? "—"
            : view === "correlation"
              ? num(Number(value), 2)
              : view === "heavy"
                ? `${num(Number(value), 1)}%`
                : `${num(Number(value))} mm`,
      },
      xAxis: {
        type: "category" as const,
        data: weeks.map((w) => day(w.valid_start)),
        axisLabel: { color: AXIS },
        axisLine: { lineStyle: { color: "#cfd6db" } },
        axisTick: { show: false },
      },
      yAxis: {
        type: "value" as const,
        name: VIEWS.find((v) => v.value === view)?.axis,
        nameTextStyle: { color: AXIS },
        axisLabel: { color: AXIS },
        splitLine: { lineStyle: { color: GRID } },
      },
      series,
    };
  }, [weeks, view, shownSource, history.data]);
  const counts = { "Too wet": 0, "About right": 0, "Too dry": 0 };
  for (const w of weeks) {
    const { word } = verdict(w);
    if (word !== "—") counts[word] += 1;
  }
  const help = VIEWS.find((v) => v.value === view)?.help;
  return (
    <Card
      title="Model performance against the observations"
      subtitle="Every verified week since the archive began, as a time series"
    >
      <div className="evidence-controls">
        <Tabs
          label="Area"
          value={area}
          onChange={setArea}
          options={[
            { value: "region", label: "Whole region (11 countries)" },
            ...COUNTRIES.map((c) => ({ value: c, label: c })),
          ]}
        />
        <Tabs
          label="Period"
          value={chosen}
          onChange={setPeriod}
          options={periods}
        />
        <Tabs
          label="What to show"
          value={view}
          onChange={setView}
          options={VIEWS}
        />
        {view !== "rainfall" && view !== "heavy" && !country && (
          <Tabs
            label="Observed by"
            value={source}
            onChange={setSource}
            options={OBSERVERS.map((o) => ({
              value: o.source,
              label: o.name,
              disabled: !weeks.some((w) => w.scores[o.source]),
            }))}
          />
        )}
      </div>
      {(result.loading || history.loading) && !weeks.length && (
        <Skeleton height={300} />
      )}
      {!result.loading && !history.loading && !weeks.length && (
        <Notice title="No week verified yet.">
          Each week is checked about two days after it ends.
        </Notice>
      )}
      {weeks.length > 0 && (
        <>
          <p style={{ margin: "0 0 12px", fontSize: 17 }}>
            {country ?? "Whole region"}: over {weeks.length} verified week
            {weeks.length === 1 ? "" : "s"} from {day(weeks[0].valid_start)},
            the forecast was about right in {counts["About right"]}, too wet in{" "}
            {counts["Too wet"]} and too dry in {counts["Too dry"]}.
          </p>
          <p className="muted-line" style={{ maxWidth: "none" }}>
            {help}
          </p>
          <Chart
            option={option}
            height={320}
            label="Model performance per week since the archive began (values in the table below)"
          />
          <Disclosure
            title="Week by week"
            subtitle={`${country ?? "Region"} mean, mm`}
          >
            <div className="table-wrap">
              <table className="data">
                <thead>
                  <tr>
                    <th>Week</th>
                    <th className="num">This forecast</th>
                    {OBSERVERS.map((o) => (
                      <th key={o.source} className="num">
                        {o.name}
                      </th>
                    ))}
                    <th>Verdict</th>
                  </tr>
                </thead>
                <tbody>
                  {[...weeks].reverse().map((w) => {
                    const v = verdict(w);
                    return (
                      <tr key={w.forecast_id}>
                        <td className="strong">{day(w.valid_start)}</td>
                        <td className="num strong">{num(w.forecast)}</td>
                        {OBSERVERS.map((o) => (
                          <td key={o.source} className="num">
                            {num(w.observed[o.source])}
                          </td>
                        ))}
                        <td>
                          {v.word}
                          {v.against && (
                            <span className="muted-line"> vs {v.against}</span>
                          )}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
            <p className="muted-line" style={{ maxWidth: "none" }}>
              About right: within 20% of what fell (or 1 mm in a dry week),
              judged against CHIRPS, else the first estimate available. The
              estimates disagree with each other too: that spread is the
              uncertainty in what fell.
            </p>
          </Disclosure>
        </>
      )}
    </Card>
  );
}
