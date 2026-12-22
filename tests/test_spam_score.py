"""The spam word score: check_spam_score, and the score in create/update replies."""

import asyncio
import json
from typing import Any

import httpx
import pytest

import listmonk_mcp.server as server
from listmonk_mcp.client import ListmonkAPIError, ListmonkClient
from listmonk_mcp.config import Config

SCORE = {
    "score": 3.91, "level": "high", "words": 384, "count": 15,
    "matches": [{"phrase": "get", "count": 14}, {"phrase": "act now", "count": 1}],
}


class Client:
    """Fake Listmonk client. PUT /api/campaigns/:id returns the stored campaign."""

    def __init__(self) -> None:
        self.campaign: dict[str, Any] = {
            "id": 7, "subject": "Saved subject", "body": "Saved body", "content_type": "markdown",
        }
        self.score: dict[str, Any] = dict(SCORE)
        self.error: Exception | None = None
        self.scored: list[tuple[str, str, str]] = []

    async def get_list(self, list_id: int) -> dict[str, Any]:
        return {"data": {"id": list_id, "name": "Test"}}

    async def get_recipient_estimate(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return {"data": {"count": 22}}

    async def get_campaign(self, campaign_id: int) -> dict[str, Any]:
        return {"data": dict(self.campaign)}

    async def create_campaign(self, **kwargs: Any) -> dict[str, Any]:
        body = kwargs["body"] or ""
        if kwargs["type"] == "optin":
            body = "<p>Confirm subscription</p>"
        return {"data": {"id": 7, "subject": kwargs["subject"], "body": body, "content_type": kwargs["content_type"]}}

    async def update_campaign(self, campaign_id: int, **kwargs: Any) -> dict[str, Any]:
        self.campaign.update({k: v for k, v in kwargs.items() if v is not None})
        return {"data": dict(self.campaign)}

    async def get_spam_score(self, subject: str, body: str, content_type: str) -> dict[str, Any]:
        self.scored.append((subject, body, content_type))
        if self.error:
            raise self.error
        return {"data": self.score}


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> Client:
    fake = Client()
    monkeypatch.setattr(server, "get_client", lambda: fake)
    return fake


async def test_check_draft(client: Client) -> None:
    result = await server.check_spam_score(subject="Hi", body="<p>Act now</p>")

    assert client.scored == [("Hi", "<p>Act now</p>", "richtext")]
    assert result == "Spam word score: 3.91% (high), 15 found in 384 words: get x14, act now."


async def test_check_saved_campaign(client: Client) -> None:
    await server.check_spam_score(campaign_id=7)
    await server.check_spam_score(campaign_id=7, body="New body")

    assert client.scored == [
        ("Saved subject", "Saved body", "markdown"),
        ("Saved subject", "New body", "markdown"),
    ]


async def test_check_needs_content(client: Client) -> None:
    assert "Error: Give a campaign_id" in await server.check_spam_score()
    assert client.scored == []


async def test_short_and_clean_emails(client: Client) -> None:
    client.score = {**SCORE, "words": 40, "score": 37.5}
    assert "The email is short" in await server.check_spam_score(body="x")

    client.score = {"score": 0, "level": "low", "words": 55, "count": 0, "matches": []}
    assert await server.check_spam_score(body="x") == "Spam word score: 0% (low), 0 found in 55 words."


@pytest.mark.parametrize("status", [404, 405])
async def test_check_on_older_server(client: Client, status: int) -> None:
    client.error = ListmonkAPIError("Method Not Allowed", status_code=status)
    assert "needs v6.2.0-kvs.15 or later" in await server.check_spam_score(body="x")


async def test_create_and_update_show_the_score(client: Client) -> None:
    client.score = {**SCORE, "matches": [{"phrase": f"w{i}", "count": 4 if i == 0 else 1} for i in range(12)]}
    created = await server.create_campaign(name="n", subject="Hi", lists=[1], content_type="html", body="Act now")
    updated = await server.update_campaign(7, subject="New subject")

    assert client.scored == [("Hi", "Act now", "html"), ("New subject", "Saved body", "markdown")]
    for reply in (created, updated):
        assert "\nSpam word score: 3.91% (high)" in reply
        assert reply.endswith("w9 and 2 more.")


@pytest.mark.parametrize("body", [None, "Act now"])
async def test_create_scores_generated_optin_message(client: Client, body: str | None) -> None:
    result = await server.create_campaign(name="n", subject="News", lists=[1], type="optin", body=body)
    assert client.scored == [("News", "<p>Confirm subscription</p>", "richtext")]
    assert "Spam word score" in result


@pytest.mark.parametrize("payload", [
    None, [], {"text": "<html>login</html>"}, {"data": None}, {"data": {}},
    {"data": {k: v for k, v in SCORE.items() if k != "score"}},
    {"data": {**SCORE, "score": 0, "level": "low"}},
    {"data": {**SCORE, "score": False}}, {"data": {**SCORE, "score": float("nan")}},
    {"data": {**SCORE, "level": "unknown"}}, {"data": {**SCORE, "words": "384"}},
    {"data": {**SCORE, "matches": [{"count": 15}]}}, {"data": {**SCORE, "matches": []}},
])
async def test_invalid_score_is_never_reported_as_clean(
    client: Client, monkeypatch: pytest.MonkeyPatch, payload: Any
) -> None:
    async def malformed(*args: Any) -> Any:
        return payload

    monkeypatch.setattr(client, "get_spam_score", malformed)
    reply = await server.check_spam_score(body="Act now")
    assert reply.startswith("Error:") and "0%" not in reply and "Traceback" not in reply
    created = await server.create_campaign(name="n", subject="Hi", lists=[1], body="Act now")
    assert created.startswith("Successfully created campaign") and "Spam word score" not in created
    assert await server.update_campaign(7, body="Act now") == "Successfully updated campaign 7"


async def test_missing_saved_content_is_not_scored_as_empty(client: Client) -> None:
    del client.campaign["body"]
    assert (await server.check_spam_score(campaign_id=7)).startswith("Error:")
    assert client.scored == []


@pytest.mark.parametrize("campaign_id", [None, 7])
async def test_transport_failure_is_a_tool_error(monkeypatch: pytest.MonkeyPatch, campaign_id: int | None) -> None:
    def timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("", request=request)

    client = ListmonkClient(Config(url="http://listmonk.test", username="u", password="p", max_retries=0))
    async with httpx.AsyncClient(transport=httpx.MockTransport(timeout)) as http:
        client._client = http
        monkeypatch.setattr(server, "get_client", lambda: client)
        reply = await server.check_spam_score(campaign_id=campaign_id, body="Act now")
        assert reply.startswith("Error:") and "timed out" in reply and "Traceback" not in reply


async def test_old_server_with_non_object_error_body(monkeypatch: pytest.MonkeyPatch) -> None:
    client = ListmonkClient(Config(url="http://listmonk.test", username="u", password="p"))
    transport = httpx.MockTransport(lambda request: httpx.Response(405, json=["Method Not Allowed"]))
    async with httpx.AsyncClient(transport=transport) as http:
        client._client = http
        monkeypatch.setattr(server, "get_client", lambda: client)
        assert "needs v6.2.0-kvs.15 or later" in await server.check_spam_score(body="Act now")


async def test_not_scored_without_content_changes(client: Client) -> None:
    await server.create_campaign(name="n", subject="Hi", lists=[1])
    await server.update_campaign(7, name="Renamed")
    assert client.scored == []


async def test_failed_score_does_not_hide_the_save(client: Client) -> None:
    client.error = ListmonkAPIError("Method Not Allowed", status_code=405)
    created = await server.create_campaign(name="n", subject="Hi", lists=[1], body="Act now")
    updated = await server.update_campaign(7, body="Act now")

    assert created.startswith("Successfully created campaign") and "Spam word" not in created
    assert updated == "Successfully updated campaign 7"


async def test_slow_score_does_not_hold_up_the_save(client: Client, monkeypatch: pytest.MonkeyPatch) -> None:
    async def slow(*args: Any) -> dict[str, Any]:
        await asyncio.sleep(60)
        return {"data": SCORE}

    monkeypatch.setattr(client, "get_spam_score", slow)
    monkeypatch.setattr(server, "_SPAM_SCORE_WAIT", 0.01)
    assert await server.update_campaign(7, body="Act now") == "Successfully updated campaign 7"


async def test_client_request() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"data": SCORE})

    c = ListmonkClient(Config(url="http://listmonk.test", username="u", password="p"))
    c._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    assert (await c.get_spam_score("Hi", "Body", "plain"))["data"] == SCORE

    assert (seen[0].method, seen[0].url.path) == ("POST", "/api/campaigns/spam-score")
    assert json.loads(seen[0].content) == {"subject": "Hi", "body": "Body", "content_type": "plain"}
