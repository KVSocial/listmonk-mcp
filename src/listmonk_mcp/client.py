"""Listmonk API client abstraction using httpx."""

import asyncio
from typing import Any
from urllib.parse import urljoin

import httpx
from httpx import AsyncClient, Response

from .config import Config


class ListmonkAPIError(Exception):
    """Base exception for Listmonk API errors."""

    def __init__(self, message: str, status_code: int | None = None, response: dict[str, Any] | None = None):
        super().__init__(message)
        self.status_code = status_code
        self.response = response


def campaign_list_ids(campaign: object) -> frozenset[int] | None:
    """Return a complete, nonempty audience. Never silently drop an invalid ID."""
    lists = campaign.get("lists") if isinstance(campaign, dict) else None
    if not isinstance(lists, list) or not lists:
        return None
    ids: set[int] = set()
    for item in lists:
        list_id = item.get("id") if isinstance(item, dict) else None
        if type(list_id) is not int or list_id <= 0 or list_id in ids:
            return None
        ids.add(list_id)
    return frozenset(ids)


class ListmonkClient:
    """Async HTTP client for Listmonk API operations."""

    def __init__(self, config: Config):
        self.config = config
        self.base_url = config.url.rstrip('/')
        self._client: AsyncClient | None = None

    async def __aenter__(self) -> "ListmonkClient":
        """Async context manager entry."""
        await self.connect()
        return self

    async def __aexit__(self, exc_type: type[BaseException] | None, exc_val: BaseException | None, exc_tb: object) -> None:
        """Async context manager exit."""
        await self.close()

    async def connect(self) -> None:
        """Initialize the HTTP client with authentication."""
        # Use API token authentication format: "username:token"
        auth_token = f"{self.config.username}:{self.config.password}"

        self._client = AsyncClient(
            timeout=self.config.timeout,
            limits=httpx.Limits(max_keepalive_connections=5, max_connections=10),
            headers={
                "User-Agent": "Listmonk-MCP-Server/0.1.0",
                "Accept": "application/json",
                "Content-Type": "application/json",
                "Authorization": f"token {auth_token}"
            }
        )

        # Test connection with health check
        await self.health_check()

    async def close(self) -> None:
        """Close the HTTP client."""
        if self._client:
            await self._client.aclose()
            self._client = None

    def _get_client(self) -> AsyncClient:
        """Get the HTTP client, raising error if not connected."""
        if self._client is None:
            raise RuntimeError("Client not connected. Call connect() first or use as async context manager.")
        return self._client

    def _build_url(self, endpoint: str) -> str:
        """Build full URL from endpoint."""
        return urljoin(f"{self.base_url}/", endpoint.lstrip('/'))

    async def _request(
        self,
        method: str,
        endpoint: str,
        params: dict[str, Any] | None = None,
        json_data: dict[str, Any] | None = None,
        retry_count: int = 0,
        *,
        retry: bool = True
    ) -> dict[str, Any]:
        """Make HTTP request with retry logic and error handling."""
        client = self._get_client()
        url = self._build_url(endpoint)

        try:
            response = await client.request(
                method=method,
                url=url,
                params=params,
                json=json_data
            )

            return await self._handle_response(response)

        except httpx.RequestError as e:
            if retry and retry_count < self.config.max_retries:
                await asyncio.sleep(2 ** retry_count)  # Exponential backoff
                return await self._request(method, endpoint, params, json_data, retry_count + 1)

            raise ListmonkAPIError(f"Request failed: {str(e)}") from e

    async def _handle_response(self, response: Response) -> dict[str, Any]:
        """Handle HTTP response and extract data."""
        try:
            response_data = response.json()
        except Exception:
            response_data = {"text": response.text}

        if response.is_success:
            return response_data  # type: ignore[no-any-return]

        # Handle API errors
        if not isinstance(response_data, dict):
            response_data = {}
        error_message = response_data.get("message", f"HTTP {response.status_code}")
        raise ListmonkAPIError(
            message=error_message,
            status_code=response.status_code,
            response=response_data
        )

    # Health and Authentication
    async def health_check(self) -> dict[str, Any]:
        """Check if Listmonk server is healthy and accessible."""
        return await self._request("GET", "/api/health")

    # Subscriber Operations
    async def get_subscribers(
        self,
        page: int = 1,
        per_page: int = 20,
        order_by: str = "created_at",
        order: str = "desc",
        query: str | None = None
    ) -> dict[str, Any]:
        """Get subscribers with pagination and filtering."""
        params = {
            "page": page,
            "per_page": per_page,
            "order_by": order_by,
            "order": order,
        }
        if query:
            params["query"] = query

        return await self._request("GET", "/api/subscribers", params=params)

    async def get_subscriber(self, subscriber_id: int) -> dict[str, Any]:
        """Get subscriber by ID."""
        return await self._request("GET", f"/api/subscribers/{subscriber_id}")

    async def get_subscriber_by_email(self, email: str) -> dict[str, Any]:
        """Get subscriber by email address."""
        params = {"query": f"subscribers.email = '{email}'"}
        response = await self._request("GET", "/api/subscribers", params=params)

        if response.get("data", {}).get("results"):
            return {"data": response["data"]["results"][0]}
        else:
            raise ListmonkAPIError(f"Subscriber with email {email} not found", status_code=404)

    async def create_subscriber(
        self,
        email: str,
        name: str,
        status: str = "enabled",
        lists: list[int] | None = None,
        attribs: dict[str, Any] | None = None,
        preconfirm_subscriptions: bool = False
    ) -> dict[str, Any]:
        """Create a new subscriber."""
        data = {
            "email": email,
            "name": name,
            "status": status,
            "lists": lists or [],
            "attribs": attribs or {},
            "preconfirm_subscriptions": preconfirm_subscriptions
        }
        return await self._request("POST", "/api/subscribers", json_data=data)

    async def update_subscriber(
        self,
        subscriber_id: int,
        email: str | None = None,
        name: str | None = None,
        status: str | None = None,
        lists: list[int] | None = None,
        attribs: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Update an existing subscriber."""
        data: dict[str, Any] = {}
        if email is not None:
            data["email"] = email
        if name is not None:
            data["name"] = name
        if status is not None:
            data["status"] = status
        if lists is not None:
            data["lists"] = lists
        if attribs is not None:
            data["attribs"] = attribs

        return await self._request("PUT", f"/api/subscribers/{subscriber_id}", json_data=data)

    async def delete_subscriber(self, subscriber_id: int) -> dict[str, Any]:
        """Delete a subscriber."""
        return await self._request("DELETE", f"/api/subscribers/{subscriber_id}")

    async def set_subscriber_status(self, subscriber_id: int, status: str) -> dict[str, Any]:
        """Set subscriber status (enabled, disabled, blocklisted)."""
        data = {"status": status}
        return await self._request("PUT", f"/api/subscribers/{subscriber_id}", json_data=data)

    # List Operations
    async def get_lists(
        self,
        page: int = 1,
        per_page: int = 100,
        query: str | None = None,
        status: str | None = None,
        minimal: bool = False,
        tags: list[str] | None = None,
        order_by: str | None = None,
        order: str | None = None
    ) -> dict[str, Any]:
        """Get mailing lists with pagination and optional filters."""
        params: dict[str, Any] = {
            "page": page,
            "per_page": per_page,
        }
        if query:
            params["query"] = query
        if status:
            params["status"] = status
        if minimal:
            params["minimal"] = "true"
        if tags:
            params["tag"] = tags
        if order_by:
            params["order_by"] = order_by
        if order:
            params["order"] = order

        return await self._request("GET", "/api/lists", params=params)

    async def get_list(self, list_id: int) -> dict[str, Any]:
        """Get mailing list by ID."""
        return await self._request("GET", f"/api/lists/{list_id}")

    async def create_list(
        self,
        name: str,
        type: str = "public",
        optin: str = "single",
        tags: list[str] | None = None,
        description: str | None = None
    ) -> dict[str, Any]:
        """Create a new mailing list."""
        data = {
            "name": name,
            "type": type,
            "optin": optin,
            "tags": tags or [],
        }
        if description:
            data["description"] = description

        return await self._request("POST", "/api/lists", json_data=data)

    async def update_list(
        self,
        list_id: int,
        name: str | None = None,
        type: str | None = None,
        optin: str | None = None,
        tags: list[str] | None = None,
        description: str | None = None
    ) -> dict[str, Any]:
        """Update an existing mailing list."""
        data: dict[str, Any] = {}
        if name is not None:
            data["name"] = name
        if type is not None:
            data["type"] = type
        if optin is not None:
            data["optin"] = optin
        if tags is not None:
            data["tags"] = tags
        if description is not None:
            data["description"] = description

        return await self._request("PUT", f"/api/lists/{list_id}", json_data=data)

    async def delete_list(self, list_id: int) -> dict[str, Any]:
        """Delete a mailing list."""
        return await self._request("DELETE", f"/api/lists/{list_id}")

    async def get_list_subscribers(self, list_id: int, page: int = 1, per_page: int = 20) -> dict[str, Any]:
        """Get subscribers for a specific list."""
        params = {"page": page, "per_page": per_page, "list_id": list_id}
        return await self._request("GET", "/api/subscribers", params=params)

    # Campaign Operations
    async def get_campaigns(
        self,
        page: int = 1,
        per_page: int = 20,
        status: str | None = None
    ) -> dict[str, Any]:
        """Get campaigns with pagination and filtering."""
        params: dict[str, Any] = {"page": page, "per_page": per_page}
        if status:
            params["status"] = status

        return await self._request("GET", "/api/campaigns", params=params)

    async def get_campaign(self, campaign_id: int) -> dict[str, Any]:
        """Get campaign by ID."""
        return await self._request("GET", f"/api/campaigns/{campaign_id}")

    async def create_campaign(
        self,
        name: str,
        subject: str,
        lists: list[int],
        type: str = "regular",
        content_type: str = "richtext",
        body: str | None = None,
        template_id: int | None = None,
        tags: list[str] | None = None,
        daily_limit: int | None = None,
        exclude_unengaged: int | None = None,
        anti_promo: bool | None = None,
        anti_promo_ab: bool | None = None
    ) -> dict[str, Any]:
        """Create a new campaign."""
        data: dict[str, Any] = {
            "name": name,
            "subject": subject,
            "lists": lists,
            "type": type,
            "content_type": content_type,
            "tags": tags or []
        }

        if body:
            data["body"] = body
        if template_id:
            data["template_id"] = template_id
        if daily_limit is not None:
            data["daily_limit"] = daily_limit
        if exclude_unengaged is not None:
            data["exclude_unengaged"] = exclude_unengaged
        if anti_promo is not None:
            data["anti_promo"] = anti_promo
        if anti_promo_ab is not None:
            data["anti_promo_ab"] = anti_promo_ab

        return await self._request("POST", "/api/campaigns", json_data=data)

    async def update_campaign(
        self,
        campaign_id: int,
        name: str | None = None,
        subject: str | None = None,
        lists: list[int] | None = None,
        body: str | None = None,
        tags: list[str] | None = None,
        daily_limit: int | None = None,
        exclude_unengaged: int | None = None,
        anti_promo: bool | None = None,
        anti_promo_ab: bool | None = None,
        send_at: str | None = None,
        expected_list_ids: frozenset[int] | None = None
    ) -> dict[str, Any]:
        """Update an existing campaign.

        Listmonk merges the request onto the stored campaign, except for lists
        and attribs: it replaces lists with the request's (none when left out)
        and clears attribs when they are left out. So both are read from the
        current campaign and sent back unless lists is given. Other fields left
        as None are not sent, so Listmonk keeps their current values.
        Attachments are kept when "media" is left out.
        When scheduling, expected_list_ids pins the audience that passed
        the individual list permission checks.
        """
        current = (await self.get_campaign(campaign_id)).get("data", {})
        # Scheduling reads the campaign again after checking list permissions.
        # Don't overwrite another editor's audience or submit unchecked IDs.
        if expected_list_ids is not None:
            if lists is not None or campaign_list_ids(current) != expected_list_ids:
                raise ListmonkAPIError("Campaign audience changed during list verification. Update stopped.")
        if lists is None:
            lists = [lst.get("id") for lst in current.get("lists", []) if lst.get("id")]

        data: dict[str, Any] = {"lists": lists, "attribs": current.get("attribs") or {}}
        if name is not None:
            data["name"] = name
        if subject is not None:
            data["subject"] = subject
        if body is not None:
            data["body"] = body
        if tags is not None:
            data["tags"] = tags
        if daily_limit is not None:
            data["daily_limit"] = daily_limit
        if exclude_unengaged is not None:
            data["exclude_unengaged"] = exclude_unengaged
        if anti_promo is not None:
            data["anti_promo"] = anti_promo
        if anti_promo_ab is not None:
            data["anti_promo_ab"] = anti_promo_ab
        if send_at is not None:
            data["send_at"] = send_at
            # A timeout can follow a committed reschedule. The tool reads
            # the campaign back rather than replaying the update.
            return await self._request("PUT", f"/api/campaigns/{campaign_id}", json_data=data, retry=False)

        return await self._request("PUT", f"/api/campaigns/{campaign_id}", json_data=data)

    async def get_campaign_anti_promo(self, campaign_id: int) -> dict[str, Any]:
        """Get a campaign's Gmail anti-promo text: its status, stats and, for a
        started A/B test, the results of each half.

        Requires the KVSocial Listmonk fork v6.2.0-kvs.12 or later.
        """
        return await self._request("GET", f"/api/campaigns/{campaign_id}/anti-promo")

    async def get_spam_score(self, subject: str, body: str, content_type: str = "richtext") -> dict[str, Any]:
        """Score a subject and body by the spam trigger words in them. Saves nothing.

        Requires the KVSocial Listmonk fork v6.2.0-kvs.15 or later.
        """
        return await self._request(
            "POST",
            "/api/campaigns/spam-score",
            json_data={"subject": subject, "body": body, "content_type": content_type},
        )

    async def get_recipient_estimate(
        self, list_ids: list[int], campaign_type: str = "regular", exclude_unengaged: int = 0
    ) -> dict[str, Any]:
        """Get the approximate recipient count for a set of lists.

        campaign_type is "regular" or "optin". Opt-in campaigns go to unconfirmed
        subscribers, so they are counted differently.

        With exclude_unengaged > 0, the response also carries "excluded": the exact
        number of distinct subscribers the unengaged exclusion would skip.

        Requires the KVSocial Listmonk fork (GET /api/campaigns/estimate;
        exclude_unengaged needs v6.2.0-kvs.7 or later).
        """
        params: dict[str, Any] = {"list_id": list_ids, "type": campaign_type}
        if exclude_unengaged:
            params["exclude_unengaged"] = exclude_unengaged
        return await self._request("GET", "/api/campaigns/estimate", params=params)

    async def send_campaign(self, campaign_id: int) -> dict[str, Any]:
        """Send a campaign immediately."""
        # A lost response can follow a successful start. Never replay this write.
        return await self._request(
            "PUT", f"/api/campaigns/{campaign_id}/status", json_data={"status": "running"}, retry=False
        )

    async def schedule_campaign(self, campaign_id: int) -> dict[str, Any]:
        """Set a campaign's status to scheduled.

        Listmonk's status endpoint reads only the status, so the send time must
        be saved first with update_campaign(send_at=...). Its response is the
        campaign as it was before the change, with only the status replaced:
        read the campaign again for what was stored.
        """
        return await self._request(
            "PUT", f"/api/campaigns/{campaign_id}/status", json_data={"status": "scheduled"}, retry=False
        )

    async def get_campaign_preview(self, campaign_id: int) -> dict[str, Any]:
        """Get campaign HTML preview."""
        return await self._request("GET", f"/api/campaigns/{campaign_id}/preview")

    # Template Operations
    async def get_templates(self) -> dict[str, Any]:
        """Get all email templates."""
        return await self._request("GET", "/api/templates")

    async def get_template(self, template_id: int) -> dict[str, Any]:
        """Get template by ID."""
        return await self._request("GET", f"/api/templates/{template_id}")

    async def create_template(
        self,
        name: str,
        body: str,
        type: str = "campaign",
        is_default: bool = False
    ) -> dict[str, Any]:
        """Create a new email template."""
        data = {
            "name": name,
            "body": body,
            "type": type,
            "is_default": is_default
        }
        return await self._request("POST", "/api/templates", json_data=data)

    async def update_template(
        self,
        template_id: int,
        name: str | None = None,
        body: str | None = None,
        is_default: bool | None = None
    ) -> dict[str, Any]:
        """Update an existing template.

        Fetches the current template first and merges changes, as Listmonk
        requires all fields in PUT requests.
        """
        # Fetch current template to get all existing values
        current = await self.get_template(template_id)
        template_data = current.get("data", {})

        # Build update data with current values as defaults
        # IMPORTANT: type must be included, otherwise Listmonk validates as transactional template
        data: dict[str, Any] = {
            "name": name if name is not None else template_data.get("name", ""),
            "type": template_data.get("type", "campaign"),
            "body": body if body is not None else template_data.get("body", ""),
            "is_default": is_default if is_default is not None else template_data.get("is_default", False),
        }

        return await self._request("PUT", f"/api/templates/{template_id}", json_data=data)

    async def delete_template(self, template_id: int) -> dict[str, Any]:
        """Delete a template."""
        return await self._request("DELETE", f"/api/templates/{template_id}")

    # Transactional Email
    async def send_transactional_email(
        self,
        subscriber_email: str,
        template_id: int,
        data: dict[str, Any] | None = None,
        content_type: str = "html"
    ) -> dict[str, Any]:
        """Send a transactional email."""
        payload = {
            "subscriber_email": subscriber_email,
            "template_id": template_id,
            "data": data or {},
            "content_type": content_type
        }
        return await self._request("POST", "/api/tx", json_data=payload)

    # Media Operations
    async def get_media(self) -> dict[str, Any]:
        """Get all media files."""
        return await self._request("GET", "/api/media")

    async def upload_media(self, file_path: str, title: str | None = None) -> dict[str, Any]:
        """Upload a media file.

        Args:
            file_path: Absolute path to the file to upload
            title: Optional title for the media file (defaults to filename)

        Returns:
            Dict containing the uploaded media data including URL
        """
        from pathlib import Path

        url = self._build_url("/api/media")

        file_path_obj = Path(file_path)
        if not file_path_obj.exists():
            raise ListmonkAPIError(f"File not found: {file_path}")

        # Determine content type from file extension
        content_types = {
            '.jpg': 'image/jpeg',
            '.jpeg': 'image/jpeg',
            '.png': 'image/png',
            '.gif': 'image/gif',
            '.webp': 'image/webp',
            '.svg': 'image/svg+xml',
        }
        ext = file_path_obj.suffix.lower()
        content_type = content_types.get(ext, 'application/octet-stream')

        # Use filename as title if not provided
        if title is None:
            title = file_path_obj.name

        # Read file content
        with open(file_path, 'rb') as f:
            file_content = f.read()

        # Prepare multipart form data
        files = {
            'file': (file_path_obj.name, file_content, content_type)
        }
        data = {}
        if title:
            data['title'] = title

        # Create a new client without Content-Type header for multipart upload
        # The client will automatically set multipart/form-data with boundary
        upload_client = AsyncClient(
            timeout=self.config.timeout,
            headers={
                "Authorization": f"token {self.config.username}:{self.config.password}",
                "User-Agent": "Listmonk-MCP-Server/0.1.0",
                "Accept": "application/json",
                # No Content-Type - will be set automatically by httpx for multipart
            }
        )

        try:
            response = await upload_client.post(url, files=files, data=data)
            return await self._handle_response(response)
        except httpx.RequestError as e:
            raise ListmonkAPIError(f"Media upload failed: {str(e)}") from e
        finally:
            await upload_client.aclose()

    async def update_media(self, media_id: int, title: str) -> dict[str, Any]:
        """Update media file metadata (rename).

        Args:
            media_id: ID of the media file
            title: New title for the media file
        """
        data = {"title": title}
        return await self._request("PUT", f"/api/media/{media_id}", json_data=data)

    async def delete_media(self, media_id: int) -> dict[str, Any]:
        """Delete a media file.

        Args:
            media_id: ID of the media file to delete
        """
        return await self._request("DELETE", f"/api/media/{media_id}")


async def create_client(config: Config) -> ListmonkClient:
    """Create and connect a Listmonk client."""
    client = ListmonkClient(config)
    await client.connect()
    return client
