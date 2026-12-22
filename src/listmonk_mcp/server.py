"""Listmonk MCP Server using FastMCP framework."""

import asyncio
import logging
import re
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

import typer
from mcp.server import FastMCP
from pydantic import ValidationError

from .client import ListmonkAPIError, ListmonkClient, campaign_list_ids, create_client
from .config import Config, load_config, validate_config
from .exceptions import safe_execute_async
from .models import SpamScore

# Global state
_client: ListmonkClient | None = None
_config: Config | None = None

# Setup logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: Any) -> Any:
    """Server lifespan context manager."""
    global _client, _config

    try:
        # Load and validate configuration
        _config = load_config()
        validate_config()

        logger.info(f"Connecting to Listmonk at {_config.url}")

        # Create and connect client
        _client = await create_client(_config)

        logger.info("Listmonk MCP Server started successfully")
        yield

    except Exception as e:
        logger.error(f"Failed to start server: {e}")
        raise
    finally:
        # Cleanup
        if _client:
            await _client.close()
            logger.info("Listmonk client disconnected")


# Create a basic MCP server just for decorator registration (no lifespan)
mcp = FastMCP("Listmonk MCP Server")


def create_production_server() -> FastMCP:
    """Create the production MCP server with lifespan management."""
    # Create a new server with the same tools but with lifespan
    production_server = FastMCP("Listmonk MCP Server", lifespan=lifespan)

    # Copy all registered tools from the decorator server to production server
    # Access the tool manager to copy tools properly
    if hasattr(mcp, '_tool_manager') and hasattr(mcp._tool_manager, '_tools'):
        for tool_name, tool_func in mcp._tool_manager._tools.items():
            production_server._tool_manager._tools[tool_name] = tool_func

    return production_server


def get_client() -> ListmonkClient:
    """Get the global Listmonk client."""
    if _client is None:
        raise RuntimeError("Listmonk client not initialized")
    return _client


def get_config() -> Config:
    """Get the global configuration."""
    if _config is None:
        raise RuntimeError("Configuration not loaded")
    return _config


def _extract_list_page(
    result: dict[str, Any],
    requested_page: int,
    requested_per_page: int
) -> tuple[list[dict[str, Any]], int, int, int]:
    """Extract list results and pagination metadata from a Listmonk response."""
    data = result.get("data", {})
    if isinstance(data, dict):
        raw_lists = data.get("results", [])
        total = data.get("total", len(raw_lists))
        page = data.get("page", requested_page)
        per_page = data.get("per_page", requested_per_page)
    else:
        raw_lists = data
        total = len(raw_lists) if isinstance(raw_lists, list) else 0
        page = requested_page
        per_page = requested_per_page

    if not isinstance(raw_lists, list):
        raw_lists = []

    lists = [item for item in raw_lists if isinstance(item, dict)]
    return lists, int(total), int(page), int(per_page)


def _format_list_results(
    result: dict[str, Any],
    requested_page: int,
    requested_per_page: int,
    query: str | None = None
) -> str:
    """Format a paginated list response for an MCP tool."""
    lists, total, page, per_page = _extract_list_page(
        result,
        requested_page=requested_page,
        requested_per_page=requested_per_page
    )
    scope = f" matching '{query}'" if query else ""

    if not lists:
        return f"No mailing lists found{scope}. Total matching lists: {total}."

    list_items = []
    for lst in lists:
        list_items.append(
            f"- ID: {lst.get('id')} | {lst.get('name')} | "
            f"UUID: {lst.get('uuid')} | "
            f"Subscribers: {lst.get('subscriber_count', 0)} | "
            f"Status: {lst.get('status', 'unknown')} | "
            f"Type: {lst.get('type', 'unknown')}"
        )

    return (
        f"Found {total} mailing lists{scope} "
        f"(showing {len(lists)} on page {page}, {per_page} per page):\n"
        + "\n".join(list_items)
    )


# Health Check Tool
@mcp.tool()
async def check_listmonk_health() -> str:
    """Check if Listmonk server is healthy and accessible."""
    async def _check_health_logic() -> str:
        client = get_client()
        health_data = await client.health_check()
        config = get_config()

        return f"Listmonk server is healthy at {config.url}. Health data: {health_data}"

    return await safe_execute_async(_check_health_logic)  # type: ignore[no-any-return]


# Subscriber Management Tools
@mcp.tool()
async def add_subscriber(
    email: str,
    name: str,
    lists: list[int],
    status: str = "enabled",
    attributes: dict[str, Any] | None = None,
    preconfirm: bool = False
) -> str:
    """
    Add a new subscriber to Listmonk.

    Args:
        email: Subscriber email address
        name: Subscriber name
        lists: List of mailing list IDs to subscribe to
        status: Subscriber status (enabled, disabled, blocklisted)
        attributes: Custom subscriber attributes
        preconfirm: Whether to preconfirm subscriptions
    """
    async def _add_subscriber_logic() -> str:
        client = get_client()
        result = await client.create_subscriber(
            email=email,
            name=name,
            status=status,
            lists=lists,
            attribs=attributes or {},
            preconfirm_subscriptions=preconfirm
        )

        subscriber_data = result.get("data", {})
        subscriber_id = subscriber_data.get("id", "unknown")
        return f"Successfully added subscriber: {email} (ID: {subscriber_id})"

    return await safe_execute_async(_add_subscriber_logic)  # type: ignore[no-any-return]


@mcp.tool()
async def update_subscriber(
    subscriber_id: int,
    email: str | None = None,
    name: str | None = None,
    status: str | None = None,
    lists: list[int] | None = None,
    attributes: dict[str, Any] | None = None
) -> str:
    """
    Update an existing subscriber.

    Args:
        subscriber_id: ID of the subscriber to update
        email: New email address
        name: New name
        status: New status (enabled, disabled, blocklisted)
        lists: New list of mailing list IDs
        attributes: New custom attributes
    """
    async def _update_subscriber_logic() -> str:
        client = get_client()
        await client.update_subscriber(
            subscriber_id=subscriber_id,
            email=email,
            name=name,
            status=status,
            lists=lists,
            attribs=attributes
        )

        return f"Successfully updated subscriber {subscriber_id}"

    return await safe_execute_async(_update_subscriber_logic)  # type: ignore[no-any-return]


@mcp.tool()
async def remove_subscriber(subscriber_id: int) -> str:
    """
    Remove a subscriber from Listmonk.

    Args:
        subscriber_id: ID of the subscriber to remove
    """
    async def _remove_subscriber_logic() -> str:
        client = get_client()
        await client.delete_subscriber(subscriber_id)

        return f"Successfully removed subscriber {subscriber_id}"

    return await safe_execute_async(_remove_subscriber_logic)  # type: ignore[no-any-return]


@mcp.tool()
async def change_subscriber_status(subscriber_id: int, status: str) -> str:
    """
    Change subscriber status.

    Args:
        subscriber_id: ID of the subscriber
        status: New status (enabled, disabled, blocklisted)
    """
    async def _change_status_logic() -> str:
        client = get_client()
        await client.set_subscriber_status(subscriber_id, status)

        return f"Successfully changed subscriber {subscriber_id} status to {status}"

    return await safe_execute_async(_change_status_logic)  # type: ignore[no-any-return]


# Subscriber Resources
@mcp.resource("listmonk://subscriber/{subscriber_id}")
async def get_subscriber_by_id(subscriber_id: str) -> str:
    """Get subscriber details by ID."""
    try:
        client = get_client()
        result = await client.get_subscriber(int(subscriber_id))

        subscriber = result.get("data", {})

        lists_items = "\n".join(f"- {lst.get('name')} (ID: {lst.get('id')})" for lst in subscriber.get('lists', []))
        attributes_items = "\n".join(f"- **{k}:** {v}" for k, v in subscriber.get('attribs', {}).items())

        return f"""# Subscriber Details

**ID:** {subscriber.get('id')}
**Email:** {subscriber.get('email')}
**Name:** {subscriber.get('name')}
**Status:** {subscriber.get('status')}
**Created:** {subscriber.get('created_at')}
**Updated:** {subscriber.get('updated_at')}

## Lists
{lists_items}

## Attributes
{attributes_items}
"""

    except ListmonkAPIError as e:
        return f"Error retrieving subscriber {subscriber_id}: {str(e)}"


@mcp.resource("listmonk://subscriber/email/{email}")
async def get_subscriber_by_email(email: str) -> str:
    """Get subscriber details by email address."""
    try:
        client = get_client()
        result = await client.get_subscriber_by_email(email)

        subscriber = result.get("data", {})

        lists_items = "\n".join(f"- {lst.get('name')} (ID: {lst.get('id')})" for lst in subscriber.get('lists', []))
        attributes_items = "\n".join(f"- **{k}:** {v}" for k, v in subscriber.get('attribs', {}).items())

        return f"""# Subscriber Details

**ID:** {subscriber.get('id')}
**Email:** {subscriber.get('email')}
**Name:** {subscriber.get('name')}
**Status:** {subscriber.get('status')}
**Created:** {subscriber.get('created_at')}
**Updated:** {subscriber.get('updated_at')}

## Lists
{lists_items}

## Attributes
{attributes_items}
"""

    except ListmonkAPIError as e:
        return f"Error retrieving subscriber {email}: {str(e)}"


