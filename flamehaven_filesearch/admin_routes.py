"""
Admin routes for API key management in FLAMEHAVEN FileSearch v1.2.0

Endpoints:
- POST /api/admin/keys - Create new API key
- GET /api/admin/keys - List user's API keys
- DELETE /api/admin/keys/{key_id} - Revoke API key
- GET /api/admin/usage - Get usage statistics
"""

import hmac
import logging
import os
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field

from .auth import get_iam_provider, get_key_manager
from .cache import get_all_cache_stats, reset_all_caches
from .config import Config
from .oauth import is_jwt_format, oauth_has_admin, validate_oauth_token
from .security import client_address, record_key, refuse_guessing
from .usage_tracker import QuotaConfig, get_usage_tracker
from .vector_store import create_vector_store

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/admin", tags=["Admin"])


# Pydantic models
class CreateAPIKeyRequest(BaseModel):
    """Request to create new API key"""

    name: str = Field(..., description="Friendly name for the key")
    permissions: Optional[List[str]] = Field(
        default=None,
        description="Permissions list. Default: [upload, search, stores]. To see and "
        "open whole documents: documents:read, to delete single ones: documents:delete",
    )
    rate_limit_per_minute: int = Field(
        default=100, ge=1, description="Rate limit in requests per minute"
    )
    expires_in_days: Optional[int] = Field(
        default=None, ge=1, description="Days until expiration"
    )


class CreateAPIKeyResponse(BaseModel):
    """Response with new API key (shown only once)"""

    id: str
    key: str
    name: str
    created_at: str
    permissions: List[str]
    rate_limit_per_minute: int
    warning: str = (
        "Save your API key in a secure location. " "You won't be able to see it again."
    )


class ListAPIKeysResponse(BaseModel):
    """Response with list of API keys"""

    keys: List[dict]


class UsageStatsResponse(BaseModel):
    """Usage statistics response"""

    period_days: int
    total_requests: int
    by_endpoint: dict
    by_key: dict


# Helper functions


def _parse_bearer_token(request: Request) -> str:
    """Extract bearer token from Authorization header; raise 401 on invalid format."""
    auth_header = request.headers.get("Authorization", "")
    if not auth_header:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
            headers={"WWW-Authenticate": "Bearer"},
        )
    parts = auth_header.split()
    if len(parts) != 2 or parts[0].lower() != "bearer":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid Authorization header",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return parts[1]


def _try_oauth_admin(key: str, config: Config) -> "Optional[str]":
    """Return subject if key is a valid admin OAuth token, None if OAuth path doesn't apply.

    Raises 403 if token looks like OAuth but lacks admin permission.
    """
    if not (config.oauth_enabled and is_jwt_format(key)):
        return None
    oauth_info = validate_oauth_token(key, config=config)
    if oauth_info and oauth_has_admin(oauth_info, config=config):
        return oauth_info.subject
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="Admin permission required",
    )


def _find_admin(key: str) -> str:
    """Resolve admin identity from env admin key, IAM provider, or API key with admin perm."""
    admin_key = os.getenv("FLAMEHAVEN_ADMIN_KEY")
    if admin_key and hmac.compare_digest(key.encode(), admin_key.encode()):
        return "admin"

    iam = get_iam_provider()
    iam_user = iam.validate_admin_token(key)
    if iam_user:
        return iam_user

    key_manager = get_key_manager()
    api_key_info = key_manager.validate_key(key)
    if not api_key_info:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid API key",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if "admin" not in set(api_key_info.permissions or []):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin permission required",
        )
    return api_key_info.user_id


def _get_admin_user(request: Request) -> str:
    """Extract and validate admin identity from the request Authorization header."""
    return admin_of(request, _parse_bearer_token(request))


def admin_of(request: Request, key: str) -> str:
    """Who manages the server with this key; raises 401 or 403 if nobody does."""
    address = client_address(request)
    refuse_guessing(address, key)
    try:
        user = _try_oauth_admin(key, Config.from_env()) or _find_admin(key)
    except HTTPException as exc:
        if exc.status_code == status.HTTP_401_UNAUTHORIZED:
            record_key(address, key, right=False)
        raise
    record_key(address, key, right=True)
    return user


# Admin endpoints


