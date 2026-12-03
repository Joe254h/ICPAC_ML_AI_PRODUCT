"""Scheduling and recovery contracts; no live acquisition or external messages."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from threading import Event
from types import SimpleNamespace

import pytest

from backend.app.db import Repository
from backend.app.schemas import OperationRequest
from backend.app.services.automation import AutomationService, scheduler_settings
from backend.app.services.operations import OperationService
from climate_engine.inputs.ecmwf_opendata import ECMWFDataUnavailable


@pytest.fixture
def platform(tmp_path, monkeypatch):
    monkeypatch.setenv("OPERATION_WORKER_ENABLED", "false")
    repo = Repository(f"sqlite:///{tmp_path / 'automation.db'}")
    yield SimpleNamespace(repo=repo)
    repo.engine.dispose()


def test_weekly_outbox_is_explicit_bounded_and_survives_restarts(platform, monkeypatch):
    """The weekly forecast is made at the end of each Sunday (00:00 EAT on Monday) from that
    Sunday's run, once a week, also across restarts."""
    eat = timezone(timedelta(hours=3))
    stamp = datetime(2026, 10, 19, 0, 30, tzinfo=eat)  # just after Sunday 18 October ended
    service = AutomationService(platform)
    assert service.tick(stamp) is None
    monkeypatch.setenv("AUTOMATION_SCHEDULER_ENABLED", "true")
    assert scheduler_settings()["when"] == "Every Sunday at midnight (00:00 EAT on Monday)"
    first = service.tick(stamp)
    assert first is not None
    assert first["action"] == "end_to_end" and first["initialization"] == "2026-10-18"
    second_platform = SimpleNamespace(repo=Repository(platform.repo.url))
    try:
        # Later in the week, and on Sunday evening, it is still that Sunday's forecast.
        for later in (stamp + timedelta(days=3), datetime(2026, 10, 25, 23, 59, tzinfo=eat)):
            again = AutomationService(second_platform).tick(later)
            assert again is not None and again["id"] == first["id"]

        def actions():
            return sorted(r["action"] for r in platform.repo.list("operation"))

        # Each week's run is followed by filling the last twelve weeks, once a week; the
        # weeks that have ended are verified once in every three hours (EAT): the three
        # ticks above fell in three such periods.
        assert actions() == ["end_to_end", "refresh_archive"] + ["verify_due"] * 3
        fill = next(r for r in platform.repo.list("operation") if r["action"] == "refresh_archive")
        assert fill["request"]["weeks"] == 12
        service.tick(datetime(2026, 10, 25, 13, 0, tzinfo=eat))
        service.tick(datetime(2026, 10, 25, 14, 59, tzinfo=eat))  # the same three hours
        assert actions() == ["end_to_end", "refresh_archive"] + ["verify_due"] * 4
        next_week = service.tick(datetime(2026, 10, 26, 0, 0, tzinfo=eat))
        assert next_week is not None and next_week["initialization"] == "2026-10-25"
        assert next_week["id"] != first["id"]
        assert actions() == ["end_to_end"] * 2 + ["refresh_archive"] * 2 + ["verify_due"] * 5
    finally:
        second_platform.repo.engine.dispose()
    with pytest.raises(ValueError, match="timezone"):
        service.tick(stamp.replace(tzinfo=None))


def test_concurrent_enqueue_never_overwrites_the_first_request(platform):
    def enqueue(index):
        service = OperationService(platform)
        return service.start(
            OperationRequest(action="end_to_end", actor=f"Operator {index}"),
            identifier="same-outbox-id",
        )

    with ThreadPoolExecutor(max_workers=4) as pool:
        records = list(pool.map(enqueue, range(4)))
    assert {r["id"] for r in records} == {"same-outbox-id"}
    assert len(platform.repo.list("operation")) == 1
    assert len({r["created_by"] for r in records}) == 1


