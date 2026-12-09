"use client";
/** The weekly forecasts (Sunday runs), newest first, with this week's and the latest marked;
 * forecasts of other days' runs and earlier versions on request. */
import StaffOnly from "@/components/staff-only";
import Link from "next/link";
import { Fragment, useEffect, useRef, useState } from "react";
import { RefreshCw, RotateCcw } from "lucide-react";
import {
  Button,
  Card,
  ErrorState,
  Notice,
  PageBanner,
  Skeleton,
  Status,
} from "@/components/ui";
import { useActor } from "@/lib/actor";
import { dateTime, day, runTime, validDays } from "@/lib/format";
import { useApi } from "@/services/hooks";
import { useOperation } from "@/services/operations";
import type {
  ForecastRun,
  OperationalModel,
  UpcomingForecast,
} from "@/types/operational";
import { OBSERVED_ANCHOR } from "@/features/operational/observed";
import { ForecastVsObserved } from "@/features/operational/skill";
import {
  NoForecast,
  VerificationState,
  coversToday,
  observedBy,
  isWeekly,
  methodName,
} from "@/features/operational/shared";

/** Weeks shown before "Show all". */
/** The archive starts with the first Sunday run of June 2026 (the scheduler's
 * AUTOMATION_ARCHIVE_SINCE on the API) and keeps every week since, up to a year. */
const ARCHIVE_SINCE = "2026-06-07";
const WEEKS = Math.min(
  52,
  Math.max(
    12,
    Math.floor((Date.now() - Date.parse(ARCHIVE_SINCE)) / (7 * 86_400_000)) + 1,
  ),
);

type Group = { main: ForecastRun; earlier: ForecastRun[] };

/** The forecasts of each ECMWF run: the one of record first, then earlier versions. */
function byRun(runs: ForecastRun[]): Group[] {
  const groups = new Map<string, ForecastRun[]>();
  for (const run of runs) {
    const key = run.initialization.slice(0, 10);
    groups.set(key, [...(groups.get(key) ?? []), run]);
  }
  return [...groups.values()].map((items) => {
    const main = items.find((r) => r.of_record) ?? items[0];
    return { main, earlier: items.filter((r) => r !== main) };
  });
}

function Row({
  run,
  latest,
  earlier,
  weekly,
  model,
}: {
  run: ForecastRun;
  latest?: boolean;
  earlier?: boolean;
  /** A weekly forecast: "This week" is marked on these only. */
  weekly?: boolean;
  /** The model's name, shown for another version of the week. */
  model?: string;
}) {
  return (
    <tr className={earlier ? "earlier-version" : undefined}>
      <td>{runTime(run.initialization)}</td>
      <td className="strong">
        {earlier ? "Other version" : validDays(run.valid_start, run.valid_end)}
        {!earlier && latest && (
          <span style={{ marginLeft: 10 }}>
            <Status tone="info">Latest</Status>
          </span>
        )}
        {!earlier && weekly && coversToday(run) && (
          <span style={{ marginLeft: 10 }}>
            <Status tone="ok">This week</Status>
          </span>
        )}
      </td>
      <td>
        {methodName(run)}
        {model && (
          <span style={{ display: "block", color: "var(--muted)" }}>
            {model}
          </span>
        )}
      </td>
      <td>
        <VerificationState run={run} />
        {observedBy(run).length > 0 && (
          <Link
            className="link-amber"
            style={{ display: "block", marginTop: 6 }}
            href={`/forecasts?id=${run.forecast_id}#${OBSERVED_ANCHOR}`}
          >
            Forecast vs observed →
          </Link>
        )}
      </td>
      <td style={{ color: "var(--muted)" }}>{dateTime(run.generation_time)}</td>
      <td>
        <Link className="link-amber" href={`/forecasts?id=${run.forecast_id}`}>
          Open →
        </Link>
      </td>
    </tr>
  );
}

