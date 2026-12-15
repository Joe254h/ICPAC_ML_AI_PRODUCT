"use client";
/** The week's forecast against climatology: what is normal for the forecast's own week
 * (CHIRPS), where the forecast is below, near or above normal, and by how much, region and
 * country. A tab of its own beside Forecast, Countries, Maps and Bulletin. */
import { useEffect, useState } from "react";
import {
  Card,
  ErrorState,
  MapFigure,
  Notice,
  PageBanner,
  Skeleton,
  Stat,
  Tabs,
} from "@/components/ui";
import type { PageProps } from "@/features/view";
import {
  NoForecast,
  forecastFacts,
  primaryOf,
  useForecast,
} from "@/features/operational/shared";
import { SERIES, num, weekPeriod } from "@/lib/format";
import { useApi } from "@/services/hooks";
import type { CountryRow, ForecastDetail } from "@/types/operational";

const TITLE = "Climatology";
const CRUMBS = [
  { label: "Forecasts", href: "/forecasts" },
  { label: "Climatology" },
];

const CATEGORY_COLOURS: Record<string, string> = {
  "above normal": "#1b8a5a",
  "near normal": "#8a8a80",
  "below normal": "#b5651d",
  "often dry": "#9c8f6a",
};

function capital(text?: string): string {
  return text ? text.charAt(0).toUpperCase() + text.slice(1) : "—";
}

/** One country's forecast and normal in mm, from its anomaly. */
function amounts(row: CountryRow): { normal?: number; forecast?: number } {
  const a = row.anomaly;
  if (a?.status !== "available" || a.normal_mm == null) return {};
  return { normal: a.normal_mm, forecast: a.normal_mm + (a.anomaly_mm ?? 0) };
}