@mcp.resource("listmonk://subscribers")
async def list_subscribers() -> str:
    """List all subscribers with basic information."""
    try:
        client = get_client()
        result = await client.get_subscribers(per_page=50)

        data = result.get("data", {})
        subscribers = data.get("results", [])
        total = data.get("total", 0)

        subscriber_list = []
        for sub in subscribers:
            lists_str = ", ".join(lst.get('name', '') for lst in sub.get('lists', []))
            subscriber_list.append(
                f"- **{sub.get('name')}** ({sub.get('email')}) - Status: {sub.get('status')} - Lists: {lists_str}"
            )

        subscriber_items = "\n".join(subscriber_list)

        return f"""# Subscribers List

**Total Subscribers:** {total}
**Showing:** {len(subscribers)} subscribers

{subscriber_items}

*Use the get_subscriber_by_id or get_subscriber_by_email resources for detailed information.*
"""

    except ListmonkAPIError as e:
        return f"Error retrieving subscribers: {str(e)}"


# List Management Tools
@mcp.tool()
async def get_mailing_lists(
    page: int = 1,
    per_page: int = 100,
    query: str | None = None,
    status: str | None = None
) -> str:
    """
    Get a page of mailing lists with optional name search and status filtering.

    This tool defaults to 100 lists per page. The configured Listmonk server
    controls any maximum; use page to retrieve additional pages, or use query
    to search list names on the server.

    Args:
        page: Page number, starting at 1
        per_page: Number of lists per page, defaulting to 100
        query: Optional search text matched against list names
        status: Optional status filter (active or archived)
    """
    async def _get_lists_logic() -> str:
        client = get_client()
        result = await client.get_lists(
            page=page,
            per_page=per_page,
            query=query,
            status=status
        )
        return _format_list_results(
            result,
            requested_page=page,
            requested_per_page=per_page,
            query=query
        )

    return await safe_execute_async(_get_lists_logic)  # type: ignore[no-any-return]


@mcp.tool()
async def search_mailing_lists(
    query: str,
    include_archived: bool = False,
    page: int = 1,
    per_page: int = 100
) -> str:
    """
    Search mailing lists by name and return their IDs for targeting campaigns.

    Archived lists are excluded by default because Listmonk hides them from
    campaign selectors. Set include_archived to true when they are needed.

    Args:
        query: Text to search for in mailing list names
        include_archived: Include archived lists in the search results
        page: Page number, starting at 1
        per_page: Number of lists per page, defaulting to 100
    """
    normalized_query = query.strip()
    if not normalized_query:
        return "Error: Search query must not be empty."

    async def _search_lists_logic() -> str:
        client = get_client()
        status = None if include_archived else "active"
        result = await client.get_lists(
            page=page,
            per_page=per_page,
            query=normalized_query,
            status=status,
            order_by="name",
            order="ASC"
        )
        return _format_list_results(
            result,
            requested_page=page,
            requested_per_page=per_page,
            query=normalized_query
        )

    return await safe_execute_async(_search_lists_logic)  # type: ignore[no-any-return]


@mcp.tool()
async def create_mailing_list(
    name: str,
    type: str = "public",
    optin: str = "single",
    tags: list[str] | None = None,
    description: str | None = None
) -> str:
    """
    Create a new mailing list.

    Args:
        name: List name
        type: List type (public, private)
        optin: Opt-in type (single, double)
        tags: List tags
        description: List description
    """
    async def _create_list_logic() -> str:
        client = get_client()
        result = await client.create_list(
            name=name,
            type=type,
            optin=optin,
            tags=tags or [],
            description=description
        )

        list_data = result.get("data", {})
        list_id = list_data.get("id", "unknown")
        return f"Successfully created mailing list '{name}' (ID: {list_id})"

    return await safe_execute_async(_create_list_logic)  # type: ignore[no-any-return]


@mcp.tool()
async def update_mailing_list(
    list_id: int,
    name: str | None = None,
    type: str | None = None,
    optin: str | None = None,
    tags: list[str] | None = None,
    description: str | None = None
) -> str:
    """
    Update an existing mailing list.

    Args:
        list_id: ID of the list to update
        name: New list name
        type: New list type (public, private)
        optin: New opt-in type (single, double)
        tags: New list tags
        description: New list description
    """
    async def _update_list_logic() -> str:
        client = get_client()
        await client.update_list(
            list_id=list_id,
            name=name,
            type=type,
            optin=optin,
            tags=tags,
            description=description
        )

        return f"Successfully updated mailing list {list_id}"

    return await safe_execute_async(_update_list_logic)  # type: ignore[no-any-return]


@mcp.tool()
async def delete_mailing_list(list_id: int) -> str:
    """
    Delete a mailing list.

    Args:
        list_id: ID of the list to delete
    """
    async def _delete_list_logic() -> str:
        client = get_client()
        await client.delete_list(list_id)

        return f"Successfully deleted mailing list {list_id}"

    return await safe_execute_async(_delete_list_logic)  # type: ignore[no-any-return]


@mcp.tool()
async def get_list_subscribers_tool(
    list_id: int,
    page: int = 1,
    per_page: int = 20
) -> str:
    """
    Get subscribers for a specific mailing list.

    Args:
        list_id: ID of the mailing list
        page: Page number for pagination
        per_page: Number of subscribers per page
    """
    async def _get_list_subscribers_logic() -> str:
        client = get_client()
        result = await client.get_list_subscribers(
            list_id=list_id,
            page=page,
            per_page=per_page
        )

        data = result.get("data", {})
        subscribers = data.get("results", []) if isinstance(data, dict) else data
        total = data.get("total", 0) if isinstance(data, dict) else len(subscribers)
        return f"Successfully retrieved {len(subscribers)} subscribers for list {list_id} (Total: {total}, Page: {page})"

    return await safe_execute_async(_get_list_subscribers_logic)  # type: ignore[no-any-return]


# Campaign Management Tools
@mcp.tool()
async def get_campaigns(
    status: str | None = None,
    page: int = 1,
    per_page: int = 20
) -> str:
    """
    Get all campaigns with optional status filter.

    Args:
        status: Filter by status (draft, running, paused, finished, cancelled)
        page: Page number for pagination
        per_page: Number of campaigns per page
    """
    async def _get_campaigns_logic() -> str:
        client = get_client()
        result = await client.get_campaigns(page=page, per_page=per_page, status=status)

        data = result.get("data", {})
        campaigns = data.get("results", []) if isinstance(data, dict) else data
        total = data.get("total", 0) if isinstance(data, dict) else len(campaigns)

        if not campaigns:
            return "No campaigns found."

        campaign_items = []
        for c in campaigns:
            lists_str = ", ".join(str(lst.get("id")) for lst in c.get("lists", []))
            item = (
                f"- ID: {c.get('id')} | {c.get('name')} | "
                f"Status: {c.get('status', 'unknown')} | "
                f"Lists: [{lists_str}]"
            )
            exclude_n = int(c.get("exclude_unengaged") or 0)
            if exclude_n > 0:
                item += f" | Skips unengaged (last {exclude_n})"
            if c.get("anti_promo"):
                item += " | Anti-promo (A/B)" if c.get("anti_promo_ab") else " | Anti-promo"
            campaign_items.append(item)

        return f"Found {total} campaigns (showing {len(campaigns)}):\n" + "\n".join(campaign_items)

    return await safe_execute_async(_get_campaigns_logic)  # type: ignore[no-any-return]


@mcp.tool()
async def get_campaign(campaign_id: int) -> str:
    """
    Get a specific campaign by ID including its full body content.

    Args:
        campaign_id: ID of the campaign to retrieve
    """
    async def _get_campaign_logic() -> str:
        client = get_client()
        result = await client.get_campaign(campaign_id)

        campaign = result.get("data", {})
        body = campaign.get('body', 'No content')
        lists_str = ", ".join(str(lst.get("id")) for lst in campaign.get("lists", []))
        anti_promo_line = await _anti_promo_line(client, campaign)

        return f"""Campaign ID: {campaign.get('id')}
Name: {campaign.get('name')}
Subject: {campaign.get('subject')}
Status: {campaign.get('status')}
Saved send time: {campaign.get('send_at') or 'none'}
Template ID: {campaign.get('template_id')}
Lists: [{lists_str}]
Content Type: {campaign.get('content_type', 'richtext')}
Daily Limit: {_daily_limit_summary(campaign)}{_exclude_unengaged_line(campaign)}{anti_promo_line}

Body:
{body}"""

    return await safe_execute_async(_get_campaign_logic)  # type: ignore[no-any-return]


