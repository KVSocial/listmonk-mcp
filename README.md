# Listmonk MCP Server

An MCP (Model Context Protocol) server implementation for Listmonk, providing programmatic access to newsletter and mailing list management functionality.

<image width=200px src="docs/logo.png" alt="Listmonk MCP Logo">

## Project Status

✅ **Implementation Complete** - The core MCP server is fully implemented and functional.

## Goal

Create an MCP server that enables LLMs and AI assistants to interact with Listmonk instances through the Model Context Protocol. This will allow for:

- Subscriber management (add, remove, update subscribers)
- Mailing list operations (create, manage lists)
- Campaign management (create, send newsletters)
- Analytics and reporting access
- Template and content management

## Architecture

This server will bridge the MCP protocol with Listmonk's REST API, providing a standardized interface for AI models to interact with Listmonk installations.

## Features

- **Complete Listmonk API Coverage**: All major Listmonk operations supported
- **32 MCP Tools**: Comprehensive subscriber, list, campaign, and template management
- **MCP Resources**: Easy access to subscriber, list, campaign, and template data
- **Async Operations**: Built with modern async/await patterns
- **Type Safety**: Full Pydantic model validation
- **Environment Configuration**: Easy setup with environment variables
- **Paginated list discovery**: Search mailing lists by name and retrieve every page

## Installation

### Using uvx (Recommended)

Install and run directly from PyPI without managing dependencies:

```bash
# Run directly (installs if needed)
uvx listmonk-mcp --help

# Or install globally
uvx install listmonk-mcp
listmonk-mcp --help
```

### Using pip

```bash
pip install listmonk-mcp
```

### Development Installation

```bash
git clone https://github.com/rhnvrm/listmonk-mcp.git
cd listmonk-mcp
uv sync --extra dev
```

## Development

### Code Quality Checks

Run the same checks that are executed in the CI/CD pipeline:

```bash
# Install development dependencies
uv sync --extra dev

# Run linting (same as CI)
uv run ruff check src/

# Auto-fix linting issues
uv run ruff check src/ --fix

# Run type checking (same as CI)
uv run mypy src/

# Run all checks together
uv run ruff check src/ && uv run mypy src/
```

### Building and Testing

```bash
# Build the package (same as CI)
uv build

# Test CLI locally (using entry point)
uv run listmonk-mcp --help
uv run listmonk-mcp --version

# Or install locally and test
uv pip install -e .
listmonk-mcp --help
```

### Version Management

To release a new version:

```bash
# 1. Update version in pyproject.toml (e.g., 0.0.1 -> 0.0.2)
# 2. Commit and tag
git add pyproject.toml
git commit -m "chore: bump version to 0.0.2"
git tag v0.0.2
git push origin master
git push origin v0.0.2

# GitHub Actions will automatically:
# - Run linting and type checking
# - Build and publish to PyPI  
# - Create GitHub release with auto-generated notes
```

## Quick Start

### 1. Set up Listmonk (Local Development)

For testing, you can run a local Listmonk instance using Docker:

```bash
# Option 1: Use the provided compose file
docker compose -f docs/listmonk-docker-compose.yml up -d

# Option 2: Download the latest compose file
curl -LO https://github.com/knadh/listmonk/raw/master/docker-compose.yml
docker compose up -d

# Access Listmonk at http://localhost:9000
# Default credentials: admin / listmonk
```

### 2. Create API User and Token

