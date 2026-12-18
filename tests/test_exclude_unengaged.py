"""The unengaged exclusion (exclude_unengaged) on campaign tools."""

import pytest

import listmonk_mcp.server as server
from listmonk_mcp.client import ListmonkClient


class Client:
    """Fake Listmonk client that records requests and echoes stored campaign fields."""

    def __init__(self, stored_exclude: object = "echo", report_excluded: bool = True) -> None:
        self.create_request: dict[str, object] | None = None
        self.update_request: dict[str, object] | None = None
        self.estimate_calls: list[tuple[list[int], str, int]] = []
        # "echo" stores what was sent; an int forces that stored value; None omits the field
        # (a Listmonk server without the feature).
        self.stored_exclude = stored_exclude
        self.report_excluded = report_excluded

    def _stored(self, sent: object) -> dict[str, object]:
        if self.stored_exclude is None:
            return {}
        value = sent if self.stored_exclude == "echo" else self.stored_exclude
        return {"exclude_unengaged": value or 0}

    async def get_list(self, list_id: int) -> dict[str, object]:
        return {"data": {"id": list_id, "name": f"List {list_id}"}}

    async def create_campaign(self, **kwargs: object) -> dict[str, object]:
        self.create_request = kwargs
        return {"data": {"id": 101, **self._stored(kwargs.get("exclude_unengaged"))}}

    async def update_campaign(self, **kwargs: object) -> dict[str, object]:
        self.update_request = kwargs
        return {"data": {"id": kwargs["campaign_id"], **self._stored(kwargs.get("exclude_unengaged"))}}

    async def get_recipient_estimate(
        self, list_ids: list[int], campaign_type: str = "regular", exclude_unengaged: int = 0
    ) -> dict[str, object]:
        self.estimate_calls.append((list_ids, campaign_type, exclude_unengaged))
        data: dict[str, object] = {"count": 700}
        if self.report_excluded:
            data["excluded"] = 449 if exclude_unengaged else 0
        return {"data": data}


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> Client:
    fake = Client()
    monkeypatch.setattr(server, "get_client", lambda: fake)
    return fake


async def test_create_sends_setting_and_reports_skipped(client: Client) -> None:
    result = await server.create_campaign(
        name="Still interested", subject="Hi", lists=[626], daily_limit=100, exclude_unengaged=2
    )

    assert client.create_request is not None
    assert client.create_request["exclude_unengaged"] == 2
    assert client.estimate_calls == [([626], "regular", 2)]
    assert "Approx. 700 recipients; 449 unengaged subscribers will be skipped" in result
    # 700 - 449 = 251 to send at 100/day.
    assert "about 3 day(s)" in result
    assert "Skips unengaged subscribers (no opens or clicks in their last 2 campaigns)" in result


async def test_create_default_leaves_setting_out(client: Client) -> None:
    result = await server.create_campaign(name="News", subject="Hi", lists=[7])

    assert client.create_request is not None
    assert client.create_request["exclude_unengaged"] is None
    assert client.estimate_calls == [([7], "regular", 0)]
    assert "unengaged" not in result


@pytest.mark.parametrize("value", [-1, 11, True])
async def test_create_rejects_out_of_range(client: Client, value: int) -> None:
    result = await server.create_campaign(name="X", subject="Hi", lists=[7], exclude_unengaged=value)

    assert result.startswith("Error: exclude_unengaged must be 0")
    assert client.create_request is None


async def test_create_rejects_optin(client: Client) -> None:
    result = await server.create_campaign(
        name="X", subject="Confirm", lists=[7], type="optin", exclude_unengaged=2
    )

    assert result == "Error: exclude_unengaged only applies to regular campaigns, not opt-in campaigns."
    assert client.create_request is None


