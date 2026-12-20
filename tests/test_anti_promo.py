"""The Gmail anti-promo text (anti_promo, anti_promo_ab) on campaign tools."""

import json
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest

import listmonk_mcp.server as server
from listmonk_mcp.client import ListmonkAPIError, ListmonkClient
from listmonk_mcp.config import Config


class Client:
    """Fake Listmonk client that follows the real API contract (cmd/campaigns.go,
    internal/core/campaigns.go, queries/campaigns.sql in KVSocial/listmonk):

    - GET /api/campaigns/:id has no anti_promo_status (only the list query fills it).
    - PUT /api/campaigns/:id merges onto the stored campaign, rejects past send
      times, and keeps the anti-promo settings of a started campaign.
    - PUT /api/campaigns/:id/status reads only "status". "running" on a campaign
      with a send time stores "scheduled". It returns the campaign as it was
      before, with only the status replaced.
    """

    def __init__(self, supports: bool = True, started: bool = False) -> None:
        self.supports = supports
        self.started = started
        self.campaign: dict[str, Any] = {
            "id": 153,
            "status": "draft",
            "content_type": "richtext",
            "lists": [{"id": 628, "name": "Test"}],
            "attribs": {"utm": "x"},
            "send_at": None,
            "anti_promo": False,
            "anti_promo_ab": False,
        }
        self.create_request: dict[str, Any] | None = None
        self.update_request: dict[str, Any] | None = None
        self.update_requests: list[dict[str, Any]] = []
        self.status_requests: list[str] = []
        self.anti_promo: dict[str, Any] = {"configured": True}
        self.ai_configured = True
        self.fail_update: str | None = None
        self.store_send_at: str | None = None  # a server that stores another time

    def _store(self, sent: dict[str, Any]) -> dict[str, Any]:
        if not self.supports:
            return {"id": self.campaign["id"]}
        if not self.started:
            if sent.get("anti_promo") is not None:
                self.campaign["anti_promo"] = sent["anti_promo"]
            if sent.get("anti_promo_ab") is not None:
                self.campaign["anti_promo_ab"] = sent["anti_promo_ab"]
            # Listmonk turns the A/B test off with the text.
            if not self.campaign["anti_promo"]:
                self.campaign["anti_promo_ab"] = False
        return dict(self.campaign)

    async def get_list(self, list_id: int) -> dict[str, Any]:
        return {"data": {"id": list_id, "name": f"List {list_id}"}}

    async def get_recipient_estimate(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return {"data": {"count": 22}}

    async def create_campaign(self, **kwargs: Any) -> dict[str, Any]:
        self.create_request = kwargs
        self.campaign["anti_promo"] = False
        self.campaign["anti_promo_ab"] = False
        return {"data": self._store(kwargs)}

    async def get_campaign(self, campaign_id: int) -> dict[str, Any]:
        return {"data": dict(self.campaign)}

    async def update_campaign(self, campaign_id: int, **kwargs: Any) -> dict[str, Any]:
        self.update_request = {"campaign_id": campaign_id, **kwargs}
        self.update_requests.append(self.update_request)
        if self.fail_update:
            raise ListmonkAPIError(self.fail_update, status_code=500)
        if self.campaign["status"] not in ("draft", "paused", "scheduled"):
            raise ListmonkAPIError("Cannot update a running or a finished campaign.", status_code=400)
        send_at = kwargs.get("send_at")
        if send_at is not None:
            if datetime.fromisoformat(send_at.replace("Z", "+00:00")) <= datetime.now(UTC):
                raise ListmonkAPIError("Invalid or past send_at date.", status_code=400)
            self.campaign["send_at"] = self.store_send_at or send_at
        return {"data": self._store(kwargs)}

    def _text_ready(self) -> bool:
        return self.anti_promo.get("status") == "ready" and not self.anti_promo.get("stale")

    async def schedule_campaign(self, campaign_id: int) -> dict[str, Any]:
        self.status_requests.append("scheduled")
        before = dict(self.campaign)
        if before["status"] not in ("draft", "paused"):
            raise ListmonkAPIError("Only draft campaigns can be scheduled.", status_code=400)
        if not before["send_at"]:
            raise ListmonkAPIError("A send_at date is needed to schedule the campaign.", status_code=400)
        if before["anti_promo"] and not self._text_ready() and not self.ai_configured:
            raise ListmonkAPIError("AI is not configured.", status_code=400)
        self.campaign["status"] = "scheduled"
        return {"data": {**before, "status": "scheduled"}}

    async def send_campaign(self, campaign_id: int) -> dict[str, Any]:
        self.status_requests.append("running")
        before = dict(self.campaign)
        if before["status"] not in ("draft", "paused"):
            raise ListmonkAPIError("Only paused and draft campaigns can be started.", status_code=400)
        if before["anti_promo"] and not self._text_ready() and not before["send_at"]:
            # Started before its text is ready: scheduled for now.
            self.campaign["send_at"] = datetime.now(UTC).isoformat()
            self.campaign["status"] = "scheduled"
            return {"data": {**before, "status": "scheduled"}}
        self.campaign["status"] = "scheduled" if before["send_at"] else "running"
        return {"data": {**before, "status": "running"}}

    async def get_campaign_anti_promo(self, campaign_id: int) -> dict[str, Any]:
        if isinstance(self.anti_promo, Exception):
            raise self.anti_promo
        return {"data": self.anti_promo}


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> Client:
    fake = Client()
    monkeypatch.setattr(server, "get_client", lambda: fake)
    return fake


async def test_create_turns_on_ab_test_by_default(client: Client) -> None:
    result = await server.create_campaign(name="Webinar", subject="Hi", lists=[628], anti_promo=True)

    assert client.create_request is not None
    assert client.create_request["anti_promo"] is True
    assert client.create_request["anti_promo_ab"] is True
    assert "Hidden anti-promo text is on, as an A/B test" in result
    assert "shows as 'scheduled'" in result


async def test_create_for_every_recipient_when_ab_is_off(client: Client) -> None:
    result = await server.create_campaign(
        name="Webinar", subject="Hi", lists=[628], anti_promo=True, anti_promo_ab=False
    )

    assert client.create_request is not None
    assert client.create_request["anti_promo"] is True
    assert client.create_request["anti_promo_ab"] is None
    assert "for every recipient (no A/B test)" in result


async def test_create_default_leaves_settings_out(client: Client) -> None:
    result = await server.create_campaign(name="News", subject="Hi", lists=[7])

    assert client.create_request is not None
    assert client.create_request["anti_promo"] is None
    assert client.create_request["anti_promo_ab"] is None
    assert "anti-promo" not in result.lower()


async def test_create_rejects_ab_without_text(client: Client) -> None:
    result = await server.create_campaign(name="X", subject="Hi", lists=[7], anti_promo_ab=True)

    assert result == "Error: anti_promo_ab (the A/B test) only applies when anti_promo is on."
    assert client.create_request is None


async def test_create_rejects_plain_text(client: Client) -> None:
    result = await server.create_campaign(
        name="X", subject="Hi", lists=[7], content_type="plain", anti_promo=True
    )

    assert result.startswith("Error: the anti-promo text only works with HTML campaigns")
    assert client.create_request is None


async def test_create_warns_when_server_lacks_feature(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = Client(supports=False)
    monkeypatch.setattr(server, "get_client", lambda: fake)

    result = await server.create_campaign(name="X", subject="Hi", lists=[7], anti_promo=True)

    assert "Successfully created campaign" in result
    assert "did not confirm anti_promo" in result


async def test_update_leaves_settings_alone_when_not_given(client: Client) -> None:
    result = await server.update_campaign(campaign_id=153, subject="New subject")

    assert client.update_request is not None
    assert client.update_request["anti_promo"] is None
    assert client.update_request["anti_promo_ab"] is None
    assert result == "Successfully updated campaign 153"


async def test_update_turning_on_starts_ab_test(client: Client) -> None:
    result = await server.update_campaign(campaign_id=153, anti_promo=True)

    assert client.update_request is not None
    assert client.update_request["anti_promo_ab"] is True
    assert "as an A/B test" in result


async def test_update_keeps_ab_choice_when_already_on(client: Client) -> None:
    client.campaign.update(anti_promo=True, anti_promo_ab=False)

    result = await server.update_campaign(campaign_id=153, anti_promo=True)

    assert client.update_request is not None
    assert client.update_request["anti_promo_ab"] is None
    assert "for every recipient (no A/B test)" in result


async def test_update_turns_off(client: Client) -> None:
    client.campaign.update(anti_promo=True, anti_promo_ab=True)

    result = await server.update_campaign(campaign_id=153, anti_promo=False)

    assert client.update_request is not None
    assert client.update_request["anti_promo"] is False
    assert result.endswith("Anti-promo text is off")


async def test_update_rejects_ab_when_text_is_off(client: Client) -> None:
    result = await server.update_campaign(campaign_id=153, anti_promo_ab=True)

    assert result.startswith("Error: anti_promo_ab")
    assert client.update_request is None

    result = await server.update_campaign(campaign_id=153, anti_promo=False, anti_promo_ab=True)
    assert result.startswith("Error: anti_promo_ab")
    assert client.update_request is None


async def test_update_rejects_plain_text_campaign(client: Client) -> None:
    client.campaign["content_type"] = "plain"

    result = await server.update_campaign(campaign_id=153, anti_promo=True)

    assert result.startswith("Error: the anti-promo text only works with HTML campaigns")
    assert client.update_request is None


async def test_update_reports_started_campaign_kept_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = Client(started=True)
    monkeypatch.setattr(server, "get_client", lambda: fake)

    result = await server.update_campaign(campaign_id=153, anti_promo=True)

    assert "kept the anti-promo settings because the campaign has already started" in result


def _future(hours: int = 24) -> str:
    when = datetime.now(UTC).replace(microsecond=0) + timedelta(hours=hours)
    return when.isoformat().replace("+00:00", "Z")


# Scheduling (send_at is saved with a campaign update; the status endpoint ignores it)


async def test_schedule_fresh_draft(client: Client) -> None:
    when = _future()

    result = await server.schedule_campaign(153, when)

    assert result == f"Successfully scheduled campaign 153 for {when}"
    assert client.update_request is not None
    assert client.update_request["send_at"] == when
    assert client.status_requests == ["scheduled"]
    assert client.campaign["status"] == "scheduled"
    assert client.campaign["send_at"] == when


async def test_schedule_replaces_existing_time(client: Client) -> None:
    old, new = _future(8), _future(15)
    client.campaign.update(status="scheduled", send_at=old)

    result = await server.schedule_campaign(153, new)

    assert result == f"Successfully scheduled campaign 153 for {new} (was {old})"
    assert client.campaign["send_at"] == new
    # Already scheduled: the new time is enough, no status change.
    assert client.status_requests == []


async def test_schedule_accepts_other_timezones(client: Client) -> None:
    when = datetime.now(UTC).replace(microsecond=0) + timedelta(days=1)
    local = when.astimezone(datetime.now(UTC).astimezone().tzinfo).isoformat()

    result = await server.schedule_campaign(153, local)

    assert result.startswith("Successfully scheduled campaign 153 for ")
    assert client.campaign["send_at"] == when.isoformat().replace("+00:00", "Z")


@pytest.mark.parametrize(
    ("send_at", "error"),
    [
        ("next tuesday", "is not an ISO 8601 time"),
        ("2030-01-01T10:00:00", "has no timezone"),
        ("2020-01-01T10:00:00Z", "is in the past"),
    ],
)
async def test_schedule_rejects_bad_times(client: Client, send_at: str, error: str) -> None:
    result = await server.schedule_campaign(153, send_at)

    assert result.startswith("Error: send_at") and error in result
    assert client.update_requests == [] and client.status_requests == []


async def test_schedule_reports_failed_save(client: Client) -> None:
    client.fail_update = "database is down"

    result = await server.schedule_campaign(153, _future())

    assert result.startswith("Error:") and "database is down" in result
    assert "draft" in result and "no send time" in result
    assert client.status_requests == []
    assert client.campaign["status"] == "draft"


async def test_schedule_reports_different_stored_time(client: Client) -> None:
    client.store_send_at = _future(8)

    result = await server.schedule_campaign(153, _future(15))

    assert result.startswith("Error:") and client.store_send_at in result and "draft" in result
    assert client.status_requests == []


async def test_schedule_reports_failed_status_change(client: Client) -> None:
    client.campaign["anti_promo"] = True
    client.ai_configured = False
    when = _future()

    result = await server.schedule_campaign(153, when)

    assert result.startswith("Error:") and when in result
    assert "AI is not configured" in result and "draft" in result


@pytest.mark.parametrize("lost", ["status", "reschedule", "draft_time", "verification"])
async def test_schedule_lost_response(monkeypatch: pytest.MonkeyPatch, lost: str) -> None:
    """Exercise the HTTP client, including its normal transport retry settings."""
    when = _future()
    campaign = {
        "status": "scheduled" if lost == "reschedule" else "draft",
        "send_at": _future(2),
        "lists": [{"id": 4}],
    }
    writes: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/lists/4":
            return httpx.Response(200, json={"data": {"id": 4}})
        if request.method == "PUT":
            step = "status" if request.url.path.endswith("/status") else "time"
            writes.append(step)
            if step == "status":
                if campaign["status"] == "scheduled":
                    return httpx.Response(400, json={"message": "Already scheduled"})
                campaign["status"] = "scheduled"
            else:
                campaign["send_at"] = json.loads(request.content)["send_at"]
            if (step == "status" and lost == "status") or (
                step == "time" and lost in ("reschedule", "draft_time")
            ):
                raise httpx.ReadTimeout("reply lost after commit", request=request)
        elif lost == "verification" and "status" in writes:
            return httpx.Response(503, json={"message": "read unavailable"})
        return httpx.Response(200, json={"data": campaign})

    client = ListmonkClient(Config(url="https://test.invalid", username="test", password="test", max_retries=1))
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
        client._client = http
        monkeypatch.setattr(server, "get_client", lambda: client)
        result = await server.schedule_campaign(153, when)

    assert writes == (["time"] if lost in ("reschedule", "draft_time") else ["time", "status"])
    if lost == "verification":
        assert "could not verify" in result and "before retrying" in result
    elif lost == "draft_time":
        assert result.startswith("Error:") and "draft" in result and when in result
    else:
        assert result.startswith(f"Successfully scheduled campaign 153 for {when}")


async def test_reschedule_failure_reports_live_schedule(client: Client) -> None:
    old = _future(8)
    client.campaign.update(status="scheduled", send_at=old)
    client.fail_update = "save failed"
    result = await server.schedule_campaign(153, _future(15))
    assert result.startswith("Error:") and old in result and "scheduled" in result
    assert "was not scheduled" not in result


async def test_schedule_rejects_running_campaign(client: Client) -> None:
    client.campaign["status"] = "running"

    result = await server.schedule_campaign(153, _future())

    assert result.startswith("Error: campaign 153 is running")
    assert client.update_requests == []


async def test_schedule_with_anti_promo(client: Client) -> None:
    client.campaign["anti_promo"] = True
    client.anti_promo = {"status": "running", "held": True}

    result = await server.schedule_campaign(153, _future())
    assert "being written" in result and "waits" in result

    client.campaign.update(status="draft")
    client.anti_promo = {"configured": True, "status": "ready", "stale": False}
    result = await server.schedule_campaign(153, _future(30))
    assert result.endswith("Anti-promo text: ready")


@pytest.mark.parametrize(("state", "expected"), [
    ({"status": "failed", "held": True, "error": "no room"}, "failed: no room"),
    ({"status": "pending"}, "queued"),
    ({"status": "ready", "stale": True}, "out of date"),
    ({"configured": True}, "not written yet"),
    ({"configured": False}, "AI is not set up"),
    (ListmonkAPIError("HTTP 503", status_code=503), "status unavailable"),
])
async def test_schedule_reports_actual_generation_state(client: Client, state: Any, expected: str) -> None:
    client.campaign.update(status="scheduled", anti_promo=True)
    client.anti_promo = state
    result = await server.schedule_campaign(153, _future())
    assert result.startswith("Successfully scheduled") and expected in result
    assert "being written" not in result


async def test_schedule_keeps_campaign_settings(client: Client) -> None:
    await server.schedule_campaign(153, _future())

    assert client.update_request is not None
    assert set(client.update_request) == {"campaign_id", "send_at", "expected_list_ids"}
    assert client.update_request["expected_list_ids"] == frozenset({628})
    assert client.campaign["anti_promo"] is False
    assert client.campaign["lists"] == [{"id": 628, "name": "Test"}]


async def test_client_update_sends_back_lists_and_attribs(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, str, object]] = []
    stored = {"id": 9, "lists": [{"id": 4}, {"id": 5}], "attribs": {"utm": "x"}}

    async def fake_request(self: object, method: str, endpoint: str, params: object = None,
                           json_data: object = None, *, retry: bool = True) -> dict[str, object]:
        assert retry == (method == "GET")
        calls.append((method, endpoint, json_data))
        return {"data": stored}

    monkeypatch.setattr(ListmonkClient, "_request", fake_request)
    c = ListmonkClient.__new__(ListmonkClient)

    await c.update_campaign(9, send_at="2030-01-01T10:00:00Z")
    await c.schedule_campaign(9)

    assert calls[1] == ("PUT", "/api/campaigns/9",
                        {"lists": [4, 5], "attribs": {"utm": "x"}, "send_at": "2030-01-01T10:00:00Z"})
    assert calls[2] == ("PUT", "/api/campaigns/9/status", {"status": "scheduled"})


# Sending: the MCP reports what Listmonk stored, not what was asked for


async def test_send_now(client: Client) -> None:
    assert await server.send_campaign(153) == "Campaign 153 is running."
    assert client.campaign["status"] == "running"


async def test_send_with_saved_send_time_reports_schedule(client: Client) -> None:
    when = _future(8)
    client.campaign["send_at"] = when

    result = await server.send_campaign(153)

    assert result.startswith(f"Campaign 153 was not sent now: it has a saved send time, {when}")
    assert client.campaign["status"] == "scheduled"


async def test_send_waits_for_anti_promo_text(client: Client) -> None:
    client.campaign["anti_promo"] = True
    client.anti_promo = {"status": "pending", "held": True}

    result = await server.send_campaign(153)

    assert "queued" in result and "waits" in result


async def test_send_reports_failed_generation(client: Client) -> None:
    client.campaign["anti_promo"] = True
    client.anti_promo = {"status": "failed", "held": True, "error": "bad key"}
    result = await server.send_campaign(153)
    assert "failed: bad key" in result and "will send" not in result


async def test_send_with_ready_anti_promo_text(client: Client) -> None:
    client.campaign["anti_promo"] = True
    client.anti_promo = {"configured": True, "status": "ready", "stale": False}

    assert await server.send_campaign(153) == "Campaign 153 is running."


async def test_send_reports_listmonk_error(client: Client) -> None:
    client.campaign["status"] = "finished"

    result = await server.send_campaign(153)

    assert result.startswith("Error:") and "can be started" in result


# get_campaign: the text's real status, from the anti-promo endpoint


async def test_get_campaign_exposes_time_for_schedule_verification(client: Client) -> None:
    when = _future()
    client.campaign.update(status="scheduled", send_at=when)
    result = await server.get_campaign(153)
    assert "Status: scheduled" in result and f"Saved send time: {when}" in result


@pytest.mark.parametrize(
    ("anti_promo", "want"),
    [
        ({"configured": True}, "text: not written yet; it is written when the campaign is sent or scheduled"),
        ({"configured": False}, "AI is not set up on this Listmonk server"),
        ({"configured": True, "status": "pending"}, "text: queued to be written"),
        ({"configured": True, "status": "running", "progress": {"step": "writing"}}, "text: being written (writing)"),
        ({"configured": True, "status": "ready", "stale": False}, "text: ready\n"),
        ({"configured": True, "status": "failed", "error": "bad key"}, "text: failed: bad key. It is tried again"),
        ({"configured": True, "status": "ready", "stale": True}, "text: ready, but out of date"),
        ({"configured": True, "status": "running", "held": True}, "waits for this text before it sends"),
    ],
)
async def test_get_campaign_shows_text_status(client: Client, anti_promo: dict[str, Any], want: str) -> None:
    client.campaign.update(name="Webinar", subject="Hi", anti_promo=True, anti_promo_ab=True)
    client.anti_promo = anti_promo

    result = await server.get_campaign(153)

    assert "Anti-promo: on, A/B test, half the recipients get the hidden text; " in result
    assert want in result


async def test_get_campaign_status_unavailable(client: Client) -> None:
    client.campaign["anti_promo"] = True
    client.anti_promo = ListmonkAPIError("HTTP 404", status_code=404)  # type: ignore[assignment]

    result = await server.get_campaign(153)

    assert "text: status unavailable (HTTP 404)" in result
    assert "not written yet" not in result


async def test_get_campaign_off_and_unsupported(client: Client) -> None:
    assert "Anti-promo: off" in await server.get_campaign(153)

    for key in ("anti_promo", "anti_promo_ab"):
        del client.campaign[key]
    assert "Anti-promo" not in await server.get_campaign(153)


# get_campaign_anti_promo


async def test_get_campaign_anti_promo_formats_status_stats_and_halves(client: Client) -> None:
    client.campaign["status"] = "finished"
    client.anti_promo = {
        "configured": True,
        "status": "ready",
        "html": "<p>Hidden essay</p>",
        "stats": {
            "words": 3543, "flagged": 15, "rewritten": 14, "remaining": 1,
            "trimmed": 0, "duration_ms": 90240,
            "writer_model": "deepseek/deepseek-v4.1-flash-1017",
        },
        "stale": False,
        "held": False,
        "ab": [
            {"with_text": False, "delivered": 12, "opens": 6, "clicks": 1, "bounces": 0, "complaints": 0},
            {"with_text": True, "delivered": 10, "opens": 8, "clicks": 2, "bounces": 0, "complaints": 0},
        ],
    }

    result = await server.get_campaign_anti_promo(204)

    assert "Status: ready" in result
    assert "3,543 words; 14 of 15 flagged sentences rewritten, 1 left; written in 90 s" in result
    lines = result.splitlines()
    with_i = next(i for i, line in enumerate(lines) if line.startswith("- With text"))
    without_i = next(i for i, line in enumerate(lines) if line.startswith("- Without text"))
    assert with_i < without_i
    assert lines[with_i] == (
        "- With text: 10 delivered; opens 8 (80.0%); clicks 2 (20.0%); "
        "spam complaints 0 (0.0%); bounces 0"
    )
    assert "Bounces are a count, not a rate" in result
    assert "will change" not in result
    assert "Hidden essay" not in result

    assert "<p>Hidden essay</p>" in await server.get_campaign_anti_promo(204, include_text=True)


@pytest.mark.parametrize(
    ("half", "want", "note"),
    [
        # Zero deliveries: no rates at all.
        ({"delivered": 0, "opens": 0, "clicks": 0, "bounces": 0, "complaints": 0},
         "0 delivered; opens 0; clicks 0; spam complaints 0; bounces 0", False),
        # More bounces than deliveries: a count, never "200%".
        ({"delivered": 1, "opens": 1, "clicks": 0, "bounces": 2, "complaints": 0},
         "1 delivered; opens 1 (100.0%); clicks 0 (0.0%); spam complaints 0 (0.0%); bounces 2", False),
        # Missing delivery events: more opens than deliveries.
        ({"delivered": 3, "opens": 7, "clicks": 1, "bounces": 0, "complaints": 0},
         "3 delivered; opens 7; clicks 1 (33.3%)", True),
        ({"delivered": 0, "opens": 4, "clicks": 0, "bounces": 1, "complaints": 0},
         "0 delivered; opens 4; clicks 0; spam complaints 0; bounces 1", True),
    ],
)
async def test_ab_rates(client: Client, half: dict[str, Any], want: str, note: bool) -> None:
    client.campaign["status"] = "finished"
    client.anti_promo = {"configured": True, "status": "ready", "ab": [{"with_text": True, **half}]}

    result = await server.get_campaign_anti_promo(153)

    assert "%)" not in result.split("bounces")[-1].splitlines()[0]
    assert want in result
    assert ("some delivery events are missing" in result) is note


async def test_ab_partially_sent(client: Client) -> None:
    client.campaign["status"] = "running"
    client.anti_promo = {"configured": True, "status": "ready", "ab": [
        {"with_text": True, "delivered": 5, "opens": 1, "clicks": 0, "bounces": 0, "complaints": 0},
    ]}

    result = await server.get_campaign_anti_promo(153)

    assert "The campaign is running, not finished, so these numbers will change." in result


async def test_get_campaign_anti_promo_before_and_during_writing(client: Client) -> None:
    client.anti_promo = {"configured": False}
    result = await server.get_campaign_anti_promo(204)
    assert "AI is not set up" in result
    assert "not written yet" in result

    client.anti_promo = {
        "configured": True, "status": "running", "elapsed_seconds": 40, "held": True,
        "progress": {"step": "rewriting", "done": 5, "total": 21},
    }
    result = await server.get_campaign_anti_promo(204)
    assert "Status: being written (rewriting, 5 of 21 sentences), 40 s so far" in result
    assert "waits for this text before it sends" in result
