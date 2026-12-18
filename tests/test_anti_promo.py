"""The Gmail anti-promo text (anti_promo, anti_promo_ab) on campaign tools."""

from typing import Any

import pytest

import listmonk_mcp.server as server


class Client:
    """Fake Listmonk client that records requests and stores campaign fields like Listmonk."""

    def __init__(self, supports: bool = True, started: bool = False) -> None:
        self.supports = supports
        self.started = started
        self.campaign: dict[str, Any] = {
            "id": 153,
            "status": "draft",
            "content_type": "richtext",
            "anti_promo": False,
            "anti_promo_ab": False,
        }
        self.create_request: dict[str, Any] | None = None
        self.update_request: dict[str, Any] | None = None
        self.anti_promo: dict[str, Any] = {}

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

    async def update_campaign(self, **kwargs: Any) -> dict[str, Any]:
        self.update_request = kwargs
        return {"data": self._store(kwargs)}

    async def send_campaign(self, campaign_id: int) -> dict[str, Any]:
        status = "scheduled" if self.campaign["anti_promo"] else "running"
        return {"data": {**self.campaign, "status": status}}

    async def schedule_campaign(self, campaign_id: int, send_at: str) -> dict[str, Any]:
        return {"data": {**self.campaign, "status": "scheduled"}}

    async def get_campaign_anti_promo(self, campaign_id: int) -> dict[str, Any]:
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


async def test_send_says_campaign_waits_for_text(client: Client) -> None:
    assert await server.send_campaign(153) == "Successfully sent campaign 153"

    client.campaign["anti_promo"] = True
    result = await server.send_campaign(153)
    assert "will send as soon as its anti-promo text is ready" in result

    result = await server.schedule_campaign(153, "2026-12-25T10:00:00Z")
    assert "anti-promo text is being written now" in result


async def test_get_campaign_shows_setting(client: Client) -> None:
    client.campaign.update(
        name="Webinar", subject="Hi", lists=[], anti_promo=True, anti_promo_ab=True,
        anti_promo_status="running",
    )

    result = await server.get_campaign(153)
    assert "Anti-promo: on, A/B test, half the recipients get the hidden text; text: running" in result


async def test_get_campaign_anti_promo_formats_status_stats_and_halves(client: Client) -> None:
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
    assert "opens 8 (80.0%)" in lines[with_i]
    assert "Hidden essay" not in result

    assert "<p>Hidden essay</p>" in await server.get_campaign_anti_promo(204, include_text=True)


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