async def test_create_warns_when_server_lacks_feature(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = Client(stored_exclude=None, report_excluded=False)
    monkeypatch.setattr(server, "get_client", lambda: fake)

    result = await server.create_campaign(name="X", subject="Hi", lists=[7], exclude_unengaged=2)

    assert "Successfully created campaign" in result
    assert "did not confirm exclude_unengaged" in result


async def test_update_sends_setting_only_when_given(client: Client) -> None:
    result = await server.update_campaign(campaign_id=153, subject="New subject")

    assert client.update_request is not None
    assert client.update_request["exclude_unengaged"] is None
    assert result == "Successfully updated campaign 153"

    result = await server.update_campaign(campaign_id=153, exclude_unengaged=3)
    assert client.update_request["exclude_unengaged"] == 3
    assert "Skips unengaged subscribers (no opens or clicks in their last 3 campaigns)" in result

    result = await server.update_campaign(campaign_id=153, exclude_unengaged=0)
    assert client.update_request["exclude_unengaged"] == 0
    assert "Unengaged exclusion is off" in result


async def test_update_reports_value_kept_after_start(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = Client(stored_exclude=2)
    monkeypatch.setattr(server, "get_client", lambda: fake)

    result = await server.update_campaign(campaign_id=9, exclude_unengaged=0)

    assert "Listmonk kept exclude_unengaged at last 2 campaigns" in result
    assert "already started" in result


async def test_update_rejects_out_of_range(client: Client) -> None:
    result = await server.update_campaign(campaign_id=9, exclude_unengaged=11)

    assert result.startswith("Error: exclude_unengaged must be 0")
    assert client.update_request is None


async def test_estimate_reports_skipped(client: Client) -> None:
    result = await server.estimate_campaign_recipients(lists=[626], exclude_unengaged=2, daily_limit=100)

    assert client.estimate_calls == [([626], "regular", 2)]
    assert result == (
        "Approx. 700 recipients; 449 unengaged subscribers will be skipped; "
        "at 100/day this takes about 3 day(s)"
    )


async def test_estimate_without_setting_is_unchanged(client: Client) -> None:
    result = await server.estimate_campaign_recipients(lists=[626])

    assert result == "Approx. 700 recipients"


async def test_estimate_rejects_optin_and_range(client: Client) -> None:
    assert (await server.estimate_campaign_recipients(lists=[1], type="optin", exclude_unengaged=2)).startswith(
        "Error: exclude_unengaged only applies to regular"
    )
    assert (await server.estimate_campaign_recipients(lists=[1], exclude_unengaged=12)).startswith(
        "Error: exclude_unengaged must be 0"
    )
    assert client.estimate_calls == []


async def test_estimate_on_server_without_feature(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = Client(report_excluded=False)
    monkeypatch.setattr(server, "get_client", lambda: fake)

    result = await server.estimate_campaign_recipients(lists=[1], exclude_unengaged=2)

    assert result.startswith("Approx. 700 recipients (this Listmonk server doesn't report")


@pytest.mark.parametrize(
    ("campaign", "expected"),
    [
        ({}, ""),
        ({"exclude_unengaged": 0}, "\nExclude Unengaged: off"),
        (
            {"exclude_unengaged": 1},
            "\nExclude Unengaged: on, last 1 campaign (skips subscribers with no opens or clicks since then)",
        ),
        (
            {"exclude_unengaged": 2, "type": "optin"},
            "\nExclude Unengaged: on, last 2 campaigns (skips subscribers with no opens or clicks "
            "since then); not applied to opt-in campaigns",
        ),
    ],
)
def test_exclude_unengaged_line(campaign: dict[str, object], expected: str) -> None:
    assert server._exclude_unengaged_line(campaign) == expected


def test_format_estimate_with_no_one_skipped() -> None:
    assert server._format_estimate(10, None, 0) == "Approx. 10 recipients; no unengaged subscribers will be skipped"
    assert server._format_estimate(10, None, 1) == "Approx. 10 recipients; 1 unengaged subscriber will be skipped"


async def test_get_campaign_and_list_show_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    campaign = {"id": 153, "name": "Still", "status": "scheduled", "type": "regular",
                "lists": [{"id": 626}], "daily_limit": 0, "exclude_unengaged": 2, "body": "x"}

    class ReadClient:
        async def get_campaign(self, campaign_id: int) -> dict[str, object]:
            return {"data": campaign}

        async def get_campaigns(self, **kwargs: object) -> dict[str, object]:
            return {"data": {"results": [campaign, {**campaign, "id": 154, "exclude_unengaged": 0}], "total": 2}}

    monkeypatch.setattr(server, "get_client", lambda: ReadClient())

    detail = await server.get_campaign(153)
    assert "Exclude Unengaged: on, last 2 campaigns" in detail

    listing = await server.get_campaigns()
    lines = listing.splitlines()
    assert lines[1].endswith("| Skips unengaged (last 2)")
    assert "Skips unengaged" not in lines[2]


async def test_client_payloads(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, str, object, object]] = []

    async def fake_request(self: object, method: str, endpoint: str, params: object = None,
                           json_data: object = None) -> dict[str, object]:
        calls.append((method, endpoint, params, json_data))
        return {"data": {}}

    monkeypatch.setattr(ListmonkClient, "_request", fake_request)
    c = ListmonkClient.__new__(ListmonkClient)

    await c.get_recipient_estimate([4], "regular", 2)
    await c.get_recipient_estimate([4])
    await c.create_campaign(name="N", subject="S", lists=[4], exclude_unengaged=2)
    await c.update_campaign(9, lists=[4], exclude_unengaged=0)
    await c.update_campaign(9, lists=[4], subject="S")

    assert calls[0] == ("GET", "/api/campaigns/estimate", {"list_id": [4], "type": "regular", "exclude_unengaged": 2}, None)
    assert calls[1] == ("GET", "/api/campaigns/estimate", {"list_id": [4], "type": "regular"}, None)
    assert calls[2][3]["exclude_unengaged"] == 2  # type: ignore[index]
    # Each update reads the campaign first, to send its attribs back.
    puts = [c[3] for c in calls if c[0] == "PUT"]
    assert puts[0] == {"lists": [4], "attribs": {}, "exclude_unengaged": 0}
    assert puts[1] == {"lists": [4], "attribs": {}, "subject": "S"}
