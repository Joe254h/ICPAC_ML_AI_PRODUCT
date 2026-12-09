"use client";
/** The eleven member states side by side: Week-2 rainfall of each, wettest first. */
import CountryCards from "@/components/country-cards";
import { Card, ErrorState, PageBanner, Skeleton, Stat } from "@/components/ui";
import type { PageProps } from "@/features/view";
import { SERIES, num, validDays } from "@/lib/format";
import type { ForecastDetail } from "@/types/operational";
import {
  NoForecast,
  forecastFacts,
  primaryOf,
  useForecast,
} from "@/features/operational/shared";
import { regionTotals } from "@/lib/region";

const TITLE = "Member States";
const CRUMBS = [{ label: "Countries" }];

function Body({ detail }: { detail: ForecastDetail }) {
  const primary = primaryOf(detail);
  const byCountry = new Map(detail.countries.map((r) => [r.country, r]));
  const totals = regionTotals(
    detail.countries.map((r) => ({
      country: r.country,
      mean_mm: r[primary]?.mean_mm,
    })),
  );
  const rows = [...totals.rows].sort((a, b) => b.volume_km3 - a.volume_km3);
  return (
    <>
      <PageBanner
        title={TITLE}
        crumbs={CRUMBS}
        subtitle={`Week-2 (days 8–14) rainfall outlook for the eleven ICPAC member states, valid ${validDays(detail.valid_start, detail.valid_end)}.`}
        facts={forecastFacts(detail)}
      />
      <div className="stats">
        <Stat
          label="Total rain over the region"
          value={`${num(totals.volume_km3, 0)}`}
          unit="billion m³"
          hint={`over the week, on ${num(totals.area_km2 / 1e6, 2)} million km²`}
        />
        <Stat
          label="Region average"
          value={num(totals.mean_mm)}
          unit="mm"
          hint="the total spread evenly over the 11 countries"
        />
        <Stat
          label="Most rain by volume"
          value={rows[0]?.country ?? "—"}
          hint={
            rows[0]
              ? `${num(rows[0].share_pct, 0)}% of the region's rain`
              : undefined
          }
          tone="amber"
        />
      </div>
      <CountryCards detail={detail} />
      <Card
        title="How the countries add up to the region"
        subtitle={`${SERIES[primary].label}: each country's average depth of rain, and the volume it makes over the country's area. The volumes add up to the region's total.`}
      >
        <div className="table-wrap">
          <table className="data">
            <thead>
              <tr>
                <th>Country</th>
                <th className="num">Average (mm)</th>
                <th className="num">Highest locally (mm)</th>
                <th className="num">Area (thousand km²)</th>
                <th className="num">Rain over the week (billion m³)</th>
                <th className="num">Share of the region&apos;s rain</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((row) => (
                <tr key={row.country}>
                  <td className="strong">{row.country}</td>
                  <td className="num">{num(row.mean_mm)}</td>
                  <td className="num">
                    {num(byCountry.get(row.country)?.[primary]?.max_mm, 0)}
                  </td>
                  <td className="num">{num(row.area_km2 / 1000, 0)}</td>
                  <td className="num">{num(row.volume_km3, 1)}</td>
                  <td className="num">{num(row.share_pct, 0)}%</td>
                </tr>
              ))}
              <tr>
                <td className="strong">All 11 member states</td>
                <td className="num strong">{num(totals.mean_mm)}</td>
                <td className="num">—</td>
                <td className="num strong">{num(totals.area_km2 / 1000, 0)}</td>
                <td className="num strong">{num(totals.volume_km3, 1)}</td>
                <td className="num strong">100%</td>
              </tr>
            </tbody>
          </table>
        </div>
        <p className="muted-line" style={{ maxWidth: "none" }}>
          Region average = total volume ÷ total area. Large dry countries
          (Sudan, Ethiopia&apos;s lowlands, Somalia) pull it below the wet
          countries&apos; averages. 1 mm over 1 km² is 1,000 m³ of water.
        </p>
      </Card>
    </>
  );
}

export default function Countries({ id }: PageProps) {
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