def test_unpublished_data_has_three_bounded_attempts_and_preserves_explicit_date(
    platform, monkeypatch
):
    dates = []

    def missing(self, identifier, body):
        dates.append(body.initialization)
        raise ECMWFDataUnavailable("Not yet published")

    monkeypatch.setattr(OperationService, "_fetch_ecmwf", missing)
    service = OperationService(platform)
    record = service.start(
        OperationRequest(action="fetch_ecmwf", initialization=date(2026, 10, 17), actor="Operator")
    )
    for attempt in range(1, 4):
        assert service.run_pending()
        current = service.get(record["id"])
        assert current["attempts"] == attempt
        assert current["status"] == "failed"
        assert bool(current["retry_at"]) == (attempt < 3)
        assert not service.run_pending()  # Never retry early.
        if attempt < 3:
            current["retry_at"] = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
            platform.repo.save("operation", current, current["id"])
    assert dates == [date(2026, 10, 17)] * 3


def test_scientific_errors_are_not_retried(platform, monkeypatch):
    def invalid(self, identifier, body):
        raise ValueError("Training settings differ")

    monkeypatch.setattr(OperationService, "_fetch_ecmwf", invalid)
    service = OperationService(platform)
    record = service.start(
        OperationRequest(action="fetch_ecmwf", initialization=date(2026, 10, 17), actor="Operator"),
        background=False,
    )
    assert record["retry_at"] is None and not record["retryable"]
    assert not service.run_pending()


def test_implicit_selection_falls_back_before_pinning_but_explicit_dates_do_not(
    platform, monkeypatch
):
    from backend.app.services.forecasts import ForecastService
    from climate_engine.inputs import ecmwf_opendata

    fetched = []

    def fetch(self, initialization, actor):
        fetched.append(initialization)
        if initialization == date(2026, 10, 18):
            raise ECMWFDataUnavailable("503 Slow Down")
        return {}

    monkeypatch.setattr(ecmwf_opendata, "latest_weekly_initialization", lambda: date(2026, 10, 18))
    monkeypatch.setattr(ecmwf_opendata, "is_published", lambda *args: True)
    monkeypatch.setattr(ForecastService, "fetch_ecmwf", fetch)
    monkeypatch.setattr(
        OperationService,
        "_run_forecast",
        lambda self, identifier, body: {"initialization": body.initialization.isoformat()},
    )
    service = OperationService(platform)
    record = service.start(
        OperationRequest(action="run_forecast", actor="Operator"), background=False
    )
    # The weekly forecast steps back a week, to the Sunday before, not a day.
    assert record["status"] == "complete"
    assert record["request"]["initialization"] == "2026-10-11"
    assert fetched == [date(2026, 10, 18), date(2026, 10, 11)]
    fetched.clear()
    record = service.start(
        OperationRequest(
            action="run_forecast", initialization=date(2026, 10, 18), actor="Operator"
        ),
        background=False,
    )
    assert record["request"]["initialization"] == "2026-10-18"
    assert fetched == []


def test_retry_alert_is_waiting_and_recovered_failures_stay_only_in_history(platform):
    platform.repo.save(
        "operation",
        {
            "action": "fetch_ecmwf",
            "status": "failed",
            "title": "Acquisition",
            "created_at": "2026-10-18T09:00:00Z",
            "retry_at": "2026-10-18T09:15:00Z",
        },
    )
    alerts = AutomationService(platform).status()["alerts"]
    retry = next(a for a in alerts if a["code"] == "operation_retry")
    assert retry["severity"] == "warning"
    platform.repo.save(
        "operation",
        {
            "action": "end_to_end",
            "status": "complete",
            "title": "Connected cycle",
            "created_at": "2026-10-18T10:00:00Z",
        },
    )
    assert not any(
        a["code"].startswith("operation_") for a in AutomationService(platform).status()["alerts"]
    )
    assert len(platform.repo.list("operation")) == 2


