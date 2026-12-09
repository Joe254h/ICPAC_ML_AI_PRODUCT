"""Editing a weekly bulletin draft on the website and translating it, every figure kept."""

import json
import threading
import time
from types import SimpleNamespace

import httpx

from backend.tests.test_forecasts import env as env  # noqa: F401
from backend.tests.test_forecasts import fast_maps as fast_maps  # noqa: F401
from backend.tests.test_forecasts import run
from chatbot import agent


def draft(env):
    run(env)
    return env.client.post("/bulletins/generate", json={"actor": "Joe N"}).json()


def section(record, key):
    return next(s for s in record["facts"]["sections"] if s["key"] == key)


def test_a_draft_is_edited_on_the_website_as_a_new_version(env, fast_maps):
    first = draft(env)
    edited = env.client.post(
        f"/bulletins/{first['id']}/edit",
        json={
            "changes": [
                {"section": "headline", "paragraphs": ["Light rain over most of the region."]}
            ],
            "add_notes": [
                {"title": "Advice for farmers", "paragraphs": ["Plant after the rain starts."]}
            ],
            "summary": "Shorter headline and farming advice",
        },
    )
    assert edited.status_code == 200, edited.text
    record = edited.json()
    assert record["parent_id"] == first["id"] and record["version"] == 2
    assert section(record, "headline")["text"] == ["Light rain over most of the region."]
    assert any(
        s.get("note") and s["title"] == "Advice for farmers" for s in record["facts"]["sections"]
    )
    assert record["edited"]["with"] == "the bulletin editor"
    # The Word document follows the new version.
    word = env.client.get(f"/bulletins/{record['id']}/export?format=docx")
    assert word.status_code == 200
    # The country table comes from the forecast and is not edited.
    refused = env.client.post(
        f"/bulletins/{record['id']}/edit",
        json={"changes": [{"section": "countries", "paragraphs": ["x"]}]},
    )
    assert refused.status_code == 422


class Translator:
    """An AI service that translates by marking every paragraph, keeping or changing a
    figure as asked."""

    label = "test"

    def __init__(self, keep_figures=True):
        self.keep = keep_figures
        self.requests = []

    def respond(self, system, transcript, tools):
        self.requests.append((system, transcript, tools))
        text = transcript[0]["text"]  # the request itself, also when it is asked again
        payload = json.loads(text.rsplit("\n\n", 1)[1])
        out = []
        for item in payload:
            paragraphs = [f"[sw] {p}" for p in item["paragraphs"]]
            if not self.keep:
                paragraphs[0] += " 999 mm"
            out.append(
                {
                    "key": item["key"],
                    "title": f"[sw] {item['title']}",
                    "paragraphs": paragraphs,
                    **({"why": f"[sw] {item['why']}"} if item.get("why") else {}),
                }
            )
        return SimpleNamespace(text=json.dumps(out, ensure_ascii=False), calls=[])


def test_a_draft_is_translated_and_its_figures_are_checked(env, fast_maps, monkeypatch):
    first = draft(env)
    translator = Translator()
    monkeypatch.setattr(agent, "chat_model", lambda *_, **__: translator)
    response = env.client.post(f"/bulletins/{first['id']}/translate", json={"language": "sw"})
    assert response.status_code == 200, response.text
    record = response.json()
    assert record["edited"]["language"] == "Kiswahili"
    assert "Kiswahili speaker" in record["edited"]["summary"]
    assert all(p.startswith("[sw] ") for p in section(record, "rainfall")["text"])
    assert translator.requests[0][2] == []  # a plain request, without tools
    # One section per request: a slow AI service answers each within its time.
    assert len(translator.requests) > 1
    assert all(
        len(json.loads(r[1][-1]["text"].rsplit("\n\n", 1)[1])) == 1 for r in translator.requests
    )
    # A service that takes too long is said in words, not an error page.

    class Slow:
        label = "slow"

        def respond(self, system, transcript, tools):
            raise httpx.ReadTimeout("slow")

    monkeypatch.setattr(agent, "chat_model", lambda *_, **__: Slow())
    slow = env.client.post(f"/bulletins/{first['id']}/translate", json={"language": "fr"})
    assert slow.status_code == 422
    assert "took too long" in slow.json()["detail"] and "Nothing was saved" in slow.json()["detail"]
    # A translation that changes a figure is not saved.
    monkeypatch.setattr(agent, "chat_model", lambda *_, **__: Translator(keep_figures=False))
    refused = env.client.post(f"/bulletins/{record['id']}/translate", json={"language": "am"})
    assert refused.status_code == 422
    assert "did not keep the bulletin's figures" in refused.json()["detail"]
    assert (
        env.client.post(f"/bulletins/{first['id']}/translate", json={"language": "en"}).status_code
        == 422
    )


