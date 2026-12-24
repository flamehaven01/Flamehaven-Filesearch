"""
Usage tracking middleware for Flamehaven FileSearch v1.4.1

Records every authenticated API request. Quotas are enforced where the key is
checked (security.py), because the key is not known yet when a middleware starts.
"""

import logging
import time
from datetime import datetime, timezone
from typing import Optional

from fastapi import Request
from starlette.concurrency import run_in_threadpool
from starlette.middleware.base import BaseHTTPMiddleware

from .usage_tracker import (
    UsageRecord,
    get_usage_tracker,
    usage_tracking_enabled,
)

logger = logging.getLogger(__name__)


def _collect_exceeded_quotas(quota_status: dict) -> list:
    """Extract human-readable list of exceeded quota labels from quota_status dict."""
    exceeded = []
    for period in ("daily", "monthly"):
        for metric in ("requests", "tokens"):
            entry = quota_status.get(period, {}).get(metric, {})
            if entry.get("exceeded"):
                exceeded.append(
                    f"{period}_{metric}: {entry['current']}/{entry['limit']}"
                )
    return exceeded


def quota_refusal(api_key_id: str) -> Optional[str]:
    """Reason to refuse a request of this key, None if no set quota is used up."""
    if not usage_tracking_enabled():
        return None
    tracker = get_usage_tracker()
    if tracker.has_quota(tracker.GLOBAL_QUOTA_KEY):
        if tracker.check_global_quota_exceeded()["exceeded"]:
            return "Global system budget exceeded"
    if tracker.has_quota(api_key_id):
        exceeded = _collect_exceeded_quotas(tracker.check_quota_exceeded(api_key_id))
        if exceeded:
            return f"Quota exceeded: {', '.join(exceeded)}"
    return None


class UsageTrackingMiddleware(BaseHTTPMiddleware):
    """Middleware to track API usage"""

    def __init__(self, app, enabled: bool = True):
        super().__init__(app)
        self.enabled = enabled
        if self.enabled:
            logger.info("[UsageMiddleware] Usage tracking enabled")

    async def dispatch(self, request: Request, call_next):
        if not self.enabled:
            return await call_next(request)

        # Skip tracking for non-API routes
        if not request.url.path.startswith("/api"):
            return await call_next(request)

        # Track request
        start_time = time.time()
        request_size = int(request.headers.get("content-length", 0))

        # Process request
        response = await call_next(request)

        # Set while the key was checked; absent on public endpoints
        context = getattr(request.state, "request_context", None)
        if context is None:
            return response
        api_key_id = context.api_key_id

        # Calculate metrics
        duration_ms = (time.time() - start_time) * 1000
        response_size = 0

        # Try to get response size from headers
        if hasattr(response, "headers"):
            response_size = int(response.headers.get("content-length", 0))

        # Estimate token usage (rough approximation: 1 token = 4 characters)
        # For actual token counting, you would integrate with the LLM provider
        request_tokens = request_size // 4
        response_tokens = response_size // 4

        # Record usage
        record = UsageRecord(
            api_key_id=api_key_id,
            endpoint=request.url.path,
            request_tokens=request_tokens,
            response_tokens=response_tokens,
            request_bytes=request_size,
            response_bytes=response_size,
            duration_ms=duration_ms,
            status_code=response.status_code,
            timestamp=datetime.now(timezone.utc),
        )

        try:
            await run_in_threadpool(get_usage_tracker().record_usage, record)
        except Exception as exc:
            # Don't fail request if usage tracking fails
            logger.error(f"[UsageMiddleware] Failed to record usage: {exc}")

        return response
