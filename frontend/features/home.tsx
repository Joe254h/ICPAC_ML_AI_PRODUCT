"use client";
/**
 * Home: this week's outlook first. The forecast period and the bulletin's headline beside
 * the live map, the week in plain figures, the member states ranked, and the bulletin.
 */
import Link from "next/link";
import { useState } from "react";
import { ArrowRight, FileText, Play } from "lucide-react";
import RainMap, { LegendBar } from "@/components/rain-map";
import {
  FORECAST_CREDIT,
  LAYERS,
  RAIN_CLASSES,
  useForecastHover,
} from "@/components/forecast-map";
import { rainColour } from "@/components/country-cards";
import { countrySlug } from "@/features/routes";
import { useTheme } from "@/lib/theme";
import { useApp } from "@/components/shell";
import { LinkButton, Skeleton } from "@/components/ui";
import { day, num, runTime, weekPeriod } from "@/lib/format";
import { useApi } from "@/services/hooks";
import type { Loaded } from "@/services/hooks";
import type {
  BulletinStatus,
  ForecastDetail,
  Variant,
} from "@/types/operational";
import { laterModel, layersOf, primaryOf } from "@/features/operational/shared";

function Lead({ text, lead }: { text: string; lead?: string }) {
  if (lead && text.startsWith(lead))
    return (
      <>
        <strong>{lead}</strong>
        {text.slice(lead.length)}
      </>
    );
  return <>{text}</>;
}

function useBulletin(detail?: ForecastDetail) {
  return useApi<BulletinStatus>(
    detail ? `/forecasts/${detail.forecast_id}/bulletin` : null,
  );
}

// ------------------------------------------------------------------ hero

/** Legend labels as short ranges: "<1", "1–10" … ">200". */
const LEGEND = RAIN_CLASSES.map(([colour, label]) => [
  colour,
  label
    .replace(" mm", "")
    .replace("Below ", "<")
    .replace("Above ", ">")
    .replace(" – ", "–"),
]) as [string, string][];

function OutlookHero({
  latest,
  bulletin,
}: {
  latest: Loaded<ForecastDetail>;
  bulletin: Loaded<BulletinStatus>;
}) {
  const detail = latest.data;
  const [chosen, setChosen] = useState<Variant | null>(null);
  const [theme] = useTheme();
  const layer = detail ? (chosen ?? primaryOf(detail)) : "mbc";
  const hover = useForecastHover(
    detail ?? ({ countries: [] } as unknown as ForecastDetail),
    layer,
  );
  const headline = bulletin.data?.sections?.find((s) => s.key === "headline");
  const { current } = useApp();
  const now = detail ? laterModel(detail, current.data) : null;

  if (!detail || !detail.overlay_bounds || !detail.overlays)
    return (
      <section className="front">
        <div className="wrap front-grid">
          <div className="front-text">
            <p className="front-kicker">
              Week-2 rainfall outlook, days 8 to 14
            </p>
            {latest.loading ? (
              <>
                <h1>Loading this week&apos;s outlook…</h1>
                <Skeleton height={90} />
              </>
            ) : latest.status === 404 ? (
              <>
                <h1>The first forecast is on its way</h1>
                <p className="front-lead">
                  This week&apos;s outlook appears here as soon as the newest
                  ECMWF ensemble has been downloaded and the forecast issued.
                </p>
                <div className="front-actions">
                  <LinkButton href="/data/runs" variant="green">
                    <Play size={17} /> Run the weekly cycle
                  </LinkButton>
                </div>
              </>
            ) : (
              <>
                <h1>The outlook could not be loaded</h1>
                <p className="front-lead">
                  The forecast service did not answer. It may be starting up;
                  try again in a minute.
                </p>
                <div className="front-actions">
                  <button
                    type="button"
                    className="btn btn-green"
                    onClick={latest.reload}
                  >
                    Try again
                  </button>
                </div>
              </>
            )}
          </div>
        </div>
      </section>
    );

  const available = new Set(layersOf(detail));
  return (
    <section className="front" aria-label="This week's rainfall outlook">
      <div className="wrap front-grid">
        <div className="front-text">
          <p className="front-kicker">Week-2 rainfall outlook, days 8 to 14</p>
          <h1>{weekPeriod(detail.valid_start, detail.valid_end)}</h1>
          <p className="front-meta">
            ECMWF ensemble of {runTime(detail.initialization)}, issued{" "}
            {day(detail.generation_time)}
          </p>
          {now && (
            <p className="front-note">
              Issued by the earlier model. Forecasts are now made by{" "}
              {now.model_name ?? "a newer model"}.{" "}
              <Link href="/data/runs">Run the weekly cycle</Link>
            </p>
          )}
          {headline?.text[0] && (
            <p className="front-lead">
              <Lead text={headline.text[0]} lead={headline.leads?.[0]} />
            </p>
          )}
          <div
            className="segmented light"
            role="group"
            aria-label="Forecast layer"
          >
            {LAYERS.map(({ key, short }) => (
              <button
                key={key}
                type="button"
                aria-pressed={layer === key}
                disabled={!available.has(key)}
                title={available.has(key) ? short : `${short}: in progress`}
                onClick={() => setChosen(key)}
              >
                {short}
                {!available.has(key) && <small>in progress</small>}
              </button>
            ))}
          </div>
          <div className="front-actions">
            <LinkButton href="/forecasts" variant="green">
              Open the forecast map
            </LinkButton>
            <LinkButton href="/bulletin" variant="outline">
              <FileText size={17} /> Read the bulletin
            </LinkButton>
          </div>
        </div>
        <figure className="front-map">
          <RainMap
            key={theme}
            theme={theme}
            overlay={
              detail.overlays[layer] ?? Object.values(detail.overlays)[0]
            }
            bounds={detail.overlay_bounds}
            hover={hover}
            credit={FORECAST_CREDIT}
            padding={{ west: 0.5, east: 0.5, south: 0.5, north: 0.5 }}
            fitPadding={{ top: 12, bottom: 12, left: 12, right: 12 }}
            className="front-map-canvas"
          />
          <figcaption>
            <LegendBar
              title="Total rainfall"
              unit="mm per week"
              classes={LEGEND}
            />
          </figcaption>
        </figure>
      </div>
    </section>
  );
}

