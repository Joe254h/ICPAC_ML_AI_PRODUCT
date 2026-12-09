"""Did the forecast catch the heavy rain? Extreme-event scores, their explanation, the
archive history and the Copilot's tools on them."""

import numpy as np

from backend.tests.test_forecasts import env as env  # noqa: F401
from backend.tests.test_forecasts import fast_maps as fast_maps  # noqa: F401
from backend.tests.test_forecasts import run, write_observation
from chatbot import agent, extreme_note
from climate_engine.verification import extremes


def test_hits_misses_and_false_alarms_are_area_shares():
    observed = np.array([60.0, 60.0, 10.0, 10.0, 120.0])
    forecast = np.array([55.0, 20.0, 70.0, 5.0, 40.0])
    weights = np.ones(5)
    s = extremes.scores(forecast, observed, weights)
    t = s["thresholds"]["50"]
    # Observed >= 50 in 3 cells, forecast caught 1 of them, and gave 1 false alarm.
    assert t["observed_area_pct"] == 60.0 and t["forecast_area_pct"] == 40.0
    assert t["hit_rate"] == round(1 / 3, 3) and t["false_alarm_ratio"] == 0.5
    assert s["thresholds"]["100"]["hit_rate"] == 0.0
    assert s["wettest"]["observed_mm"] == 120.0 and s["wettest"]["forecast_mm"] == 40.0
    assert extremes.caught(s) == "partly caught"
    dry = extremes.scores(np.full(5, 3.0), np.full(5, 2.0), weights)
    assert dry["thresholds"]["50"]["hit_rate"] is None
    assert extremes.caught(dry) == "no heavy rain observed"


def verified(env):
    record = run(env)
    name = write_observation(env, record, "obs.nc")
    response = env.client.post(
        f"/forecasts/{record['forecast_id']}/verification",
        json={"observation": name, "actor": "Joe"},
    )
    assert response.status_code == 200, response.text
    return record["forecast_id"]


def test_a_verified_week_says_whether_it_caught_the_heavy_rain(env, fast_maps):
    forecast_id = verified(env)
    ex = env.client.get(f"/forecasts/{forecast_id}/extremes").json()
    assert ex["issued_layer"] in ex["layers"] and set(ex["layers"][ex["issued_layer"]]) >= {
        "thresholds",
        "wettest",
    }
    assert ex["verdict_50mm"] in ("caught", "partly caught", "missed", "no heavy rain observed")
    note = env.client.get(f"/forecasts/{forecast_id}/extremes/explanation").json()
    assert note["text"] and note["by"] in ("computed", "test", "Claude")
    facts = extreme_note.facts(ex)
    assert facts is not None and extreme_note.problems(extreme_note.computed(facts), facts) == []
    history = env.client.get("/verification/history").json()
    assert history["weeks"][-1]["forecast_id"] == forecast_id
    assert "chirps_observed_mean_mm" in history["weeks"][-1]
    unverified = run(env, "2026-10-12")["forecast_id"]
    assert env.client.get(f"/forecasts/{unverified}/extremes").status_code in (404, 409, 503)


def test_the_copilot_reads_the_archive_and_the_extremes(env, fast_maps):
    forecast_id = verified(env)
    tools = agent.ToolBox(env.platform, {"forecast_id": forecast_id})
    history = tools.run("get_forecast_history", {})
    assert "error" not in history and history["weeks"][0]["forecast_id"] == forecast_id
    ex = tools.run("get_extremes", {"forecast": "current"})
    assert "error" not in ex and "at_50_mm" in next(iter(ex["layers"].values()))
    assert "get_forecast_history" in {t["name"] for t in agent.tools()}
