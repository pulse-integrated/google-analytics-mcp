#!/usr/bin/env bash
#
# Deploy the ALL-CLIENT GA4 MCP as a Cloud Run service, ready to add as a
# Claude organization connector.
#
# This is a sibling of the single-property `ga-mcp` service (see README.md in
# this folder). Same image, same code, two differences:
#
#   1. It runs as the analytics service account that already has GA access to
#      every Pulse client account, instead of the one-property runtime SA.
#   2. GA_ALLOWED_PROPERTY_ID is deliberately NOT set, so no code-level pin
#      narrows it to a single property. The service account's GA permissions
#      are the scope: it can read exactly the properties it has been added to,
#      and nothing else. The server exposes no mutation tools.
#
# Safe to re-run: every step is idempotent, and the auth token is only created
# if the secret does not already exist.
#
# Usage:   ./deploy/deploy-all-clients.sh
# Requires: gcloud, authenticated as someone with Owner/Editor on $PROJECT_ID.

set -euo pipefail

PROJECT_ID="${PROJECT_ID:-balmy-link-497713-u1}"
REGION="${REGION:-us-central1}"
SERVICE="${SERVICE:-ga-mcp-all}"
SA_EMAIL="${SA_EMAIL:-hosting-analytics@balmy-link-497713-u1.iam.gserviceaccount.com}"
SECRET="${SECRET:-mcp-auth-token-all}"

DEPLOY_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
URL_FILE="${DEPLOY_DIR}/.connector-url-all.txt"
cd "${DEPLOY_DIR}/.."   # repo root: this is the Cloud Run build context

echo "==> project ${PROJECT_ID} | service ${SERVICE} | region ${REGION}"
echo "    runtime service account: ${SA_EMAIL}"

echo "==> enabling APIs (no-op if already on)"
gcloud services enable --project "${PROJECT_ID}" \
  run.googleapis.com \
  cloudbuild.googleapis.com \
  artifactregistry.googleapis.com \
  secretmanager.googleapis.com \
  analyticsadmin.googleapis.com \
  analyticsdata.googleapis.com

echo "==> shared auth token"
if gcloud secrets describe --project "${PROJECT_ID}" "${SECRET}" >/dev/null 2>&1; then
  echo "    secret ${SECRET} already exists, reusing it"
else
  # Hex, not base64: the token travels as a URL path segment because this
  # Claude org does not have the connector request-headers beta enabled.
  openssl rand -hex 32 | tr -d '\n' |
    gcloud secrets create --project "${PROJECT_ID}" "${SECRET}" --data-file=- --replication-policy=automatic
  echo "    created secret ${SECRET}"
fi
gcloud secrets add-iam-policy-binding --project "${PROJECT_ID}" "${SECRET}" \
  --member="serviceAccount:${SA_EMAIL}" \
  --role="roles/secretmanager.secretAccessor" >/dev/null
echo "    runtime SA can read it"

# --allow-unauthenticated refers to Cloud Run's own IAM layer only. Claude's
# servers call this endpoint with no GCP credentials; the shared token in the
# URL path is the gate (see analytics_mcp/http_server.py).
echo "==> deploying (builds from source; first run takes a few minutes)"
gcloud run deploy "${SERVICE}" \
  --project "${PROJECT_ID}" \
  --source . \
  --region "${REGION}" \
  --service-account "${SA_EMAIL}" \
  --allow-unauthenticated \
  --set-secrets "MCP_AUTH_TOKEN=${SECRET}:latest" \
  --min-instances 1 \
  --max-instances 4

# Guard: the whole point of this service is multi-property access. If a pin
# ever gets set on it by hand, every by-ID tool would fail for other clients.
if gcloud run services describe "${SERVICE}" --project "${PROJECT_ID}" --region "${REGION}" \
  --format='value(spec.template.spec.containers[0].env)' 2>/dev/null |
  grep -q 'GA_ALLOWED_PROPERTY_ID'; then
  echo "WARNING: GA_ALLOWED_PROPERTY_ID is set on ${SERVICE}. This service is" >&2
  echo "         supposed to be unpinned; remove it with:" >&2
  echo "         gcloud run services update ${SERVICE} --project ${PROJECT_ID} --region ${REGION} \\" >&2
  echo "           --remove-env-vars GA_ALLOWED_PROPERTY_ID" >&2
fi

URL="$(gcloud run services describe "${SERVICE}" --project "${PROJECT_ID}" --region "${REGION}" --format='value(status.url)')"
TOKEN="$(gcloud secrets versions access latest --project "${PROJECT_ID}" --secret="${SECRET}")"
INIT='{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"smoke","version":"1"}}}'

echo "==> smoke test"
probe() { # probe <path> -> http status
  curl -s -o /dev/null -w '%{http_code}' -X POST "${URL}$1" \
    -H 'Content-Type: application/json' \
    -H 'Accept: application/json, text/event-stream' \
    -d "${INIT}"
}
echo "    /mcp with no token      -> $(probe "/mcp")            (expect 401)"
echo "    /mcp/<token>            -> $(probe "/mcp/${TOKEN}")            (expect 200)"
echo "    /.well-known probe      -> $(curl -s -o /dev/null -w '%{http_code}' \
  "${URL}/.well-known/oauth-protected-resource/mcp")            (expect 404)"
# No /healthz check: Cloud Run's frontend answers that exact path itself
# (404) before the request reaches the container, on this service and on ga-mcp
# alike. The container is proven live by the 200 above.

# The connector URL contains the token, so it goes to a gitignored file (and
# the clipboard) instead of the terminal.
( umask 077; printf '%s/mcp/%s\n' "${URL}" "${TOKEN}" >"${URL_FILE}" )
if command -v pbcopy >/dev/null 2>&1; then
  tr -d '\n' <"${URL_FILE}" | pbcopy
  echo "==> connector URL copied to your clipboard"
fi
echo "==> connector URL also saved to: deploy/$(basename "${URL_FILE}")"
echo "    (gitignored, contains the auth token: paste it into Claude admin"
echo "     settings only, never into chat or a ticket)"