def test_scheduler_failure_never_starves_the_existing_queue(platform, monkeypatch):
    stopped = Event()
    drained = []

    def failed_tick(self):
        raise RuntimeError("The queue is full")

    def drain(self):
        drained.append(True)
        stopped.set()
        return True

    monkeypatch.setattr(AutomationService, "tick", failed_tick)
    monkeypatch.setattr(OperationService, "run_pending", drain)
    OperationService(platform).worker(stopped)
    assert drained == [True]


def test_catalogue_is_read_only_and_never_claims_missing_hybrid_is_available(platform, monkeypatch):
    from backend.app.services import automation

    monkeypatch.setattr(
        automation,
        "hybrid_status",
        lambda model=None: {"status": "in_progress", "reason": "Frozen upper-air steps missing"},
    )
    status = AutomationService(platform).status()
    assert [item["id"] for item in status["capabilities"]] == list(range(1, 21))
    assert status["capabilities"][8]["status"] == "blocked"
    assert status["schedule"]["enabled"] is False
    assert platform.repo.list("operation") == []
    # Nothing is claimed before it has happened: no ensemble, observation or bulletin yet.
    states = {item["name"]: item["status"] for item in status["capabilities"]}
    for name in (
        "ECMWF acquisition",
        "Observational updates",
        "Forecast preprocessing",
        "Extreme rainfall",
        "Weekly Word bulletin",
    ):
        assert states[name] == "ready", name
    # Optional HPC runs do not hold back workflow monitoring; approvals by signed-in
    # staff are accountable, typed names in the public evaluation app are not.
    assert states["Workflow and HPC monitoring"] == "available"
    assert states["Reviewed dissemination"] == "available"
    monkeypatch.setenv("ACCESS_MODE", "public")
    public = {item["name"]: item for item in AutomationService(platform).status()["capabilities"]}
    assert public["Reviewed dissemination"]["status"] == "partial"
    assert "staff sign-in" in public["Reviewed dissemination"]["detail"]


def test_overdue_schedule_stays_due_until_the_weekly_outbox_exists(platform, monkeypatch):
    monkeypatch.setenv("AUTOMATION_SCHEDULER_ENABLED", "true")
    service = AutomationService(platform)
    stamp = datetime.now(timezone.utc)
    due = datetime.fromisoformat(service.status()["schedule"]["next_due"])
    # The latest Sunday's slot (Monday 00:00 EAT) has passed and stays due until queued.
    assert due <= stamp and stamp - due < timedelta(weeks=1)
    assert due.astimezone(timezone(timedelta(hours=3))).strftime("%a %H:%M") == "Mon 00:00"
    service.tick(stamp)
    assert datetime.fromisoformat(service.status()["schedule"]["next_due"]) == due + timedelta(
        weeks=1
    )