// ------------------------------------------------------------------ readout

const MONTH = (month: number) =>
  new Date(Date.UTC(2000, month - 1, 1)).toLocaleString("en-GB", {
    month: "long",
    timeZone: "UTC",
  });

/** This week in plain words: how much, where, how close such forecasts usually are, and
 * when the week is checked. The usual miss is the mean absolute error of the frozen
 * 2022–2024 check, never this week's. */
function Readout({ detail }: { detail: ForecastDetail }) {
  const layer = primaryOf(detail);
  const rows = detail.countries.filter((r) => r[layer]);
  const wettest = [...rows].sort(
    (a, b) => (b[layer]?.mean_mm ?? 0) - (a[layer]?.mean_mm ?? 0),
  )[0];
  const peak = [...rows].sort(
    (a, b) => (b[layer]?.max_mm ?? 0) - (a[layer]?.max_mm ?? 0),
  )[0];
  const means = detail.interpretation.domain_mean_mm;
  const error = detail.typical_error;
  const scores = error?.layers[layer];
  const usual = scores?.month?.mae ?? scores?.all.mae;
  const verified = detail.verification_status === "available";
  const end = new Date(new Date(detail.valid_end).getTime() + 2 * 86_400_000);
  return (
    <section className="readout-band" aria-label="This week in figures">
      <div className="wrap">
        <div className="readout">
          <div>
            <span>Average rain next week</span>
            <b>
              {num(means[layer])}
              <small>mm</small>
            </b>
            <span>
              {layer !== "raw" && means.raw != null
                ? `across the 11 countries; the uncorrected model said ${num(means.raw)} mm`
                : "across the 11 countries"}
            </span>
          </div>
          {wettest && (
            <div>
              <span>Wettest country</span>
              <b>{wettest.country}</b>
              <span>{num(wettest[layer]?.mean_mm)} mm on average</span>
            </div>
          )}
          {peak && (
            <div>
              <span>Wettest spot</span>
              <b>
                {num(peak[layer]?.max_mm, 0)}
                <small>mm</small>
              </b>
              <span>in {peak.country}</span>
            </div>
          )}
          {usual != null && error && (
            <div title={`${error.label}. ${error.note}`}>
              <span>Usually off by</span>
              <b>
                about {num(usual, 0)}
                <small>mm</small>
              </b>
              <span>
                in a typical place, for forecasts issued in{" "}
                {scores?.month ? MONTH(error.month) : "any month"} (2022–2024)
              </span>
            </div>
          )}
          <div>
            <span>Checked against rainfall</span>
            <b>{verified ? "Done" : `From ${day(end.toISOString())}`}</b>
            <span>
              {verified
                ? "this week has been scored against CHIRPS"
                : "when CHIRPS satellite rainfall covers the week"}
            </span>
          </div>
        </div>
      </div>
    </section>
  );
}

