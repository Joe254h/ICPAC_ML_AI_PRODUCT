"""The sentence under the reliability diagram and ROC curve: worded by the AI service from
computed facts, every number checked, the computed sentence when it fails."""

from types import SimpleNamespace

import numpy as np

from backend.tests.test_probabilistic import week
from chatbot import skill_note
from climate_engine.verification import probabilistic


def summary(skill: float = 1.0) -> dict:
    rng = np.random.default_rng(3)
    out = probabilistic.summary([week(10, rng, skill) for _ in range(6)], 10)
    return {**out, "layer": "hybrid", "threshold_mm": 25.0}


class Model:
    label = "Claude"

    def __init__(self, replies: list[str]):
        self.replies = list(replies)
        self.prompts: list[str] = []

    def respond(self, system, transcript, tools):
        self.prompts.append(transcript[-1]["text"])
        return SimpleNamespace(text=self.replies.pop(0), calls=[], raw=None)


def setup_function():
    skill_note._cache.clear()


def facts(s: dict) -> dict:
    f = skill_note.facts(s)
    assert f is not None
    return f


def test_the_computed_sentence_states_the_scores():
    f = facts(summary())
    text = skill_note.computed(f)
    assert f"ROC area {f['roc_area']:.2f}" in text and "6 weeks" in text
    assert text.count(". ") == 0 and text.endswith(".")
    assert skill_note.facts({"weeks": 0}) is None


def test_an_over_confident_forecast_is_called_so():
    s = summary()
    for row in s["reliability"]:
        if row["probability"] >= 0.5:
            row["observed"] = row["probability"] / 2
    f = facts(s)
    assert f["calibration"] == "over-confident"
    assert f"{f['high_chance_stated_pct']}%" in skill_note.computed(f)


def test_the_ai_sentence_is_kept_only_when_its_numbers_are_facts():
    s = summary()
    f = facts(s)
    good = f"The chance of a wet week separates wet from dry places well (ROC area {f['roc_area']:.2f})."
    model = Model([good])
    assert skill_note.explain(s, model) == {"text": good, "by": "Claude"}
    skill_note._cache.clear()
    # An invented figure twice: the computed sentence stands.
    bad = "The forecast is right 97% of the time."
    model = Model([bad, bad])
    result = skill_note.explain(s, model)
    assert result is not None and result["by"] == "computed" and "97" not in result["text"]
    assert "97" in model.prompts[1]  # told which figure to drop


def test_the_explanation_endpoint_answers_without_an_ai_service(env, fast_maps):
    from backend.tests.test_forecasts import run, write_observation

    record = run(env)
    name = write_observation(env, record, "obs.nc")
    env.client.post(
        f"/forecasts/{record['forecast_id']}/verification",
        json={"observation": name, "actor": "Joe"},
    )
    note = env.client.get("/verification/probabilistic/explanation?threshold=25").json()
    assert note["text"].startswith("This week the ") and "ROC area" in note["text"]
    assert note["by"] in ("computed", "test", "Claude")
    # The forecast's own week, under its maps.
    week = env.client.get(
        f"/forecasts/{record['forecast_id']}/probabilistic/explanation?threshold=25&source=chirps"
    ).json()
    assert week["text"].startswith("This week the ") and "Brier skill" in week["text"]
    assert env.client.get("/forecasts/unknown/probabilistic/explanation").status_code == 404


from backend.tests.test_forecasts import env as env  # noqa: E402,F401
from backend.tests.test_forecasts import fast_maps as fast_maps  # noqa: E402,F401
