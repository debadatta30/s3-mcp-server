"""
Auth0 OAuth2 token validation middleware for the MCP server.

Every request (except the ALB health check) must carry a valid
'Authorization: Bearer <access_token>' header issued by the configured
Auth0 tenant for the configured API audience. The token signature is
checked against Auth0's public JWKS (cached in memory, refreshed hourly
or on unknown 'kid').
"""

import os
import time
import logging

import httpx
from jose import jwt, JWTError
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse

logger = logging.getLogger("mcp-s3-server.auth")

AUTH0_DOMAIN = os.environ["AUTH0_DOMAIN"]
AUTH0_CLIENT_ID = os.environ["AUTH0_CLIENT_ID"]
AUTH0_AUDIENCE = os.environ["AUTH0_AUDIENCE"]

ISSUER = f"https://{AUTH0_DOMAIN}/"
JWKS_URL = f"https://{AUTH0_DOMAIN}/.well-known/jwks.json"

# Paths that must be reachable without a token: the ALB health check,
# and the OAuth discovery doc MCP clients fetch before they have a token.
PUBLIC_PATHS = {"/health", "/.well-known/oauth-protected-resource"}

_jwks_cache = {"keys": None, "fetched_at": 0.0}
JWKS_CACHE_TTL_SECONDS = 3600


def _get_jwks():
    now = time.time()
    stale = (now - _jwks_cache["fetched_at"]) > JWKS_CACHE_TTL_SECONDS
    if _jwks_cache["keys"] is None or stale:
        resp = httpx.get(JWKS_URL, timeout=5)
        resp.raise_for_status()
        _jwks_cache["keys"] = resp.json()["keys"]
        _jwks_cache["fetched_at"] = now
    return _jwks_cache["keys"]


def _find_key(kid: str):
    for key in _get_jwks():
        if key["kid"] == kid:
            return key
    # kid not found — could be a key rotation, force one refresh and retry
    _jwks_cache["fetched_at"] = 0.0
    for key in _get_jwks():
        if key["kid"] == kid:
            return key
    return None


def validate_token(token: str) -> dict:
    """Validate an Auth0-issued JWT and return its claims.

    Raises jose.JWTError (or a subclass) on any validation failure —
    bad signature, wrong audience/issuer, expired.
    """
    unverified_header = jwt.get_unverified_header(token)
    kid = unverified_header.get("kid")
    if not kid:
        raise JWTError("Token header missing 'kid'")

    key = _find_key(kid)
    if key is None:
        raise JWTError(f"No matching JWKS key for kid={kid}")

    # Auth0 access tokens carry a proper 'aud' claim (set to the API
    # identifier configured in the Auth0 dashboard), unlike Cognito's,
    # so audience verification can go straight through jose.
    claims = jwt.decode(
        token,
        key,
        algorithms=["RS256"],
        issuer=ISSUER,
        audience=AUTH0_AUDIENCE,
        options={"require_exp": True, "require_iat": True},
    )

    # 'azp' (authorized party) identifies which client the token was
    # issued to. Auth0 only includes it when relevant, so only enforce
    # the match when present rather than requiring it outright.
    azp = claims.get("azp")
    if azp is not None and azp != AUTH0_CLIENT_ID:
        raise JWTError("Token was not issued for this app client")

    return claims


class Auth0AuthMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        if request.url.path in PUBLIC_PATHS:
            return await call_next(request)

        auth_header = request.headers.get("authorization", "")
        if not auth_header.lower().startswith("bearer "):
            logger.warning("Missing/malformed Authorization header from %s", request.client)
            return JSONResponse({"error": "unauthorized"}, status_code=401)

        token = auth_header.split(" ", 1)[1].strip()

        try:
            claims = validate_token(token)
        except JWTError as exc:
            logger.warning("Token rejected: %s", exc)
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        except Exception:
            logger.exception("Unexpected error validating token")
            return JSONResponse({"error": "unauthorized"}, status_code=401)

        # Available to tool handlers / logging further down the stack.
        request.state.user_claims = claims
        request.state.user_sub = claims.get("sub")

        return await call_next(request)
