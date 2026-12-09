import io
import re
import shutil
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.app.schemas import ReviewRequest
from backend.app.services import bulletins
from backend.app.services.bulletins import BulletinService, check_consistency
from climate_engine.products.store import PackageStore


class Blobs:
    """In-memory stand-in for the Blob container behind PackageStore."""

    def __init__(self):
        self.blobs: dict[str, bytes] = {}

    def upload_blob(self, name, data, *, overwrite=None, **kwargs):
        self.blobs[name] = data

    def list_blobs(self, name_starts_with=None, **kwargs):
        prefix = name_starts_with or ""
        return [SimpleNamespace(name=n) for n in self.blobs if n.startswith(prefix)]

    def download_blob(self, blob, **kwargs):
        return SimpleNamespace(readall=lambda: self.blobs[blob])


# ---------------------------------------------------------------- weekly bulletin drafts

from backend.tests.test_forecasts import env as env  # noqa: E402
from backend.tests.test_forecasts import fast_maps as fast_maps  # noqa: E402
from backend.tests.test_forecasts import run  # noqa: E402


def test_drafts_are_the_weekly_bulletin_of_the_latest_forecast(env, fast_maps, monkeypatch):
    blobs = Blobs()
    monkeypatch.setattr(bulletins, "package_store", lambda: PackageStore(blobs))
    record = run(env)
    client = env.client
    draft = client.post("/bulletins/generate", json={}).json()
    assert draft["kind"] == "icpac-weekly" and draft["forecast_id"] == record["forecast_id"]
    assert draft["title"] == "Weekly Forecast for 12-18 October 2026"
    # Asking again opens the forecast's open draft instead of adding a duplicate.
    again = client.post("/bulletins/generate", json={"forecast_id": record["forecast_id"]}).json()
    assert again["id"] == draft["id"] and again["reused"] is True
    assert len(client.get("/bulletins").json()) == 1
    assert draft["consistency"]["status"] == "PASS"
    assert draft["text"].startswith("Weekly Forecast for 12-18 October 2026\n\nHeadline")
    assert {f"bulletins/{draft['id']}/map.png", f"bulletins/{draft['id']}/bulletin.docx"} <= set(
        blobs.blobs
    )

    word = client.get(f"/bulletins/{draft['id']}/export?format=docx")
    assert word.headers["content-type"].startswith("application/vnd.openxmlformats")
    assert "Weekly_Forecast_for_12-18_October_2026.docx" in word.headers["content-disposition"]
    page = client.get(f"/bulletins/{draft['id']}/export?inline=true")
    assert page.headers["content-disposition"] == "inline"
    text = page.text
    # The page carries the draft's words with their bold leads, the document's maps and the
    # member states' table; products the service does not have are not shown.
    assert "<h1>Weekly Forecast for 12-18 October 2026</h1>" in text
    assert "<strong>Decision-Support Note:</strong>" in text
    assert "<li><strong>Heavy rainfall (above 200 mm)</strong>" in text
    # The regional and the focus rainfall maps, and the correction chart.
    assert text.count('<figure><img alt="') == 3
    assert '<span class="tag">In progress</span>' not in text
    assert "<h2>Rainfall by Country</h2>" in text and "<h2>About this forecast</h2>" not in text
    assert "DRAFT - NOT APPROVED" in text and "SYNTHETIC" not in text
    # The method beside the run date is the issued layer's: a hybrid bulletin's label also
    # begins with "ECMWF ensemble + MBC", which made it say MBC.
    hybrid = "ECMWF ensemble + MBC + AI/ML" in draft["facts"]["label"].split(" · ")
    # What the correction changed, and where the ensemble agrees on heavier rain.
    keys = [s["key"] for s in draft["facts"]["sections"]]
    assert "correction" in keys and keys.index("correction") < keys.index("about")
    correction = next(s for s in draft["facts"]["sections"] if s["key"] == "correction")
    assert correction["text"][0].startswith("Why it differs: In past years (2005–2021)")
    assert correction["text"][-1].startswith("Which to use:")
    assert "<h2>Why This Forecast Differs from the ECMWF Model</h2>" in text
    assert ("Method: MBC<" in text) is not hybrid
    assert 'class="chip draft"' in text and "IGAD Climate Prediction and Applications" in text
    attachment = client.get(f"/bulletins/{draft['id']}/export").headers["content-disposition"]
    assert attachment == 'attachment; filename="Weekly_Forecast_for_12-18_October_2026.html"'

    review = {"actor": "Reviewer", "confirmed": True, "comment": "Checked"}
    assert client.post(f"/bulletins/{draft['id']}/submit", json=review).json()["status"] == (
        "under_review"
    )
    # A reset disk loses the frozen files; review restores them from storage or, without
    # it, by producing them again from the package and matching the recorded checksums.
    shutil.rmtree(Path(draft["document_path"]).parent)
    assert client.post(f"/bulletins/{draft['id']}/approve", json=review).json()["status"] == (
        "approved"
    )
    monkeypatch.setattr(bulletins, "package_store", lambda: None)
    shutil.rmtree(Path(draft["document_path"]).parent)
    approved = client.get(f"/bulletins/{draft['id']}/export?format=docx").content
    # The exported document names the decision in its page header; the reviewed text and
    # maps are the frozen ones.
    assert part(approved, "word/document.xml") == part(word.content, "word/document.xml")
    header = part(approved, "word/header1.xml")
    # The authenticated staff identity overrides the name typed into the request.
    assert re.search(r"APPROVED by Joe254h on \d{1,2} [A-Z][a-z]{2} 20\d\d", header)
    assert "DRAFT - NOT APPROVED" not in header
    assert "forecaster review required" not in header
    published = client.post(f"/bulletins/{draft['id']}/publish", json=review).json()
    assert published["status"] == "published"
    page = client.get(f"/bulletins/{draft['id']}/export").text
    assert "PUBLISHED by Joe254h" in page and 'class="chip approved">' in page
    # The released Word bulletin has a clean page header: no draft or review label.
    released = client.get(f"/bulletins/{draft['id']}/export?format=docx").content
    header = part(released, "word/header1.xml")
    assert not re.search(r"PUBLISHED|APPROVED|DRAFT|candidate model|review", header)
    assert part(released, "word/document.xml") == part(word.content, "word/document.xml")

    revision = client.post(f"/bulletins/generate?parent_id={draft['id']}", json={}).json()
    assert revision["forecast_id"] == record["forecast_id"]
    assert client.get(f"/bulletins/compare?left={draft['id']}&right={revision['id']}").json()[
        "facts_identical"
    ]