@mcp.tool()
async def create_campaign(
    name: str,
    subject: str,
    lists: list[int],
    type: str = "regular",
    content_type: str = "richtext",
    body: str | None = None,
    template_id: int | None = None,
    tags: list[str] | None = None,
    daily_limit: int = 0,
    exclude_unengaged: int = 0,
    anti_promo: bool = False,
    anti_promo_ab: bool | None = None
) -> str:
    """
    Create a new email campaign.

    Args:
        name: Campaign name
        subject: Email subject line
        lists: List of mailing list IDs to send to
        type: Campaign type (regular, optin)
        content_type: Content type (richtext, html, markdown, plain)
        body: Campaign content body
        template_id: Template ID to use (optional)
        tags: Campaign tags
        daily_limit: Max e-mails to send per 24 hours (0 = no limit). When the limit
            is hit, sending pauses and resumes at the same time the next day.
        exclude_unengaged: Skip unengaged subscribers (0 = off, the default). With N
            from 1 to 10, a subscriber is skipped when they received at least N
            campaigns more than 48 hours ago and have not opened or clicked anything
            since the oldest of those. Subscribers with fewer deliveries are kept.
            Regular campaigns only.
        anti_promo: Add the Gmail anti-promo hidden text (default off). EXPERIMENTAL.
            An AI writes about 3,000 words on the email's topics, free of spam-trigger
            words, and adds them to the email hidden, to keep it out of Gmail's
            Promotions tab. In tests it moved soft-promotional emails (webinar
            invites, product notes) to Primary or Updates, but it did not help
            hard-sell emails (discounts, deadlines, "last chance"). Google's sender
            guidelines advise against hidden content, so it can hurt sender
            reputation: turn it on only when the user asks for it, and keep the A/B
            test on. HTML campaigns only (not plain). Needs the KVSocial Listmonk
            fork v6.2.0-kvs.12 or later with an AI key.
        anti_promo_ab: With anti_promo, give the text to only half the recipients so
            the halves can be compared (get_campaign_anti_promo shows each half's
            results). On by default whenever anti_promo is turned on; set it to
            false to give every recipient the text.
    """
    async def _create_campaign_logic() -> str:
        client = get_client()

        if not lists:
            return "Error: At least one mailing list ID is required."
        if any(not isinstance(list_id, int) or list_id <= 0 for list_id in lists):
            return "Error: Mailing list IDs must be positive integers."
        if len(set(lists)) != len(lists):
            return "Error: Mailing list IDs must be unique."
        if daily_limit < 0:
            return "Error: daily_limit must be 0 (no limit) or a positive number."
        exclude_error = _exclude_unengaged_error(exclude_unengaged, type)
        if exclude_error:
            return exclude_error
        anti_promo_error = _anti_promo_error(anti_promo, anti_promo_ab, content_type)
        if anti_promo_error:
            return anti_promo_error
        # While the feature is being tested, turning it on runs an A/B test
        # unless the caller asks for every recipient to get the text.
        ab = anti_promo_ab if anti_promo_ab is not None else anti_promo

        # Resolve each ID before creating anything so a stale or mistyped ID
        # cannot silently produce a campaign with the wrong audience.
        list_targets: list[dict[str, Any]] = []
        for list_id in lists:
            list_result = await client.get_list(list_id)
            list_data = list_result.get("data", {})
            if not isinstance(list_data, dict) or not list_data:
                return f"Error: Mailing list {list_id} could not be resolved."
            list_targets.append(list_data)

        result = await client.create_campaign(
            name=name,
            subject=subject,
            lists=lists,
            type=type,
            content_type=content_type,
            body=body,
            template_id=template_id,
            tags=tags or [],
            daily_limit=daily_limit,
            exclude_unengaged=exclude_unengaged or None,
            anti_promo=anti_promo or None,
            anti_promo_ab=ab or None
        )

        campaign_data = result.get("data", {})
        campaign_id = campaign_data.get("id", "unknown")
        target_summary = ", ".join(
            f"{target.get('name', 'Unnamed list')} (ID: {list_id})"
            for list_id, target in zip(lists, list_targets, strict=True)
        )
        message = (
            f"Successfully created campaign '{name}' (ID: {campaign_id}). "
            f"Target lists: {target_summary}"
        )
        estimate = await _recipient_estimate(lists, type, exclude_unengaged)
        if estimate is not None:
            count, excluded = estimate
            message += f". {_format_estimate(count, daily_limit, excluded if exclude_unengaged else None)}"
        elif daily_limit:
            message += f". Daily limit: {daily_limit:,}/day"
        if exclude_unengaged:
            message += _exclude_unengaged_outcome(campaign_data, exclude_unengaged)
        if anti_promo:
            message += _anti_promo_outcome(campaign_data, True, ab)
        # Listmonk generates its own body for opt-in campaigns.
        message += await _spam_score_line(campaign_data)
        return message

    return await safe_execute_async(_create_campaign_logic)  # type: ignore[no-any-return]


@mcp.tool()
async def update_campaign(
    campaign_id: int,
    name: str | None = None,
    subject: str | None = None,
    lists: list[int] | None = None,
    body: str | None = None,
    tags: list[str] | None = None,
    daily_limit: int | None = None,
    exclude_unengaged: int | None = None,
    anti_promo: bool | None = None,
    anti_promo_ab: bool | None = None
) -> str:
    """
    Update an existing campaign.

    Args:
        campaign_id: ID of the campaign to update
        name: New campaign name
        subject: New email subject
        lists: New list of mailing list IDs. Lists can only change before a
            campaign starts sending: once it has started, its audience is fixed
            and Listmonk rejects list changes. Clone the campaign to send it to
            other lists. Leave this out to keep the current lists.
        body: New campaign content
        tags: New campaign tags
        daily_limit: Max e-mails to send per 24 hours (0 removes the limit).
            Running campaigns must be paused before they can be edited. Leave
            this out to keep the current limit.
        exclude_unengaged: Skip unengaged subscribers: 0 turns it off, 1 to 10 sets
            how many recent campaigns to check. Leave this out to keep the current
            setting. It can only change before a campaign starts sending; after
            that Listmonk keeps the value the campaign started with.
        anti_promo: Turn the Gmail anti-promo hidden text on (true) or off (false).
            Leave this out to keep the current setting. EXPERIMENTAL.
            An AI writes about 3,000 words on the email's topics, free of spam-trigger
            words, and adds them to the email hidden, to keep it out of Gmail's
            Promotions tab. In tests it moved soft-promotional emails (webinar
            invites, product notes) to Primary or Updates, but it did not help
            hard-sell emails (discounts, deadlines, "last chance"). Google's sender
            guidelines advise against hidden content, so it can hurt sender
            reputation: turn it on only when the user asks for it, and keep the A/B
            test on. HTML campaigns only (not plain). Needs the KVSocial Listmonk
            fork v6.2.0-kvs.12 or later with an AI key.
            It can only change before the campaign starts sending.
        anti_promo_ab: With anti_promo, give the text to only half the recipients so
            the halves can be compared (get_campaign_anti_promo shows each half's
            results). On by default whenever anti_promo is turned on; set it to
            false to give every recipient the text. Leave this
            out to keep the current setting.
    """
    async def _update_campaign_logic() -> str:
        if daily_limit is not None and daily_limit < 0:
            return "Error: daily_limit must be 0 (no limit) or a positive number."
        exclude_error = _exclude_unengaged_error(exclude_unengaged)
        if exclude_error:
            return exclude_error
        if anti_promo is False and anti_promo_ab:
            return _anti_promo_error(anti_promo, anti_promo_ab) or ""
        client = get_client()

        ab = anti_promo_ab
        if anti_promo or (anti_promo is None and anti_promo_ab):
            current = (await client.get_campaign(campaign_id)).get("data", {})
            on = anti_promo if anti_promo is not None else bool(current.get("anti_promo"))
            anti_promo_error = _anti_promo_error(on, anti_promo_ab, current.get("content_type"))
            if anti_promo_error:
                return anti_promo_error
            # Turning the text on runs an A/B test unless the caller says otherwise.
            if anti_promo and ab is None and not current.get("anti_promo"):
                ab = True
        result = await client.update_campaign(
            campaign_id=campaign_id,
            name=name,
            subject=subject,
            lists=lists,
            body=body,
            tags=tags,
            daily_limit=daily_limit,
            exclude_unengaged=exclude_unengaged,
            anti_promo=anti_promo,
            anti_promo_ab=ab
        )

        message = f"Successfully updated campaign {campaign_id}"
        data = result.get("data", {}) if isinstance(result, dict) else {}
        if exclude_unengaged is not None:
            message += _exclude_unengaged_outcome(data, exclude_unengaged)
        if anti_promo is not None or ab is not None:
            message += _anti_promo_outcome(data, anti_promo, ab)
        if subject is not None or body is not None:
            message += await _spam_score_line(data)
        return message

    return await safe_execute_async(_update_campaign_logic)  # type: ignore[no-any-return]


@mcp.tool()
async def check_spam_score(
    campaign_id: int | None = None,
    subject: str | None = None,
    body: str | None = None,
    content_type: str | None = None
) -> str:
    """
    Score an email by the spam trigger words in its subject and body, and list the
    words found. Nothing is saved or sent.

    The score is the spam words found per 100 words: under 2% is low, 2% to 3% is
    medium, and over 3% is high. It is a writing guide, not a prediction of where
    Gmail puts the email, and a high score doesn't stop a campaign from sending.
    Many of the words are common ("get", "now", "free"), so reword where it reads
    naturally instead of chasing 0%.

    Args:
        campaign_id: Score this saved campaign. A subject, body or content_type given
            as well is used in place of the saved one, to try a change before saving it.
        subject: Email subject line
        body: Email content
        content_type: Content type of the body (richtext, html, markdown, plain,
            visual). Defaults to the campaign's, or richtext without a campaign.

    Needs the KVSocial Listmonk fork v6.2.0-kvs.15 or later.
    """
    async def _check_spam_score_logic() -> str:
        client = get_client()
        if campaign_id is None and not subject and not body:
            return "Error: Give a campaign_id, or a subject and body to check."

        saved_subject, saved_body, saved_type = "", "", "richtext"
        if campaign_id is not None:
            campaign = await client.get_campaign(campaign_id)
            saved_subject, saved_body, saved_type = _score_content(
                campaign.get("data") if isinstance(campaign, dict) else None
            )
        try:
            result = await client.get_spam_score(
                subject if subject is not None else saved_subject,
                body if body is not None else saved_body,
                content_type or saved_type,
            )
        except ListmonkAPIError as e:
            if e.status_code in (404, 405):
                return "Error: This Listmonk server has no spam score. It needs v6.2.0-kvs.15 or later."
            raise
        return _format_spam_score(result)

    return await safe_execute_async(_check_spam_score_logic)  # type: ignore[no-any-return]


# How many of the spam words found are named in a reply that is about something else.
_SPAM_WORDS_SHOWN = 10

# How many seconds the reply to a save waits for the score.
_SPAM_SCORE_WAIT = 5.0

# A few spam words move the score of an email shorter than this a lot.
_SHORT_EMAIL_WORDS = 100


def _score_content(campaign: object) -> tuple[str, str, str]:
    """Only score a saved campaign when Listmonk returned its content."""
    if not isinstance(campaign, dict) or not all(
        isinstance(campaign.get(key), str) for key in ("subject", "body", "content_type")
    ):
        raise ListmonkAPIError("Listmonk did not return the campaign content.")
    return campaign["subject"], campaign["body"], campaign["content_type"]