@router.post("/keys", response_model=CreateAPIKeyResponse)
async def create_api_key(
    key_data: CreateAPIKeyRequest,
    current_user: str = Depends(_get_admin_user),
):
    """
    Create a new API key

    Requires admin authentication (separate admin key management flow)
    """
    key_manager = get_key_manager()

    try:
        default_permissions = key_data.permissions or ["upload", "search", "stores"]
        key_id, plain_key = key_manager.generate_key(
            user_id=current_user,
            name=key_data.name,
            permissions=default_permissions,
            rate_limit_per_minute=key_data.rate_limit_per_minute,
            expires_in_days=key_data.expires_in_days,
        )

        logger.info(
            "API key created: %s (name=%s, user=%s)",
            key_id,
            key_data.name,
            current_user,
        )

        return {
            "id": key_id,
            "key": plain_key,
            "name": key_data.name,
            "created_at": key_manager.validate_key(plain_key).created_at,
            "permissions": default_permissions,
            "rate_limit_per_minute": key_data.rate_limit_per_minute,
        }

    except Exception as e:
        logger.error("Failed to create API key: %s", e)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to create API key",
        )


@router.get("/keys", response_model=ListAPIKeysResponse)
async def list_api_keys(
    current_user: str = Depends(_get_admin_user),
):
    """
    List all API keys for current user

    Returns keys without secrets
    """
    key_manager = get_key_manager()

    try:
        keys = key_manager.list_keys(current_user)
        return {"keys": [key.to_dict() for key in keys]}

    except Exception as e:
        logger.error("Failed to list API keys: %s", e)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to list API keys",
        )


@router.delete("/keys/{key_id}")
async def revoke_api_key(
    key_id: str,
    current_user: str = Depends(_get_admin_user),
):
    """
    Revoke (disable) an API key

    The key cannot be used after revocation but is not deleted
    """
    key_manager = get_key_manager()

    try:
        # Verify user owns this key
        keys = key_manager.list_keys(current_user)
        if not any(k.id == key_id for k in keys):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You don't have permission to revoke this key",
            )

        # Revoke the key
        if key_manager.revoke_key(key_id):
            logger.info("API key revoked: %s (user=%s)", key_id, current_user)
            return {"status": "success", "message": "API key revoked"}
        else:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="API key not found",
            )

    except HTTPException:
        raise
    except Exception as e:
        logger.error("Failed to revoke API key: %s", e)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to revoke API key",
        )


@router.get("/usage", response_model=UsageStatsResponse)
async def get_usage_stats(
    days: int = 30,
    current_user: str = Depends(_get_admin_user),
):
    """
    Get API usage statistics for current user

    Parameters:
        days: Number of days to look back (default: 30)
    """
    key_manager = get_key_manager()

    try:
        key_ids = [key.id for key in key_manager.list_keys(current_user)]
        return get_usage_tracker().get_usage_by_keys(key_ids, days=days)

    except Exception as e:
        logger.error("Failed to get usage stats: %s", e)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to get usage statistics",
        )


@router.get("/cache/stats")
async def get_cache_stats(current_user: str = Depends(_get_admin_user)):
    """
    Return current cache statistics (search/file caches).
    """
    try:
        return get_all_cache_stats()
    except Exception as e:
        logger.error("Failed to get cache stats: %s", e)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to get cache stats",
        )


@router.post("/cache/flush")
async def flush_caches(current_user: str = Depends(_get_admin_user)):
    """
    Flush all caches (search + file metadata).
    """
    try:
        reset_all_caches()
        return {"status": "ok", "message": "Caches flushed"}
    except Exception as e:
        logger.error("Failed to flush caches: %s", e)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to flush caches",
        )


# ===== Usage Tracking & Quota Management (v1.4.1) =====


class QuotaConfigRequest(BaseModel):
    """Request to set quota configuration"""

    daily_requests: int = Field(default=10000, ge=0, description="Daily request limit")
    daily_tokens: int = Field(default=1000000, ge=0, description="Daily token limit")
    monthly_requests: int = Field(
        default=300000, ge=0, description="Monthly request limit"
    )
    monthly_tokens: int = Field(
        default=30000000, ge=0, description="Monthly token limit"
    )
    alert_threshold_pct: float = Field(
        default=80.0, description="Alert threshold percentage"
    )


class QuotaStatusResponse(BaseModel):
    """Response with quota status"""

    api_key_id: str
    exceeded: bool
    enforced: bool  # False: no quota was set, the numbers are only shown
    daily: dict
    monthly: dict


