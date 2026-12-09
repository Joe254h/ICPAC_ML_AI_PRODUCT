"""The Forecaster Copilot: answers grounded in the operational forecast packages.

With a tool-using language model configured (chatbot/agent.py), the model answers forecast
questions from the service's tools and general questions from its own knowledge. Without
one, or when it fails or quotes a number the tools did not return, the Copilot answers
with checked, fixed sentences from the forecast package.
"""

import json

import anthropic
import httpx

from backend.app.db import now
from backend.app.schemas import ChatRequest
from chatbot import agent
from chatbot.attachments import Attachments, for_model, public
from chatbot.budget import request_budget
from chatbot.conversation import OperationalConversation
from chatbot.providers import render_grounded
from chatbot.retrieval import ReferenceIndex
from chatbot.retrieval import source as cited

# Labels the language model may not drop: what, when, which model, which input.
REQUIRED_SENTENCES = (
    "scope",
    "input",
    "model_status",
    "hybrid_status",
    "metric_scope",
    "comparison_scope",
    # The details of a forecast answer: where each rainfall class falls, the ranking, the
    # range and the map caption go with the answer, never instead of it.
    "class_0",
    "class_1",
    "class_2",
    "rank",
    "range",
    "map",
)
# The fixed-sentence path's tools, in the words the answer shows.
FIXED_EVIDENCE = {
    "get_country_forecast": "Country forecast figures",
    "get_verification_metrics": "Verification against observed rainfall",
    "get_bulletin_context": "Weekly bulletin",
    "compare_forecast_values": "Country comparison",
    "compare_observations": "Data sources",
    "get_model_metadata": "Model registry",
    "get_available_datasets": "Data sources",
    "get_glossary": "ICPAC glossary",
}
GROUNDING = (
    "Forecast figures come from the checked forecast package; the conversation keeps the "
    "same forecast across turns."
)


def selection(body: ChatRequest) -> str | None:
    """What the forecaster picked in the side panel, as a hint for the model."""
    parts = []
    if body.forecast_id:
        parts.append("forecast week chosen on the page for this question")
    if body.country and body.country != "GHA":
        parts.append(f"area selected: {body.country}")
    if body.variant:
        parts.append(f"layer selected: {agent.LAYER_NAMES[body.variant]}")
    return "; ".join(parts) or None


GENERAL_UNAVAILABLE = (
    "I can't answer that just now: questions outside the forecast need the AI assistant, which "
    "is not available at the moment. Questions about this week's "
    'forecast still work, for example "Explain the forecast for Kenya", "Show the rainfall map '
    'for Kenya", "Has this forecast been verified?" or "Draft the weekly bulletin".'
)


def plain_reason(exc: Exception) -> str:
    """Why the language model did not answer, in words for the person asking."""
    if isinstance(exc, agent.Ungrounded):
        return "the assistant quoted a figure that is not in the forecast"
    if isinstance(exc, httpx.HTTPStatusError):
        return agent.explain_refusal(exc.response.status_code, exc.response.text)
    if isinstance(exc, anthropic.APIStatusError):
        return agent.explain_refusal(exc.status_code, str(exc.message or ""))
    if isinstance(exc, (httpx.TimeoutException, anthropic.APITimeoutError)):
        return "the AI service took too long"
    if isinstance(exc, (httpx.TransportError, anthropic.APIConnectionError)):
        return "the AI service could not be reached"
    if isinstance(exc, ValueError) and "not configured" in str(exc):
        return "no AI service is set up"
    return "the assistant could not finish its answer"


def provider_said(exc: Exception) -> str | None:
    """The provider's own words when it refused, for the System page."""
    if isinstance(exc, httpx.HTTPStatusError):
        return agent.provider_message(exc.response.text)
    if isinstance(exc, anthropic.APIStatusError) and exc.body:
        return agent.provider_message(json.dumps(exc.body))
    return None


#: How much of a file's text an answer without the AI shows.
PREVIEW_CHARACTERS = 1800