def _format_spam_score(result: object, max_words: int | None = None) -> str:
    try:
        data = SpamScore.model_validate(result.get("data") if isinstance(result, dict) else None, strict=True)
    except ValidationError as exc:
        raise ListmonkAPIError("Listmonk returned an invalid spam score.") from exc

    text = f"Spam word score: {data.score:g}% ({data.level}), {data.count} found in {data.words:,} words"
    matches = data.matches
    if matches:
        shown = matches[:max_words]
        text += ": " + ", ".join(
            m.phrase + (f" x{m.count}" if m.count > 1 else "") for m in shown
        )
        if len(shown) < len(matches):
            text += f" and {len(matches) - len(shown)} more"
    text += "."
    if data.count and data.words < _SHORT_EMAIL_WORDS:
        text += " The email is short, so a few words change the score a lot."
    return text


async def _spam_score_line(campaign: object) -> str:
    """Return the score of a saved campaign as a line for a tool's reply, or
    nothing if the server can't score it soon: the campaign is saved either way,
    and a late reply could make the caller save it again."""
    try:
        subject, body, content_type = _score_content(campaign)
        if not body:
            return ""
        async with asyncio.timeout(_SPAM_SCORE_WAIT):
            result = await get_client().get_spam_score(subject, body, content_type)
        return "\n" + _format_spam_score(result, _SPAM_WORDS_SHOWN)
    except Exception:
        return ""


def _parse_time(value: Any) -> datetime | None:
    """Parse a time from Listmonk, or return None."""
    if not value or not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else None


def _iso(when: datetime) -> str:
    """Format a time in UTC the way Listmonk reads it (RFC 3339)."""
    return when.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _parse_send_at(send_at: str) -> datetime | str:
    """Parse a requested send time, or return an error message."""
    try:
        when = datetime.fromisoformat(send_at.strip().replace("Z", "+00:00"))
    except ValueError:
        return (
            f"Error: send_at {send_at!r} is not an ISO 8601 time; use for example "
            "'2026-12-25T10:00:00Z'."
        )
    if when.tzinfo is None:
        return (
            f"Error: send_at {send_at!r} has no timezone; add one, for example 'Z' for "
            "UTC or '+05:45'."
        )
    if when <= datetime.now(UTC):
        return f"Error: send_at {send_at!r} is in the past; Listmonk only schedules future times."
    return when


ANTI_PROMO_HOW = (
    "The text is written when the campaign is sent or scheduled, usually in 1 to 3 "
    "minutes. Until it is ready the campaign shows as 'scheduled' and waits, then "
    "sends by itself. get_campaign_anti_promo shows its progress"
)


def _anti_promo_error(
    anti_promo: bool | None, anti_promo_ab: bool | None, content_type: str | None = None
) -> str | None:
    """Check anti-promo settings the way Listmonk applies them."""
    if anti_promo_ab and not anti_promo:
        return "Error: anti_promo_ab (the A/B test) only applies when anti_promo is on."
    if anti_promo and content_type == "plain":
        return (
            "Error: the anti-promo text only works with HTML campaigns (richtext, html "
            "or markdown), not plain text."
        )
    return None


async def _anti_promo_line(client: Any, campaign: dict[str, Any]) -> str:
    """Return the "Anti-promo" line for a campaign, or "" if the server doesn't support it.

    Listmonk's single-campaign response has no text status (only the campaign
    list fills anti_promo_status), so it is read from the anti-promo endpoint.
    """
    if "anti_promo" not in campaign:
        return ""
    if not campaign.get("anti_promo"):
        return "\nAnti-promo: off"
    who = (
        "A/B test, half the recipients get the hidden text"
        if campaign.get("anti_promo_ab")
        else "every recipient gets the hidden text"
    )
    state = await _read_anti_promo_state(client, campaign["id"])
    return f"\nAnti-promo: on, {who}; text: {state}"


async def _read_anti_promo_state(client: ListmonkClient, campaign_id: int) -> str:
    """A scheduled campaign can be held by a failed or missing generation."""
    try:
        result = await client.get_campaign_anti_promo(campaign_id)
    except ListmonkAPIError as e:
        return f"status unavailable ({e})"
    data = result.get("data") if isinstance(result, dict) else None
    if not isinstance(data, dict) or not data:
        return "status unavailable"
    return _anti_promo_state(data)


ANTI_PROMO_STATUS = {
    "pending": "queued to be written",
    "running": "being written",
    "ready": "ready",
    "failed": "failed",
}


def _anti_promo_state(data: dict[str, Any]) -> str:
    """Describe the text's state from Listmonk's anti-promo endpoint response."""
    status = data.get("status")
    if not status:
        text = "not written yet; it is written when the campaign is sent or scheduled"
        if data.get("configured") is False:
            text = "not written yet, and AI is not set up on this Listmonk server (no AI key), so it can't be"
    else:
        text = ANTI_PROMO_STATUS.get(status, status)
        progress = data.get("progress") or {}
        if status == "running":
            step = progress.get("step")
            if step:
                text += f" ({step}"
                if progress.get("total"):
                    text += f", {progress.get('done', 0)} of {progress['total']} sentences"
                text += ")"
            if data.get("elapsed_seconds"):
                text += f", {data['elapsed_seconds']} s so far"
        if status == "failed":
            if data.get("error"):
                text += f": {data['error']}"
            if not data.get("held"):
                text += ". It is tried again when the campaign is sent or scheduled"
        if data.get("stale"):
            text += (
                ", but out of date: the subject or body changed after it was written. "
                "It is written again when the campaign is sent or scheduled"
            )
    if data.get("held"):
        text += ". The campaign is scheduled and waits for this text before it sends"
    return text


def _anti_promo_outcome(
    campaign: dict[str, Any], anti_promo: bool | None, anti_promo_ab: bool | None
) -> str:
    """Describe what Listmonk stored for the anti-promo settings after a create or update."""
    if "anti_promo" not in campaign:
        return (
            ". Warning: this Listmonk server did not confirm anti_promo; it needs the "
            "KVSocial fork v6.2.0-kvs.12 or later, so the setting may not have been saved"
        )
    on = bool(campaign.get("anti_promo"))
    ab = bool(campaign.get("anti_promo_ab"))
    if (anti_promo is not None and on != anti_promo) or (
        on and anti_promo_ab is not None and ab != anti_promo_ab
    ):
        return (
            ". Note: Listmonk kept the anti-promo settings because the campaign has "
            "already started sending"
        )
    if not on:
        return ". Anti-promo text is off"
    who = (
        "as an A/B test: half the recipients get it, so the halves can be compared"
        if ab
        else "for every recipient (no A/B test)"
    )
    return f". Hidden anti-promo text is on, {who}. {ANTI_PROMO_HOW}"


MAX_EXCLUDE_UNENGAGED = 10


def _exclude_unengaged_error(value: int | None, campaign_type: str = "regular") -> str | None:
    """Validate an exclude_unengaged value the way Listmonk does (0 to 10)."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= MAX_EXCLUDE_UNENGAGED:
        return (
            "Error: exclude_unengaged must be 0 (off) or the number of recent "
            f"campaigns to check, from 1 to {MAX_EXCLUDE_UNENGAGED}."
        )
    if value and campaign_type != "regular":
        return "Error: exclude_unengaged only applies to regular campaigns, not opt-in campaigns."
    return None


def _campaigns_noun(n: int) -> str:
    return "campaign" if n == 1 else "campaigns"


def _exclude_unengaged_line(campaign: dict[str, Any]) -> str:
    """Return the "Exclude Unengaged" line for a campaign, or "" if the server doesn't support it."""
    if "exclude_unengaged" not in campaign:
        return ""
    n = int(campaign.get("exclude_unengaged") or 0)
    if n <= 0:
        return "\nExclude Unengaged: off"
    text = (
        f"\nExclude Unengaged: on, last {n} {_campaigns_noun(n)} "
        "(skips subscribers with no opens or clicks since then)"
    )
    if campaign.get("type") == "optin":
        text += "; not applied to opt-in campaigns"
    return text


def _exclude_unengaged_outcome(campaign: dict[str, Any], requested: int) -> str:
    """Describe what Listmonk actually stored for exclude_unengaged after a create or update."""
    if "exclude_unengaged" not in campaign:
        return (
            ". Warning: this Listmonk server did not confirm exclude_unengaged; it needs "
            "the KVSocial fork v6.2.0-kvs.7 or later, so the setting may not have been saved"
        )
    stored = int(campaign.get("exclude_unengaged") or 0)
    if stored != requested:
        state = "off" if stored == 0 else f"last {stored} {_campaigns_noun(stored)}"
        return (
            f". Note: Listmonk kept exclude_unengaged at {state} because the campaign has "
            "already started; its audience was fixed when sending began"
        )
    if stored == 0:
        return ". Unengaged exclusion is off"
    return (
        f". Skips unengaged subscribers (no opens or clicks in their last "
        f"{stored} {_campaigns_noun(stored)})"
    )


async def _recipient_estimate(
    list_ids: list[int], campaign_type: str = "regular", exclude_unengaged: int = 0
) -> tuple[int, int | None] | None:
    """Return (count, excluded), or None if the server doesn't support estimates.

    excluded is None when the server didn't report it.
    """
    try:
        result = await get_client().get_recipient_estimate(list_ids, campaign_type, exclude_unengaged)
        data = result.get("data", {})
        excluded = data.get("excluded")
        return int(data.get("count", 0)), (int(excluded) if excluded is not None else None)
    except Exception:
        return None