1. Access the Listmonk admin interface at http://localhost:9000/admin
2. Login with the default credentials: `admin` / `listmonk`
3. Navigate to **Admin → Users** (http://localhost:9000/admin/users)
4. Create a new API user:
   - Click "Add new"
   - Enter a username (e.g., `api-user`)
   - Assign appropriate role/permissions
   - Save the user
5. Generate an API token:
   - Click on the created user
   - Click "Generate API token"
   - Copy the generated token

### 3. Configure Environment Variables

The MCP server requires the following environment variables:

```bash
export LISTMONK_MCP_URL=http://localhost:9000
export LISTMONK_MCP_USERNAME=your-api-username
export LISTMONK_MCP_PASSWORD=your-generated-api-token
```

**Important**: The password field should contain the API token (not the user's login password). The server uses Listmonk's token authentication format: `Authorization: token username:api_token`.

**Troubleshooting Configuration**:
- **Verify variables**: `echo $LISTMONK_MCP_URL` should show your Listmonk URL
- **Test API access**: `curl -H "Authorization: token username:api_token" http://localhost:9000/api/health`
- **Common errors**: "invalid session" or 403 errors indicate incorrect credentials

### 4. Run the MCP Server

```bash
# Using uv (recommended)
uv run python -m listmonk_mcp.server

# Or using the entry point
listmonk-mcp
```

**Common Issues**:
- **Connection refused**: Listmonk server not running or wrong URL
- **Module not found**: Install dependencies with `uv install` or `pip install -e .`

## Campaign Targeting

Campaign creation requires numeric Listmonk list IDs. Use the list search tool
first to resolve a human-readable name to the correct ID:

1. Call `search_mailing_lists` with part of the list name.
2. Confirm the returned list name, ID, status, and subscriber count.
3. Pass the confirmed ID or IDs to `create_campaign`.

The campaign tool verifies every target list with Listmonk before creating the
campaign. Creating a campaign does not send it; `send_campaign` is a separate,
explicit operation.

## Sending and Scheduling

- `schedule_campaign(campaign_id, send_at)` takes an ISO 8601 time with a
  timezone, in the future (for example `2026-12-25T10:00:00Z`). It checks read
  access to every attached list before writing. If any list cannot be verified,
  the campaign stays unchanged. The tool saves the time with a campaign update,
  checks the list IDs before requesting scheduled status, then verifies the
  stored audience, status and time. For an already scheduled campaign, the time
  update itself changes the schedule. Avoid simultaneous edits during these
  separate API calls. If the tool reports an audience mismatch, check the
  campaign in Listmonk immediately.
- `send_campaign(campaign_id)` submits one start request and reads the campaign
  back, including after a timeout. A running campaign has started and may
  still be sending. A campaign with a saved send time may stay scheduled.
  If verification fails, check `get_campaign` before retrying.
- `update_campaign` and the body-editing tools send the campaign's lists and
  attribs back with every update, because Listmonk replaces lists and clears
  attribs that an update leaves out.

## Recipient Estimates and Daily Send Limits

These features need a KVSocial Listmonk release that includes
[KVSocial/listmonk#9](https://github.com/KVSocial/listmonk/pull/9) (database
migration `v6.2.1-kvs.3`). On a stock Listmonk server the estimate is skipped
and `daily_limit` is ignored.

- `estimate_campaign_recipients(lists, daily_limit=0, type="regular")` returns
  an approximate recipient count for a set of list IDs, and how many days
  sending takes at a given daily limit. The count comes from Listmonk's cached
  list stats and follows the sending rules: unsubscribed and blocklisted
  subscribers are excluded, and so are unconfirmed subscribers on double opt-in
  lists. Pass `type="optin"` for opt-in campaigns, which go to unconfirmed
  subscribers instead. A subscriber on several lists is counted once per list,
  so treat it as an upper bound.
- `create_campaign` and `update_campaign` accept `daily_limit`: the maximum
  e-mails sent per 24 hours (0 = no limit). When the limit is hit, sending
  waits for the rolling 24-hour window to end and then carries on where it
  left off. A running campaign must be paused before its limit can be changed.
  Leaving `daily_limit` out of an update keeps the current limit.
- A campaign's audience is fixed when it starts sending, so its lists can't be
  changed afterwards: Listmonk rejects the update. Clone the campaign to send
  it to other lists.
- `create_campaign` reports the estimate after creating the campaign, using
  the campaign's type. `get_campaign` shows the limit, how many were sent in the
  current 24-hour window, and when the next window opens once the limit is
  reached.

## Excluding Unengaged Subscribers

This needs KVSocial Listmonk `v6.2.0-kvs.7` or later
([KVSocial/listmonk#10](https://github.com/KVSocial/listmonk/pull/10),
database migration `v6.2.1-kvs.4`).

A campaign can skip subscribers who have stopped engaging. With
`exclude_unengaged=N` (1 to 10), a subscriber is skipped when they received at
least N campaigns more than 48 hours ago and have not opened or clicked
anything since the oldest of those deliveries. Subscribers who have received
fewer than N campaigns are always kept, and opt-in campaigns are never
filtered. `0` turns it off, which is the default.

- `create_campaign(..., exclude_unengaged=2)` turns it on for a new campaign and
  reports how many subscribers will be skipped.
- `update_campaign(campaign_id, exclude_unengaged=N)` changes it, and `0` turns it
  off. Leaving it out keeps the current setting, and so do the body-editing tools.
  Once a campaign has started sending, Listmonk keeps the value it started with;
  the tool says so instead of reporting a change.
- `estimate_campaign_recipients(lists, exclude_unengaged=2)` also returns the
  exact number of distinct subscribers that would be skipped right now, and
  bases the "days to send" figure on the remaining recipients.
- `get_campaign` shows the setting, and `get_campaigns` marks campaigns that
  use it with "Skips unengaged (last N)".
- On a Listmonk server without the feature, the tools warn that the setting
  was not confirmed rather than reporting success.

## Gmail Anti-Promo Text (experimental)

This needs KVSocial Listmonk `v6.2.0-kvs.12` or later
([KVSocial/listmonk#14](https://github.com/KVSocial/listmonk/pull/14)) with an
AI key set on the server.

With `anti_promo=true`, an AI writes about 3,000 words on the email's topics,
free of spam-trigger words, and adds them to the email hidden, to keep it out of
Gmail's Promotions tab. In tests it moved soft-promotional emails (webinar
invites, product notes) to Primary or Updates, but did not help hard-sell
emails. Google's sender guidelines advise against hidden content, so it can
hurt sender reputation: the tools describe it as experimental, and it is off
unless asked for.

- `create_campaign(..., anti_promo=True)` turns it on **as an A/B test**: only
  half the recipients get the text, so the halves can be compared. Pass
  `anti_promo_ab=False` to give every recipient the text.
- `update_campaign(campaign_id, anti_promo=True/False, anti_promo_ab=...)`
  changes it. Turning it on starts an A/B test unless `anti_promo_ab=False` is
  given; leaving both out keeps the current settings. They can only change
  before the campaign starts sending.
- HTML campaigns only (richtext, html, markdown); plain-text campaigns are
  rejected, and so is `anti_promo_ab` without the text.
- The text is written when the campaign is sent or scheduled, usually in 1 to
  3 minutes. Until it is ready the campaign shows as "scheduled" and waits, then
  sends by itself. `send_campaign` and `schedule_campaign` say so.
- `get_campaign_anti_promo(campaign_id, include_text=False)` shows whether the
  text is ready, its stats (words, rewritten sentences, words cut for length)
  and, once an A/B test is sending, each half's results in distinct
  subscribers: delivered (from the email provider's delivery events), opens,
  clicks, spam complaints and bounces. Opens, clicks and complaints are shown
  as a share of delivered emails when that is meaningful; bounces are a count
  only, since Listmonk doesn't record how many emails each half was sent. The
  tool notes missing delivery events and a campaign that is still sending.
- `get_campaign` shows the setting and the text's status (not written yet,
  queued, being written, ready, failed, out of date, and whether the campaign
  waits for it), read from Listmonk's anti-promo endpoint. If that can't be
  read, it says the status is unavailable. `get_campaigns` marks campaigns that
  use it with "Anti-promo" or "Anti-promo (A/B)".
- On a Listmonk server without the feature, the tools warn that the setting
  was not confirmed rather than reporting success.

## Spam Word Score

This needs KVSocial Listmonk `v6.2.0-kvs.15` or later. It gives the same score as
the campaign editor: the spam trigger words found per 100 words of the subject
and content. Under 2% is low, 2% to 3% is medium, and over 3% is high. It is a
writing guide: it doesn't predict where Gmail puts an email or stop a campaign
from sending.

- `check_spam_score(campaign_id=...)` scores a saved campaign and lists the
  words found. `check_spam_score(subject=..., body=..., content_type=...)` scores
  a draft that isn't saved. Give both to try a change to a saved campaign.
- `create_campaign` scores the saved content, including the message Listmonk
  generates for opt-in campaigns. `update_campaign` scores the saved content
  when you change the subject or body. Both tools confirm the save even when
  the body is empty, the score is unavailable or scoring takes over five seconds.

`get_mailing_lists` supports `page`, `per_page` (default 100), `query`, and
`status`. The configured Listmonk server controls any maximum. The response
reports the API's total separately from the number of lists returned on the
current page.