def document_preview(record: dict) -> str:
    """A file as read: its name and size, then the start of its text."""
    size = record.get("bytes") or 0
    head = (
        f"**{record['name']}** ({size / 1024:.0f} KB)"
        if size >= 1024
        else (f"**{record['name']}** ({size} bytes)")
    )
    if record.get("kind") == "image":
        return f"{head}: an image. The AI assistant describes images when it is available."
    text = str(record.get("text") or "").strip()
    if not text:
        return f"{head}: {record.get('note') or 'its content cannot be read as text'}."
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    shown: list[str] = []
    used = 0
    for line in lines:
        if used + len(line) > PREVIEW_CHARACTERS and shown:
            break
        shown.append(line[:PREVIEW_CHARACTERS])
        used += len(line)
    rest = len(lines) - len(shown)
    words = len(text.split())
    body = "\n\n".join(shown)
    more = (
        f"\n\n… {rest} more {'line' if rest == 1 else 'lines'} ({words:,} words in all)."
        if rest
        else ""
    )
    return f"{head}, {words:,} words. It begins:\n\n{body}{more}"


def model_name(model) -> str:
    return str(getattr(model, "model", "") or "the language model")


class Copilot:
    def __init__(self, platform):
        self.platform = platform
        self.references = ReferenceIndex()
        #: The files attached to the question being answered, as the page shows them.
        self._files: list[dict] = []
        #: The same files with what was read from them, for an answer without the AI.
        self._read: list[dict] = []

    @request_budget
    def answer(
        self, body: ChatRequest, owner: str | None = None, actor: str = "Forecaster"
    ) -> dict:
        session: dict = (
            self.platform.repo.get("chat_session", body.session_id)
            if body.session_id
            else {"messages": [], "created_at": now(), "title": body.message[:80]}
        )
        if owner is not None:
            if body.session_id and session.get("owner") != owner:
                raise KeyError(body.session_id)
            session["owner"] = owner
        if body.edit_index is not None:
            # An earlier question edited: it and what followed are replaced.
            held = session["messages"]
            if body.edit_index >= len(held) or held[body.edit_index].get("role") != "user":
                raise ValueError("Only one of your own questions can be edited")
            session["messages"] = held[: body.edit_index]
        files = [Attachments(self.platform).get(i, owner) for i in body.attachment_ids]
        self._files = [public(f) for f in files]
        self._read = files
        fallback = None
        reason = None
        try:
            model = agent.chat_model(body.claude_model)
        except ValueError as exc:  # e.g. the Anthropic key is missing
            model, fallback = None, f"The language model is not configured ({exc})."
            reason = "no AI service is set up"
        if model is not None:
            previous = {} if body.reset_context else dict(session.get("context") or {})
            if body.forecast_id:
                previous["forecast_id"] = body.forecast_id
            if body.external_id:
                previous["external_id"] = body.external_id
            try:
                result = agent.answer(
                    self.platform,
                    model,
                    body.message,
                    session["messages"],
                    previous,
                    selection(body),
                    actor,
                    body.language,
                    for_model(files),
                )
                response = {**result, "created_at": now(), "grounding": GROUNDING}
                session["context"] = response["context"]
                agent.record_outcome(model_name(model), True)
                return self._save(body, session, response)
            except agent.Ungrounded as exc:
                fallback = (
                    "The language model quoted a figure that is not in the forecast, so the "
                    "checked answer is shown instead."
                )
                reason = plain_reason(exc)
                agent.record_outcome(model_name(model), False, reason)
            except (
                anthropic.APIError,
                httpx.HTTPError,
                ValueError,
                KeyError,
                TypeError,
                IndexError,
            ) as exc:
                fallback = (
                    "The language model could not answer just now, so the checked answer is "
                    f"shown instead ({type(exc).__name__})."
                )
                reason = plain_reason(exc)
                agent.record_outcome(model_name(model), False, reason, provider_said(exc))
        return self._fixed(body, session, fallback, reason)

    def _fixed(
        self, body: ChatRequest, session: dict, fallback: str | None, reason: str | None = None
    ) -> dict:
        if body.external_id:
            return self._fixed_comparison(body, session, fallback, reason)
        if self._read:
            return self._fixed_documents(body, session, fallback, reason)
        history = session["messages"]
        evidence = OperationalConversation(self.platform).compose(body, session)
        tools = {t["tool"] for t in evidence["tool_trace"]}
        references = self.references.search(body.message) if tools else []
        if "get_glossary" in tools:
            references = [cited(self.references.get("glossary")), *references[:2]]
        sentences = evidence.pop("sentences")
        if list(sentences) == ["help"]:
            # A general question ("what is love?") needs the language model itself, which
            # did not answer or is not set up.
            sentences = {"general": GENERAL_UNAVAILABLE}
        required = [key for key in REQUIRED_SENTENCES if key in sentences]
        rendered = render_grounded(body.message, sentences, references, history, required)
        if "get_bulletin_context" in tools and evidence.get("context", {}).get("forecast_id"):
            from backend.app.services.bulletins import BulletinService

            draft = BulletinService(self.platform).latest(evidence["context"]["forecast_id"])
            if draft is not None:  # the newest draft, as the tool-using answer shows it
                evidence["bulletin"] = agent.bulletin_card(draft)
                evidence["links"] = agent.bulletin_links(draft)
        response = {
            **rendered,
            **evidence,
            "fallback": fallback or rendered["fallback"],
            # Why the assistant did not answer, in words the page can show.
            "fallback_reason": reason,
            "kind": "forecast" if tools - {"get_glossary"} else "general",
            "evidence": list(dict.fromkeys(FIXED_EVIDENCE.get(t, "Forecast data") for t in tools)),
            "sources": references,
            "created_at": now(),
            "grounding": GROUNDING,
        }
        session["context"] = response["context"]
        return self._save(body, session, response)

    def _fixed_documents(
        self, body: ChatRequest, session: dict, fallback: str | None, reason: str | None
    ) -> dict:
        """The attached files as read, when the AI cannot answer about them: a question about
        a document should show the document, not this week's forecast."""
        response = {
            "text": "\n\n".join(document_preview(f) for f in self._read),
            "kind": "document",
            "evidence": ["Attached file" if len(self._read) == 1 else "Attached files"],
            "provider": "fixed",
            "fallback": fallback,
            "fallback_reason": reason,
            "tool_trace": [],
            "images": [],
            "links": [],
            "sources": [],
            "context": dict(session.get("context") or {}),
            "created_at": now(),
            "grounding": GROUNDING,
        }
        return self._save(body, session, response)

    def _fixed_comparison(
        self, body: ChatRequest, session: dict, fallback: str | None, reason: str | None
    ) -> dict:
        """An uploaded forecast's comparison in fixed sentences, when the AI does not answer."""
        from backend.app.services.external import ExternalForecasts, card, describe

        service = ExternalForecasts(self.platform)
        record = service.get(str(body.external_id))
        if record.get("verification_status") != "available":
            record = service.compare(record["id"])
        context = {**(session.get("context") or {}), "external_id": record["id"]}
        context.setdefault("mode", "operational")
        context.setdefault("country", "GHA")
        response = {
            "text": describe(record),
            "kind": "forecast",
            "evidence": ["Uploaded forecast comparison"],
            "provider": "fixed",
            "fallback": fallback,
            "fallback_reason": reason,
            "tool_trace": [{"tool": "compare_uploaded_forecast", "arguments": {}}],
            "images": [],
            "links": [],
            "sources": [],
            "comparison": card(record),
            "context": context,
            "created_at": now(),
            "grounding": GROUNDING,
        }
        session["context"] = context
        return self._save(body, session, response)

    def _save(self, body: ChatRequest, session: dict, response: dict) -> dict:
        question: dict = {"role": "user", "text": body.message, "created_at": now()}
        if self._files:
            question["attachments"] = self._files
        session["messages"] = [
            *session["messages"],
            question,
            {"role": "assistant", **json.loads(json.dumps(response, default=str))},
        ]
        session["updated_at"] = now()
        session.setdefault("title", body.message[:80])
        session.pop("archived_at", None)  # a conversation taken up again is back in the list
        record = self.platform.repo.save("chat_session", session, body.session_id)
        self.platform.repo.audit(
            "copilot_answer",
            "copilot",
            record["id"],
            {
                "tools": [t["tool"] for t in response["tool_trace"]],
                "provider": response["provider"],
                "agent_version": response.get("agent_version"),
            },
        )
        return {**response, "session_id": record["id"]}
