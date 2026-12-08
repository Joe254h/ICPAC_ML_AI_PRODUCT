"""Operational tasks run in the background: fetch ECMWF input, run the forecast, verify
against CHIRPS, update the CHIRPS rainfall monitoring, the whole weekly cycle, or forecast
and verify past weeks.

Downloads and runs take minutes, longer than a web request should wait, so each task is
recorded (status, progress messages, result or error) and executed in a worker thread
while the interface polls its record. A renewable database lease permits one worker at a
time. Persisted requests resume after restart; legacy requests without parameters are
marked interrupted. Azure must keep one replica running to drain the queue when idle.
"""

from __future__ import annotations

import logging
import re
import threading
import time
import traceback
from collections.abc import Sequence
from datetime import date, datetime, timedelta, timezone
from typing import Any
from uuid import NAMESPACE_URL, uuid4, uuid5

from backend.app.db import now
from backend.app.schemas import ForecastRunRequest, OperationRequest
from backend.app.services import events
from backend.app.services.forecasts import ForecastService, RunInProgress, Unavailable
from backend.app.services.registry import ModelRegistry

KIND = "operation"
#: A request to stop a task, kept apart from the task's record so that the worker, which
#: rewrites that record at every step, cannot overwrite it.
STOP_KIND = "operation_stop"
TERMINAL = {"complete", "failed", "interrupted", "cancelled"}


class OperationCancelled(BaseException):
    """A person stopped the task. Like asyncio's CancelledError it is not an Exception, so
    the steps that let one source fail without stopping the others do not swallow it."""


def _today() -> date:
    return datetime.now(timezone.utc).date()


def _plain(exc: Exception) -> str:
    """Why a past week could not be done, in words for the task log (no links or internals)."""
    from climate_engine.inputs.ecmwf_opendata import ECMWFDataUnavailable

    if isinstance(exc, ECMWFDataUnavailable):
        return "the ECMWF archive does not hold that run"
    if isinstance(exc, RunInProgress):
        return "another forecast run was in progress"
    text = re.sub(r"https?://\S+", "", str(exc)).strip(" :;")
    return text[:160] or "the service could not finish it"


def _day(value: date | str) -> str:
    day = value if isinstance(value, date) else date.fromisoformat(str(value)[:10])
    return f"{day.day} {day:%B %Y}"


ACTIONS = {
    "fetch_ecmwf": "Download ECMWF ensemble rainfall",
    "run_forecast": "Run the Week-2 forecast",
    "verify_due": "Verify finished forecasts against CHIRPS",
    "verify_forecast": "Verify one forecast against CHIRPS",
    "update_chirps": "Update the rainfall monitoring (CHIRPS and the further estimates)",
    "cycle": "Weekly cycle: download ECMWF, run the forecast, verify against CHIRPS, draft the bulletin",
    "end_to_end": "Connected forecast workflow: acquire, forecast, verify, map and prepare bulletin",
    "past_weeks": "Forecast and verify past weeks (ECMWF archive and CHIRPS)",
    "check_ecmwf": "Check which ECMWF ensemble run is published",
    "observations": "Update the rainfall monitoring and compare forecasts with ARC 2.0, RFE 2.0 and GPM IMERG",
    "refresh_archive": "Forecast the last weeks (Sunday runs) with the model in use, then verify them",
    "restart_archive": "Start the archive again: set aside every forecast, then forecast and "
    "verify the last weeks (Sunday runs)",
}
#: Weeks tried beyond those asked for, when CHIRPS does not cover the newest ones yet.
SPARE_WEEKS = 3