function Body({ detail }: { detail: ForecastDetail }) {
  const anomaly = detail.interpretation.anomaly;
  const category = detail.interpretation.category;
  const [chosen, setView] = useState<"normal" | "category">("normal");
  // The normal map needs the updated service; an older one cannot draw it, so the page
  // shows the comparison map instead of an empty frame.
  const normalUrl = `/api/forecasts/${detail.forecast_id}/map?layer=normal`;
  const [normalOk, setNormalOk] = useState<boolean | null>(null);
  useEffect(() => {
    const probe = new Image();
    probe.onload = () => setNormalOk(true);
    probe.onerror = () => setNormalOk(false);
    probe.src = normalUrl;
    return () => {
      probe.onload = probe.onerror = null;
    };
  }, [normalUrl]);
  const view = chosen;
  // An older service cannot draw the normal map: the site's own normal map for the month
  // the forecast was issued in (the basis that service compares with) is shown instead.
  const month = String(
    new Date(detail.initialization).getUTCMonth() + 1,
  ).padStart(2, "0");
  const mapSrc =
    view === "normal" && normalOk === false
      ? `/climatology/normal-month-${month}.png`
      : `/api/forecasts/${detail.forecast_id}/map?layer=${view}`;
  const available = category?.status === "available";
  const note = useApi<{ text: string; by: string }>(
    available ? `/forecasts/${detail.forecast_id}/normal/explanation` : null,
  );
  const week = weekPeriod(detail.valid_start, detail.valid_end);
  const weekly = anomaly?.basis === "valid_week";
  const primary = primaryOf(detail);
  const banner = (
    <PageBanner
      title={TITLE}
      crumbs={CRUMBS}
      subtitle={`What is normal for ${week}, and how the forecast (${SERIES[primary].label}) compares with it.`}
      facts={forecastFacts(detail)}
    />
  );
  if (!available || anomaly?.status !== "available")
    return (
      <>
        {banner}
        <Notice title="No climatology for this forecast.">
          This forecast was made before the climatology was installed, so it is
          not compared with normal. Forecasts issued from now on are.
        </Notice>
      </>
    );
  const forecastMm = (anomaly.normal_mm ?? 0) + (anomaly.anomaly_mm ?? 0);
  const rows = [...detail.countries]
    .filter((r) => r.anomaly?.status === "available")
    .sort((a, b) => (amounts(b).normal ?? 0) - (amounts(a).normal ?? 0));
  const shares: [string, number | undefined][] = [
    ["above normal", category.above_pct],
    ["near normal", category.near_pct],
    ["below normal", category.below_pct],
    ["often dry", category.no_category_pct],
  ];
  return (
    <>
      {banner}
      <div className="stats">
        <Stat
          label={`Normal for ${week}`}
          value={num(anomaly.normal_mm)}
          unit="mm"
          hint={`CHIRPS ${anomaly.period}, averaged over the 11 countries`}
        />
        <Stat
          label="This week's forecast"
          value={num(forecastMm)}
          unit="mm"
          hint={SERIES[primary].label}
        />
        <Stat
          label="Compared with normal"
          value={
            anomaly.percent_of_normal != null
              ? `${anomaly.percent_of_normal}%`
              : `${num(anomaly.anomaly_mm)} mm`
          }
          hint={
            anomaly.percent_of_normal != null
              ? "of normal"
              : "against normal (too little rain is normal for a percentage)"
          }
          tone="amber"
        />
      </div>
      <Card
        title={
          view === "normal"
            ? `Normal rainfall for ${week}`
            : "Forecast compared with normal"
        }
        subtitle={
          weekly
            ? `CHIRPS, the same week of the year in ${anomaly.period}`
            : `CHIRPS ${anomaly.period}, forecasts issued in the same month`
        }
        action={
          <Tabs
            label="Map"
            value={view}
            onChange={setView}
            options={[
              {
                value: "normal",
                label: "Normal for this week",
              },
              { value: "category", label: "Forecast compared with normal" },
            ]}
          />
        }
      >
        <div className="grid-2" style={{ alignItems: "start" }}>
          <MapFigure
            src={mapSrc}
            alt={
              view === "normal"
                ? `Map of the normal rainfall for ${week}`
                : "Map of where next week's rain is expected to be below, near or above normal"
            }
          />
          <div style={{ display: "grid", gap: 16 }}>
            {note.data?.text && (
              <p style={{ margin: 0, fontSize: 17, lineHeight: 1.55 }}>
                {note.data.text}
              </p>
            )}
            <div className="stats" style={{ margin: 0 }}>
              {shares.map(([label, value]) => (
                <Stat
                  key={label}
                  label={capital(label)}
                  value={value == null ? "—" : `${num(value, 0)}%`}
                  hint={
                    <span style={{ color: CATEGORY_COLOURS[label] }}>
                      of the region
                    </span>
                  }
                />
              ))}
            </div>
            <p className="muted-line" style={{ margin: 0 }}>
              Below and above normal: drier or wetter than two-thirds of the
              same {weekly ? "week of the year" : "weeks"} in {anomaly.period}.
              Often dry: no rain in at least a third of those weeks, so no
              category is given.
            </p>
          </div>
        </div>
      </Card>
      <Card
        title="Each country against normal"
        subtitle={`Week-2 total, mm, averaged over the country · normal: CHIRPS ${anomaly.period}`}
      >
        <div className="table-wrap">
          <table className="data">
            <thead>
              <tr>
                <th>Country</th>
                <th className="num">Normal</th>
                <th className="num">Forecast</th>
                <th className="num">Difference</th>
                <th className="num">% of normal</th>
                <th>Category</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((row) => {
                const { normal, forecast } = amounts(row);
                const dominant = row.category?.dominant;
                return (
                  <tr key={row.country}>
                    <td className="strong">{row.country}</td>
                    <td className="num">{num(normal)}</td>
                    <td className="num strong">{num(forecast)}</td>
                    <td className="num">
                      {row.anomaly?.anomaly_mm != null
                        ? `${row.anomaly.anomaly_mm > 0 ? "+" : ""}${num(row.anomaly.anomaly_mm)}`
                        : "—"}
                    </td>
                    <td className="num">
                      {row.anomaly?.percent_of_normal != null
                        ? `${row.anomaly.percent_of_normal}%`
                        : "—"}
                    </td>
                    <td>
                      <span
                        style={{
                          color: dominant
                            ? CATEGORY_COLOURS[dominant]
                            : undefined,
                          fontWeight: 600,
                        }}
                      >
                        {capital(dominant)}
                      </span>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
        <p className="muted-line" style={{ maxWidth: "none" }}>
          A country is often dry when most of its area gets no rain in at least
          a third of the normal years: its percent of normal can look large from
          a few millimetres, so read the amounts.
        </p>
      </Card>
    </>
  );
}

export default function Climatology({ id }: PageProps) {
  const forecast = useForecast(id);
  return (
    <div className="page">
      <div className="wrap">
        {forecast.loading && <Skeleton height={520} />}
        {forecast.status === 404 && (
          <>
            <PageBanner title={TITLE} crumbs={CRUMBS} />
            <NoForecast />
          </>
        )}
        {forecast.error && forecast.status !== 404 && (
          <ErrorState message={forecast.error} retry={forecast.reload} />
        )}
        {forecast.data && <Body detail={forecast.data} />}
      </div>
    </div>
  );
}