@router.get("/usage/detailed")
async def get_detailed_usage(
    api_key_id: Optional[str] = None,
    hours: int = 24,
    current_user: str = Depends(_get_admin_user),
):
    """
    Get detailed usage statistics for the past N hours

    Parameters:
        api_key_id: Optional API key ID to filter by
        hours: Number of hours to look back (default: 24)
    """
    tracker = get_usage_tracker()
    key_manager = get_key_manager()

    try:
        # Verify user owns the key if specified
        if api_key_id:
            keys = key_manager.list_keys(current_user)
            if not any(k.id == api_key_id for k in keys):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="You don't own this API key",
                )

        from datetime import datetime, timedelta, timezone

        end_time = datetime.now(timezone.utc)
        start_time = end_time - timedelta(hours=hours)

        stats = tracker.get_usage_stats(
            api_key_id=api_key_id, start_time=start_time, end_time=end_time
        )

        return {
            "period": f"last_{hours}_hours",
            "start_time": start_time.isoformat(),
            "end_time": end_time.isoformat(),
            "total_requests": stats.total_requests,
            "total_tokens": stats.total_tokens,
            "total_bytes": stats.total_bytes,
            "avg_duration_ms": stats.avg_duration_ms,
            "success_rate": stats.success_rate,
            "top_endpoints": stats.top_endpoints,
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.error("Failed to get detailed usage: %s", e)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to get usage statistics",
        )


# Before /usage/quota/{api_key_id}, which would match it too
@router.get("/usage/quota/global")
async def get_global_quota_status(
    current_user: str = Depends(_get_admin_user),
):
    """Get system-wide global budget quota status."""
    tracker = get_usage_tracker()

    try:
        status_data = tracker.check_global_quota_exceeded()
        quota = tracker.get_quota(tracker.GLOBAL_QUOTA_KEY)
        status_data["enforced"] = tracker.has_quota(tracker.GLOBAL_QUOTA_KEY)
        status_data["config"] = {
            "daily_requests": quota.daily_requests,
            "daily_tokens": quota.daily_tokens,
            "monthly_requests": quota.monthly_requests,
            "monthly_tokens": quota.monthly_tokens,
            "alert_threshold_pct": quota.alert_threshold_pct,
        }
        return status_data

    except Exception as e:
        logger.error("Failed to get global quota status: %s", e)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to get global quota status",
        )


@router.post("/usage/quota/global")
async def set_global_quota(
    quota_request: QuotaConfigRequest,
    current_user: str = Depends(_get_admin_user),
):
    """Set system-wide global budget quota limits."""
    tracker = get_usage_tracker()

    try:
        quota_config = QuotaConfig(
            daily_requests=quota_request.daily_requests,
            daily_tokens=quota_request.daily_tokens,
            monthly_requests=quota_request.monthly_requests,
            monthly_tokens=quota_request.monthly_tokens,
            alert_threshold_pct=quota_request.alert_threshold_pct,
        )
        tracker.set_quota(tracker.GLOBAL_QUOTA_KEY, quota_config)

        return {
            "status": "ok",
            "message": "Global quota configured",
            "config": {
                "daily_requests": quota_config.daily_requests,
                "daily_tokens": quota_config.daily_tokens,
                "monthly_requests": quota_config.monthly_requests,
                "monthly_tokens": quota_config.monthly_tokens,
                "alert_threshold_pct": quota_config.alert_threshold_pct,
            },
        }

    except Exception as e:
        logger.error("Failed to set global quota: %s", e)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to set global quota",
        )


# ===== Vector Store Maintenance (v1.4.1) =====


def _get_pg_vector_store():
    """Get PgVectorStore instance or raise 400 if not configured."""
    from .engine.embedding_generator import get_embedding_generator

    config = Config.from_env()
    store = create_vector_store(config, get_embedding_generator().vector_dim)
    if store is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Vector maintenance requires PostgreSQL backend (set VECTOR_BACKEND=postgres)",
        )
    return store


@router.get("/vector/stats")
async def get_vector_stats(
    current_user: str = Depends(_get_admin_user),
):
    """Get vector store index statistics (PostgreSQL backend only)."""
    try:
        store = _get_pg_vector_store()
        return store.get_index_stats()
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Failed to get vector stats: %s", e)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to get vector stats",
        )


@router.get("/vector/export")
async def export_vector_stats(
    current_user: str = Depends(_get_admin_user),
):
    """Export comprehensive vector store statistics for monitoring."""
    try:
        store = _get_pg_vector_store()
        return store.export_stats()
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Failed to export vector stats: %s", e)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to export vector stats",
        )


@router.post("/vector/reindex")
async def reindex_vector(
    current_user: str = Depends(_get_admin_user),
):
    """
    Rebuild HNSW vector index for optimal search performance.
    Warning: index rebuild causes brief query degradation.
    """
    try:
        store = _get_pg_vector_store()
        result = store.reindex_hnsw()
        if result.get("status") == "error":
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=result.get("error", "Reindex failed"),
            )
        return result
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Failed to reindex vector store: %s", e)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to reindex vector store",
        )