def test_connected_workflow_prepares_one_draft_and_never_takes_review_actions(
    platform, monkeypatch
):
    from backend.app.services.bulletins import BulletinService
    from backend.app.services.supplemental import SupplementalService

    fake = SimpleNamespace(
        get=lambda identifier: {
            "layers": ["raw", "mbc"],
            "products": {"hybrid": {"status": "in_progress"}},
        },
        countries=lambda identifier: [{"country": "Kenya"}],
    )
    monkeypatch.setattr(OperationService, "_forecasts", lambda self: fake)
    monkeypatch.setattr(
        OperationService,
        "_cycle",
        lambda self, identifier, body: {
            "forecast_id": "forecast",
            "initialization": "2026-10-17",
            "draft_forecast_id": "forecast",
        },
    )
    monkeypatch.setattr(SupplementalService, "build", lambda *args: {"status": "blocked"})
    monkeypatch.setattr(SupplementalService, "appendix", lambda *args: None)
    generated = []

    def draft(self, forecast_id, actor):
        generated.append(forecast_id)
        return platform.repo.save(
            "bulletin", {"kind": "icpac-weekly", "status": "draft", "forecast_id": forecast_id}
        )

    monkeypatch.setattr(BulletinService, "generate", draft)
    monkeypatch.setattr(
        BulletinService,
        "transition",
        lambda *args: pytest.fail("Automatic review/publication is forbidden"),
    )
    service = OperationService(platform)
    body = OperationRequest(
        action="end_to_end", initialization=date(2026, 10, 17), actor="Operator"
    )
    first = service.start(body, background=False)
    second = service.start(body, background=False)
    assert first["status"] == second["status"] == "complete"
    assert first["result"]["review_required"] is True
    assert first["result"]["bulletin_id"] == second["result"]["bulletin_id"]
    assert generated == ["forecast"]
    # Next week's forecast (its week has not begun): the cycle drafts nothing, and neither
    # does the workflow; the draft is made on that week's Sunday.
    monkeypatch.setattr(
        OperationService,
        "_cycle",
        lambda self, identifier, body: {
            "forecast_id": "next",
            "initialization": "2026-10-24",
            "draft_forecast_id": None,
        },
    )
    later = service.start(
        OperationRequest(action="end_to_end", initialization=date(2026, 10, 24), actor="Operator"),
        background=False,
    )
    assert later["status"] == "complete" and "bulletin_id" not in later["result"]
    assert generated == ["forecast"]


def test_a_task_can_be_stopped_queued_or_at_its_next_step(platform, monkeypatch):
    """A queued task stops at once; a running one at its next step, with the stop recorded
    by name; the steps already finished stand, and it is not retried."""
    service = OperationService(platform)
    queued = service.start(OperationRequest(action="verify_due", actor="Operator"))
    stopped = service.stop(queued["id"], "Joe254h")
    assert stopped["status"] == "cancelled"
    assert stopped["messages"][-1]["text"] == "Stopped by Joe254h before it ran"
    assert not service.run_pending()  # nothing left to run
    with pytest.raises(ValueError, match="queued or running"):
        service.stop(queued["id"], "Joe254h")

    steps: list[str] = []

    def slow_pass(self, operation_id, body, compare=True):
        self._log(operation_id, "Verifying the first week")
        steps.append("first")
        # A forecaster presses Stop while the pass is under way.
        service.stop(operation_id, "Joe254h")
        assert service.read(operation_id)["stop_requested"] is True
        self._log(operation_id, "Verifying the second week")
        steps.append("second")
        return {}

    monkeypatch.setattr(OperationService, "_verify_due", slow_pass)
    running = service.start(OperationRequest(action="verify_due", actor="Operator"))
    assert service.run_pending()
    record = service.read(running["id"])
    assert steps == ["first"]
    assert record["status"] == "cancelled" and not record.get("retry_at")
    assert "stop_requested" not in record
    texts = [m["text"] for m in record["messages"]]
    assert texts[-1] == "Stopped by Joe254h. The steps already finished are kept"
    assert "Verifying the second week" not in texts
    assert not service.run_pending()
    assert len(platform.repo.list("operation")) == 2


