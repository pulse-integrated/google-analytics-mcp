# Google Analytics MCP — Pulse Integrated

## What this project is

A fork of Google's official [google-analytics-mcp](https://github.com/googleanalytics/google-analytics-mcp), wired up under the Pulse Integrated org. Pairs with the [Google Ads MCP](../googleads/) — together they feed the **Friday recap skill**, which ties ad spend to on-site behavior in plain-English client emails.

## Why we're building this

The Friday recap that summarizes Google Ads performance is incomplete without the on-site half of the story. Knowing a client spent $4,200 on Google Ads tells you nothing about whether those clicks actually did anything — did people land, browse, convert? The GA4 MCP closes that loop.

## What's in this folder

- [`analytics_mcp/`](analytics_mcp/) — the MCP server itself (unchanged from upstream so we can `git pull upstream main` cleanly)
  - [`tools/admin/`](analytics_mcp/tools/admin/) — account/property discovery: `get_account_summaries`, `get_property_details`, `list_google_ads_links` (the critical one for client mapping), `list_property_annotations`
  - [`tools/reporting/`](analytics_mcp/tools/reporting/) — reports: `run_report`, `run_realtime_report`, `run_funnel_report`, `run_conversions_report`, `get_custom_dimensions_and_metrics`
- [`README.md`](README.md) — upstream README + Pulse teammate onboarding section
- [`setup_credentials.py`](setup_credentials.py) — interactive wrapper around `gcloud auth application-default login` with the right scopes
- [`pyproject.toml`](pyproject.toml) — Python 3.10+, managed by `uv`

## How the pieces connect

```
Claude Code (stdio)
    │
    ▼
analytics-mcp  ──reads──▶  ~/.config/gcloud/application_default_credentials.json
    │
    ▼
GA4 Admin API + GA4 Data API
    │
    ▼
get_account_summaries → [{account: "...", properties: [{name: "...", id: "..."}]}]
list_google_ads_links(property_id) → [{customer_id: "1234567890", ...}]
run_report(property_id, dimensions, metrics, date_ranges) → table of values
```

## Auth model — different from Ads, on purpose

The Google Ads MCP used a hand-rolled `google-ads.yaml` with OAuth refresh tokens. This MCP uses Google's **Application Default Credentials (ADC)** flow instead — the standard library reads from `~/.config/gcloud/application_default_credentials.json` and refreshes the token automatically.

Why the difference:
- The upstream GA MCP is built on Google's ADC convention. Diverging means rewriting Google's code, fighting the merge train every time upstream updates.
- ADC tokens refresh longer than the 7-day testing-mode OAuth quirk on the Ads side. Published consent screen → indefinite life.

Reuses the same OAuth client we created for Ads — same GCP project, same client ID. Just needs the `analytics.readonly` and `cloud-platform` scopes added.

## Status

| Phase | Status |
|---|---|
| Repo forked into pulse-integrated | ✅ |
| `uv` deps installed | ✅ |
| `gcloud` CLI installed | ✅ |
| `setup_credentials.py` helper written | ✅ |
| MCP registered in `~/.claude.json` | ✅ |
| GA Admin + Data APIs enabled in GCP project | ✅ |
| ADC generated via `setup_credentials.py` | ✅ |
| Restart Claude Code + smoke test | ✅ |
| Update `/friday-ads-recap` skill to layer GA4 data | ✅ |
| Pulse teammate onboarding section in README | ✅ |
| First scoped run (`/friday-ads-recap` on a single client) | ⏳ |
| Remote HTTP transport + Cloud Run deploy (org-wide connector) | ✅ |
| All-client remote service (`ga-mcp-all`) deployed + verified | ✅ |
| All-client connector added in Claude admin settings | ⏳ (org Owner, manual) |

## Org-wide remote connectors

Beyond the local/stdio install, the server can run as a **remote MCP server** and
be added as a Claude **org connector** (available to every member on desktop /
web / mobile), scoped to **one GA4 property**. See [`deploy/README.md`](deploy/README.md).

- Transport: `analytics_mcp/http_server.py` — streamable HTTP (Starlette +
  `StreamableHTTPSessionManager`, stateless), entry point `analytics-mcp-http`.
- Auth: single shared bearer token (`MCP_AUTH_TOKEN`), fail-closed; presented to
  Claude via the connector **Request headers** feature (a gated beta). Raw-ASGI
  gate, not `BaseHTTPMiddleware`, so it doesn't buffer/break SSE.
- Identity: Cloud Run runtime **service account** (no key file — workload
  identity), granted **Viewer on one GA4 property**. That ACL is the primary
  single-site guard.
- Backstop: `GA_ALLOWED_PROPERTY_ID` pins every by-ID tool in
  `tools/utils.py:construct_property_rn` (the shared chokepoint). Unset = local
  behavior unchanged.
- Hosting: `Dockerfile` (uv, `--frozen --no-dev`); `gcloud run deploy --source .`.

Two services run from this same image in project `balmy-link-497713-u1`:

| Service | Scope | Runtime SA |
|---|---|---|
| `ga-mcp` | one property (`GA_ALLOWED_PROPERTY_ID` pin) | `ga-mcp-runtime@…` |
| `ga-mcp-all` | all 29 client accounts / 41 properties, no pin | `hosting-analytics@…` |

`ga-mcp-all` is deployed by [`deploy/deploy-all-clients.sh`](deploy/deploy-all-clients.sh);
its scope is purely the service account's GA ACL. Verified 2026-09-02: 9 tools
over the remote transport, 29 accounts listed, reports returned for properties
in three different client accounts.

## Friday recap integration

Once both MCPs are live, the recap skill will add a **"What happened on-site this week"** section to each per-client email:

- Paid sessions from `google/cpc` (this week vs last week)
- Conversion rate of paid traffic
- Total conversions attributed to `google/cpc`
- Top 3 landing pages for paid traffic
- Average session duration / engagement rate

`list_google_ads_links(property_id)` returns the Google Ads customer IDs linked to each GA4 property — solving the Ads ↔ GA4 client mapping problem without us building it by hand.

## Naming

- **GA4** = Google Analytics 4 (the only currently supported GA version)
- **ADC** = Application Default Credentials, Google's local-machine credential file
- **Property** = a GA4 site/app (analogous to a Google Ads account but flat — no MCC layer)
- **`property_id`** = a numeric ID like `123456789` (no leading "properties/" in the MCP calls)

## Tools used by the recap skill (from this MCP)

- `get_account_summaries` — discover available properties
- `list_google_ads_links` — map Ads customer IDs to GA4 properties
- `run_report` — pull all the metrics for the email

## Working with Claude on this project

Same defaults as the Google Ads MCP and `~/Projects/wealth/CLAUDE.md`:
- Plain English; outputs and visual behavior over diffs
- Make reasonable calls and flag assumptions instead of blocking
- End-of-turn summary: 1–2 sentences, what changed and what's next

Future sessions: read this file first to orient. Update in place when status changes or design decisions land.
