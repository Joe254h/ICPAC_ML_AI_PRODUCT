"use client";
import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { openStaffAccess } from "@/components/bulletin-access";
import {
  Button,
  Card,
  Disclosure,
  ErrorState,
  Notice,
  PageBanner,
  Skeleton,
  Stat,
  Status,
} from "@/components/ui";
import { request } from "@/services/api";
import { useApi } from "@/services/hooks";
import { useStaff } from "@/services/staff";
import { useOperation } from "@/services/operations";
import { operationActive, operationLabel } from "@/services/operation-state";
import { dateTime } from "@/lib/format";
import type { Operation } from "@/types/operational";

type Workspace = {
  schedule: {
    enabled: boolean;
    when: string;
    verification?: string;
    next_due: string | null;
  };
  last_cycle: Operation | null;
  alerts: {
    code: string;
    message: string;
    operation_id?: string;
    retry_at?: string;
  }[];
  release_mode: string;
};

type Coordinator = {
  configured: boolean;
  destinations: string[];
  secret_set: boolean;
  recent: {
    id: string;
    kind: string;
    time: string;
    status: string;
    detail: string;
  }[];
};

/** n8n: whether the service tells it what happens, the newest deliveries, and a test. */
function Coordination({
  coordinator,
  staff,
  scheduled,
  onSent,
}: {
  coordinator?: Coordinator;
  staff: boolean;
  scheduled: boolean;
  onSent: () => void;
}) {
  const [sending, setSending] = useState(false);
  const [answer, setAnswer] = useState("");
  if (!coordinator) return null;
  const send = async () => {
    setSending(true);
    setAnswer("");
    try {
      const result = await request<{
        deliveries: { status: string; detail: string }[];
      }>("/automations/coordinator/test", { method: "POST" });
      const delivery = result.deliveries[0];
      setAnswer(
        delivery?.status === "delivered"
          ? "n8n received the test event; its message should arrive shortly."
          : `n8n did not accept it (${delivery?.detail ?? "no answer"}).`,
      );
      onSent();
    } catch (failure) {
      setAnswer((failure as Error).message);
    } finally {
      setSending(false);
    }
  };
  return (
    <Disclosure
      title="Messages to forecasters (n8n)"
      subtitle={
        coordinator.configured
          ? "Connected: the forecasters are told what each run did"
          : "Not connected: optional email or chat messages after each run"
      }
    >
      {coordinator.configured ? (
        <p>
          <Status tone="ok">Connected</Status> Signed events go to{" "}
          {coordinator.destinations.join(", ")}.
          {scheduled &&
            " The service's own weekly schedule is also on: switch one off so the week is not started twice."}
        </p>
      ) : (
        <p>
          The service
          {scheduled ? "'s own schedule already runs" : " does not yet run"} the
          weekly forecast and the verification. n8n is optional: it adds email
          or chat messages to the forecasters. To connect it, an administrator
          sets N8N_WEBHOOK_URL and N8N_WEBHOOK_SECRET on the service
          (deploy/n8n/README.md).
        </p>
      )}
      {coordinator.configured && (
        <div className="row">
          {staff ? (
            <Button variant="outline" disabled={sending} onClick={send}>
              {sending ? "Sending…" : "Send a test event"}
            </Button>
          ) : (
            <Button variant="outline" onClick={openStaffAccess}>
              Staff access to test
            </Button>
          )}
          {answer && <span role="status">{answer}</span>}
        </div>
      )}
      {coordinator.recent.length > 0 && (
        <table className="table">
          <thead>
            <tr>
              <th scope="col">Sent</th>
              <th scope="col">Event</th>
              <th scope="col">Delivery</th>
            </tr>
          </thead>
          <tbody>
            {coordinator.recent.map((item) => (
              <tr key={item.id}>
                <td>{dateTime(item.time)}</td>
                <td>{item.kind}</td>
                <td>
                  <Status tone={item.status === "delivered" ? "ok" : "bad"}>
                    {item.status}
                  </Status>{" "}
                  {item.detail}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </Disclosure>
  );
}

/** A run's failure in a forecaster's words; the technical detail stays in the steps. */
function plainReason(error: string): string {
  const text = error.toLowerCase();
  if (text.startsWith("negative rainfall"))
    return "ECMWF's rainfall file failed a quality check: some week totals came out below zero.";
  if (text.includes("not published") || text.includes("not available yet"))
    return "ECMWF has not published this run yet. The service tries again automatically.";
  if (text.includes("timed out") || text.includes("connection"))
    return "The ECMWF data server did not answer in time.";
  return error.split(":")[0] + ".";
}

function age(iso?: string | null): string {
  if (!iso) return "";
  const days = Math.floor((Date.now() - new Date(iso).getTime()) / 86_400_000);
  return days <= 0 ? "today" : days === 1 ? "yesterday" : `${days} days ago`;
}

export default function Automations() {
  const workspace = useApi<Workspace>("/automations");
  const integrations = useApi<{
    coordinator?: Coordinator;
  }>("/automations/integrations");
  const { staff } = useStaff();
  const reload = useCallback(() => {
    workspace.reload();
    integrations.reload();
  }, [workspace.reload, integrations.reload]);
  const task = useOperation(reload, "automations");
  useEffect(() => {
    const current = workspace.data?.last_cycle;
    if (current && !task.running && current.id !== task.operation?.id)
      task.follow(current);
  }, [
    workspace.data?.last_cycle,
    task.running,
    task.operation?.id,
    task.follow,
  ]);
  useEffect(() => {
    const timer = window.setInterval(reload, 30000);
    return () => window.clearInterval(timer);
  }, [reload]);
  if (workspace.loading && !workspace.data)
    return (
      <div className="wrap page">
        <Skeleton height={420} />
      </div>
    );
  if (workspace.status === 404)
    return (
      <div className="page">
        <div className="wrap">
          <PageBanner
            title="Weekly run"
            subtitle="The frontend is ready; the matching backend update is pending."
          />
          <Notice>
            The backend needs the automation release before this workspace can
            run. <Link href="/forecasts">Open the current forecasts →</Link>
          </Notice>
        </div>
      </div>
    );
  if (workspace.error)
    return (
      <div className="wrap page">
        <ErrorState message={workspace.error} retry={workspace.reload} />
      </div>
    );
  if (!workspace.data) return null;
  const data = workspace.data;
  const cycle = task.operation ?? data.last_cycle;
  const failed = cycle && !operationActive(cycle) && cycle.status === "failed";
  const when = cycle?.finished_at ?? cycle?.started_at ?? cycle?.created_at;
  return (
    <div className="page">
      <div className="wrap">
        <PageBanner
          title="Weekly run"
          subtitle="Each Sunday the newest ECMWF ensemble becomes the forecast, its maps, the verification of finished weeks and a bulletin draft for review."
        />
        {data.alerts.map((alert, i) => (
          <Notice key={`${alert.code}-${i}`} tone="red">
            {alert.message}
            {alert.retry_at && <> Retry at {dateTime(alert.retry_at)}.</>}
          </Notice>
        ))}
        <div className="stats">
          <Stat
            label="Last run"
            value={cycle ? operationLabel(cycle) : "None yet"}
            hint={when ? `${dateTime(when)} · ${age(when)}` : undefined}
            tone={failed ? "amber" : undefined}
          />
          <Stat
            label="Next scheduled run"
            value={
              data.schedule.enabled && data.schedule.next_due
                ? dateTime(data.schedule.next_due)
                : "Not scheduled"
            }
            hint={
              data.schedule.enabled
                ? "From that Sunday's ECMWF run"
                : "Run it by hand below"
            }
          />
          <Stat
            label="Verification"
            value={data.schedule.enabled ? "Every 3 hours" : "By hand"}
            hint="Finished weeks against CHIRPS, about two days after they end"
          />
        </div>
        <Card
          title={failed ? "The last run stopped" : "Run the week"}
          subtitle="Download the ensemble, make the forecast and maps, verify finished weeks and draft the bulletin. Preparing a draft does not approve or publish it."
        >
          {cycle?.error && (
            <Notice tone={operationActive(cycle) ? "amber" : "red"}>
              {plainReason(cycle.error)}
            </Notice>
          )}
          <div className="row" style={{ gap: 10, marginTop: 12 }}>
            {staff || task.running ? (
              <Button
                disabled={task.running}
                onClick={() => task.start("end_to_end", "website automation")}
              >
                {task.running
                  ? "Running…"
                  : failed
                    ? "Run again"
                    : "Prepare forecast and bulletin"}
              </Button>
            ) : (
              <Button variant="outline" onClick={openStaffAccess}>
                Staff access to run it
              </Button>
            )}
            {task.running && (
              <Button
                variant="outline"
                disabled={!!task.operation?.stop_requested}
                onClick={() => task.stop("website automation")}
              >
                {task.operation?.stop_requested ? "Stopping…" : "Stop the run"}
              </Button>
            )}
            {typeof cycle?.result?.bulletin_id === "string" && (
              <Link href={`/bulletins?id=${cycle.result.bulletin_id}`}>
                Open the prepared bulletin
              </Link>
            )}
          </div>
          {task.error && <p role="alert">{task.error}</p>}
          {cycle && (
            <div aria-live="polite" style={{ marginTop: 14 }}>
              <Disclosure
                title="Steps of the last run"
                subtitle={`${cycle.messages.length} steps · ${cycle.attempts ?? 1} attempt(s)`}
              >
                <ol style={{ margin: 0, paddingLeft: 20 }}>
                  {cycle.messages.slice(-12).map((message, i) => (
                    <li key={`${message.time}-${i}`}>{message.text}</li>
                  ))}
                </ol>
                {cycle.error && (
                  <p className="muted-line" style={{ maxWidth: "none" }}>
                    Detail: {cycle.error}
                  </p>
                )}
                {cycle.retry_at && (
                  <p>Next automatic retry: {dateTime(cycle.retry_at)}</p>
                )}
                <Link href="/data/runs">All task logs</Link>
              </Disclosure>
            </div>
          )}
        </Card>
        <Card
          title="Schedule"
          subtitle="Set in the server deployment by an administrator."
        >
          <p style={{ marginTop: 0 }}>
            {data.schedule.enabled
              ? `On: ${data.schedule.when}. Missed weeks are not replayed; a forecaster can run any week by hand on the Operations page.`
              : integrations.data?.coordinator?.configured
                ? "Started by n8n; the service's own schedule is off."
                : "Off: nothing runs on its own. An administrator can switch the schedule on in the backend deployment."}
          </p>
          <Coordination
            coordinator={integrations.data?.coordinator}
            staff={staff}
            scheduled={data.schedule.enabled}
            onSent={integrations.reload}
          />
        </Card>
      </div>
    </div>
  );
}
