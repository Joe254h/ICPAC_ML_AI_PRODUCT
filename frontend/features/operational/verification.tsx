"use client";
/** Verification of issued forecasts against CHIRPS. */
import StaffOnly from "@/components/staff-only";
import Link from "next/link";
import { useState } from "react";
import { CheckCircle2 } from "lucide-react";
import {
  Button,
  Disclosure,
  ErrorState,
  Notice,
  PageBanner,
  Skeleton,
  Status,
} from "@/components/ui";
import { useActor } from "@/lib/actor";
import {
  SERIES,
  day,
  num,
  personName,
  sentence,
  signed,
  validDays,
} from "@/lib/format";
import type { ChatComparison } from "@/types/workflows";
import { useApi } from "@/services/hooks";
import type { Loaded } from "@/services/hooks";
import { useOperation } from "@/services/operations";
import type {
  ExperimentalEvidence,
  ForecastDetail,
  ForecastRun,
  Metrics,
  ReferenceComparison,
  Variant,
} from "@/types/operational";
import {
  MetricsTable,
  chirpsFrom,
  observedBy,
  ofRecord,
  primaryOf,
} from "@/features/operational/shared";
import PastWeeks, { PAST_WEEKS } from "@/features/operational/past-weeks";
import {
  ProbabilisticVerification,
  SkillSummary,
} from "@/features/operational/skill";

function LatestVerified({ run }: { run: ForecastRun }) {
  const detail = useApi<ForecastDetail>(`/forecasts/${run.forecast_id}`);
  if (!detail.data) return <Skeleton height={200} />;
  const v = detail.data.verification;
  const sources = observedBy(run);
  return (
    <Disclosure
      title={`Latest week by observation · ${validDays(run.valid_start, run.valid_end)}`}
      subtitle={`ECMWF run of ${day(run.initialization)} · ${sources.join(", ")}`}
    >
      <p style={{ margin: 0 }}>
        <Link href={`/forecasts?id=${run.forecast_id}`}>Open forecast</Link>
      </p>
      {v.domain && <MetricsTable metrics={v.domain} />}
      <OtherObservations run={run} chirps={v.domain ?? undefined} />
    </Disclosure>
  );
}