def _parse_timestamp(value: Any) -> datetime | None:
    """Parse a Listmonk timestamp (RFC 3339), or return None if it is missing or invalid."""
    if not isinstance(value, str) or not value:
        return None
    # Keep at most microseconds, which is all datetime supports.
    text = re.sub(r"(\.\d{6})\d+", r"\1", value.replace("Z", "+00:00"))
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _daily_limit_summary(campaign: dict[str, Any], now: datetime | None = None) -> str:
    """Describe a campaign's daily limit and its current 24-hour window."""
    limit = int(campaign.get("daily_limit") or 0)
    if limit <= 0:
        return "none"

    now = now or datetime.now(UTC)
    start = _parse_timestamp(campaign.get("daily_window_start"))
    window_end = start + timedelta(hours=24) if start else None

    # Listmonk only resets daily_sent at the first send after a window ends,
    # so an expired window means nothing has been sent in the current one.
    if window_end is None or now >= window_end:
        return f"{limit:,}/day (0 sent in the current 24-hour window)"

    sent = int(campaign.get("daily_sent") or 0)
    text = f"{limit:,}/day ({sent:,} sent in the current 24-hour window"
    if sent >= limit and campaign.get("status") in ("running", "paused"):
        text += (
            "; limit reached, the next window opens at "
            f"{window_end.astimezone(UTC):%Y-%m-%d %H:%M} UTC"
        )
    return text + ")"


