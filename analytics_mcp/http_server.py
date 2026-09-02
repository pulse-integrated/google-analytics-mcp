# Copyright 2025 Google LLC All Rights Reserved.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#      http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Pulse fork: streamable-HTTP transport for org-wide remote deployment.

Upstream ships stdio only (see ``server.py``). This module serves the SAME
``coordinator.app`` over streamable HTTP so the server can run remotely
(Cloud Run) and be added as a Claude *organization connector* — available to
every member across web, desktop, and mobile.

Identity & scope (see deploy/README.md):
  * The process runs as a single GA4 *service account* (Cloud Run runtime SA),
    granted Viewer on exactly ONE GA4 property. That property ACL is the
    primary single-site guard.
  * ``GA_ALLOWED_PROPERTY_ID`` pins every by-ID tool to that same property in
    code (defense in depth — see analytics_mcp/tools/utils.py).

Auth: a single shared bearer token (``MCP_AUTH_TOKEN``). This matches the
"everyone shares one credential / service account" model that Claude's
connector Request-headers feature is built for — Claude sends
``Authorization: Bearer <token>`` on every request. There is no per-user
login and no OAuth server to run.
"""

import contextlib
import hmac
import os
import sys

import uvicorn
from starlette.applications import Starlette
from starlette.responses import Response
from starlette.routing import Mount, Route
from starlette.types import Receive, Scope, Send

from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings

import analytics_mcp.coordinator as coordinator

# Path the MCP endpoint is mounted at. The Claude connector URL is
# "https://<host>/mcp".
_MCP_PATH = "/mcp"
# Unauthenticated paths (Cloud Run health checks hit "/").
_OPEN_PATHS = frozenset({"/healthz"})


def _require_token() -> str:
    """Returns the shared bearer token, or exits if it is missing.

    Fails closed: we never want to accidentally deploy a public, read-write
    path to a client's analytics behind no credential at all.
    """
    token = os.environ.get("MCP_AUTH_TOKEN", "").strip()
    if not token:
        print(
            "FATAL: MCP_AUTH_TOKEN is not set. Refusing to start an "
            "unauthenticated public MCP endpoint. Set MCP_AUTH_TOKEN, or "
            "MCP_ALLOW_UNAUTHENTICATED=1 for local development only.",
            file=sys.stderr,
        )
        sys.exit(1)
    return token


class BearerAuthASGI:
    """Pure-ASGI shared-token gate.

    Implemented as raw ASGI (not Starlette ``BaseHTTPMiddleware``) on purpose:
    BaseHTTPMiddleware buffers the response body, which breaks the streamable
    transport's SSE streams. This wrapper only inspects the request headers and
    either short-circuits with 401 or passes the untouched scope through.
    """

    def __init__(self, app, token: str):
        self._app = app
        self._expected_header = f"Bearer {token}".encode()
        self._path_token = token

    async def __call__(
        self, scope: Scope, receive: Receive, send: Send
    ) -> None:
        if scope["type"] != "http" or scope.get("path") in _OPEN_PATHS:
            await self._app(scope, receive, send)
            return

        if self._authorized(scope):
            await self._app(scope, receive, send)
            return

        # Unauthorized. If this is an OAuth discovery probe, answer 404 with no
        # WWW-Authenticate header. Newer Claude clients probe RFC 9728 /
        # RFC 8414 well-known paths on connect; a 401+WWW-Authenticate there is
        # read as "this server is OAuth-protected" and triggers dynamic client
        # registration, which fails ("Couldn't register with sign-in service")
        # because we run no OAuth server. A clean 404 tells the client there is
        # no OAuth here, so it connects using the token in the URL path instead.
        if scope.get("path", "").startswith("/.well-known/"):
            await send(
                {
                    "type": "http.response.start",
                    "status": 404,
                    "headers": [(b"content-type", b"application/json")],
                }
            )
            await send(
                {
                    "type": "http.response.body",
                    "body": b'{"error": "not found"}',
                }
            )
            return

        await send(
            {
                "type": "http.response.start",
                "status": 401,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"www-authenticate", b"Bearer"),
                ],
            }
        )
        await send(
            {
                "type": "http.response.body",
                "body": b'{"error": "unauthorized"}',
            }
        )

    def _authorized(self, scope: Scope) -> bool:
        """Accept a valid bearer header OR the token as a URL path segment."""
        headers = dict(scope.get("headers") or [])
        presented = headers.get(b"authorization", b"")
        # Constant-time compare to avoid leaking the token via timing.
        if hmac.compare_digest(presented, self._expected_header):
            return True
        # Fallback for clients that can't send a custom Authorization header
        # (e.g. Claude orgs without the Request-headers beta): accept the token
        # as a URL path segment — connector URL "https://<host>/mcp/<TOKEN>".
        # ponytail: a token in the URL can surface in access logs; acceptable
        # for this read-only, single-property internal connector. Use a
        # URL-safe token, rotate if exposed, and prefer the header method once
        # the beta is enabled. Both methods work at once.
        for seg in scope.get("path", "").strip("/").split("/"):
            if seg and hmac.compare_digest(seg, self._path_token):
                return True
        return False


def build_app():
    """Builds the ASGI application (Starlette + streamable-HTTP + auth gate)."""
    session_manager = StreamableHTTPSessionManager(
        app=coordinator.app,
        # Stateless: each request is independent, so Cloud Run can scale out
        # with no session affinity. GA reporting is request/response only.
        stateless=True,
        security_settings=TransportSecuritySettings(
            # The bearer token is the real gate. DNS-rebinding protection
            # guards browser-reachable localhost servers, which does not apply
            # to this token-gated, server-to-server public endpoint.
            enable_dns_rebinding_protection=False,
        ),
    )

    async def handle_mcp(scope: Scope, receive: Receive, send: Send) -> None:
        await session_manager.handle_request(scope, receive, send)

    async def healthz(_request):
        return Response("ok")

    @contextlib.asynccontextmanager
    async def lifespan(_app):
        # The session manager must run inside its own task-group lifespan.
        async with session_manager.run():
            yield

    app = Starlette(
        routes=[
            # Health route is matched first. The MCP handler is a catch-all so
            # the connector URL works at exactly "/mcp" (and "/mcp/") with no
            # 307 redirect — the handler dispatches on HTTP method, not path.
            Route("/healthz", healthz),
            Mount("/", app=handle_mcp),
        ],
        lifespan=lifespan,
    )

    if os.environ.get("MCP_ALLOW_UNAUTHENTICATED") == "1":
        print(
            "WARNING: MCP auth is DISABLED (MCP_ALLOW_UNAUTHENTICATED=1). "
            "Local development only — never deploy this way.",
            file=sys.stderr,
        )
        return app

    return BearerAuthASGI(app, _require_token())


def run_http():
    """Runs the streamable-HTTP server (entry point: analytics-mcp-http)."""
    port = int(os.environ.get("PORT", "8080"))
    host = os.environ.get("HOST", "0.0.0.0")
    print(
        f"Starting MCP streamable-HTTP server on {host}:{port}{_MCP_PATH}",
        file=sys.stderr,
    )
    uvicorn.run(build_app(), host=host, port=port, log_level="info")


if __name__ == "__main__":
    run_http()
