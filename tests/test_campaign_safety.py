"""Campaign writes through the real HTTP client, with no external network."""

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest

import listmonk_mcp.server as server
from listmonk_mcp.client import ListmonkClient
from listmonk_mcp.config import Config


def future() -> str:
    return (datetime.now(UTC) + timedelta(days=1)).isoformat().replace("+00:00", "Z")


async def run_tool(
    monkeypatch: pytest.MonkeyPatch,
    handle: Callable[[httpx.Request], httpx.Response],
    when: str | None = None,
) -> str:
    client = ListmonkClient(
        Config(
            url="https://test.invalid", username="test", password="test", max_retries=1
        )
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
        client._client = http
        monkeypatch.setattr(server, "get_client", lambda: client)
        if when is not None:
            return await server.schedule_campaign(153, when)
        return await server.send_campaign(153)


@pytest.mark.parametrize("initial", ["draft", "paused", "scheduled"])
@pytest.mark.parametrize("denial", [403, 404, 503, "wrong_id"])
async def test_no_write_when_one_list_is_inaccessible(
    monkeypatch: pytest.MonkeyPatch, initial: str, denial: int | str
) -> None:
    checked = []
    writes = []

    def handle(request: httpx.Request) -> httpx.Response:
        if request.method != "GET":
            writes.append(request.url.path)
        if request.url.path.startswith("/api/lists/"):
            list_id = int(request.url.path.split("/")[-1])
            checked.append(list_id)
            if list_id == 42 and isinstance(denial, int):
                return httpx.Response(denial, json={"message": "unavailable"})
            return httpx.Response(200, json={"data": {"id": 17}})
        return httpx.Response(
            200,
            json={
                "data": {
                    "status": initial,
                    "lists": [{"id": 17}, {"id": 42}],
                    "send_at": None,
                }
            },
        )

    result = await run_tool(monkeypatch, handle, future())
    assert writes == []
    assert checked == [17, 42]
    assert result.startswith("Error:") and "42" in result


@pytest.mark.parametrize(
    "lists", [None, [], [{}], [{"id": None}], [{"id": True}], [{"id": 7}, {"id": 7}]]
)
async def test_invalid_audience_stops_before_any_write(
    monkeypatch: pytest.MonkeyPatch, lists: Any
) -> None:
    calls = []

    def handle(request: httpx.Request) -> httpx.Response:
        calls.append(request.method)
        return httpx.Response(200, json={"data": {"status": "draft", "lists": lists}})

    result = await run_tool(monkeypatch, handle, future())
    assert calls == ["GET"]
    assert "cannot verify the audience" in result


@pytest.mark.parametrize("change", ["before_save", "saved", "readback", "reordered"])
async def test_check_audience_at_each_step(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    when = future()
    campaign: dict[str, Any] = {
        "lists": [{"id": 17}, {"id": 42}],
        "status": "draft",
        "send_at": None,
    }
    reads = 0
    writes = []

    def handle(request: httpx.Request) -> httpx.Response:
        nonlocal reads
        if request.url.path.startswith("/api/lists/"):
            return httpx.Response(
                200, json={"data": {"id": int(request.url.path.split("/")[-1])}}
            )
        if request.method == "GET":
            reads += 1
            if change == "before_save" and reads == 2:
                campaign["lists"].append({"id": 88})
            if change == "readback" and campaign["status"] == "scheduled":
                campaign["lists"].pop()
        elif request.url.path.endswith("/status"):
            writes.append("status")
            campaign["status"] = "scheduled"
        else:
            writes.append("time")
            assert sorted(json.loads(request.content)["lists"]) == [17, 42]
            campaign["send_at"] = when
            if change == "saved":
                campaign["lists"].pop()
            if change == "reordered":
                campaign["lists"].reverse()
        return httpx.Response(200, json={"data": campaign})

    result = await run_tool(monkeypatch, handle, when)
    if change == "reordered":
        assert result.startswith("Successfully scheduled")
        assert writes == ["time", "status"]
    else:
        assert result.startswith("Error:") and "audience" in result.lower()
        assert (
            writes
            == {"before_save": [], "saved": ["time"], "readback": ["time", "status"]}[
                change
            ]
        )
        if change == "readback":
            assert "scheduled" in result


@pytest.mark.parametrize(
    "status",
    [
        "running",
        "finished",
        "scheduled",
        "draft",
        "paused",
        "cancelled",
        "unavailable",
        "missing",
        "unknown",
    ],
)
async def test_send_timeout_reads_status_without_replaying(
    monkeypatch: pytest.MonkeyPatch, status: str
) -> None:
    when = future()
    calls = []

    def handle(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        if request.method == "PUT":
            assert json.loads(request.content) == {"status": "running"}
            raise httpx.ReadTimeout("response lost", request=request)
        if status == "unavailable":
            return httpx.Response(503, json={"message": "unavailable"})
        if status == "missing":
            return httpx.Response(200, json={"data": {}})
        return httpx.Response(200, json={"data": {"status": status, "send_at": when}})

    result = await run_tool(monkeypatch, handle)
    assert calls == [
        ("PUT", "/api/campaigns/153/status"),
        ("GET", "/api/campaigns/153"),
    ]
    if status in ("unavailable", "missing", "unknown"):
        assert "could not verify" in result and "before retrying" in result
    else:
        assert status in result
        if status == "scheduled":
            assert when in result
        if status in ("running", "finished"):
            assert not result.startswith("Error:")
        if status in ("draft", "paused", "cancelled"):
            assert "before retrying" in result


@pytest.mark.parametrize("reply", [200, 408, 502])
async def test_send_warns_when_readback_fails(
    monkeypatch: pytest.MonkeyPatch, reply: int
) -> None:
    calls = []

    def handle(request: httpx.Request) -> httpx.Response:
        calls.append(request.method)
        if request.method == "PUT":
            return httpx.Response(reply, json={"data": {"status": "running"}})
        return httpx.Response(503, json={"message": "temporarily unavailable"})

    result = await run_tool(monkeypatch, handle)
    assert calls == ["PUT", "GET"]
    assert "could not verify" in result and "before retrying" in result