// ------------------------------------------------------------------ countries

function CountryRanking({ detail }: { detail: ForecastDetail }) {
  const layer = primaryOf(detail);
  const rows = detail.countries
    .filter((r) => r[layer])
    .sort((a, b) => (b[layer]?.mean_mm ?? 0) - (a[layer]?.mean_mm ?? 0));
  const top = Math.max(...rows.map((r) => r[layer]?.mean_mm ?? 0), 1);
  return (
    <section className="section ranking">
      <div className="wrap ranking-grid">
        <div>
          <h2 className="section-title left">Rain by country</h2>
          <p className="section-sub left">
            Average over each member state, wettest first. Each bar takes the
            colour of its rainfall class on the map.
          </p>
          <Link className="link-amber" href="/countries">
            All member states <ArrowRight size={15} />
          </Link>
        </div>
        <ol className="ranking-list">
          {rows.map((row) => {
            const stats = row[layer]!;
            return (
              <li key={row.country}>
                <Link
                  href={`/countries/${countrySlug(row.country)}?id=${encodeURIComponent(detail.forecast_id)}`}
                  className="country-card country-row"
                  title={`Up to ${num(stats.max_mm, 0)} mm locally`}
                >
                  <span className="country-name">{row.country}</span>
                  <span className="country-bar" aria-hidden>
                    <span
                      style={{
                        width: `${Math.max(4, (100 * stats.mean_mm) / top)}%`,
                        background: rainColour(stats.mean_mm),
                      }}
                    />
                  </span>
                  <span className="country-value">
                    {num(stats.mean_mm)}
                    <small>mm</small>
                  </span>
                </Link>
              </li>
            );
          })}
        </ol>
      </div>
    </section>
  );
}

// ------------------------------------------------------------------ bulletin

function BulletinPreview({
  detail,
  bulletin,
}: {
  detail: ForecastDetail;
  bulletin: Loaded<BulletinStatus>;
}) {
  const rainfall = bulletin.data?.sections?.find((s) => s.key === "rainfall");
  return (
    <section className="section tinted">
      <div className="wrap bulletin-preview">
        <div>
          <p className="kicker-text">Weekly bulletin</p>
          <h2 className="section-title left">
            {/* The site's own calendar days: the bulletin's title follows ICPAC's template,
                which counts to the closing 00 UTC (15-22 for days 15 to 21). */}
            Weekly bulletin for{" "}
            {weekPeriod(detail.valid_start, detail.valid_end)}
          </h2>
          {bulletin.loading && <Skeleton height={160} />}
          {rainfall && (
            <ul className="bullets">
              {rainfall.text.map((text, i) => (
                <li key={i}>
                  <Lead text={text} lead={rainfall.leads?.[i]} />
                </li>
              ))}
            </ul>
          )}
          <p className="muted-text">
            Drafted from this forecast in the ICPAC bulletin&apos;s wording and
            released after forecaster review.
          </p>
          <div className="row-actions">
            <LinkButton href="/bulletin" variant="green">
              Read the bulletin <ArrowRight size={16} />
            </LinkButton>
            <LinkButton href="/bulletins" variant="outline">
              Drafts and review
            </LinkButton>
          </div>
        </div>
        {rainfall?.map && (
          <figure className="bulletin-map">
            {/* The bulletin's own map, as printed in the Word document. */}
            <img
              src={"/api" + rainfall.map}
              alt={`Total rainfall map for ${weekPeriod(detail.valid_start, detail.valid_end)}`}
              loading="lazy"
            />
          </figure>
        )}
      </div>
    </section>
  );
}

export default function Home() {
  const latest = useApi<ForecastDetail>("/forecasts/latest");
  const bulletin = useBulletin(latest.data);
  return (
    <>
      <OutlookHero latest={latest} bulletin={bulletin} />
      {latest.data && <Readout detail={latest.data} />}
      {latest.data && <CountryRanking detail={latest.data} />}
      {latest.data && (
        <BulletinPreview detail={latest.data} bulletin={bulletin} />
      )}
    </>
  );
}