def part(document: bytes, name: str) -> str:
    with zipfile.ZipFile(io.BytesIO(document)) as archive:
        return archive.read(name).decode("utf-8")


def test_rejected_drafts_and_changed_facts_are_refused(env, fast_maps):
    run(env)
    service = BulletinService(env.platform)
    draft = service.generate(actor="Joe N")
    review = ReviewRequest(actor="Reviewer", confirmed=True, comment="Needs revision")
    with pytest.raises(ValueError, match="status approved"):
        service.transition(draft["id"], "publish", review)
    with pytest.raises(ValueError, match="confirmation"):
        service.transition(draft["id"], "submit", review.model_copy(update={"confirmed": False}))
    service.transition(draft["id"], "submit", review)
    assert service.transition(draft["id"], "reject", review)["status"] == "rejected"
    with pytest.raises(ValueError):
        service.transition(draft["id"], "approve", review)
    assert [
        a["action"] for a in env.platform.repo.list("approval") if a["entity"] == draft["id"]
    ] == [
        "submit",
        "reject",
    ]
    changed = {**draft, "text": "Rainfall is 999999 mm."}
    assert check_consistency(changed)["status"] == "FAIL"
    # Drafts of the retired demonstration stay in old databases but are never listed.
    env.platform.repo.save("bulletin", {"title": "demo", "status": "draft"}, "old-demo")
    # So are weekly drafts made from synthetic test input by earlier versions.
    synthetic = {**draft, "facts": {**draft["facts"], "input": {"synthetic": True}}}
    env.platform.repo.save("bulletin", {**synthetic, "id": "old-synthetic"}, "old-synthetic")
    assert [b["id"] for b in env.client.get("/bulletins").json()] == [draft["id"]]
    assert env.client.get("/bulletins/old-demo/export").status_code == 404


