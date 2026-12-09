"""The one line under the rainfall maps: the forecast's own numbers for the area, worded by
the AI service only when every number it writes is one of them."""

from types import SimpleNamespace

from backend.tests.test_forecasts import env as env  # noqa: F401
from backend.tests.test_forecasts import fast_maps as fast_maps  # noqa: F401
from backend.tests.test_forecasts import run
from chatbot import maps_note


class Model:
    label = "Claude"

    def __init__(self, text):
        self.text = text

    def respond(self, system, transcript, tools):
        return SimpleNamespace(text=self.text, calls=[], raw=None)


def test_the_maps_line_for_the_region_and_a_country(env, fast_maps):
    forecast_id = run(env)["forecast_id"]
    region = env.client.get(f"/forecasts/{forecast_id}/maps/explanation").json()
    assert region["text"].startswith("Over Eastern Africa") and region["by"] in (
        "computed", "Claude", "test",
    )  # fmt: skip
    detail = env.client.get(f"/forecasts/{forecast_id}").json()
    name = detail["countries"][0]["country"]
    one = env.client.get(f"/forecasts/{forecast_id}/maps/explanation?country={name}").json()
    assert one["text"].startswith(f"Over {name}")
    f = maps_note.facts(detail)
    assert f is not None and f["issued_average_mm"] is not None
    maps_note._cache.clear()
    good = f"The forecast gives {f['issued_average_mm']:.1f} mm on average over the region."
    assert maps_note.explain(detail, None, Model(good)) == {"text": good, "by": "Claude"}
    maps_note._cache.clear()
    invented = maps_note.explain(detail, None, Model("Expect 987 mm everywhere."))
    assert invented is not None and invented["by"] == "computed" and "987" not in invented["text"]
    assert maps_note.facts(detail, "Atlantis") is None
