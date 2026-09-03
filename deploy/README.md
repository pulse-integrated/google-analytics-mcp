# Remote deployment — org-wide Claude connector (Cloud Run)

This deploys the GA4 MCP as a **remote MCP server** on Cloud Run and adds it to
your Claude organization as a **custom connector**, so every member can use it
in the desktop app, web, and mobile — scoped to **one GA4 property**.

How the scoping works (two layers, defense in depth):

1. **Service-account GA ACL (primary).** The server runs as one GCP service
   account. You grant that account **Viewer on exactly one GA4 property**.
   It physically cannot read any other property.
2. **`GA_ALLOWED_PROPERTY_ID` pin (backstop).** Every property-scoped tool is
   locked to that same ID in code (`analytics_mcp/tools/utils.py`), so even a
   mis-granted account can't be steered to another site.

Auth to the endpoint is a single **shared bearer token** — matching the
"everyone shares one service-account credential" model. No per-user login, no
OAuth server.

---

## 0. Prerequisites

- `gcloud` CLI, authenticated (`gcloud auth login`) as someone with
  Owner/Editor on the GCP project.
- Reuse the **same GCP project** as the Google Ads MCP (the GA Admin + Data
  APIs are enabled there already — see the main README).
- The numeric **GA4 property ID** for the one site (e.g. `123456789`).
- You are an **Owner** of the Claude organization (to add the connector).

```bash
# --- Fill these in ---
export PROJECT_ID="your-gcp-project"        # same project as the Ads MCP
export REGION="us-central1"
export PROPERTY_ID="123456789"              # the ONE GA4 property to expose
export SERVICE="ga-mcp"
export SA_NAME="ga-mcp-runtime"
export SA_EMAIL="${SA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com"

gcloud config set project "$PROJECT_ID"
```

## 1. Enable APIs (one-time)

```bash
gcloud services enable \
  run.googleapis.com \
  cloudbuild.googleapis.com \
  artifactregistry.googleapis.com \
  secretmanager.googleapis.com \
  analyticsadmin.googleapis.com \
  analyticsdata.googleapis.com
```

## 2. Create the runtime service account

No GCP project IAM roles are needed for GA access — GA permissions are granted
inside Analytics (step 3), not via GCP IAM.

```bash
gcloud iam service-accounts create "$SA_NAME" \
  --display-name="GA4 MCP (Cloud Run runtime)"
```

## 3. Grant the service account access to the ONE property  ⚠️ the crux

This is what limits the connector to a single site. In the **Google Analytics
Admin UI**:

1. Open **Admin** → select the target **property** → **Property Access
   Management**.
2. Click **+** → **Add users**.
3. Email: the service-account address (`echo $SA_EMAIL`).
4. Role: **Viewer** (read-only). Uncheck "Notify by email".
5. Save.

Do **not** grant access at the account level — property-level only.

## 4. Create the shared bearer token

```bash
# Strong random token; store it in Secret Manager.
openssl rand -base64 32 | tr -d '\n' | \
  gcloud secrets create mcp-auth-token --data-file=-

# Let the runtime SA read it.
gcloud secrets add-iam-policy-binding mcp-auth-token \
  --member="serviceAccount:${SA_EMAIL}" \
  --role="roles/secretmanager.secretAccessor"
```

Keep a copy of the token value — you'll paste it into Claude in step 6:

```bash
gcloud secrets versions access latest --secret=mcp-auth-token; echo
```

## 5. Deploy to Cloud Run

Public ingress is intentional: Claude's servers call the endpoint without GCP
credentials, and **our bearer token is the gate**. `--allow-unauthenticated`
refers only to Cloud Run's own IAM layer.

```bash
gcloud run deploy "$SERVICE" \
  --source . \
  --region "$REGION" \
  --service-account "$SA_EMAIL" \
  --allow-unauthenticated \
  --set-env-vars "GA_ALLOWED_PROPERTY_ID=${PROPERTY_ID}" \
  --set-secrets "MCP_AUTH_TOKEN=mcp-auth-token:latest" \
  --min-instances 0 --max-instances 4

# Endpoint:
URL="$(gcloud run services describe "$SERVICE" --region "$REGION" --format='value(status.url)')"
echo "Connector URL:  ${URL}/mcp"
```

Smoke-test (expect `401` without the token, `200` with it):

```bash
TOKEN="$(gcloud secrets versions access latest --secret=mcp-auth-token)"
curl -s -o /dev/null -w "no-token  -> %{http_code}\n" -X POST "${URL}/mcp" \
  -H "Content-Type: application/json" -H "Accept: application/json, text/event-stream" \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"c","version":"1"}}}'
curl -s -o /dev/null -w "with-token-> %{http_code}\n" -X POST "${URL}/mcp" \
  -H "Authorization: Bearer ${TOKEN}" \
  -H "Content-Type: application/json" -H "Accept: application/json, text/event-stream" \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"c","version":"1"}}}'
```

## 6. Add it as a Claude organization connector

As an **org Owner** → **Admin settings → Connectors → Add custom connector**:

- **URL:** `${URL}/mcp`
- **Request headers** → add `Authorization` with value `Bearer <token>`
  (include the word `Bearer` and a space, then the token from step 4).
- Add.

Members then go to **Settings → Connectors**, find it under the **Custom**
label, and click **Connect**. It's now available via the **+** menu in any
chat, on desktop / web / mobile.