class OperationService:
    def __init__(self, platform):
        self.platform = platform
        self.repo = platform.repo

    def list(self, limit: int = 50) -> list[dict[str, Any]]:
        records = sorted(self.repo.list(KIND), key=lambda r: r["created_at"], reverse=True)
        stops = {r["operation_id"] for r in self.repo.list(STOP_KIND)}
        return [self._with_stop(r, stops) for r in records[:limit]]

    def get(self, operation_id: str) -> dict[str, Any]:
        return self.repo.get(KIND, operation_id)

    def read(self, operation_id: str) -> dict[str, Any]:
        """The task as shown to people: a running task says when a stop was asked for."""
        return self._with_stop(
            self.get(operation_id), {operation_id} if self._stop_asked(operation_id) else set()
        )

    @staticmethod
    def _with_stop(record: dict[str, Any], stops: set[str]) -> dict[str, Any]:
        if record["id"] in stops and record["status"] not in TERMINAL:
            return {**record, "stop_requested": True}
        return record

    def _stop_asked(self, operation_id: str) -> bool:
        try:
            self.repo.get(STOP_KIND, f"stop-{operation_id}")
        except KeyError:
            return False
        return True

    def stop(self, operation_id: str, actor: str) -> dict[str, Any]:
        """Stop a queued task now, or a running one at its next step (a download under way
        finishes first). Work already done is kept; nothing is half-written."""
        record = self.get(operation_id)
        waiting = record["status"] == "queued" or (
            record["status"] == "failed" and record.get("retry_at")
        )
        if not waiting and record["status"] != "running":
            raise ValueError("Only a queued or running task can be stopped")
        self.repo.save(
            STOP_KIND,
            {"operation_id": operation_id, "requested_at": now(), "requested_by": actor},
            f"stop-{operation_id}",
        )
        self.repo.audit("operation_stop_requested", actor, operation_id, {})
        if waiting:
            record["messages"].append({"time": now(), "text": f"Stopped by {actor} before it ran"})
            record.update(status="cancelled", finished_at=now(), retry_at=None, retryable=False)
            self.repo.save(KIND, record, operation_id)
            return record
        return self.read(operation_id)

    def recover(self) -> None:
        """Only called while holding the database lease; legacy tasks lack parameters."""
        for record in self.repo.list(KIND):
            if record["status"] in {"queued", "running"} and not record.get("request"):
                record.update(
                    status="interrupted",
                    finished_at=now(),
                    error="The service restarted before the task finished; start it again",
                )
                self.repo.save(KIND, record, record["id"])

    def start(
        self, body: OperationRequest, background: bool = True, identifier: str | None = None
    ) -> dict[str, Any]:
        identifier = identifier or (f"request-{body.request_id}" if body.request_id else None)
        if identifier:
            try:
                held = self.get(identifier)
            except KeyError:
                pass
            else:
                if body.request_id:
                    requested = body.model_dump(mode="json")
                    original = dict(held.get("request") or {})
                    # A latest past-weeks request records today's effective date.
                    if body.action == "past_weeks" and body.initialization is None:
                        original["initialization"] = None
                    if original != requested:
                        raise ValueError("This request identity already belongs to another task")
                return held
        if body.action == "verify_forecast" and not body.forecast_id:
            raise ValueError("Name the forecast to verify")
        if body.model_id:
            try:
                self._forecasts().model_record(body.model_id)  # registered, not retired
            except KeyError:
                raise ValueError(f"No model called {body.model_id} is registered") from None
        if len([r for r in self.repo.list(KIND) if r["status"] in {"queued", "running"}]) >= 10:
            raise RunInProgress("Another operational task is running; wait for it to finish")
        if body.action == "past_weeks" and body.initialization is None:
            # A local clock read is safe on submission; no network lookup is needed.
            body = body.model_copy(update={"initialization": _today()})
        payload: dict[str, Any] = {
            "action": body.action,
            "title": ACTIONS[body.action]
            + (f" with {self._model_name(body.model_id)}" if body.model_id else ""),
            "status": "queued",
            "initialization": body.initialization.isoformat() if body.initialization else None,
            "forecast_id": body.forecast_id,
            "created_at": now(),
            "created_by": body.actor,
            "messages": [],
            "result": None,
            "error": None,
            "request": body.model_dump(mode="json"),
            "selection_mode": "explicit" if body.initialization else "latest",
        }
        if identifier:
            if not self.repo.insert_once(KIND, payload, identifier):
                # A concurrent submission won the unique claim: apply the same
                # request-content check as an ordinary retry before returning it.
                return self.start(body, background=background, identifier=identifier)
            record = self.get(identifier)
        else:
            record = self.repo.save(KIND, payload)
        if background:
            return record
        self.run_pending()
        return self.get(record["id"])

    def _pending(self) -> Sequence[dict[str, Any]]:
        stamp = datetime.now(timezone.utc)
        return [
            r
            for r in self.repo.list(KIND)
            if r.get("request")
            and (
                r["status"] in {"queued", "running"}
                or (
                    r["status"] == "failed"
                    and r.get("retry_at")
                    and datetime.fromisoformat(r["retry_at"]) <= stamp
                )
            )
        ]

    def run_pending(self) -> bool:
        """Execute one persisted request under a renewable cross-process lease.

        Delivery is at least once. Forecast/date identities and immutable verification
        commits let retries reuse completed scientific work; mail is never a queued action.
        """
        # Idle polling must not take a write lock (especially on a local SQLite DB).
        if not self._pending() and not any(
            r["status"] in {"queued", "running"} for r in self.repo.list(KIND)
        ):
            return False
        owner = str(uuid4())
        if not self.repo.lease(owner):
            return False
        stopped = threading.Event()
        lost = threading.Event()

        def heartbeat():
            while not stopped.wait(10):
                try:
                    if not self.repo.lease(owner, renew=True):
                        lost.set()
                        return
                except Exception:
                    lost.set()
                    return

        thread = threading.Thread(target=heartbeat, name="icpac-lease-heartbeat", daemon=False)
        thread.start()
        self._lease_lost = lost
        try:
            self.recover()
            pending = self._pending()
            if not pending:
                return False
            record = min(pending, key=lambda r: r["created_at"])
            self._execute(record["id"], OperationRequest(**record["request"]))
            return True
        finally:
            stopped.set()
            thread.join()
            self.repo.release_lease(owner)

    def worker(self, stopped: threading.Event) -> None:
        last_tick = float("-inf")
        while not stopped.is_set():
            try:
                if time.monotonic() - last_tick >= 60:
                    from backend.app.services.automation import AutomationService

                    last_tick = time.monotonic()
                    try:
                        AutomationService(self.platform).tick()
                    except Exception:
                        import logging

                        logging.getLogger("icpac").exception(
                            "Daily scheduling failed; queued operations will still drain"
                        )
                worked = self.run_pending()
            except Exception:
                import logging

                logging.getLogger("icpac").exception("Operation worker will retry")
                worked = False
            if not worked:
                stopped.wait(2)

    # ------------------------------------------------------------------ execution

    def _log(self, operation_id: str, message: str, **changes: Any) -> None:
        if getattr(self, "_lease_lost", threading.Event()).is_set():
            raise RunInProgress("The worker lost its lease; another worker will resume")
        if changes.get("status") not in TERMINAL and self._stop_asked(operation_id):
            raise OperationCancelled
        record = self.get(operation_id)
        record["messages"].append({"time": now(), "text": message})
        record.update(changes)
        self.repo.save(KIND, record, operation_id)

    def _execute(self, operation_id: str, body: OperationRequest) -> None:
        try:
            self._log(
                operation_id,
                "Started",
                status="running",
                started_at=self.get(operation_id).get("started_at") or now(),
                attempts=self.get(operation_id).get("attempts", 0) + 1,
                retry_at=None,
                retryable=False,
                error=None,
                error_type=None,
                trace=None,
            )
            if not body.initialization and body.action in {
                "fetch_ecmwf",
                "run_forecast",
                "cycle",
                "end_to_end",
                "past_weeks",
            }:
                from climate_engine.inputs.ecmwf_opendata import latest_weekly_initialization

                # Resolve on the worker, not the HTTP request. Persist before any work
                # so a resumed request retries the same scientific date. Without a date,
                # the forecast is the weekly one: from the latest Sunday run.
                initialization = (
                    date.fromisoformat(self.get(operation_id)["created_at"][:10])
                    if body.action == "past_weeks"
                    else self._latest_retrievable(
                        operation_id, body, latest_weekly_initialization(), step=7
                    )
                )
                body = body.model_copy(update={"initialization": initialization})
                self._log(
                    operation_id,
                    "Selected initialization",
                    request=body.model_dump(mode="json"),
                    initialization=initialization.isoformat(),
                )
            result = getattr(self, f"_{body.action}")(operation_id, body)
            self._log(operation_id, "Finished", status="complete", finished_at=now(), result=result)
            self.repo.audit(f"operation_{body.action}", body.actor, operation_id, {})
            self._event("operation.completed", operation_id)
        except OperationCancelled:
            who = self.repo.get(STOP_KIND, f"stop-{operation_id}").get(
                "requested_by", "a forecaster"
            )
            self._log(
                operation_id,
                f"Stopped by {who}. The steps already finished are kept",
                status="cancelled",
                finished_at=now(),
                retry_at=None,
                retryable=False,
            )
            self._event("operation.cancelled", operation_id)
        except Exception as exc:
            if getattr(self, "_lease_lost", threading.Event()).is_set():
                return
            from climate_engine.inputs.ecmwf_opendata import ECMWFDataUnavailable

            retry = (
                isinstance(exc, ECMWFDataUnavailable)
                and self.get(operation_id).get("attempts", 1) < 3
            )
            self._log(
                operation_id,
                f"Failed: {exc}",
                status="failed",
                finished_at=now(),
                error=str(exc) or type(exc).__name__,
                error_type=type(exc).__name__,
                trace=traceback.format_exc(limit=5),
                retry_at=(datetime.now(timezone.utc) + timedelta(minutes=15)).isoformat()
                if retry
                else None,
                retryable=retry,
            )
            self._event("operation.failed", operation_id)

    def _event(self, kind: str, operation_id: str) -> None:
        """Tell the coordinator (n8n) how a task ended; never raises."""
        try:
            record = self.get(operation_id)
            result = record.get("result") if isinstance(record.get("result"), dict) else {}
            site = events.site()
            forecast = (result or {}).get("forecast_id")
            events.emit(
                kind,
                {
                    "operation_id": operation_id,
                    "action": record.get("action") or (record.get("request") or {}).get("action"),
                    "status": record.get("status"),
                    "initialization": record.get("initialization"),
                    "created_by": record.get("created_by"),
                    "started_at": record.get("started_at"),
                    "finished_at": record.get("finished_at"),
                    "error": record.get("error"),
                    "retry_at": record.get("retry_at"),
                    "forecast_id": forecast,
                    "bulletin_id": (result or {}).get("bulletin_id"),
                    "link": f"{site}/data/runs?operation={operation_id}" if site else None,
                    "forecast_link": f"{site}/forecasts?id={forecast}"
                    if site and forecast
                    else None,
                },
            )
        except Exception:  # a coordinator never stops the service
            logging.getLogger("icpac.events").exception("Operation event not sent")

    def _forecasts(self) -> ForecastService:
        return ForecastService(self.platform)

    def _issued(
        self, initialization: date, model_id: str | None = None
    ) -> Sequence[dict[str, Any]]:
        """Forecasts already issued from this run by the model in use (or the model named):
        a retry or a second cycle reuses them; a newly activated model issues its own, and
        so does a run held for a real-time input confirmation that a reviewer has since
        recorded."""
        try:
            model = (
                self.platform.repo.get("model", model_id)
                if model_id
                else ModelRegistry(self.platform).current()["model"]
            )
        except KeyError:
            model = {}
        model_id = model.get("model_id")
        reviewed = set(model.get("realtime_reviews") or {})
        return [
            r
            for r in self._forecasts().runs()
            if r["initialization"][:10] == initialization.isoformat()
            and (model_id is None or r.get("model_id") == model_id)
            and not (
                r.get("realtime_gate_required")
                and not r.get("realtime_reviewed")
                and r.get("input_source") in reviewed
            )
        ]

    def _latest_retrievable(
        self, operation_id: str, body: OperationRequest, newest: date, step: int = 1
    ) -> date:
        """Pin an implicit date only after its complete rainfall has been acquired.

        Explicit dates never enter this path. A provider can lose availability between
        selection and transfer; a newer missing run must not prevent a usable older run
        (``step`` days earlier: a week, so the weekly forecast stays on Sundays).
        """
        from climate_engine.inputs.ecmwf_opendata import ECMWFDataUnavailable, is_published, mirrors

        for offset in range(6):
            candidate = newest - timedelta(days=offset * step)
            if offset and not any(is_published(candidate, mirror) for mirror in mirrors()):
                continue
            try:
                self._forecasts().fetch_ecmwf(candidate, body.actor)
                return candidate
            except ECMWFDataUnavailable:
                self._log(
                    operation_id,
                    f"The run of {_day(candidate)} could not be retrieved; checking an earlier published run",
                )
        raise ECMWFDataUnavailable(
            "No complete ECMWF Week-2 ensemble could be retrieved from the recent runs; automatic retry will check again"
        )

    def _check_ecmwf(self, operation_id: str, body: OperationRequest) -> dict[str, Any]:
        """Record the newest published run and whether its upper-air fields are listed."""
        from backend.app.services.readiness import check_availability

        self._log(operation_id, "Reading the ECMWF Open Data indexes")
        record = check_availability(self.platform, body.actor, body.initialization)
        self._log(operation_id, record["summary"])
        return {"availability": record["id"]}

    def _fetch_ecmwf(self, operation_id: str, body: OperationRequest) -> dict[str, Any]:
        from climate_engine.inputs import ecmwf_opendata

        initialization = body.initialization or ecmwf_opendata.latest_weekly_initialization()
        self._log(operation_id, f"Downloading the ECMWF ensemble of {_day(initialization)}, 00 UTC")
        record = self._forecasts().fetch_ecmwf(initialization, body.actor)
        self._log(
            operation_id,
            f"{record['members']} ensemble members downloaded "
            f"({record['grib_bytes'] / 1e6:.1f} MB)",
        )
        return {"input": record["id"], "initialization": record["initialization"]}

    def _run_forecast(self, operation_id: str, body: OperationRequest) -> dict[str, Any]:
        from climate_engine.inputs import ecmwf_opendata

        initialization: date = body.initialization or ecmwf_opendata.latest_weekly_initialization()
        existing = self._issued(initialization, body.model_id)
        if existing:
            return {"forecast_id": existing[0]["forecast_id"], "method": existing[0]["method"]}
        self._log(
            operation_id,
            f"Running the forecast from the run of {_day(initialization)}"
            + (f" with {self._model_name(body.model_id)}" if body.model_id else ""),
        )
        run = self._forecasts().run(
            ForecastRunRequest(
                initialization=initialization,
                source="ecmwf_opendata",
                actor=body.actor,
                model_id=body.model_id,
            ),
            upper_air=True,
            progress=lambda text: self._log(operation_id, text),
        )
        self._log(
            operation_id,
            f"Forecast for {_day(run['valid_start'])} to "
            f"{_day(date.fromisoformat(run['valid_end'][:10]) - timedelta(days=1))} published",
        )
        return {"forecast_id": run["forecast_id"], "method": run["method"]}

    def _verify_due(
        self, operation_id: str, body: OperationRequest, compare: bool = True
    ) -> dict[str, Any]:
        self._log(operation_id, "Checking forecasts whose Week-2 window has ended")
        result = self._forecasts().verify_due(
            body.actor, progress=lambda text: self._log(operation_id, text), compare=compare
        )
        self._log(
            operation_id,
            f"{len(result['verified'])} verified, {len(result['waiting'])} waiting for CHIRPS, "
            f"{len(result['failed'])} failed",
        )
        # Why the weeks that have ended are not verified yet (each once).
        reasons = [
            entry.split(": ", 1)[1]
            for entry in result["waiting"] + result["failed"]
            if ": " in entry
        ]
        for reason in list(dict.fromkeys(reasons))[:3]:
            self._log(operation_id, f"Not verified yet: {_plain(Exception(reason))}")
        return result

    def _end_to_end(self, operation_id: str, body: OperationRequest) -> dict[str, Any]:
        """Prepare products for review; never promote, approve or publish. The only email
        is the one telling the forecasters that a new draft is ready to check."""
        from backend.app.services.bulletins import WEEKLY, BulletinService

        result = self._cycle(operation_id, body)
        forecast_id = result["forecast_id"]
        forecasts = self._forecasts()
        self._log(operation_id, "Checking forecast package, maps and country summaries")
        detail = forecasts.get(forecast_id)
        countries = forecasts.countries(forecast_id)
        result["countries"] = len(countries)
        result["layers"] = detail["layers"]
        result["products"] = detail["products"]
        from backend.app.services.external_feeds import ExternalFeeds

        feeds = ExternalFeeds(self.platform)
        result["external_inputs"] = []
        for profile in feeds.status():
            if not profile["enabled"] or not profile["run_in_cycle"]:
                continue
            self._log(
                operation_id, f"Acquiring the approved {profile['id'].upper()} source profile"
            )
            try:
                record = feeds.acquire(
                    profile["id"], date.fromisoformat(result["initialization"]), body.actor
                )
                result["external_inputs"].append(
                    {"source": profile["id"], "status": "complete", "id": record["id"]}
                )
            except Exception as exc:
                result["external_inputs"].append(
                    {"source": profile["id"], "status": "failed", "error_type": type(exc).__name__}
                )
                self._log(
                    operation_id,
                    f"The {profile['id'].upper()} integration did not finish; the baseline forecast remains available",
                )
        from backend.app.services.supplemental import SupplementalService

        self._log(
            operation_id, "Checking approved climatology, extreme-rainfall and temperature inputs"
        )
        supplemental_service = SupplementalService(self.platform)
        result["supplemental"] = supplemental_service.build(forecast_id, body.actor)
        extra_record_id = (supplemental_service.appendix(forecast_id) or {}).get("record_id")
        # The bulletin follows the calendar, as the cycle decided: a forecast for a week
        # that has not begun gets its draft on that week's Sunday, not now.
        draft_for = result.pop("draft_forecast_id", None)
        if draft_for:
            self._log(
                operation_id, "Preparing a frozen weekly bulletin draft for forecaster review"
            )
            existing = next(
                (
                    b
                    for b in reversed(self.repo.list("bulletin"))
                    if b.get("kind") == WEEKLY
                    and b.get("forecast_id") == draft_for
                    and b["status"] != "rejected"
                    and (b.get("facts", {}).get("supplemental") or {}).get("record_id")
                    == extra_record_id
                ),
                None,
            )
            bulletin = existing or BulletinService(self.platform).generate(
                forecast_id=draft_for, actor=body.actor
            )
            result["bulletin_id"] = bulletin["id"]
            result["bulletin_status"] = bulletin["status"]
        result["review_required"] = True
        result["workflow_scope"] = (
            "Available forecast products and a frozen bulletin prepared for review; blocked scientific products are not approximated."
        )
        self._log(
            operation_id,
            "Products are ready for review; unavailable scientific layers remain labelled pending",
        )
        return result

    def _verify_forecast(self, operation_id: str, body: OperationRequest) -> dict[str, Any]:
        forecast_id = str(body.forecast_id)
        if self._forecasts().get(forecast_id).get("verification_status") == "available":
            return {"forecast_id": forecast_id, "status": "already_verified"}
        self._log(operation_id, "Downloading CHIRPS for the forecast's week")
        result = self._forecasts().verify_with_chirps(forecast_id, body.actor)
        self._compare_references(operation_id, [forecast_id], body.actor)
        return {"forecast_id": forecast_id, "season": result["season"]}

    def _update_chirps(self, operation_id: str, body: OperationRequest) -> dict[str, Any]:
        """The newest dekad of every monitoring source. CHIRPS is the reference: its failure
        fails the operation, after the other sources have had their turn."""
        from backend.app.services.monitoring import NAMES, MonitoringService

        result: dict[str, Any] = {}
        failed: Exception | None = None
        for source, name in NAMES.items():
            self._log(operation_id, f"Looking for the newest {name} dekad")
            try:
                found = MonitoringService(self.platform, source).check(body.actor)
            except Exception as exc:  # one source never holds up the others
                self._log(operation_id, f"{name} could not be updated: {exc}")
                if source == "chirps":
                    failed = exc
                result[source] = {"error": str(exc)}
                continue
            self._log(
                operation_id,
                f"Downloaded the newest {name} dekad"
                if found["new"]
                else f"The newest {name} dekad is already held",
            )
            if source == "chirps":
                result.update(found)
            else:
                result[source] = found
        if failed is not None:
            raise failed
        return result

    def _past_weeks(self, operation_id: str, body: OperationRequest) -> dict[str, Any]:
        """Forecast past weeks from the ECMWF runs of that time (the AWS archive of ECMWF
        Open Data keeps them), then verify each against CHIRPS, so verification scores and
        maps exist without waiting weeks for new forecasts to end.

        The weeks are those of the weekly forecast (Sunday runs), going back a week at a time
        from the newest week CHIRPS can cover; a Sunday's forecast already issued by the model
        in use is that week's forecast and is reused.
        These are real forecasts, made with the model in use (with its upper-air inputs, so
        the MBC + AI/ML layer is included) and the inputs a forecaster had then; they never
        become the latest forecast.
        """
        from climate_engine.inputs import chirps
        from climate_engine.inputs.ecmwf_opendata import weekly_run
        from climate_engine.operational.settings import settings, valid_window

        forecasts = self._forecasts()
        cfg = settings()
        today = _today()
        model_id = body.model_id or self._model_id()
        held: dict[str, dict[str, Any]] = {}
        for issued in forecasts.runs():  # newest first: the newest forecast of each run
            if model_id is None or issued.get("model_id") == model_id:
                held.setdefault(issued["initialization"][:10], issued)
        weeks: list[date] = []
        initialization = weekly_run(body.initialization or today)
        while len(weeks) < body.weeks + SPARE_WEEKS:
            if chirps.window_complete(valid_window(cfg, initialization)[0].date(), today):
                weeks.append(initialization)
            initialization -= timedelta(days=7)
        verified: list[str] = []
        waiting: list[str] = []
        failed: list[str] = []
        server = chirps.Server()  # one set of directory listings for the whole task
        for initialization in weeks:
            if len(verified) >= body.weeks:
                break
            start = valid_window(cfg, initialization)[0].date()
            week = f"the week of {_day(start)}"
            # The Sunday's forecast already issued is the week's forecast.
            record = held.get(initialization.isoformat())
            if record is None:
                self._log(
                    operation_id,
                    f"Forecasting {week} from the ECMWF run of {_day(initialization)}",
                )
                try:
                    record = forecasts.run(
                        ForecastRunRequest(
                            initialization=initialization,
                            source="ecmwf_opendata",
                            actor=body.actor,
                            model_id=body.model_id,
                        ),
                        upper_air=True,
                        progress=lambda text: self._log(operation_id, text),
                    )
                except Exception as exc:  # e.g. a run missing from the archive
                    self._log(
                        operation_id,
                        f"{week[0].upper()}{week[1:]} could not be forecast: {_plain(exc)}",
                    )
                    failed.append(f"{initialization.isoformat()}: {_plain(exc)}")
                    continue
            if record.get("verification_status") == "available":
                self._log(operation_id, f"The forecast for {week} is already verified")
                verified.append(record["forecast_id"])
                continue
            try:
                forecasts.verify_with_chirps(record["forecast_id"], body.actor, server)
            except (chirps.CHIRPSUnavailable, Unavailable):
                self._log(operation_id, f"CHIRPS does not cover {week} yet")
                waiting.append(record["forecast_id"])
            except Exception as exc:
                self._log(
                    operation_id,
                    f"The forecast for {week} could not be verified: {_plain(exc)}",
                )
                failed.append(f"{record['forecast_id']}: {_plain(exc)}")
            else:
                self._log(operation_id, f"The forecast for {week} is verified against CHIRPS")
                verified.append(record["forecast_id"])
        self._log(
            operation_id,
            f"{len(verified)} past weeks verified, {len(waiting)} waiting for CHIRPS, "
            f"{len(failed)} failed",
        )
        compared = self._compare_references(operation_id, verified, body.actor)
        return {"verified": verified, "waiting": waiting, "failed": failed, "compared": compared}

    def _model_name(self, model_id: str | None) -> str:
        try:
            return str(self.platform.repo.get("model", model_id)["model_name"])
        except (KeyError, TypeError):
            return str(model_id)

    def _model_id(self) -> str | None:
        try:
            return ModelRegistry(self.platform).current()["model"].get("model_id")
        except KeyError:
            return None

    def _refresh_archive(self, operation_id: str, body: OperationRequest) -> dict[str, Any]:
        """Give each of the last ``weeks`` weeks its weekly forecast: the Sunday runs, newest
        first, that the model in use has not forecast yet are forecast, each verified and
        compared with ARC 2.0, RFE 2.0 and GPM IMERG as soon as CHIRPS covers its week; then
        any other finished week is verified. Forecasts of other runs stay in the archive."""
        from climate_engine.inputs import chirps
        from climate_engine.inputs.ecmwf_opendata import weekly_run

        forecasts = self._forecasts()
        model_id = body.model_id or self._model_id()
        if model_id is None:
            raise ValueError("No model is in use, so there is nothing to forecast with")
        named = self._model_name(model_id) if body.model_id else "the model in use"
        runs = forecasts.runs()
        done = {r["initialization"][:10] for r in runs if r.get("model_id") == model_id}
        # Today's Sunday run is left to the scheduled run at the end of the day.
        newest = weekly_run(_today() - timedelta(days=1))
        days = [(newest - timedelta(weeks=n)).isoformat() for n in range(body.weeks)]
        todo = [day for day in days if day not in done]
        self._log(
            operation_id,
            f"{len(days) - len(todo)} of the last {len(days)} Sunday runs already have a "
            f"forecast from {named}; forecasting {len(todo)}",
        )
        issued: list[str] = []
        failed: list[str] = []
        server = chirps.Server()  # one set of directory listings for the whole task
        for position, day in enumerate(todo, start=1):
            self._log(
                operation_id,
                f"Forecasting the ECMWF run of {_day(day)} with {named} "
                f"({position} of {len(todo)})",
            )
            try:
                record = forecasts.run(
                    ForecastRunRequest(
                        initialization=date.fromisoformat(day),
                        source="ecmwf_opendata",
                        actor=body.actor,
                        model_id=body.model_id,
                    ),
                    upper_air=True,
                    progress=lambda text: self._log(operation_id, text),
                )
            except Exception as exc:  # a run missing from the archive, a failed check
                self._log(
                    operation_id, f"The run of {_day(day)} could not be forecast: {_plain(exc)}"
                )
                failed.append(f"{day}: {_plain(exc)}")
                continue
            issued.append(record["forecast_id"])
            self._verify_week(operation_id, record, body.actor, server)
        verification = self._verify_due(operation_id, body, compare=True)
        return {"issued": issued, "failed": failed, "verification": verification}

    def _verify_week(
        self, operation_id: str, record: dict[str, Any], actor: str, server: Any
    ) -> None:
        """Verify a new forecast at once when CHIRPS covers its week, and compare it with
        ARC 2.0, RFE 2.0 and GPM IMERG, so the archive fills verified week by week. One
        that cannot be verified yet is tried again by the verification at the end."""
        from climate_engine.inputs import chirps

        start = date.fromisoformat(str(record["valid_start"])[:10])
        if not chirps.window_complete(start, _today()):
            return
        week = f"the week of {_day(start)}"
        try:
            self._forecasts().verify_with_chirps(record["forecast_id"], actor, server)
        except Exception as exc:
            self._log(operation_id, f"The forecast for {week} is not verified yet: {_plain(exc)}")
            return
        self._log(operation_id, f"The forecast for {week} is verified against CHIRPS")
        self._compare_references(operation_id, [record["forecast_id"]], actor)

    def _restart_archive(self, operation_id: str, body: OperationRequest) -> dict[str, Any]:
        """Start the archive again: every forecast is set aside (kept for the bulletins that
        cite it, but no longer listed or scored), the last ``weeks`` Sunday runs are
        forecast with the model in use and verified week by week, and the latest forecast
        gets its bulletin draft."""
        if (body.model_id or self._model_id()) is None:
            raise ValueError("No model is in use, so there is nothing to forecast with")
        forecasts = self._forecasts()
        # Once per task: a task resumed after a restart keeps the forecasts it has made.
        count = self.get(operation_id).get("set_aside")
        if count is None:
            count = forecasts.set_aside(body.actor)
            self._log(
                operation_id,
                f"{count} forecasts taken out of the archive; forecasting the last "
                f"{body.weeks} weeks again",
                set_aside=count,
            )
        result: dict[str, Any] = {"set_aside": count, **self._refresh_archive(operation_id, body)}
        try:
            latest = forecasts.latest_id()
        except KeyError:
            return result
        week = self._week_to_draft(operation_id, latest)
        return {**result, **self._prepare_draft(operation_id, body, week)} if week else result

    def _week_to_draft(self, operation_id: str, forecast_id: str) -> str | None:
        """The bulletin follows the calendar: it is drafted for the week we are in. A
        forecast for a week that has not begun waits for that week's Sunday (the cycle that
        day drafts it); a forecast for a week already begun or past is drafted as asked."""
        from backend.app.services.forecasts import _begun, _moment

        forecasts = self._forecasts()
        now = datetime.now(timezone.utc)
        try:
            listed = forecasts.listing()
            record = forecasts.repo.get("forecast_run", forecast_id)
        except Exception:  # the week cannot be read: draft the forecast as asked
            return forecast_id
        current = next(
            (
                r
                for r in listed
                if r.get("of_record")
                and _begun(r, now)
                and now < _moment(r["valid_end"])
                and r.get("weekly")
            ),
            None,
        )
        if current:
            return str(current["forecast_id"])
        if _begun(record, now):
            return forecast_id
        self._log(
            operation_id,
            "No bulletin draft yet: this forecast's week begins on "
            f"{_moment(record['valid_start']):%d %B %Y}, and its bulletin is drafted then",
        )
        return None

    def _compare_last_weeks(self, operation_id: str, forecast_id: str, actor: str) -> None:
        """Score the two newest weeks that ended before this forecast's week against the
        further references, when they are not yet (each comparison is made once)."""
        forecasts = self._forecasts()
        try:
            start = str(forecasts.get(forecast_id).get("valid_start", ""))
        except (KeyError, ValueError):
            return
        ended = sorted(
            (
                r
                for r in forecasts.runs()
                if r["forecast_id"] != forecast_id and str(r.get("valid_end", "")) <= start
            ),
            key=lambda r: str(r["valid_end"]),
            reverse=True,
        )[:2]
        due = [
            r["forecast_id"]
            for r in ended
            if not any(
                held.get("status") == "available" for held in forecasts.references(r["forecast_id"])
            )
        ]
        if due:
            self._log(operation_id, "Scoring last week's forecast against the observations")
            self._compare_references(operation_id, due, actor)

    def _compare_references(
        self, operation_id: str, forecast_ids: Sequence[str], actor: str
    ) -> int:
        """Score verified forecasts against ARC 2.0, RFE 2.0 and GPM IMERG as well; these
        comparisons never hold up the CHIRPS verification."""
        forecasts = self._forecasts()
        compared = 0
        for forecast_id in forecast_ids:
            try:
                compared += sum(
                    c["status"] == "available"
                    for c in forecasts.compare_references(forecast_id, actor)
                )
            except Exception as exc:
                self._log(operation_id, f"A further comparison failed: {_plain(exc)}")
        if forecast_ids:
            self._log(
                operation_id,
                f"{compared} comparisons with ARC 2.0, RFE 2.0 and GPM IMERG held "
                f"for {len(forecast_ids)} verified forecasts",
            )
        return compared

    def _cycle(self, operation_id: str, body: OperationRequest) -> dict[str, Any]:
        from climate_engine.inputs import ecmwf_opendata

        initialization = body.initialization or ecmwf_opendata.latest_weekly_initialization()
        existing = self._issued(initialization, body.model_id)
        result: dict[str, Any] = {"initialization": initialization.isoformat()}
        if existing:
            self._log(
                operation_id,
                f"The forecast from the run of {_day(initialization)} was already issued",
            )
            result["forecast_id"] = existing[0]["forecast_id"]
        else:
            result.update(
                self._run_forecast(
                    operation_id, body.model_copy(update={"initialization": initialization})
                )
            )
        result["verification"] = self._verify_due(operation_id, body, compare=False)
        if body.model_id and body.model_id != self._model_id():
            # The bulletin follows the model in use; this forecast is for comparison.
            self._log(
                operation_id,
                f"No bulletin draft: {self._model_name(body.model_id)} is not the model in "
                "use, so its forecast is kept for comparison",
            )
        else:
            week = self._week_to_draft(operation_id, result["forecast_id"])
            # The week the bulletin is for (None: not yet), for the connected workflow.
            result["draft_forecast_id"] = week
            if week:
                result.update(self._prepare_draft(operation_id, body, week))
        # The monitoring and the further comparisons download many files from slower
        # servers; they run as their own task, so the forecast and its bulletin draft are
        # not held up by them.
        try:
            follow_up = self.start(
                OperationRequest(action="observations", actor=body.actor),
                identifier=str(uuid5(NAMESPACE_URL, f"icpac/observations/{operation_id}")),
            )
        except RunInProgress:
            self._log(operation_id, "The rainfall monitoring is left for the next cycle")
        else:
            result["follow_up"] = follow_up["id"]
            self._log(
                operation_id,
                "The rainfall monitoring and the comparisons with ARC 2.0, RFE 2.0 and "
                "GPM IMERG follow as a separate task",
            )
        return result

    def _prepare_draft(
        self, operation_id: str, body: OperationRequest, forecast_id: str
    ) -> dict[str, Any]:
        """The forecast's weekly bulletin draft (its open draft if one exists), and an email
        telling the forecasters a new draft is ready to check. Never approved or published
        here; a draft that cannot be made does not undo the forecast."""
        from backend.app.services import bulletin_mail
        from backend.app.services.bulletins import BulletinService

        # "How Last Week's Forecast Did" needs the last ended weeks scored before the draft
        # freezes them: ARC 2.0, RFE 2.0 and GPM IMERG while CHIRPS is not read yet. It
        # never holds up the draft.
        try:
            self._compare_last_weeks(operation_id, forecast_id, body.actor)
        except Exception as exc:
            self._log(operation_id, f"Last week could not be scored first: {_plain(exc)}")
        self._log(operation_id, "Drafting the weekly bulletin for the forecasters to check")
        try:
            draft = BulletinService(self.platform).generate(
                forecast_id=forecast_id, actor=body.actor
            )
            if (
                draft.get("reused")
                and draft["status"] == "draft"
                and not (draft.get("facts") or {}).get("previous_week")
                and self._forecasts().previous_verification(forecast_id)
            ):
                # The open draft was made before last week was scored: a new version adds
                # how last week's forecast did, with its maps.
                draft = BulletinService(self.platform).generate(
                    forecast_id=forecast_id, parent_id=draft["id"], actor=body.actor
                )
                self._log(
                    operation_id,
                    "A new version of the draft adds how last week's forecast did",
                )
        except Exception as exc:  # the forecast stands; the draft can be made on its page
            self._log(operation_id, f"The bulletin draft could not be prepared: {_plain(exc)}")
            return {}
        if draft.get("reused"):
            self._log(operation_id, "The forecast's open bulletin draft is kept")
        else:
            try:
                writing = BulletinService(self.platform).start_ai_writing(draft, body.actor)
            except Exception as exc:  # the computed draft stands
                writing = None
                self._log(operation_id, f"The AI service could not write the draft: {_plain(exc)}")
            if writing:
                self._log(
                    operation_id,
                    "The AI service is writing the draft's wording from the forecast; it is "
                    "saved as a new version when every figure checks",
                )
            try:
                sent = bulletin_mail.notify(self.platform, draft)
            except Exception as exc:
                sent = {"sent": [], "skipped": f"the email could not be sent ({_plain(exc)})"}
            self._log(
                operation_id,
                f"Emailed {', '.join(sent['sent'])} that the draft is ready to check"
                if sent.get("sent")
                else f"The draft is ready; no email was sent: {sent.get('skipped') or 'no address'}",
            )
        return {"bulletin_id": draft["id"], "bulletin_status": draft["status"]}

    def _observations(self, operation_id: str, body: OperationRequest) -> dict[str, Any]:
        """The rainfall monitoring, then the further comparisons of verified forecasts.
        A CHIRPS monitoring failure fails the task after the comparisons have had their
        turn."""
        result: dict[str, Any] = {}
        failed: Exception | None = None
        try:
            result["monitoring"] = self._update_chirps(operation_id, body)
        except Exception as exc:
            failed = exc
        result["compared"] = self._forecasts().compare_due(
            body.actor, progress=lambda text: self._log(operation_id, text)
        )
        self._log(operation_id, f"{result['compared']} comparisons held")
        if failed is not None:
            raise failed
        return result
