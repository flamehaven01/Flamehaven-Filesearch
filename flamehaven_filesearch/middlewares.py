"""
Middleware components for FLAMEHAVEN FileSearch API

Request ID tracing, security headers, and request logging.
"""

import asyncio
import logging
import re
import time
import uuid
from typing import Callable

from starlette.exceptions import HTTPException
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from .metrics import MetricsCollector

logger = logging.getLogger(__name__)


class BodyLimitMiddleware:
    """
    Refuses large bodies before they are read.

    FastAPI stores the whole body before it looks at the key, so without this
    anybody could fill the disk.
    """

    # Read without a known key, as much as a form or a question needs
    FREE_BYTES = 1024 * 1024
    WAIT_SECONDS = 30

    def __init__(self, app, limit_for: Callable, is_known: Callable):
        self.app = app
        self.limit_for = limit_for  # path -> bytes
        self.is_known = is_known  # Request -> awaitable bool

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] in ("GET", "HEAD", "OPTIONS"):
            await self.app(scope, receive, send)
            return
        request = Request(scope)
        kind = request.headers.get("content-type", "").lower()
        if kind.startswith("multipart/") and "charset" in kind:
            # CVE-2026-155725: Starlette before 1.11.0 decodes with any codec
            await self._refuse(400, "charset is not allowed here", scope, receive, send)
            return
        length = request.headers.get("content-length", "")
        size = int(length) if length.isdigit() else None
        limit = self.limit_for(scope["path"])
        if size is not None and size > limit:
            await self._refuse(413, "Request is too large", scope, receive, send)
            return
        if size is None and "transfer-encoding" not in request.headers:
            size = 0
        if size is None or size > self.FREE_BYTES:
            try:
                known = await self.is_known(request)
            except HTTPException as exc:
                await self._refuse(
                    exc.status_code, str(exc.detail), scope, receive, send
                )
                return
            if not known:
                await self._refuse(401, "A valid key is needed", scope, receive, send)
                return
        read = 0

        async def counted():
            nonlocal read
            message = await receive()
            read += len(message.get("body") or b"")
            if read > limit:
                raise HTTPException(status_code=413, detail="Request is too large")
            return message

        await self.app(scope, counted, send)

    async def _refuse(self, code: int, message: str, scope, receive, send):
        body = {"error": "HTTP_ERROR", "message": message, "detail": message}
        response = JSONResponse({**body, "status_code": code}, status_code=code)
        response.headers["Connection"] = "close"
        start = {"type": "http.response.start", "status": code}
        await send({**start, "headers": response.raw_headers})
        await send(
            {"type": "http.response.body", "body": response.body, "more_body": True}
        )
        # Most clients read the answer after sending everything, and lose it if the
        # connection is closed before
        try:
            await asyncio.wait_for(self._discard(scope, receive), self.WAIT_SECONDS)
        except asyncio.TimeoutError:
            pass
        await send({"type": "http.response.body", "body": b"", "more_body": False})

    async def _discard(self, scope, receive):
        left = self.limit_for(scope["path"])
        while left > 0:
            message = await receive()
            left -= len(message.get("body") or b"")
            if not message.get("more_body"):
                return