> ⚠️ **Beta gate:** the connector **Request headers** feature is currently a
> gated beta. If you don't see a Request-headers section in the dialog, contact
> your Anthropic representative to enable it for the org. Until then, the
> alternatives are: (a) put the token in the URL path instead (a small server
> change — ask and I'll wire `/<token>/mcp`), or (b) implement OAuth (heavier,
> only needed if you want per-user identity, which this shared-SA model does
> not).

---

## Operations

- **Rotate the token:** add a new secret version, redeploy (`--set-secrets …:latest`),
  then update the header value in the Claude connector.
  ```bash
  openssl rand -base64 32 | tr -d '\n' | gcloud secrets versions add mcp-auth-token --data-file=-
  gcloud run services update "$SERVICE" --region "$REGION" --set-secrets "MCP_AUTH_TOKEN=mcp-auth-token:latest"
  ```
- **Change the exposed property:** update the GA property grant (step 3) **and**
  `GA_ALLOWED_PROPERTY_ID`:
  ```bash
  gcloud run services update "$SERVICE" --region "$REGION" --set-env-vars "GA_ALLOWED_PROPERTY_ID=NEW_ID"
  ```
- **Logs:** `gcloud run services logs read "$SERVICE" --region "$REGION"`
- **Tear down:** `gcloud run services delete "$SERVICE" --region "$REGION"`

## Notes

- No credential **key file** is ever created — Cloud Run's runtime service
  account authenticates to GA via the metadata server (workload identity). The
  server keeps requesting the `analytics.readonly` scope (see
  `analytics_mcp/tools/client.py`); if you hit a scope error, that's the line
  to check.
- The server is **read-only** (no mutation tools), stateless, and scales to
  zero when idle.

---

# All-client variant (`ga-mcp-all`)

A second Cloud Run service in the same project exposes **every Pulse client
property** instead of one. Deployed by
[`deploy-all-clients.sh`](deploy-all-clients.sh): re-runnable, idempotent:

```bash
./deploy/deploy-all-clients.sh          # then add the printed URL as a connector
```

| | `ga-mcp` (single property) | `ga-mcp-all` (all clients) |
|---|---|---|
| Runtime service account | `ga-mcp-runtime@…` | `hosting-analytics@…` |
| GA access | Viewer on 1 property | already Viewer across all client accounts |
| `GA_ALLOWED_PROPERTY_ID` | set (code pin) | **unset on purpose** |
| Auth secret | `mcp-auth-token` | `mcp-auth-token-all` |
| Scope comes from | the pin + the ACL | the ACL only |

Why reuse `hosting-analytics` instead of creating a new runtime SA: it already
holds GA access to all 29 client accounts (it is the identity the hosting
automation reports with). A fresh SA would need a manual Viewer grant on each
account one at a time in the GA UI, because the Admin API `accessBindings`
route needs v1alpha *and* a custom OAuth client: gcloud's default client is
blocked for analytics scopes.

The server exposes no mutation tools, so this connector is read-only whatever
its identity can see. **Adding a new client site later:** add
`hosting-analytics@balmy-link-497713-u1.iam.gserviceaccount.com` as a Viewer on
the new GA property (or its account): no redeploy needed.

## Adding it as the org connector

**Preferred: header auth.** The connector dialog now exposes request headers,
so set it up as:

- **URL:** `https://ga-mcp-all-818312959370.us-central1.run.app/mcp` (bare, no
  token in the path)
- **Authentication:** None. The server runs no OAuth and no authorization
  server, so leave the auth-client fields alone.
- **Request header:** `Authorization` = `Bearer <token>` (the value of secret
  `mcp-auth-token-all`)

The dialog warns that sign-in was "Detected" and that the connector will likely
fail without it. That detection is just our own 401: an unauthenticated probe
of `/mcp` correctly answers `401` with `WWW-Authenticate: Bearer`, which is
bearer auth, not OAuth. Verified 2026-09-03 that the bare URL plus that header
returns `200` and lists all 9 tools. The warning can be ignored.

Keeping the token in a header instead of the URL path keeps it out of Cloud Run
access logs and browser history. The token-in-URL form below still works and is
the fallback if the header method is ever unavailable.

### Fallback: token in the URL path

Two things to remember:

- Use the **full URL including the token path segment** (the script puts it on
  your clipboard and in `deploy/.connector-url-all.txt`, which is gitignored).
  A bare URL makes Claude attempt OAuth dynamic client registration and every
  member sees "Couldn't register with … sign-in service".
- Give it a name that distinguishes it from the single-property connector,
  e.g. "Pulse Google Analytics: All Clients".

## Rotating the token

```bash
openssl rand -hex 32 | tr -d '\n' | \
  gcloud secrets versions add mcp-auth-token-all --project balmy-link-497713-u1 --data-file=-
gcloud run services update ga-mcp-all --project balmy-link-497713-u1 \
  --region us-central1 --update-secrets MCP_AUTH_TOKEN=mcp-auth-token-all:latest
```

Then update the connector URL in Claude admin settings. Old URL stops working
as soon as the new revision serves traffic.

## Notes

- `--min-instances 1`: with scale-to-zero, the first call after an idle period
  showed up in Claude as a sleeping connector with no tools.
- `GET /healthz` is answered by Cloud Run's own frontend (404) before reaching
  the container, on both services. Not a health signal; use the `/mcp/<token>`
  `initialize` probe in the script instead.
