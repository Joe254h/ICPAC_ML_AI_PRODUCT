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
  const rows = [...totals.rows].sort((a, b) => b.mean_mm - a.mean_mm);
  const highest = Math.max(
    ...rows.map((r) => byCountry.get(r.country)?.[primary]?.max_mm ?? 0),
  );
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
          label="Total rainfall forecast"
          value={num(totals.sum_mm)}
          unit="mm"
          hint="the 11 countries' averages added up"
        />
        <Stat
          label="Average rainfall"
          value={num(totals.country_mean_mm)}
          unit="mm"
          hint={`that total ÷ 11 countries. Counting each country by its size: ${num(totals.mean_mm)} mm`}
        />
        <Stat
          label="Wettest country"
          value={rows[0]?.country ?? "—"}
          hint={rows[0] ? `${num(rows[0].mean_mm)} mm on average` : undefined}
          tone="amber"
        />
      </div>
      <CountryCards detail={detail} />
      <Card
        title="The countries and the region"
        subtitle={`${SERIES[primary].label}, Week-2 total`}
      >
        <div className="table-wrap">
          <table className="data">
            <thead>
              <tr>
                <th>Country</th>
                <th className="num">Average (mm)</th>
                <th className="num">Highest locally (mm)</th>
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
                  <td className="num">{num(row.share_pct, 0)}%</td>
                </tr>
              ))}
              <tr>
                <td className="strong">
                  All 11 member states (total {num(totals.sum_mm)} mm)
                </td>
                <td className="num strong">{num(totals.country_mean_mm)}</td>
                <td className="num">{num(highest, 0)}</td>
                <td className="num strong">100%</td>
              </tr>
            </tbody>
          </table>
        </div>
        <p className="muted-line" style={{ maxWidth: "none" }}>
          Total: the 11 country averages added up. Average: that total ÷ 11.
          Counting each country by its size instead gives {num(totals.mean_mm)}{" "}
          mm, lower because large, mostly dry Sudan weighs more than small, wet
          Burundi. Share: the part of all the rain over the region that falls in
          each country.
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