@router.post("/vector/vacuum")
async def vacuum_vector_store(
    current_user: str = Depends(_get_admin_user),
):
    """
    Run VACUUM ANALYZE on the vector table to reclaim space and refresh planner statistics.
    Recommended after bulk deletes or large ingestion runs.
    """
    try:
        store = _get_pg_vector_store()
        result = store.vacuum_analyze()
        if result.get("status") == "error":
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=result.get("error", "VACUUM ANALYZE failed"),
            )
        return result
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Failed to vacuum vector store: %s", e)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to vacuum vector store",
        )


@router.get("/usage/quota/{api_key_id}", response_model=QuotaStatusResponse)
async def get_quota_status(
    api_key_id: str,
    current_user: str = Depends(_get_admin_user),
):
    """
    Get quota status for an API key

    Shows current usage against configured quotas
    """
    tracker = get_usage_tracker()
    key_manager = get_key_manager()

    try:
        # Verify user owns the key
        keys = key_manager.list_keys(current_user)
        if not any(k.id == api_key_id for k in keys):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You don't own this API key",
            )

        quota_status = tracker.check_quota_exceeded(api_key_id)
        quota_status["api_key_id"] = api_key_id
        quota_status["enforced"] = tracker.has_quota(api_key_id)

        return quota_status

    except HTTPException:
        raise
    except Exception as e:
        logger.error("Failed to get quota status: %s", e)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to get quota status",
        )


@router.post("/usage/quota/{api_key_id}")
async def set_quota_config(
    api_key_id: str,
    quota_request: QuotaConfigRequest,
    current_user: str = Depends(_get_admin_user),
):
    """
    Set quota configuration for an API key

    Configure daily/monthly limits and alert thresholds
    """
    tracker = get_usage_tracker()
    key_manager = get_key_manager()

    try:
        # Verify user owns the key
        keys = key_manager.list_keys(current_user)
        if not any(k.id == api_key_id for k in keys):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You don't own this API key",
            )

        quota_config = QuotaConfig(
            daily_requests=quota_request.daily_requests,
            daily_tokens=quota_request.daily_tokens,
            monthly_requests=quota_request.monthly_requests,
            monthly_tokens=quota_request.monthly_tokens,
            alert_threshold_pct=quota_request.alert_threshold_pct,
        )

        tracker.set_quota(api_key_id, quota_config)

        return {
            "status": "ok",
            "message": f"Quota configured for {api_key_id}",
            "config": {
                "daily_requests": quota_config.daily_requests,
                "daily_tokens": quota_config.daily_tokens,
                "monthly_requests": quota_config.monthly_requests,
                "monthly_tokens": quota_config.monthly_tokens,
                "alert_threshold_pct": quota_config.alert_threshold_pct,
            },
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.error("Failed to set quota config: %s", e)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to set quota configuration",
        )


@router.get("/usage/alerts")
async def get_usage_alerts(
    api_key_id: Optional[str] = None,
    hours: int = 24,
    current_user: str = Depends(_get_admin_user),
):
    """
    Get recent usage alerts

    Parameters:
        api_key_id: Optional API key ID to filter by
        hours: Number of hours to look back (default: 24)
    """
    tracker = get_usage_tracker()
    key_manager = get_key_manager()

    try:
        # Verify user owns the key if specified
        if api_key_id:
            keys = key_manager.list_keys(current_user)
            if not any(k.id == api_key_id for k in keys):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="You don't own this API key",
                )

        alerts = tracker.get_recent_alerts(api_key_id=api_key_id, hours=hours)

        return {
            "period": f"last_{hours}_hours",
            "total_alerts": len(alerts),
            "alerts": alerts,
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.error("Failed to get usage alerts: %s", e)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to get usage alerts",
        )


@router.get("/usage/trend")
async def get_usage_trend(
    api_key_id: Optional[str] = None,
    days: int = 30,
    current_user: str = Depends(_get_admin_user),
):
    """
    Get daily usage breakdown for trend visualization (weekly/monthly dashboard).

    Parameters:
        api_key_id: Optional API key ID to filter by (omit for system-wide)
        days: Number of days to include (default: 30)
    """
    tracker = get_usage_tracker()
    key_manager = get_key_manager()

    try:
        if api_key_id:
            keys = key_manager.list_keys(current_user)
            if not any(k.id == api_key_id for k in keys):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="You don't own this API key",
                )

        trend = tracker.get_usage_trend(api_key_id=api_key_id, days=days)

        return {
            "period_days": days,
            "api_key_id": api_key_id or "all",
            "data": trend,
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.error("Failed to get usage trend: %s", e)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to get usage trend",
        )