function Weeks({
  groups,
  names,
  latest,
  weekly,
}: {
  groups: Group[];
  names: Map<string, string>;
  latest?: string;
  weekly?: boolean;
}) {
  const [open, setOpen] = useState<Set<string>>(new Set());
  return (
    <div className="table-wrap">
      <table className="data">
        <thead>
          <tr>
            <th>ECMWF run</th>
            <th>Forecast week (days 8–14)</th>
            <th>Issued from</th>
            <th>Verification</th>
            <th>Generated</th>
            <th />
          </tr>
        </thead>
        <tbody>
          {groups.map(({ main, earlier }) => {
            const key = main.initialization.slice(0, 10);
            const shown = open.has(key);
            return (
              <Fragment key={main.forecast_id}>
                <Row
                  run={main}
                  latest={main.forecast_id === latest}
                  weekly={weekly}
                />
                {earlier.length > 0 && (
                  <tr className="earlier-toggle">
                    <td colSpan={6}>
                      <button
                        type="button"
                        className="link-amber"
                        onClick={() =>
                          setOpen((now) => {
                            const next = new Set(now);
                            if (next.has(key)) next.delete(key);
                            else next.add(key);
                            return next;
                          })
                        }
                      >
                        {shown ? "Hide" : "Show"} {earlier.length} other version
                        {earlier.length === 1 ? "" : "s"} of this week
                      </button>
                    </td>
                  </tr>
                )}
                {shown &&
                  earlier.map((run) => (
                    <Row
                      key={run.forecast_id}
                      run={run}
                      earlier
                      model={names.get(run.model_id)}
                    />
                  ))}
              </Fragment>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

export default function Archive() {
  const runs = useApi<ForecastRun[]>("/forecasts");
  const models = useApi<OperationalModel[]>("/models");
  const names = new Map(
    (models.data ?? []).map((m) => [m.model_id, m.model_name] as const),
  );
  const [actor] = useActor();
  const [all, setAll] = useState(false);
  const [others, setOthers] = useState(false);
  const upcoming = useApi<UpcomingForecast[]>("/forecasts/upcoming");
  const task = useOperation(() => runs.reload(), "archive");
  // While the archive is filled or started again, the weeks appear as they are made.
  const reload = useRef(runs.reload);
  reload.current = runs.reload;
  useEffect(() => {
    if (!task.running) return;
    const timer = setInterval(() => reload.current(), 30_000);
    return () => clearInterval(timer);
  }, [task.running]);
  const restarting = task.operation?.action === "restart_archive";
  const startAgain = () => {
    if (
      window.confirm(
        "Start the archive again?\n\nEvery forecast now in the archive is taken out of it (a bulletin that cites one still opens). Then every Sunday run since 7 June 2026 is forecast again with the model in use, and each week that has ended is verified against CHIRPS and compared with ARC 2.0, RFE 2.0 and GPM IMERG. This takes a few minutes a week.",
      )
    )
      task.start("restart_archive", actor || "Forecaster", { weeks: WEEKS });
  };
  const groups = byRun(runs.data ?? []);
  const weekly = groups.filter((g) => isWeekly(g.main));
  const other = groups.filter((g) => !isWeekly(g.main));
  const latest = (groups.find((g) => g.main.latest) ?? weekly[0] ?? groups[0])
    ?.main.forecast_id;
  const shown = all ? weekly : weekly.slice(0, WEEKS);
  return (
    <div className="page">
      <div className="wrap">
        <PageBanner
          title="Forecast Archive"
          crumbs={[
            { label: "Forecasts", href: "/forecasts" },
            { label: "Archive" },
          ]}
          subtitle="Made every Sunday at midnight (EAT) for days 8–14 of that Sunday's ECMWF run; verified about two days after the week ends."
          actions={
            <StaffOnly quiet>
              <div style={{ display: "flex", gap: 10, flexWrap: "wrap" }}>
                <Button
                  variant="amber"
                  disabled={task.running}
                  onClick={() =>
                    task.start("refresh_archive", actor || "Forecaster", {
                      weeks: WEEKS,
                    })
                  }
                  title="Forecast each Sunday run since 7 June 2026 the model in use has not forecast yet, verifying each week that has ended"
                >
                  <RefreshCw
                    size={17}
                    className={task.running && !restarting ? "spin" : ""}
                  />
                  {task.running && !restarting
                    ? "Filling every week since 7 June…"
                    : "Fill every week since 7 June"}
                </Button>
                <Button
                  variant="outline"
                  disabled={task.running}
                  onClick={startAgain}
                  title="Take every forecast out of the archive, then forecast and verify every Sunday run since 7 June 2026 again"
                >
                  <RotateCcw
                    size={17}
                    className={task.running && restarting ? "spin" : ""}
                  />
                  {task.running && restarting
                    ? "Starting again…"
                    : "Start again"}
                </Button>
              </div>
            </StaffOnly>
          }
        />
        {task.operation && (
          <Notice
            tone={task.operation.status === "failed" ? "red" : "green"}
            title={task.operation.title}
          >
            {task.operation.messages.at(-1)?.text} ·{" "}
            <Link href="/data/runs">Task log</Link>
          </Notice>
        )}
        {task.error && <ErrorState message={task.error} />}
        {runs.loading && <Skeleton height={360} />}
        {runs.error && <ErrorState message={runs.error} retry={runs.reload} />}
        {runs.data && !runs.data.length && <NoForecast />}
        {runs.data && runs.data.length > 0 && !weekly.length && (
          <Notice tone="amber" title="No weekly forecast yet">
            No forecast has been made from a Sunday&apos;s ECMWF run yet. Fill
            every week since 7 June, or wait for Sunday&apos;s run.
          </Notice>
        )}
        <ForecastVsObserved />
        {weekly.length > 0 && (
          <Card
            title={`Weekly forecasts · ${shown.length} of ${weekly.length} week${weekly.length === 1 ? "" : "s"}`}
            subtitle="One forecast per Sunday run. Latest · This week is the one the website shows."
          >
            <Weeks groups={shown} names={names} latest={latest} weekly />
            {(upcoming.data ?? []).map((next) => (
              <p
                key={next.forecast_id}
                className="muted-line"
                style={{ maxWidth: "none" }}
              >
                Next: the forecast for{" "}
                {validDays(next.valid_start, next.valid_end)} (ECMWF run of{" "}
                {day(next.initialization)}) is ready and is shown here from{" "}
                {day(next.valid_start)}.
              </p>
            ))}
            {weekly.length > WEEKS && (
              <Button
                variant="outline"
                style={{ marginTop: 14 }}
                onClick={() => setAll((now) => !now)}
              >
                {all ? `Show the last ${WEEKS} weeks` : "Show all weeks"}
              </Button>
            )}
          </Card>
        )}
        {other.length > 0 && (
          <Card
            title={`Forecasts of other runs · ${other.length}`}
            subtitle="Forecasts from other days' runs, kept for the record."
          >
            <Button variant="outline" onClick={() => setOthers((now) => !now)}>
              {others ? "Hide them" : "Show them"}
            </Button>
            {others && (
              <div style={{ marginTop: 14 }}>
                <Weeks groups={other} names={names} latest={latest} />
              </div>
            )}
          </Card>
        )}
      </div>
    </div>
  );
}