/** The same week scored against ARC 2.0, RFE 2.0 and GPM IMERG, next to CHIRPS. */
function OtherObservations({
  run,
  chirps,
}: {
  run: ForecastRun;
  chirps?: Partial<Record<Variant, Metrics>>;
}) {
  const compared = useApi<ReferenceComparison[]>(
    `/forecasts/${run.forecast_id}/references`,
  );
  const variant: Variant =
    !chirps || chirps[primaryOf(run)]
      ? primaryOf(run)
      : ((Object.keys(chirps)[0] as Variant | undefined) ?? "raw");
  const rows: {
    name: string;
    metrics?: Metrics;
    reason?: string;
  }[] = [
    {
      name: "CHIRPS (reference)",
      metrics: chirps?.[variant],
      reason: "Not read for this week yet",
    },
    ...(compared.data ?? []).map((c) => ({
      name: c.name,
      metrics: c.status === "available" ? c.domain?.[variant] : undefined,
      reason:
        c.status === "waiting"
          ? "Not published for the whole week yet"
          : sentence(c.reason ?? "Not available"),
    })),
  ];
  return (
    <div style={{ marginTop: 22 }}>
      <h4 style={{ margin: "0 0 10px" }}>
        {SERIES[variant].label} against each observation
      </h4>
      {compared.loading && <Skeleton height={120} />}
      {compared.data && compared.data.length === 0 && (
        <p style={{ margin: 0, fontSize: 14 }}>Compared in the next pass.</p>
      )}
      {compared.data && compared.data.length > 0 && (
        <div className="table-wrap">
          <table className="data">
            <thead>
              <tr>
                <th>Observation</th>
                <th className="num">Forecast mean</th>
                <th className="num">Observed mean</th>
                <th className="num">MAE</th>
                <th className="num">RMSE</th>
                <th className="num">Bias</th>
                <th className="num">Pearson r</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((row) => (
                <tr key={row.name}>
                  <td className="strong">{row.name}</td>
                  {row.metrics ? (
                    <>
                      <td className="num strong">
                        {num(row.metrics.forecast_mean, 1)} mm
                      </td>
                      <td className="num">
                        {num(row.metrics.observed_mean, 1)} mm
                      </td>
                      <td className="num">{num(row.metrics.mae, 2)} mm</td>
                      <td className="num">{num(row.metrics.rmse, 2)} mm</td>
                      <td className="num">{signed(row.metrics.bias, 2)} mm</td>
                      <td className="num">{num(row.metrics.correlation, 3)}</td>
                    </>
                  ) : (
                    <td colSpan={6} style={{ color: "var(--muted)" }}>
                      {row.reason}
                    </td>
                  )}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

/** Other models' forecasts uploaded in the Copilot, scored with ICPAC's once observed. */
function OtherModels() {
  const uploads = useApi<ChatComparison[]>("/external-forecasts");
  if (!uploads.data?.length) return null;
  return (
    <Disclosure
      title="Other models' forecasts"
      subtitle="Uploaded in the Copilot; scored once observed"
    >
      <div className="table-wrap">
        <table className="data">
          <thead>
            <tr>
              <th>Model</th>
              <th>Week</th>
              <th>Uploaded by</th>
              <th className="num">Its MAE</th>
              <th className="num">ICPAC MAE</th>
              <th>Closer to CHIRPS</th>
            </tr>
          </thead>
          <tbody>
            {uploads.data.map((upload) => {
              const theirs = upload.scores.find((s) => s.label === upload.name);
              const ours = upload.scores.find(
                (s) => s.label === `ICPAC ${upload.versus?.main_layer}`,
              );
              return (
                <tr key={upload.id}>
                  <td className="strong">{upload.name}</td>
                  <td>{upload.period}</td>
                  <td>{personName(upload.uploaded_by)}</td>
                  <td className="num">
                    {theirs ? `${num(theirs.mae_mm, 2)} mm` : "—"}
                  </td>
                  <td className="num">
                    {ours ? `${num(ours.mae_mm, 2)} mm` : "—"}
                  </td>
                  <td>
                    {upload.status !== "available" ? (
                      <Status tone="progress">Awaiting CHIRPS</Status>
                    ) : theirs && ours ? (
                      theirs.mae_mm < ours.mae_mm ? (
                        upload.name
                      ) : (
                        `ICPAC ${upload.versus?.main_layer}`
                      )
                    ) : (
                      "—"
                    )}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </Disclosure>
  );
}

/** The answer first: how much the correction improves on raw ECMWF on the independent
 * test, and how many live weeks are scored. */
/** The scores in plain words, for readers who are not verification specialists. */
function HowToRead() {
  return (
    <Disclosure title="How to read the scores">
      <dl className="score-terms">
        <div>
          <dt>RMSE and MAE</dt>
          <dd>
            Typical error, mm. RMSE weighs big misses more. Lower is better.
          </dd>
        </div>
        <div>
          <dt>Bias</dt>
          <dd>
            Forecast minus observed: above zero too wet, below zero too dry.
          </dd>
        </div>
        <div>
          <dt>Pearson r</dt>
          <dd>How well wet and dry areas match: 1 perfect, 0 none.</dd>
        </div>
        <div>
          <dt>Raw ECMWF</dt>
          <dd>
            Uncorrected ECMWF. Lower error than raw = the correction helped.
          </dd>
        </div>
      </dl>
      <p className="card-note">
        A few weeks are indicative; a season is firmer.
      </p>
    </Disclosure>
  );
}

function Answer({
  evidence,
  verified,
}: {
  evidence?: ExperimentalEvidence;
  verified: number;
}) {
  const scores = evidence?.regional ?? [];
  const hybrid = scores.find((s) => s.model === "CatBoost");
  const mbc = scores.find((s) => s.model === "MBC");
  if (!evidence || hybrid?.skill_vs_raw == null || mbc?.skill_vs_raw == null)
    return null;
  const percent = (value: number) => `${Math.round(value * 100)}%`;
  const refit = evidence.scope.kind === "retrospective";
  return (
    <section className="card answer-card" aria-label="Verification in brief">
      <p className="answer">
        {refit ? "Final refit" : "MBC + CatBoost"}, 2022–2024 (
        {evidence.scope.cases} cases):{" "}
        <strong>{percent(hybrid.skill_vs_raw)} lower RMSE</strong> than raw
        ECMWF; MBC alone {percent(mbc.skill_vs_raw)}.
      </p>
      <p className="answer-sub">
        {refit ? "Retrospective comparison. " : ""}
        {verified} live week{verified === 1 ? "" : "s"} scored.
      </p>
    </section>
  );
}

/** The frozen 551-case evaluation, kept apart from the live verification above. */
function ExperimentalSummary({
  evidence,
}: {
  evidence: Loaded<ExperimentalEvidence>;
}) {
  return (
    <Disclosure
      title={
        evidence.data?.scope.kind === "retrospective"
          ? "Model evidence: the final refit on 2022–2024"
          : "Model evidence: the independent 2022–2024 test"
      }
      subtitle="551 reforecast cases; not the live scores"
    >
      <p style={{ margin: 0 }}>
        <Link href="/verification/experimental">Full verification</Link>
      </p>
      {evidence.error && (
        <ErrorState message={evidence.error} retry={evidence.reload} />
      )}
      {!evidence.data && !evidence.error && <Skeleton height={200} />}
      {evidence.data && (
        <div className="table-wrap">
          <table className="data">
            <thead>
              <tr>
                <th>Model</th>
                <th className="num">RMSE (mm/week)</th>
                <th className="num">MAE</th>
                <th className="num">Bias</th>
                <th className="num">r</th>
                <th className="num">RMSE skill vs raw</th>
              </tr>
            </thead>
            <tbody>
              {evidence.data.regional.map((s) => (
                <tr key={s.model}>
                  <td className="strong">{s.label}</td>
                  <td className="num">{num(s.rmse, 3)}</td>
                  <td className="num">{num(s.mae, 3)}</td>
                  <td className="num">{signed(s.bias, 3)}</td>
                  <td className="num">{num(s.pearson_r, 3)}</td>
                  <td className="num">
                    {s.model === "RawECMWF"
                      ? "—"
                      : `${num((s.skill_vs_raw ?? 0) * 100, 2)}%`}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {evidence.data && (
        <p className="card-note">{String(evidence.data.scope.selection)}</p>
      )}
    </Disclosure>
  );
}

export default function Verification() {
  const runs = useApi<ForecastRun[]>("/forecasts");
  const [refresh, setRefresh] = useState(0);
  const [actor] = useActor();
  const { operation, running, error, start } = useOperation(() => {
    runs.reload();
    setRefresh((value) => value + 1);
  }, "verification");
  // Each Sunday run's forecast of record: a week is listed once. Other days' runs
  // count only while no Sunday run exists.
  const recorded = ofRecord(runs.data ?? []);
  const sundays = recorded.filter((r) => r.weekly);
  const issued = sundays.length ? sundays : recorded;
  // Verified by CHIRPS, ARC 2.0 or RFE 2.0: CHIRPS first, the others when it cannot be read.
  const verified = issued.filter((r) => observedBy(r).length > 0);
  const unverified = issued.filter((r) => observedBy(r).length === 0);
  // A week CHIRPS should cover already is overdue (it shows why); the others wait for it.
  const overdue = unverified.filter(
    (r) => chirpsFrom(r).getTime() <= Date.now(),
  );
  const waiting = unverified.filter(
    (r) => chirpsFrom(r).getTime() > Date.now(),
  );
  const evidence = useApi<ExperimentalEvidence>("/verification/experimental");
  const nextScores = waiting.map((r) => chirpsFrom(r).toISOString()).sort()[0];
  return (
    <div className="page">
      <div className="wrap">
        <PageBanner
          title="Forecast Verification"
          crumbs={[{ label: "Verification" }]}
          subtitle="Each week's forecast against CHIRPS, or ARC 2.0, RFE 2.0 and GPM IMERG when CHIRPS is missing."
          actions={
            <Button
              variant="amber"
              disabled={running}
              onClick={() => start("verify_due", actor || "Forecaster")}
            >
              <CheckCircle2 size={18} />{" "}
              {running ? "Verifying…" : "Verify finished forecasts"}
            </Button>
          }
        />
        {operation && (
          <Notice
            tone={operation.status === "failed" ? "red" : "green"}
            title={operation.title}
          >
            {operation.messages.at(-1)?.text} ·{" "}
            <Link href="/data/runs">Operations log</Link>
          </Notice>
        )}
        {error && <ErrorState message={error} />}
        <Answer evidence={evidence.data} verified={verified.length} />
        <div className="stats">
          <div className="stat">
            <div className="label">Verified forecasts</div>
            <div className="value">{runs.data ? verified.length : "…"}</div>
            <div className="hint">Sunday forecasts</div>
          </div>
          <div className="stat amber">
            <div className="label">Awaiting observations</div>
            <div className="value">{runs.data ? unverified.length : "…"}</div>
            <div className="hint">
              {overdue.length
                ? `${overdue.length} overdue`
                : "About two days after each week"}
            </div>
          </div>
          <div className="stat">
            <div className="label">Next scores</div>
            <div className="value" style={{ fontSize: 22 }}>
              {nextScores ? day(nextScores) : "—"}
            </div>
            <div className="hint">
              {nextScores ? "Next week's observations" : "Nothing waiting"}
            </div>
          </div>
        </div>
        {runs.loading && <Skeleton height={240} />}
        {!verified[0] && runs.data && (
          <Notice title="No forecast verified yet.">
            Weeks are verified about two days after they end.
          </Notice>
        )}
        <Notice title="Week by week, by month, season and country">
          Every verified week since June as a time series, with dropdowns for
          the area, the month or East African season, and the score:{" "}
          <Link href="/verification/performance">
            Model performance since June
          </Link>
          .
        </Notice>
        {verified[0] && (
          <LatestVerified
            key={`${verified[0].forecast_id}-${refresh}`}
            run={verified[0]}
          />
        )}
        <SkillSummary key={`summary-${refresh}`} />
        <ProbabilisticVerification key={`probability-${refresh}`} />
        {runs.data && verified.length < PAST_WEEKS && (
          <StaffOnly quiet>
            <PastWeeks
              onDone={() => {
                runs.reload();
                setRefresh((value) => value + 1);
              }}
            />
          </StaffOnly>
        )}
        <HowToRead />
        <OtherModels />
        <ExperimentalSummary evidence={evidence} />
      </div>
    </div>
  );
}