def test_the_weekly_cycle_leaves_the_slow_monitoring_to_a_follow_up_task(platform, monkeypatch):
    """The forecast and its verification finish first; the rainfall monitoring and the
    further comparisons, which read slower servers, follow as their own task, queued once
    even when the cycle is retried."""
    service = OperationService(platform)
    calls: list[str] = []
    monkeypatch.setattr(
        OperationService, "_issued", lambda self, day, model_id=None: [{"forecast_id": "f-1"}]
    )

    def verify(self, op, body, compare=True):
        calls.append(f"verify compare={compare}")
        return {}

    def monitoring(self, op, body):
        calls.append("monitoring")
        return {"new": False}

    monkeypatch.setattr(OperationService, "_verify_due", verify)
    monkeypatch.setattr(OperationService, "_update_chirps", monitoring)

    class Forecasts:
        def compare_due(self, actor, progress=None):
            calls.append("compare")
            return 6

    monkeypatch.setattr(OperationService, "_forecasts", lambda self: Forecasts())
    body = OperationRequest(action="cycle", actor="Operator", initialization=date(2026, 10, 20))
    cycle = service.start(body)
    assert service.run_pending()
    done = service.get(cycle["id"])
    assert done["status"] == "complete"
    assert calls == ["verify compare=False"]
    follow_up = service.get(done["result"]["follow_up"])
    assert follow_up["action"] == "observations" and follow_up["status"] == "queued"
    # A retried cycle does not queue the follow-up twice.
    assert service._cycle(cycle["id"], body)["follow_up"] == follow_up["id"]
    assert sum(r["action"] == "observations" for r in platform.repo.list("operation")) == 1
    assert service.run_pending()
    assert calls[-2:] == ["monitoring", "compare"]
    finished = service.get(follow_up["id"])
    assert finished["status"] == "complete" and finished["result"]["compared"] == 6


def test_the_archive_is_forecast_again_with_the_model_in_use(platform, monkeypatch):
    """Runs the model in use has not forecast are forecast again (with their upper-air
    inputs), newest first and only as many as asked; a run missing from the ECMWF archive
    is reported and the others go on; the weeks are then verified."""
    from backend.app.services import operations

    # Thursday 29 October: the last three weeks are the runs of Sundays 25, 18 and 11
    # October; the daily run of 28 October is not one of them.
    monkeypatch.setattr(operations, "_today", lambda: date(2026, 10, 29))
    service = OperationService(platform)
    held = [
        {"initialization": "2026-10-28T00:00:00+00:00", "model_id": "prerefit"},
        {"initialization": "2026-10-25T00:00:00+00:00", "model_id": "refit"},
        {"initialization": "2026-10-18T00:00:00+00:00", "model_id": "prerefit"},
        {"initialization": "2026-10-11T00:00:00+00:00", "model_id": "mbc-only"},
    ]
    forecast: list[tuple[str, bool]] = []

    class Forecasts:
        def runs(self):
            return held

        def run(self, body, upper_air=False, progress=None):
            day = body.initialization.isoformat()
            if day == "2026-10-11":
                raise ECMWFDataUnavailable("not in the archive")
            forecast.append((day, upper_air))
            start = body.initialization + timedelta(days=7)
            return {"forecast_id": f"w2-{day}-new", "valid_start": start.isoformat()}

    verified: list[bool] = []

    def verify(self, op, body, compare=True):
        verified.append(compare)
        return {}

    monkeypatch.setattr(OperationService, "_forecasts", lambda self: Forecasts())
    monkeypatch.setattr(OperationService, "_model_id", lambda self: "refit")
    monkeypatch.setattr(OperationService, "_verify_due", verify)
    task = service.start(OperationRequest(action="refresh_archive", actor="Operator", weeks=3))
    assert service.run_pending()
    done = service.get(task["id"])
    assert done["status"] == "complete", done
    assert forecast == [("2026-10-18", True)]
    assert done["result"]["issued"] == ["w2-2026-10-18-new"]
    assert done["result"]["failed"][0].startswith("2026-10-11")
    assert verified == [True]


