"""
MCP server entrypoint.

Runs the MCP server over SSE (HTTP), fronted by the Auth0 auth
middleware, with an unauthenticated /health route for the ALB target
group health check.

Local run:
    export AUTH0_DOMAIN=your-tenant.us.auth0.com
    export AUTH0_CLIENT_ID=xxxx
    export AUTH0_AUDIENCE=http://localhost:8080/sse
    python server.py

In ECS Fargate, these env vars are injected via the task definition,
and AWS credentials come from the task's IAM role automatically.
"""

import os
import logging

import uvicorn
from starlette.middleware import Middleware
from starlette.responses import JSONResponse, PlainTextResponse
from starlette.routing import Route
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings

from auth import Auth0AuthMiddleware, ISSUER
from s3_tools import register_s3_tools

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
logger = logging.getLogger("mcp-s3-server")

mcp = FastMCP(
    "s3-mcp-server",
    # The SDK's DNS-rebinding Host-header check defaults to an empty
    # allowlist, which rejects every request arriving through CloudFront.
    # Auth0AuthMiddleware already enforces bearer-token auth on every
    # route in front of this, so the extra protection is redundant here.
    transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
)
register_s3_tools(mcp)


async def health(request):
    # No auth on this route — it's what the ALB target group polls.
    return PlainTextResponse("ok")


async def oauth_protected_resource_metadata(request):
    # RFC 9728 discovery doc — tells MCP clients (e.g. mcp-remote) that
    # Auth0, not this server, is the authorization server to redirect to.
    #
    # request.base_url reports plain http here because CloudFront and the
    # ALB both talk to this container over HTTP — only CloudFront terminates
    # real TLS with the client. This server is only ever reached externally
    # through that HTTPS front door, so hardcode the scheme rather than
    # trust it; clients validate this value against the URL they connected
    # with, and a scheme mismatch causes them to reject the whole document.
    host = request.headers.get("host", request.url.hostname)
    resource = f"https://{host}/sse"
    return JSONResponse({
        "resource": resource,
        "authorization_servers": [ISSUER],
    })


def build_app():
    app = mcp.sse_app()

    # Health check and OAuth discovery must be reachable without a token.
    app.router.routes.insert(0, Route("/health", health))
    app.router.routes.insert(
        0, Route("/.well-known/oauth-protected-resource", oauth_protected_resource_metadata)
    )

    # Auth runs on every other route.
    app.user_middleware.insert(0, Middleware(Auth0AuthMiddleware))
    app.middleware_stack = app.build_middleware_stack()

    return app


app = build_app()

if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8080"))
    logger.info("Starting MCP S3 server on port %s", port)
    uvicorn.run(app, host="0.0.0.0", port=port)