def test_a_translation_runs_in_the_background_and_the_page_follows_it(env, fast_maps, monkeypatch):
    """A slow AI service takes minutes: the draft stays usable while the page follows the
    job section by section."""
    import time

    first = draft(env)
    monkeypatch.setattr(agent, "chat_model", lambda *_, **__: Translator())
    job = env.client.post(f"/bulletins/{first['id']}/translations", json={"language": "sw"})
    assert job.status_code == 200, job.text
    job_id = job.json()["id"]
    for _ in range(100):
        state = env.client.get(f"/bulletins/translations/{job_id}").json()
        if state["status"] != "running":
            break
        time.sleep(0.1)
    assert state["status"] == "done" and state["total"] > 1
    version = env.client.get(f"/bulletins/{state['version_id']}").json()
    assert version["edited"]["language"] == "Kiswahili"
    assert (
        env.client.post(
            f"/bulletins/{first['id']}/translations", json={"language": "en"}
        ).status_code
        == 422
    )
    assert env.client.get("/bulletins/translations/unknown").status_code == 404


def test_background_translations_are_deduplicated_and_bounded(env, fast_maps, monkeypatch):
    first = draft(env)
    release = threading.Event()

    class Waiting(Translator):
        def respond(self, system, transcript, tools):
            assert release.wait(10)
            return super().respond(system, transcript, tools)

    monkeypatch.setattr(agent, "chat_model", lambda *_, **__: Waiting())
    url = f"/bulletins/{first['id']}/translations"
    jobs = []
    try:
        one = env.client.post(url, json={"language": "sw"})
        assert one.status_code == 200
        jobs.append(one.json()["id"])
        assert env.client.post(url, json={"language": "sw"}).json()["id"] == jobs[0]
        busy = env.client.post(url, json={"language": "fr"})
        assert busy.status_code == 429 and busy.headers["Retry-After"] == "5"
    finally:
        release.set()
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        states = [env.client.get(f"/bulletins/translations/{job}").json() for job in jobs]
        if all(s["status"] != "running" for s in states):
            break
        time.sleep(0.05)
    assert all(s["status"] == "done" for s in states), states
    assert all(s["done"] == s["total"] for s in states)
    before = len(env.platform.repo.list("bulletin"))
    again = env.client.post(url, json={"language": "sw"})
    assert again.status_code == 200
    assert again.json()["id"] == jobs[0]
    assert again.json()["version_id"] == states[0]["version_id"]
    assert len(env.platform.repo.list("bulletin")) == before


def test_a_translation_keeps_its_language_and_the_copilot_shows_it(env, fast_maps, monkeypatch):
    first = draft(env)
    translator = Translator()
    monkeypatch.setattr(agent, "chat_model", lambda *_, **__: translator)
    swahili = env.client.post(f"/bulletins/{first['id']}/translate", json={"language": "sw"}).json()
    # A forecaster's later edit of the Kiswahili draft is still in Kiswahili.
    edited = env.client.post(
        f"/bulletins/{swahili['id']}/edit",
        json={"changes": [{"section": "headline", "paragraphs": ["[sw] Mvua kidogo."]}]},
    ).json()
    assert edited["edited"]["language"] == "Kiswahili"
    # The Copilot answering in Kiswahili shows that draft; in English, the newest draft.
    tools = agent.ToolBox(env.platform, {}, language="sw")
    tools.run("get_weekly_bulletin", {})
    assert tools.bulletin is not None and tools.bulletin["id"] == edited["id"]
    # In Amharic there is none yet: the tool says so, and translate_bulletin makes one
    # from the English text (never from another translation).
    tools = agent.ToolBox(env.platform, {}, language="am", model=translator)
    shown = tools.run("get_weekly_bulletin", {})
    assert "none in Amharic yet" in shown["translation"]
    made = tools.run("translate_bulletin", {})
    assert made["language"] == "Amharic" and "Amharic speaker" in made["next_step"]
    assert tools.bulletin is not None
    amharic = env.platform.repo.get("bulletin", tools.bulletin["id"])
    assert amharic["edited"]["language"] == "Amharic"
    assert amharic["parent_id"] == first["id"]
    again = tools.run("translate_bulletin", {"language": "am"})
    assert again["note"] == "Already translated."
    refused = tools.run("translate_bulletin", {"language": "en"})
    assert "Say which language" in refused["error"]


def test_a_draft_is_translated_into_any_language_named(env, fast_maps, monkeypatch):
    """Beyond the member-state shortcuts, a forecaster can name any language; English,
    digits and markup are refused."""
    first = draft(env)
    monkeypatch.setattr(agent, "chat_model", lambda *_, **__: Translator())
    named = env.client.post(f"/bulletins/{first['id']}/translate", json={"language": "kikuyu"})
    assert named.status_code == 200, named.text
    assert named.json()["edited"]["language"] == "Kikuyu"
    by_name = env.client.post(f"/bulletins/{first['id']}/translate", json={"language": "Shona"})
    assert by_name.json()["edited"]["language"] == "Shona"
    for bad in ("English", "<b>x</b>", "123", "a"):
        refused = env.client.post(f"/bulletins/{first['id']}/translations", json={"language": bad})
        assert refused.status_code == 422, bad
    assert agent.translation_target("sn") == ("sn", "Shona")
    assert agent.translation_target("Português") == ("português", "Português")