def test_a_new_week_is_verified_as_soon_as_it_is_forecast(platform, monkeypatch):
    """The fill verifies each week CHIRPS covers right after forecasting it, and compares it
    with the further references, instead of leaving every week for the end."""
    from backend.app.services import operations

    monkeypatch.setattr(operations, "_today", lambda: date(2026, 10, 29))
    done: list[str] = []

    class Forecasts:
        def runs(self):
            return []

        def run(self, body, upper_air=False, progress=None):
            day = body.initialization.isoformat()
            done.append(f"forecast {day}")
            start = body.initialization + timedelta(days=7)
            return {"forecast_id": f"w2-{day}", "valid_start": start.isoformat()}

        def verify_with_chirps(self, forecast_id, actor, server=None):
            done.append(f"verify {forecast_id}")

        def compare_references(self, forecast_id, actor):
            done.append(f"compare {forecast_id}")
            return [{"status": "available"}]

    monkeypatch.setattr(OperationService, "_forecasts", lambda self: Forecasts())
    monkeypatch.setattr(OperationService, "_model_id", lambda self: "refit")
    monkeypatch.setattr(OperationService, "_verify_due", lambda self, op, body, compare: {})
    service = OperationService(platform)
    service.start(OperationRequest(action="refresh_archive", actor="Operator", weeks=3))
    assert service.run_pending()
    # CHIRPS does not cover the weeks of 1 November and 25 October yet; the week of
    # 18 October (the run of 11 October) is verified and compared as soon as it is made.
    assert done == [
        "forecast 2026-10-25",
        "forecast 2026-10-18",
        "forecast 2026-10-11",
        "verify w2-2026-10-11",
        "compare w2-2026-10-11",
    ]


def test_the_archive_is_started_again_once(platform, monkeypatch):
    """Start again sets every forecast aside (still readable by id, no longer listed),
    forecasts the last weeks afresh and drafts the latest one's bulletin; a task resumed
    after a restart does not set aside the forecasts it has made."""
    from backend.app.services import operations
    from backend.app.services.forecasts import KIND, ForecastService

    monkeypatch.setattr(operations, "_today", lambda: date(2026, 10, 29))
    old = {
        "forecast_id": "w2-old",
        "initialization": "2026-10-28T00:00:00+00:00",
        "generation_time": "2026-10-28T08:00:00+00:00",
        "valid_start": "2026-11-04T00:00:00+00:00",
        "model_id": "refit",
    }
    platform.repo.save(KIND, old, "w2-old")
    real = ForecastService(platform)
    made: list[str] = []

    class Forecasts:
        def runs(self):
            return real.runs()

        def set_aside(self, actor):
            return real.set_aside(actor)

        def run(self, body, upper_air=False, progress=None):
            day = body.initialization.isoformat()
            made.append(day)
            record = {
                "forecast_id": f"w2-{day}",
                "initialization": f"{day}T00:00:00+00:00",
                "generation_time": "2026-10-29T10:00:00+00:00",
                "valid_start": (body.initialization + timedelta(days=7)).isoformat(),
                "model_id": "refit",
            }
            platform.repo.save(KIND, record, record["forecast_id"])
            return record

        def latest_id(self):
            return real.runs()[0]["forecast_id"]

    drafted: list[str] = []

    def draft(self, op, body, forecast_id):
        drafted.append(forecast_id)
        return {"bulletin_id": "b"}

    monkeypatch.setattr(OperationService, "_forecasts", lambda self: Forecasts())
    monkeypatch.setattr(OperationService, "_model_id", lambda self: "refit")
    monkeypatch.setattr(OperationService, "_verify_due", lambda self, op, body, compare: {})
    monkeypatch.setattr(OperationService, "_prepare_draft", draft)
    service = OperationService(platform)
    task = service.start(OperationRequest(action="restart_archive", actor="Operator", weeks=2))
    assert service.run_pending()
    result = service.get(task["id"])["result"]
    assert result["set_aside"] == 1
    assert made == ["2026-10-25", "2026-10-18"]
    assert [r["forecast_id"] for r in real.runs()] == ["w2-2026-10-25", "w2-2026-10-18"]
    assert platform.repo.get(KIND, "w2-old")["set_aside_by"] == "Operator"
    assert drafted == ["w2-2026-10-25"]
    # Resumed: the forecasts made before the restart stay in the archive.
    service._restart_archive(
        task["id"], OperationRequest(action="restart_archive", actor="Operator", weeks=2)
    )
    assert [r["forecast_id"] for r in real.runs()] == ["w2-2026-10-25", "w2-2026-10-18"]