def _format_estimate(
    count: int, daily_limit: int | None = None, excluded: int | None = None
) -> str:
    """Describe an estimate. excluded is None when the unengaged exclusion is not in play."""
    text = f"Approx. {count:,} recipients"
    if excluded is not None:
        if excluded:
            noun = "subscriber" if excluded == 1 else "subscribers"
            text += f"; {excluded:,} unengaged {noun} will be skipped"
        else:
            text += "; no unengaged subscribers will be skipped"
    sendable = max(count - (excluded or 0), 0)
    if daily_limit and sendable:
        days = -(-sendable // daily_limit)
        text += f"; at {daily_limit:,}/day this takes about {days} day(s)"
    return text


@mcp.tool()
async def estimate_campaign_recipients(
    lists: list[int], daily_limit: int = 0, type: str = "regular", exclude_unengaged: int = 0
) -> str:
    """
    Estimate how many contacts a campaign sent to these lists would reach.

    The count comes from Listmonk's cached list stats and uses the same rules as
    sending: unsubscribed and blocklisted subscribers are excluded, and so are
    unconfirmed subscribers on double opt-in lists. Opt-in campaigns count only
    unconfirmed subscribers on double opt-in lists instead. A subscriber on
    several lists is counted once per list, so treat it as an upper bound.

    Args:
        lists: Mailing list IDs
        daily_limit: Optional daily send limit, to estimate how many days sending takes
        type: Campaign type (regular, optin)
        exclude_unengaged: Optional. With N from 1 to 10, also report exactly how many
            distinct subscribers the unengaged exclusion would skip right now (no opens
            or clicks since their last N delivered campaigns). Regular campaigns only.
    """
    async def _estimate_logic() -> str:
        if not lists:
            return "Error: At least one mailing list ID is required."
        if type not in ("regular", "optin"):
            return "Error: type must be 'regular' or 'optin'."
        exclude_error = _exclude_unengaged_error(exclude_unengaged, type)
        if exclude_error:
            return exclude_error
        result = await get_client().get_recipient_estimate(lists, type, exclude_unengaged)
        data = result.get("data", {})
        count = int(data.get("count", 0))
        if not exclude_unengaged:
            return _format_estimate(count, daily_limit)
        excluded = data.get("excluded")
        if excluded is None:
            return (
                _format_estimate(count, daily_limit)
                + " (this Listmonk server doesn't report unengaged subscribers; it needs "
                "the KVSocial fork v6.2.0-kvs.7 or later)"
            )
        return _format_estimate(count, daily_limit, int(excluded))

    return await safe_execute_async(_estimate_logic)  # type: ignore[no-any-return]


@mcp.tool()
async def send_campaign(campaign_id: int) -> str:
    """
    Send a campaign immediately.

    The send request is issued once. If its outcome is uncertain, check
    get_campaign before retrying.

    Args:
        campaign_id: ID of the campaign to send
    """
    async def _send_campaign_logic() -> str:
        client = get_client()
        write_error = ""
        try:
            await client.send_campaign(campaign_id)
        except ListmonkAPIError as e:
            # A rejected request (e.g. an already finished campaign) isn't a
            # successful send. Transport errors, timeouts and 5xx are ambiguous.
            if e.status_code is not None and 400 <= e.status_code < 500 and e.status_code != 408:
                raise
            write_error = f" Send request error: {e}."

        # The status response shows the requested status, not the stored one:
        # Listmonk schedules a campaign that has a send time instead of sending it.
        try:
            camp = (await client.get_campaign(campaign_id)).get("data")
        except ListmonkAPIError as e:
            camp = None
            write_error += f" Verification error: {e}."
        status = camp.get("status") if isinstance(camp, dict) else None
        if not isinstance(camp, dict) or status not in (
            "running", "finished", "scheduled", "draft", "paused", "cancelled"
        ):
            return (
                f"Error: could not verify the send for campaign {campaign_id}. It may already "
                f"have started. Check get_campaign before retrying.{write_error}"
            )
        if status in ("running", "finished"):
            return f"Campaign {campaign_id} is {status}."
        if status != "scheduled":
            caution = " Check get_campaign before retrying." if write_error else ""
            return f"Campaign {campaign_id} is {status}.{write_error}{caution}"

        send_at = _parse_time(camp.get("send_at"))
        if send_at is None:
            message = f"Campaign {campaign_id} is scheduled. Its send time is unavailable."
        elif send_at > datetime.now(UTC):
            message = (
                f"Campaign {campaign_id} was not sent now: it has a saved send time, "
                f"{_iso(send_at)}, so Listmonk scheduled it for then. To send it sooner, "
                "schedule it for a nearer time with schedule_campaign."
            )
        else:
            message = f"Campaign {campaign_id} is scheduled to start now."
        if camp.get("anti_promo"):
            message += f" Anti-promo text: {await _read_anti_promo_state(client, campaign_id)}"
        return message

    return await safe_execute_async(_send_campaign_logic)  # type: ignore[no-any-return]


@mcp.tool()
async def schedule_campaign(campaign_id: int, send_at: str) -> str:
    """
    Schedule a draft, paused or scheduled campaign to send at a set time. A
    scheduled campaign gets the new time. Requires read access to every
    attached list so the update can preserve the audience.

    Args:
        campaign_id: ID of the campaign to schedule
        send_at: When to send, as an ISO 8601 time with a timezone, in the future
            (e.g., '2026-12-25T10:00:00Z' or '2026-12-25T15:45:00+05:45')
    """
    async def _schedule_campaign_logic() -> str:
        when = _parse_send_at(send_at)
        if isinstance(when, str):
            return when
        iso = _iso(when)

        client = get_client()
        before = (await client.get_campaign(campaign_id)).get("data", {})
        status = before.get("status")
        if status not in ("draft", "paused", "scheduled"):
            return (
                f"Error: campaign {campaign_id} is {status}; only draft, paused or "
                "scheduled campaigns can be scheduled."
            )

        # Listmonk allows campaign access through any one list, but filters
        # individual lists on update. Resolve every target before any write.
        audience = campaign_list_ids(before)
        if audience is None:
            return f"Error: cannot verify the audience for campaign {campaign_id}. No changes made."
        for list_id in sorted(audience):
            try:
                target = (await client.get_list(list_id)).get("data")
            except ListmonkAPIError as e:
                return f"Error: cannot verify access to list {list_id}. No changes made. {e}"
            if not isinstance(target, dict) or type(target.get("id")) is not int or target["id"] != list_id:
                return f"Error: cannot verify list {list_id}. No changes made."

        # Listmonk's status endpoint ignores send_at, so the time is saved with
        # a campaign update first. The update keeps the campaign's other settings.
        write_error = ""
        audience_mismatch = False
        try:
            result = await client.update_campaign(campaign_id, send_at=iso, expected_list_ids=audience)
            saved = result.get("data") or {}
            audience_mismatch = campaign_list_ids(saved) != audience
            if (
                not audience_mismatch
                and _parse_time(saved.get("send_at")) == when
                and saved.get("status") in ("draft", "paused")
            ):
                await client.schedule_campaign(campaign_id)
        except ListmonkAPIError as e:
            # Either write may have committed before the response was lost.
            write_error = f" Scheduling request error: {e}."

        try:
            after = (await client.get_campaign(campaign_id)).get("data")
        except ListmonkAPIError as e:
            after = None
            write_error += f" Verification error: {e}."
        if not isinstance(after, dict) or not after.get("status") or "send_at" not in after:
            return (
                f"Error: could not verify campaign {campaign_id} for {iso}. It may already be "
                f"scheduled. Check get_campaign before retrying.{write_error}"
            )
        stored = _parse_time(after.get("send_at"))
        if audience_mismatch or campaign_list_ids(after) != audience:
            return (
                f"Error: campaign {campaign_id} audience changed or could not be verified. "
                f"Listmonk reports {after['status']} with send time {after.get('send_at')!r}. "
                f"Check the recipient lists and the scheduled time in Listmonk now.{write_error}"
            )
        if after.get("status") != "scheduled" or stored != when:
            actual_time = after.get("send_at") or "no send time"
            return (
                f"Error: requested schedule for campaign {campaign_id} was {iso}. "
                f"Listmonk reports {after['status']} with {actual_time}.{write_error}"
            )

        message = f"Successfully scheduled campaign {campaign_id} for {iso}"
        old = _parse_time(before.get("send_at"))
        if old and old != when:
            message += f" (was {_iso(old)})"
        if after.get("anti_promo"):
            state = await _read_anti_promo_state(client, campaign_id)
            message += f". Anti-promo text: {state}"
        return message

    return await safe_execute_async(_schedule_campaign_logic)  # type: ignore[no-any-return]


@mcp.tool()
async def get_campaign_anti_promo(campaign_id: int, include_text: bool = False) -> str:
    """
    Show a campaign's Gmail anti-promo hidden text: whether it is ready, how it was
    written and, for an A/B test that has started sending, how each half did
    (deliveries, opens, clicks, bounces and spam complaints).

    Args:
        campaign_id: ID of the campaign
        include_text: Also return the hidden text itself (HTML, often 20 KB or more)
    """
    async def _get_anti_promo_logic() -> str:
        client = get_client()
        result = await client.get_campaign_anti_promo(campaign_id)
        data = result.get("data", {}) if isinstance(result, dict) else {}
        status = None
        if data.get("ab"):
            try:
                status = (await client.get_campaign(campaign_id)).get("data", {}).get("status")
            except ListmonkAPIError:
                pass
        return _format_anti_promo(campaign_id, data, include_text, status)

    return await safe_execute_async(_get_anti_promo_logic)  # type: ignore[no-any-return]


def _format_anti_promo(
    campaign_id: int, data: dict[str, Any], include_text: bool, campaign_status: str | None = None
) -> str:
    lines = [f"Anti-promo text of campaign {campaign_id}", f"Status: {_anti_promo_state(data)}"]

    stats = data.get("stats") or {}
    if stats:
        parts = [f"{stats.get('words', 0):,} words"]
        if stats.get("flagged") is not None:
            parts.append(
                f"{stats.get('rewritten', 0)} of {stats.get('flagged', 0)} flagged "
                f"sentences rewritten, {stats.get('remaining', 0)} left"
            )
        if stats.get("dropped"):
            parts.append(f"{stats['dropped']} copied or off-rule paragraphs dropped")
        if stats.get("trimmed"):
            parts.append(f"{stats['trimmed']:,} words cut for length")
        if stats.get("duration_ms"):
            parts.append(f"written in {stats['duration_ms'] / 1000:.0f} s")
        if stats.get("writer_model"):
            parts.append(f"model {stats['writer_model']}")
        lines.append("Text: " + "; ".join(parts))

    halves = data.get("ab") or []
    if halves:
        lines.extend(_format_ab(halves, campaign_status))

    if include_text and data.get("html"):
        lines.append("")
        lines.append("Text:")
        lines.append(str(data["html"]))
    return "\n".join(lines)


def _format_ab(halves: list[dict[str, Any]], campaign_status: str | None) -> list[str]:
    """Format each A/B half's results.

    Listmonk counts distinct subscribers per half: "delivered" from the email
    provider's delivery events, opens, clicks, bounces, and spam complaints
    (complaint bounces and spam reports). It does not record how many emails
    each half was sent, so bounces have no rate. Opens, clicks and complaints
    are shown as a share of delivered emails only when that is meaningful:
    with no delivery events, or more of them than deliveries (some delivery
    events missing), the raw count is shown instead.
    """
    lines = ["A/B results (distinct subscribers; rates are of delivered emails):"]
    missing = False

    def count(h: dict[str, Any], key: str) -> str:
        nonlocal missing
        n, base = int(h.get(key) or 0), int(h.get("delivered") or 0)
        if base and n <= base:
            return f"{n:,} ({n / base:.1%})"
        if n:
            missing = True
        return f"{n:,}"

    for h in sorted(halves, key=lambda x: not x.get("with_text")):
        delivered = int(h.get("delivered") or 0)
        label = "With text" if h.get("with_text") else "Without text"
        lines.append(
            f"- {label}: {delivered:,} delivered; opens {count(h, 'opens')}; clicks "
            f"{count(h, 'clicks')}; spam complaints {count(h, 'complaints')}; "
            f"bounces {int(h.get('bounces') or 0):,}"
        )
    lines.append(
        "Bounces are a count, not a rate: Listmonk doesn't record how many emails "
        "each half was sent."
    )
    if missing:
        lines.append(
            "Some counts have no rate: there are fewer delivery events than opens, "
            "clicks or complaints, so some delivery events are missing (they come from "
            "the email provider's webhook)."
        )
    if campaign_status in ("running", "paused", "scheduled"):
        lines.append(f"The campaign is {campaign_status}, not finished, so these numbers will change.")
    return lines


# Campaign Resources
@mcp.resource("listmonk://campaigns")
async def list_campaigns() -> str:
    """List all campaigns with basic information."""
    try:
        client = get_client()
        result = await client.get_campaigns(per_page=50)

        data = result.get("data", {})
        campaigns = data.get("results", [])
        total = data.get("total", 0)

        campaign_list = []
        for camp in campaigns:
            lists_str = ", ".join(lst.get('name', '') for lst in camp.get('lists', []))
            status = camp.get('status', 'unknown')
            sent = camp.get('sent', 0)
            to_send = camp.get('to_send', 0)

            campaign_list.append(
                f"- **{camp.get('name')}** - Status: {status} - Sent: {sent}/{to_send} - Lists: {lists_str}"
            )

        campaign_items = "\n".join(campaign_list)

        return f"""# Campaigns List

**Total Campaigns:** {total}
**Showing:** {len(campaigns)} campaigns

{campaign_items}

*Use the get_campaign_by_id resource for detailed information.*
"""

    except ListmonkAPIError as e:
        return f"Error retrieving campaigns: {str(e)}"


@mcp.resource("listmonk://campaign/{campaign_id}")
async def get_campaign_by_id(campaign_id: str) -> str:
    """Get campaign details by ID."""
    try:
        client = get_client()
        result = await client.get_campaign(int(campaign_id))

        campaign = result.get("data", {})

        # Format lists
        lists_info = []
        for lst in campaign.get('lists', []):
            lists_info.append(f"- {lst.get('name')} (ID: {lst.get('id')})")

        # Format tags
        tags = campaign.get('tags', [])
        tags_str = ", ".join(tags) if tags else "None"

        lists_items = "\n".join(lists_info) if lists_info else "No lists assigned"

        return f"""# Campaign Details

**ID:** {campaign.get('id')}
**Name:** {campaign.get('name')}
**Subject:** {campaign.get('subject')}
**Status:** {campaign.get('status')}
**Type:** {campaign.get('type', 'regular')}
**Content Type:** {campaign.get('content_type', 'richtext')}

## Statistics
**To Send:** {campaign.get('to_send', 0)}
**Sent:** {campaign.get('sent', 0)}
**Views:** {campaign.get('views', 0)}
**Clicks:** {campaign.get('clicks', 0)}

## Timing
**Created:** {campaign.get('created_at')}
**Updated:** {campaign.get('updated_at')}
**Started:** {campaign.get('started_at', 'Not started')}

## Lists
{lists_items}

## Tags
{tags_str}

## Template
**Template ID:** {campaign.get('template_id', 'None')}
"""

    except ListmonkAPIError as e:
        return f"Error retrieving campaign {campaign_id}: {str(e)}"


@mcp.resource("listmonk://campaign/{campaign_id}/preview")
async def get_campaign_preview(campaign_id: str) -> str:
    """Get campaign HTML preview."""
    try:
        client = get_client()
        result = await client.get_campaign_preview(int(campaign_id))

        preview_data = result.get("data", {})
        preview_html = preview_data.get("preview", "No preview available")

        return f"""# Campaign Preview

**Campaign ID:** {campaign_id}

## HTML Preview
```html
{preview_html}
```

*This is the rendered HTML content that will be sent to subscribers.*
"""

    except ListmonkAPIError as e:
        return f"Error retrieving campaign preview {campaign_id}: {str(e)}"


# List Resources
@mcp.resource("listmonk://lists")
async def list_mailing_lists() -> str:
    """List all mailing lists with basic information."""
    try:
        client = get_client()
        result = await client.get_lists(page=1, per_page=100)
        lists, total, page, per_page = _extract_list_page(
            result,
            requested_page=1,
            requested_per_page=100
        )

        list_items = []
        for lst in lists:
            subscriber_count = lst.get('subscriber_count', 0)
            # status = lst.get('status', 'active')  # unused
            tags = lst.get('tags', [])
            tags_str = ", ".join(tags) if tags else "None"

            list_items.append(
                f"- **{lst.get('name')}** (ID: {lst.get('id')}) - Type: {lst.get('type')} - Subscribers: {subscriber_count} - Tags: {tags_str}"
            )

        list_items_text = "\n".join(list_items)

        return f"""# Mailing Lists

**Total Lists:** {total}
**Showing:** {len(lists)} (page {page}, {per_page} per page)

{list_items_text}

*Use the get_list_by_id resource for detailed information.*
"""

    except ListmonkAPIError as e:
        return f"Error retrieving mailing lists: {str(e)}"


@mcp.resource("listmonk://list/{list_id}")
async def get_list_by_id(list_id: str) -> str:
    """Get mailing list details by ID."""
    try:
        client = get_client()
        result = await client.get_list(int(list_id))

        list_data = result.get("data", {})

        # Format tags
        tags = list_data.get('tags', [])
        tags_str = ", ".join(tags) if tags else "None"

        return f"""# Mailing List Details

**ID:** {list_data.get('id')}
**Name:** {list_data.get('name')}
**Type:** {list_data.get('type', 'public')}
**Opt-in:** {list_data.get('optin', 'single')}
**Status:** {list_data.get('status', 'active')}

## Statistics
**Subscriber Count:** {list_data.get('subscriber_count', 0)}

## Details
**Created:** {list_data.get('created_at')}
**Updated:** {list_data.get('updated_at')}

## Tags
{tags_str}

## Description
{list_data.get('description', 'No description provided')}

*Use get_list_subscribers_tool to see subscribers for this list.*
"""

    except ListmonkAPIError as e:
        return f"Error retrieving list {list_id}: {str(e)}"


@mcp.resource("listmonk://list/{list_id}/subscribers")
async def get_list_subscribers_resource(list_id: str) -> str:
    """Get subscribers for a specific mailing list."""
    try:
        client = get_client()
        result = await client.get_list_subscribers(int(list_id), per_page=50)

        data = result.get("data", {})
        subscribers = data.get("results", [])
        total = data.get("total", 0)

        subscriber_list = []
        for sub in subscribers:
            status = sub.get('status', 'unknown')
            created = sub.get('created_at', 'Unknown')

            subscriber_list.append(
                f"- **{sub.get('name')}** ({sub.get('email')}) - Status: {status} - Joined: {created}"
            )

        subscriber_items = "\n".join(subscriber_list) if subscriber_list else "No subscribers in this list"

        return f"""# List Subscribers

**List ID:** {list_id}
**Total Subscribers:** {total}
**Showing:** {len(subscribers)} subscribers

{subscriber_items}

*Use the get_subscriber_by_id or get_subscriber_by_email resources for detailed subscriber information.*
"""

    except ListmonkAPIError as e:
        return f"Error retrieving subscribers for list {list_id}: {str(e)}"


# Template Management Tools
@mcp.tool()
async def get_templates() -> str:
    """
    Get all email templates.

    Returns a list of all templates with their IDs, names, types, and default status.
    """
    async def _get_templates_logic() -> str:
        client = get_client()
        result = await client.get_templates()

        data = result.get("data", {})
        templates = data.get("results", []) if isinstance(data, dict) else data

        if not templates:
            return "No templates found."

        template_items = []
        for t in templates:
            default_marker = " (DEFAULT)" if t.get('is_default', False) else ""
            template_items.append(
                f"- ID: {t.get('id')} | {t.get('name')} | "
                f"Type: {t.get('type', 'campaign')}{default_marker}"
            )

        return f"Found {len(templates)} templates:\n" + "\n".join(template_items)

    return await safe_execute_async(_get_templates_logic)  # type: ignore[no-any-return]


@mcp.tool()
async def get_template(template_id: int) -> str:
    """
    Get a specific template by ID including its full body content.

    Args:
        template_id: ID of the template to retrieve
    """
    async def _get_template_logic() -> str:
        client = get_client()
        result = await client.get_template(template_id)

        template = result.get("data", {})
        body = template.get('body', 'No content')

        return f"""Template ID: {template.get('id')}
Name: {template.get('name')}
Type: {template.get('type', 'campaign')}
Default: {template.get('is_default', False)}

Body:
{body}"""

    return await safe_execute_async(_get_template_logic)  # type: ignore[no-any-return]


@mcp.tool()
async def create_template(
    name: str,
    body: str,
    type: str = "campaign",
    is_default: bool = False
) -> str:
    """
    Create a new email template.

    Args:
        name: Template name
        body: Template HTML body content
        type: Template type (campaign, tx)
        is_default: Whether this is the default template
    """
    async def _create_template_logic() -> str:
        client = get_client()
        result = await client.create_template(
            name=name,
            body=body,
            type=type,
            is_default=is_default
        )

        template_data = result.get("data", {})
        template_id = template_data.get("id", "unknown")
        return f"Successfully created template '{name}' (ID: {template_id})"

    return await safe_execute_async(_create_template_logic)  # type: ignore[no-any-return]


@mcp.tool()
async def update_template(
    template_id: int,
    name: str | None = None,
    body: str | None = None,
    is_default: bool | None = None
) -> str:
    """
    Update an existing email template.

    Args:
        template_id: ID of the template to update
        name: New template name
        body: New template HTML body content
        is_default: Whether this is the default template
    """
    async def _update_template_logic() -> str:
        client = get_client()
        await client.update_template(
            template_id=template_id,
            name=name,
            body=body,
            is_default=is_default
        )

        return f"Successfully updated template {template_id}"

    return await safe_execute_async(_update_template_logic)  # type: ignore[no-any-return]


@mcp.tool()
async def delete_template(template_id: int) -> str:
    """
    Delete an email template.

    Args:
        template_id: ID of the template to delete
    """
    async def _delete_template_logic() -> str:
        client = get_client()
        await client.delete_template(template_id)

        return f"Successfully deleted template {template_id}"

    return await safe_execute_async(_delete_template_logic)  # type: ignore[no-any-return]


@mcp.tool()
async def send_transactional_email(
    template_id: int,
    subscriber_email: str,
    data: dict[str, Any] | None = None,
    content_type: str = "html"
) -> str:
    """
    Send a transactional email using a template.

    Args:
        template_id: ID of the template to use
        subscriber_email: Recipient email address
        data: Template variables/data
        content_type: Content type (html, plain)
    """
    async def _send_transactional_logic() -> str:
        client = get_client()
        await client.send_transactional_email(
            template_id=template_id,
            subscriber_email=subscriber_email,
            data=data or {},
            content_type=content_type
        )

        return f"Successfully sent transactional email to {subscriber_email}"

    return await safe_execute_async(_send_transactional_logic)  # type: ignore[no-any-return]


# Template Resources
@mcp.resource("listmonk://templates")
async def list_templates() -> str:
    """List all email templates."""
    try:
        client = get_client()
        result = await client.get_templates()

        data = result.get("data", {})
        templates = data.get("results", []) if isinstance(data, dict) else data

        template_list = []
        for template in templates:
            template_type = template.get('type', 'campaign')
            is_default = template.get('is_default', False)
            default_marker = " (DEFAULT)" if is_default else ""

            template_list.append(
                f"- **{template.get('name')}** (ID: {template.get('id')}) - Type: {template_type}{default_marker}"
            )

        template_items = "\n".join(template_list)

        return f"""# Email Templates

**Total Templates:** {len(templates)}

{template_items}

*Use the get_template_by_id resource for detailed template information.*
"""

    except ListmonkAPIError as e:
        return f"Error retrieving templates: {str(e)}"


@mcp.resource("listmonk://template/{template_id}")
async def get_template_by_id(template_id: str) -> str:
    """Get template details by ID."""
    try:
        client = get_client()
        result = await client.get_template(int(template_id))

        template = result.get("data", {})

        # Format the body content preview (truncate if too long)
        body = template.get('body', '')
        body_preview = body[:500] + "..." if len(body) > 500 else body

        return f"""# Template Details

**ID:** {template.get('id')}
**Name:** {template.get('name')}
**Type:** {template.get('type', 'campaign')}
**Default:** {"Yes" if template.get('is_default') else "No"}

## Timing
**Created:** {template.get('created_at')}
**Updated:** {template.get('updated_at')}

## Template Body Preview
```html
{body_preview}
```

*Note: Body content may be truncated for display. Use the template in campaigns or transactional emails to see full content.*
"""

    except ListmonkAPIError as e:
        return f"Error retrieving template {template_id}: {str(e)}"


@mcp.resource("listmonk://template/{template_id}/preview")
async def get_template_preview(template_id: str) -> str:
    """Get full template body content."""
    try:
        client = get_client()
        result = await client.get_template(int(template_id))

        template = result.get("data", {})
        body = template.get('body', 'No content available')

        return f"""# Template Full Content

**Template ID:** {template_id}
**Template Name:** {template.get('name')}

## Full HTML Body
```html
{body}
```

*This is the complete template HTML that can be used for campaigns and transactional emails.*
"""

    except ListmonkAPIError as e:
        return f"Error retrieving template content {template_id}: {str(e)}"


# Media Management Tools
@mcp.tool()
async def get_media_list() -> str:
    """
    Get all media files from Listmonk.

    Returns a list of all uploaded media with their IDs, filenames, URLs, and metadata.
    """
    async def _get_media_logic() -> str:
        client = get_client()
        result = await client.get_media()

        # Debug: Check what we actually got
        if not isinstance(result, dict):
            return f"Error: Unexpected response type: {type(result)}. Response: {result}"

        data = result.get("data", [])

        # Handle both list and dict formats (Listmonk can return either)
        if isinstance(data, dict):
            # If it's a dict, it might be empty or have numbered keys
            if not data:
                return "No media files found."
            # Convert dict values to list
            media_list = list(data.values()) if data else []
        else:
            # It's already a list
            media_list = data

        # Flatten if the first element is itself a list (nested structure)
        if media_list and isinstance(media_list[0], list):
            media_list = media_list[0]

        if not media_list:
            return "No media files found."

        media_items = []
        for media in media_list:
            created = media.get('created_at', 'Unknown')[:10]  # Just the date part
            size_bytes = media.get('meta', {}).get('size', 0) if isinstance(media.get('meta'), dict) else 0
            size_kb = size_bytes / 1024 if size_bytes > 0 else 0
            media_items.append(
                f"- ID: {media.get('id')} | {media.get('filename')} | "
                f"Title: {media.get('title', media.get('filename', 'No title'))} | "
                f"Size: {size_kb:.1f} KB | "
                f"Created: {created}\n"
                f"  URL: {media.get('url', 'No URL')}"
            )

        return f"Found {len(media_list)} media files:\n" + "\n".join(media_items)

    return await safe_execute_async(_get_media_logic)  # type: ignore[no-any-return]


@mcp.tool()
async def upload_media_file(
    file_path: str,
    title: str | None = None
) -> str:
    """
    Upload a media file to Listmonk.

    Args:
        file_path: Absolute path to the image file to upload
        title: Optional title/description for the media (defaults to filename)

    Returns:
        Success message with the uploaded file's URL
    """
    async def _upload_media_logic() -> str:
        client = get_client()
        result = await client.upload_media(file_path, title)

        media_data = result.get("data", {})
        media_id = media_data.get("id", "unknown")
        url = media_data.get("url", "No URL")
        filename = media_data.get("filename", "unknown")

        return f"Successfully uploaded '{filename}' (ID: {media_id})\nURL: {url}"

    return await safe_execute_async(_upload_media_logic)  # type: ignore[no-any-return]


@mcp.tool()
async def rename_media(media_id: int, new_title: str) -> str:
    """
    Rename/update the title of a media file.

    Args:
        media_id: ID of the media file to rename
        new_title: New title/description for the media file

    Returns:
        Success message
    """
    async def _rename_media_logic() -> str:
        client = get_client()
        await client.update_media(media_id, new_title)

        return f"Successfully renamed media {media_id} to '{new_title}'"

    return await safe_execute_async(_rename_media_logic)  # type: ignore[no-any-return]


@mcp.tool()
async def delete_media_file(media_id: int) -> str:
    """
    Delete a media file from Listmonk.

    Args:
        media_id: ID of the media file to delete

    Returns:
        Success message
    """
    async def _delete_media_logic() -> str:
        client = get_client()
        await client.delete_media(media_id)

        return f"Successfully deleted media {media_id}"

    return await safe_execute_async(_delete_media_logic)  # type: ignore[no-any-return]


# Media Resources
@mcp.resource("listmonk://media")
async def list_media_files() -> str:
    """List all media files with details."""
    try:
        client = get_client()
        result = await client.get_media()

        data = result.get("data", [])

        # Handle both list and dict formats
        if isinstance(data, dict):
            if not data:
                return "# Media Files\n\nNo media files found."
            media_list = list(data.values())
        else:
            media_list = data

        # Flatten if the first element is itself a list (nested structure)
        if media_list and isinstance(media_list[0], list):
            media_list = media_list[0]

        if not media_list:
            return "# Media Files\n\nNo media files found."

        media_items = []
        for media in media_list:
            size_bytes = media.get('meta', {}).get('size', 0) if isinstance(media.get('meta'), dict) else 0
            size_kb = size_bytes / 1024 if size_bytes > 0 else 0
            created = media.get('created_at', 'Unknown')
            media_items.append(
                f"- **{media.get('filename')}** (ID: {media.get('id')})\n"
                f"  - Title: {media.get('title', media.get('filename', 'No title'))}\n"
                f"  - Size: {size_kb:.1f} KB\n"
                f"  - Created: {created}\n"
                f"  - URL: {media.get('url', 'No URL')}"
            )

        media_items_text = "\n\n".join(media_items)

        return f"""# Media Files

**Total Files:** {len(media_list)}

{media_items_text}

*Use upload_media_file to add new files, rename_media to update titles, or delete_media_file to remove files.*
"""

    except ListmonkAPIError as e:
        return f"Error retrieving media files: {str(e)}"


# Campaign Body Editing Tools

@mcp.tool()
async def replace_in_campaign_body(
    campaign_id: int,
    search: str,
    replace: str
) -> str:
    """
    Search and replace text in a campaign body (simple string matching).

    This is much more token-efficient than updating the entire campaign body.

    Args:
        campaign_id: ID of the campaign to edit
        search: Text to search for (exact string match)
        replace: Text to replace it with

    Returns:
        Success message with number of replacements made

    Example:
        replace_in_campaign_body(
            campaign_id=11,
            search="</p>",
            replace="</p>\n<img src='https://...' style='...'>"
        )
    """
    async def _replace_logic() -> str:
        client = get_client()

        # Fetch current campaign
        result = await client.get_campaign(campaign_id)
        campaign = result.get("data", {})

        if not campaign:
            return f"Campaign {campaign_id} not found"

        current_body = campaign.get("body", "")

        # Perform replacement
        new_body = current_body.replace(search, replace)
        count = current_body.count(search)

        if count == 0:
            return f"Search text not found in campaign {campaign_id}"

        # Update campaign with new body
        await client.update_campaign(
            campaign_id=campaign_id,
            name=campaign.get("name"),
            subject=campaign.get("subject"),
            lists=[lst["id"] for lst in campaign.get("lists", [])],
            body=new_body
        )

        return f"Successfully replaced {count} occurrence(s) in campaign {campaign_id}"

    return await safe_execute_async(_replace_logic)  # type: ignore[no-any-return]


@mcp.tool()
async def regex_replace_in_campaign_body(
    campaign_id: int,
    pattern: str,
    replace: str
) -> str:
    """
    Search and replace in campaign body using regex patterns.

    More powerful than simple replace - supports capturing groups and complex patterns.

    Args:
        campaign_id: ID of the campaign to edit
        pattern: Regex pattern to search for
        replace: Replacement string (can use \\1, \\2 for capture groups)

    Returns:
        Success message with number of replacements made

    Example:
        regex_replace_in_campaign_body(
            campaign_id=11,
            pattern=r"(Bondeni.*?</p>)",
            replace=r"\\1\n<img src='https://...'>"
        )
    """
    async def _regex_replace_logic() -> str:
        import re

        client = get_client()

        # Fetch current campaign
        result = await client.get_campaign(campaign_id)
        campaign = result.get("data", {})

        if not campaign:
            return f"Campaign {campaign_id} not found"

        current_body = campaign.get("body", "")

        # Perform regex replacement
        new_body, count = re.subn(pattern, replace, current_body)

        if count == 0:
            return f"Pattern not found in campaign {campaign_id}"

        # Update campaign with new body
        await client.update_campaign(
            campaign_id=campaign_id,
            name=campaign.get("name"),
            subject=campaign.get("subject"),
            lists=[lst["id"] for lst in campaign.get("lists", [])],
            body=new_body
        )

        return f"Successfully replaced {count} match(es) in campaign {campaign_id}"

    return await safe_execute_async(_regex_replace_logic)  # type: ignore[no-any-return]


@mcp.tool()
async def batch_replace_in_campaign_body(
    campaign_id: int,
    replacements: list[dict[str, str]]
) -> str:
    """
    Perform multiple search-and-replace operations in one go.

    Even more efficient - fetches campaign once, does all replacements, updates once.

    Args:
        campaign_id: ID of the campaign to edit
        replacements: List of dicts with 'search' and 'replace' keys

    Returns:
        Success message with total replacements made

    Example:
        batch_replace_in_campaign_body(
            campaign_id=11,
            replacements=[
                {"search": "Text A", "replace": "Text B"},
                {"search": "Text C", "replace": "Text D"}
            ]
        )
    """
    async def _batch_replace_logic() -> str:
        client = get_client()

        # Fetch current campaign
        result = await client.get_campaign(campaign_id)
        campaign = result.get("data", {})

        if not campaign:
            return f"Campaign {campaign_id} not found"

        current_body = campaign.get("body", "")
        new_body = current_body
        total_count = 0

        # Perform all replacements
        for replacement in replacements:
            search = replacement.get("search", "")
            replace = replacement.get("replace", "")

            if not search:
                continue

            count = new_body.count(search)
            new_body = new_body.replace(search, replace)
            total_count += count

        if total_count == 0:
            return f"No search texts found in campaign {campaign_id}"

        # Update campaign with new body
        await client.update_campaign(
            campaign_id=campaign_id,
            name=campaign.get("name"),
            subject=campaign.get("subject"),
            lists=[lst["id"] for lst in campaign.get("lists", [])],
            body=new_body
        )

        return f"Successfully completed {len(replacements)} replacement operation(s) with {total_count} total change(s) in campaign {campaign_id}"

    return await safe_execute_async(_batch_replace_logic)  # type: ignore[no-any-return]


# CLI application
cli_app = typer.Typer(
    name="listmonk-mcp",
    help="Listmonk MCP Server - Connect Claude Code to Listmonk via Model Context Protocol",
    add_completion=False
)


@cli_app.command()
def run(
    config_file: str = typer.Option(
        None,
        "--config",
        "-c",
        help="Path to configuration file (.env format)"
    ),
    debug: bool = typer.Option(
        False,
        "--debug",
        "-d",
        help="Enable debug logging"
    ),
    version: bool = typer.Option(
        False,
        "--version",
        "-v",
        help="Show version and exit"
    )
) -> None:
    """
    Start the Listmonk MCP server.

    The server requires configuration via environment variables:
    - LISTMONK_MCP_URL: Listmonk server URL (e.g., http://localhost:9000)
    - LISTMONK_MCP_USERNAME: Listmonk API username
    - LISTMONK_MCP_PASSWORD: Listmonk API password/token

    Optional environment variables:
    - LISTMONK_MCP_TIMEOUT: Request timeout in seconds (default: 30)
    - LISTMONK_MCP_MAX_RETRIES: Maximum retry attempts (default: 3)
    - LISTMONK_MCP_DEBUG: Enable debug mode (default: false)
    - LISTMONK_MCP_LOG_LEVEL: Logging level (default: INFO)
    """
    if version:
        # Import here to avoid circular imports
        try:
            from importlib.metadata import version as get_version
            pkg_version = get_version("listmonk-mcp")
        except ImportError:
            pkg_version = "0.0.1"  # fallback
        typer.echo(f"listmonk-mcp {pkg_version}")
        raise typer.Exit()

    if debug:
        logging.getLogger().setLevel(logging.DEBUG)
        logger.debug("Debug logging enabled")

    try:
        logger.info("Starting Listmonk MCP Server...")
        # Create the production MCP server with lifespan management
        server = create_production_server()
        server.run()
    except KeyboardInterrupt:
        logger.info("Server shutdown requested")
        raise typer.Exit(0) from None
    except Exception as e:
        logger.error(f"Server error: {e}")
        raise typer.Exit(1) from e


def main() -> None:
    """Main entry point for the CLI script."""
    cli_app()


if __name__ == "__main__":
    main()