def test_drafts_can_be_archived_restored_and_deleted_until_approved(env, fast_maps):
    run(env)
    client = env.client
    draft = client.post("/bulletins/generate", json={}).json()
    archived = client.post(f"/bulletins/{draft['id']}/archive", json={"archived": True})
    assert archived.status_code == 200 and archived.json()["archived"] is True
    assert client.get("/bulletins").json() == []
    assert [b["id"] for b in client.get("/bulletins?archived=true").json()] == [draft["id"]]
    assert client.get(f"/bulletins/{draft['id']}").status_code == 200  # still readable
    client.post(f"/bulletins/{draft['id']}/archive", json={"archived": False})
    assert [b["id"] for b in client.get("/bulletins").json()] == [draft["id"]]
    # Approved and published bulletins are sealed: they can be archived, not deleted.
    service = BulletinService(env.platform)
    review = ReviewRequest(actor="Reviewer", confirmed=True, comment="Fine")
    service.transition(draft["id"], "submit", review)
    service.transition(draft["id"], "approve", review)
    assert client.delete(f"/bulletins/{draft['id']}").status_code == 409
    revision = client.post(f"/bulletins/generate?parent_id={draft['id']}", json={}).json()
    assert client.delete(f"/bulletins/{revision['id']}").json() == {
        "id": revision["id"],
        "deleted": True,
    }
    assert client.get(f"/bulletins/{revision['id']}").status_code == 404
    actions = [a["action"] for a in env.platform.repo.list("audit")]
    assert {"bulletin_archived", "bulletin_restored", "bulletin_deleted"} <= set(actions)


def test_drafts_frozen_before_the_figures_still_reproduce(env, fast_maps, monkeypatch):
    """A draft (and a revision of it) frozen in the earlier format, without the section
    figures and with the earlier wording, is reproduced exactly when its files are lost."""
    from backend.app.services.bulletins import BulletinService as Service
    from climate_engine.products import weekly_bulletin as weekly

    run(env)
    service = Service(env.platform)
    # As an earlier version made it: no chart or figures, the earlier wording, format v3.
    current = weekly.sections

    def earlier(inputs):
        return [
            {k: v for k, v in section.items() if k not in ("chart", "figures")}
            for section in current(inputs)
        ]

    monkeypatch.setattr(weekly, "sections", earlier)
    token = weekly.WORDING.set("icpac-weekly-v3")
    try:
        draft = service.generate(actor="Joe N")
    finally:
        weekly.WORDING.reset(token)
    monkeypatch.setattr(weekly, "sections", current)
    draft["facts"]["format"] = "icpac-weekly-v3"  # the format an earlier version recorded
    env.platform.repo.save("bulletin", draft, draft["id"])
    old = env.platform.repo.get("bulletin", draft["id"])
    assert old["facts"]["format"] == "icpac-weekly-v3"
    assert "candidate model, not the production model" in old["facts"]["label"]
    # Reproduced in its own wording and without the chart, after losing the disk.
    shutil.rmtree(Path(old["document_path"]).parent)
    assert service.document(old)[:2] == b"PK"
    # A revision of it keeps the parent's sections, so it reproduces without figures too.
    note = {"title": "Advisory", "paragraphs": ["Check local reports before acting."]}
    edited = service.edit(old["id"], {"add_notes": [note]}, "Joe N")
    shutil.rmtree(Path(edited["document_path"]).parent)
    assert service.document(env.platform.repo.get("bulletin", edited["id"]))[:2] == b"PK"