class RequestIDMiddleware(BaseHTTPMiddleware):
    """
    Middleware to add unique request ID to each request

    Adds X-Request-ID header for tracing requests through the system.
    """

    async def dispatch(self, request: Request, call_next: Callable) -> Response:
        # Get request ID from header or generate new one
        request_id = request.headers.get("X-Request-ID") or ""
        if not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", request_id):
            request_id = str(uuid.uuid4())

        # Store in request state for access in endpoints
        request.state.request_id = request_id

        # Process request
        response = await call_next(request)

        # Add request ID to response headers
        response.headers["X-Request-ID"] = request_id

        return response


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """
    Middleware to add security headers to all responses

    Implements OWASP recommended security headers.
    """

    async def dispatch(self, request: Request, call_next: Callable) -> Response:
        response = await call_next(request)

        # Security headers
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["X-XSS-Protection"] = "1; mode=block"
        response.headers["Strict-Transport-Security"] = (
            "max-age=31536000; includeSubDomains"
        )

        # CSP: dashboard static files need external CDN access (Tailwind, Google Fonts)
        # API endpoints keep a strict policy
        if request.url.path.startswith("/dashboard"):
            csp = (
                "default-src 'self'; "
                "script-src 'self' 'unsafe-inline' https://cdn.tailwindcss.com; "
                "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
                "font-src 'self' https://fonts.gstatic.com; "
                "img-src 'self' data:; "
                "connect-src 'self'; "
                "frame-ancestors 'none';"
            )
        elif request.url.path in ("/docs", "/redoc"):
            # FastAPI's documentation pages load Swagger UI / ReDoc from a CDN
            csp = (
                "default-src 'self'; "
                "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
                "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net "
                "https://fonts.googleapis.com; "
                "font-src 'self' https://fonts.gstatic.com; "
                "img-src 'self' data: https://fastapi.tiangolo.com "
                "https://cdn.redoc.ly; "
                "worker-src 'self' blob:; "
                "connect-src 'self'; "
                "frame-ancestors 'none';"
            )
        else:
            csp = (
                "default-src 'self'; "
                "script-src 'self' 'unsafe-inline'; "
                "style-src 'self' 'unsafe-inline'; "
                "img-src 'self' data:; "
                "font-src 'self'; "
                "connect-src 'self'; "
                "frame-ancestors 'none';"
            )

        response.headers["Content-Security-Policy"] = csp
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Permissions-Policy"] = (
            "geolocation=(), microphone=(), camera=(), payment=(), usb=()"
        )

        return response


class RequestLoggingMiddleware(BaseHTTPMiddleware):
    """
    Middleware to log all requests with timing information

    Logs request method, path, status code, and duration.
    """

    async def dispatch(self, request: Request, call_next: Callable) -> Response:
        # Start timer
        start_time = time.time()

        # Get request ID
        request_id = getattr(request.state, "request_id", "unknown")

        # Log request
        logger.info(f"[{request_id}] {request.method} {request.url.path} - Started")

        # Process request
        try:
            response = await call_next(request)

            # Calculate duration
            duration = time.time() - start_time

            # Log response
            logger.info(
                f"[{request_id}] {request.method} {request.url.path} - "
                f"Status: {response.status_code} - Duration: {duration:.3f}s"
            )

            MetricsCollector.record_request(
                request.method,
                # the route, not the URL: one label per endpoint
                getattr(request.scope.get("route"), "path", "unmatched"),
                response.status_code,
                duration,
            )

            # Add timing header
            response.headers["X-Response-Time"] = f"{duration:.3f}s"

            return response

        except Exception as exc:
            # Calculate duration
            duration = time.time() - start_time

            # Log error
            logger.error(
                f"[{request_id}] {request.method} {request.url.path} - "
                f"Error: {str(exc)} - Duration: {duration:.3f}s"
            )

            raise


class CORSHeadersMiddleware(BaseHTTPMiddleware):
    """
    Enhanced CORS middleware with configurable origins

    Adds proper CORS headers based on origin whitelist.
    """

    def __init__(self, app, allowed_origins: list = None):
        super().__init__(app)
        self.allowed_origins = allowed_origins or ["*"]

    async def dispatch(self, request: Request, call_next: Callable) -> Response:
        origin = request.headers.get("origin")

        # Handle preflight without hitting downstream routes
        if request.method == "OPTIONS":
            response = Response(status_code=204)
        else:
            response = await call_next(request)

        # Add CORS headers
        if "*" in self.allowed_origins:
            response.headers["Access-Control-Allow-Origin"] = "*"
        elif origin and origin in self.allowed_origins:
            response.headers["Access-Control-Allow-Origin"] = origin
            response.headers["Vary"] = "Origin"

        response.headers["Access-Control-Allow-Methods"] = (
            "GET, POST, PUT, DELETE, OPTIONS"
        )
        response.headers["Access-Control-Allow-Headers"] = (
            "Content-Type, Authorization, X-API-Key, X-Request-ID"
        )
        response.headers["Access-Control-Expose-Headers"] = (
            "X-Request-ID, X-Response-Time"
        )
        response.headers["Access-Control-Max-Age"] = "3600"

        return response


# Helper function to extract request ID from request
def get_request_id(request: Request) -> str:
    """
    Extract request ID from request state

    Args:
        request: FastAPI Request object

    Returns:
        Request ID string
    """
    return getattr(request.state, "request_id", "unknown")