def test_the_website_shows_this_weeks_forecast_and_holds_back_the_next(platform):
    """The weekly forecast made at the end of a Sunday is for the week after; the website
    shows the forecast of the week we are in, and the next one from its Sunday."""
    from backend.app.services.forecasts import KIND, ForecastService
    from climate_engine.inputs.ecmwf_opendata import weekly_run

    this_sunday = weekly_run(datetime.now(timezone.utc).date())

    def week(run: date) -> dict:
        start = run + timedelta(days=7)
        return {
            "forecast_id": f"w2-{run.isoformat()}",
            "initialization": f"{run.isoformat()}T00:00:00+00:00",
            "generation_time": f"{run.isoformat()}T21:00:00+00:00",
            "valid_start": f"{start.isoformat()}T00:00:00+00:00",
            "valid_end": f"{(start + timedelta(days=7)).isoformat()}T00:00:00+00:00",
            "model_id": "refit",
        }

    for run in (this_sunday, this_sunday - timedelta(days=7), this_sunday - timedelta(days=14)):
        platform.repo.save(KIND, week(run), f"w2-{run.isoformat()}")
    service = ForecastService(platform)
    listed = service.listing()
    current = f"w2-{(this_sunday - timedelta(days=7)).isoformat()}"
    assert [r["forecast_id"] for r in listed] == [
        current,
        f"w2-{(this_sunday - timedelta(days=14)).isoformat()}",
    ]
    assert service.latest_id() == current and listed[0]["latest"]
    assert [r["forecast_id"] for r in service.upcoming()] == [f"w2-{this_sunday.isoformat()}"]
    # The bulletin follows the calendar: the cycle that makes next week's forecast drafts
    # this week's bulletin, and next week's is drafted on its own Sunday.
    from backend.app.services.operations import OperationService

    operations = OperationService(platform)
    task = operations.start(OperationRequest(action="cycle", actor="Operator"))["id"]
    assert operations._week_to_draft(task, f"w2-{this_sunday.isoformat()}") == current
    # Without a forecast for this week, next week's still waits for its Sunday.
    platform.repo.delete(KIND, current)
    assert operations._week_to_draft(task, f"w2-{this_sunday.isoformat()}") is None
    said = operations.get(task)["messages"][-1]["text"]
    assert said.startswith("No bulletin draft yet: this forecast's week begins on")


def test_a_week_that_cannot_be_verified_says_why(platform, monkeypatch):
    """A week CHIRPS should cover but that could not be verified shows the reason and when it
    was tried, instead of waiting silently."""
    from backend.app.services.forecasts import KIND, ForecastService
    from climate_engine.inputs import chirps

    record = {
        "forecast_id": "w2-2026-09-06",
        "initialization": "2026-09-06T00:00:00+00:00",
        "generation_time": "2026-09-06T21:00:00+00:00",
        "valid_start": "2026-09-13T00:00:00+00:00",
        "valid_end": "2026-09-20T00:00:00+00:00",
        "model_id": "refit",
        "verification_status": "unavailable",
    }
    platform.repo.save(KIND, record, record["forecast_id"])

    def unreachable(self, forecast_id, actor, server=None):
        raise chirps.CHIRPSUnavailable(
            "The CHIRPS server could not be reached after 3 attempts: https://data.chc.ucsb.edu "
            "timed out"
        )

    monkeypatch.setattr(ForecastService, "verify_with_chirps", unreachable)
    result = ForecastService(platform).verify_due("scheduled automation", compare=False)
    assert result["verified"] == [] and len(result["waiting"]) == 1
    held = platform.repo.get(KIND, record["forecast_id"])
    assert held["verification_note"].startswith("The CHIRPS server could not be reached")
    assert "https://" not in held["verification_note"] and held["verification_tried_at"]
