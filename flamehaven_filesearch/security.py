"""
Security & Authentication for FLAMEHAVEN FileSearch v1.2.0

Provides:
- API key extraction and validation
- FastAPI dependency injection for protected routes
- Permission checking
- Request context with user/key information
"""

import hashlib
import ipaddress
import json
import logging
import os
import time
from collections import OrderedDict
from datetime import datetime, timezone
from typing import List, Optional, Tuple
from urllib.parse import urlsplit

from fastapi import Depends, HTTPException, Request, status
from limits import RateLimitItemPerMinute
from limits.storage import MemoryStorage
from limits.strategies import MovingWindowRateLimiter
from starlette.requests import HTTPConnection

from .auth import APIKeyInfo, get_key_manager
from .config import Config
from .oauth import (
    OAuthTokenInfo,
    is_jwt_format,
    oauth_permissions,
    validate_oauth_token,
)
from .usage_middleware import quota_refusal

logger = logging.getLogger(__name__)

# Who opened or deleted which document. It has a level of its own, so that a quieter
# server log does not drop it
audit_logger = logging.getLogger("flamehaven_filesearch.audit")
audit_logger.setLevel(logging.INFO)


class RequestContext:
    """Request context with authentication information"""

    def __init__(
        self,
        api_key_id: str,
        user_id: str,
        key_name: str,
        permissions: list,
        rate_limit: int,
        auth_type: str = "api_key",
    ):
        self.api_key_id = api_key_id
        self.user_id = user_id
        self.key_name = key_name
        self.permissions = permissions
        self.rate_limit = rate_limit
        self.auth_type = auth_type

    def has_permission(self, permission: str) -> bool:
        """Check if context has specific permission"""
        return permission in self.permissions


# Requests of the last minute per key, in the memory of this process
key_rate_limiter = MovingWindowRateLimiter(MemoryStorage())


def enforce_limits(api_key: APIKeyInfo) -> None:
    """Raise 429 if the key used up its rate limit or its quota"""
    limit = api_key.rate_limit_per_minute
    if limit and limit > 0:
        item = RateLimitItemPerMinute(limit)
        if not key_rate_limiter.hit(item, api_key.id):
            free_at = key_rate_limiter.get_window_stats(item, api_key.id)[0]
            logger.warning("Rate limit of key %s exceeded", api_key.id)
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=f"Rate limit of this key exceeded: {limit} per minute",
                headers={"Retry-After": str(max(1, round(free_at - time.time())))},
            )

    refusal = quota_refusal(api_key.id)
    if refusal:
        logger.warning("%s (key %s)", refusal, api_key.id)
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=refusal
        )


# Keys that were right, per address: they go on working while the address is
# refused, so that nobody can lock out the people behind the same router
_known_keys: "OrderedDict[Tuple[str, str], None]" = OrderedDict()
_MAX_KNOWN_KEYS = 10000


def _guess_entry(address: str, key: str) -> Tuple[str, str]:
    return address, hashlib.sha256(key.encode("utf-8", "replace")).hexdigest()


def _guess_limit() -> RateLimitItemPerMinute:
    return RateLimitItemPerMinute(Config.from_env().failed_keys_per_minute)


def refuse_guessing(address: str, key: str) -> None:
    """Raise 429 if too many wrong keys came from this address."""
    if key_rate_limiter.test(_guess_limit(), "wrong-key", address):
        return
    if _guess_entry(address, key) in _known_keys:
        return
    raise HTTPException(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        detail="Too many wrong keys from this address",
        headers={"Retry-After": "60"},
    )


def record_key(address: str, key: str, right: bool) -> None:
    """Remember whether a key that this address sent was right."""
    if not right:
        key_rate_limiter.hit(_guess_limit(), "wrong-key", address)
        return
    entry = _guess_entry(address, key)
    _known_keys[entry] = None
    _known_keys.move_to_end(entry)
    if len(_known_keys) > _MAX_KNOWN_KEYS:
        _known_keys.popitem(last=False)


def client_address(connection: HTTPConnection) -> str:
    return connection.client.host if connection.client else "unknown"


def _is_loopback(name: str) -> bool:
    if name == "localhost":
        return True
    try:
        return ipaddress.ip_address(name).is_loopback
    except ValueError:
        return False


def _is_local_name(host: str) -> bool:
    """The same for "name:port", as in the headers Host and Origin."""
    try:
        return _is_loopback(urlsplit("//" + host).hostname or "")
    except ValueError:  # such as an unclosed "["
        return False


def is_local_request(request: Request) -> bool:
    """
    True for a program or a page of this server on the same computer: not for
    what a proxy passes on, and not for other web sites open in a browser here.
    """
    if not _is_loopback(client_address(request)):
        return False
    if any(
        name.startswith("x-forwarded-") or name in ("forwarded", "x-real-ip", "via")
        for name in request.headers.keys()
    ):
        return False
    if not _is_local_name(request.headers.get("host", "")):
        return False
    origin = request.headers.get("origin")
    return origin is None or _is_local_name(urlsplit(origin).netloc)


async def extract_api_key(request: Request) -> str:
    """Extract API key from Authorization header

    Expected format: Authorization: Bearer <key>
    """
    auth_header = request.headers.get("Authorization", "")

    # Support X-API-Key for test clients and simple integrations
    if not auth_header:
        direct_key = request.headers.get("X-API-Key")
        if direct_key:
            return direct_key
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing Authorization header",
            headers={"WWW-Authenticate": "Bearer"},
        )

    parts = auth_header.split()

    if len(parts) != 2 or parts[0].lower() != "bearer":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid Authorization header format. Use: Bearer <key>",
            headers={"WWW-Authenticate": "Bearer"},
        )

    return parts[1]


async def get_current_api_key(
    request: Request, key: str = Depends(extract_api_key)
) -> APIKeyInfo:
    """
    Validate API key and return key information

    Used as FastAPI dependency on protected routes
    """
    address = client_address(request)
    refuse_guessing(address, key)
    config = Config.from_env()
    if config.oauth_enabled and is_jwt_format(key):
        oauth_info = validate_oauth_token(key, config=config)
        record_key(address, key, right=bool(oauth_info))
        if not oauth_info:
            logger.warning("Invalid OAuth token attempted")
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid OAuth token",
                headers={"WWW-Authenticate": "Bearer"},
            )
        api_key_info = _oauth_to_api_key_info(oauth_info, config)
        enforce_limits(api_key_info)
        _store_request_context(request, api_key_info, auth_type="oauth")
        return api_key_info

    key_manager = get_key_manager()
    api_key_info = key_manager.validate_key(key)
    record_key(address, key, right=bool(api_key_info))

    if not api_key_info:
        logger.warning("Invalid API key attempted from %s", address)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or inactive API key",
            headers={"WWW-Authenticate": "Bearer"},
        )

    enforce_limits(api_key_info)
    _store_request_context(request, api_key_info, auth_type="api_key")

    logger.debug(
        "API key validated: %s (user=%s)", api_key_info.id, api_key_info.user_id
    )

    return api_key_info


def has_permission(api_key: APIKeyInfo, permission: str) -> bool:
    """True if the key holds the permission itself or "admin"."""
    return bool({permission, "admin"} & set(api_key.permissions or []))


_STORE_PREFIX = "store:"


def only_stores(api_key: APIKeyInfo) -> Optional[List[str]]:
    """The stores that the key is limited to ("store:NAME"); None: it is not."""
    permissions = api_key.permissions or []
    if "admin" in permissions:
        return None
    names = [
        p[len(_STORE_PREFIX) :] for p in permissions if p.startswith(_STORE_PREFIX)
    ]
    return names or None


def may_use_store(api_key: APIKeyInfo, store: str) -> bool:
    """False if the key is limited to stores without this one."""
    names = only_stores(api_key)
    return names is None or store in names


def require_store(api_key: APIKeyInfo, store: str) -> None:
    """Raise 403 if the key may not use this store"""
    if not may_use_store(api_key, store):
        logger.warning("Key %s refused for store %r", api_key.id, store)
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This key may not use this store",
        )


def require_permission(permission: str):
    """Dependency to require specific permission

    A key with "admin" may do everything.

    Example:
        @app.post("/upload")
        async def upload(
            api_key: APIKeyInfo = Depends(require_permission("upload"))
        ):
            ...
    """

    async def permission_checker(
        api_key: APIKeyInfo = Depends(get_current_api_key),
    ) -> APIKeyInfo:
        if not has_permission(api_key, permission):
            logger.warning(
                "Permission denied: %s (user=%s, required=%s)",
                api_key.id,
                api_key.user_id,
                permission,
            )
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Permission '{permission}' required",
            )
        return api_key

    return permission_checker


READ_DOCUMENTS = "documents:read"
DELETE_DOCUMENTS = "documents:delete"
# What opened and deleted documents in 1.12.0
_FORMER_PERMISSION = {READ_DOCUMENTS: "search", DELETE_DOCUMENTS: "stores"}


def switched_on(value: Optional[str]) -> bool:
    return (value or "").strip().lower() in {"1", "true", "yes", "on"}


def legacy_document_access() -> bool:
    """True if "search" and "stores" are to open and delete documents as in 1.12.0"""
    return switched_on(os.getenv("FLAMEHAVEN_LEGACY_DOCUMENT_ACCESS"))


def document_grant(api_key: APIKeyInfo, permission: str) -> Optional[str]:
    """The permission of the key that allows this; None: nothing does."""
    held = api_key.permissions or []
    for name in (permission, "admin"):
        if name in held:
            return name
    former = _FORMER_PERMISSION[permission]
    return former if former in held and legacy_document_access() else None


def audit(
    request: Request,
    api_key: APIKeyInfo,
    action: str,
    outcome: str,
    store: str,
    uri: Optional[str] = None,
    granted_by: Optional[str] = None,
) -> None:
    """Write to the log who did what to which document."""
    entry = {
        "action": action,
        "outcome": outcome,
        "key_id": api_key.id,
        "key_name": api_key.name,
        "user_id": api_key.user_id,
        "store": store,
        "uri": uri,
        "granted_by": granted_by,
        "address": client_address(request),
        "request_id": getattr(request.state, "request_id", None),
    }
    # JSON also in the readable log: no name can begin a line of its own
    audit_logger.log(
        logging.WARNING if outcome == "refused" else logging.INFO,
        "AUDIT %s",
        json.dumps(entry),
        extra={"audit": entry},
    )


def require_document_permission(permission: str, action: str):
    """
    Dependency for the routes of single documents: the key needs the permission, and
    the store if it is limited to some. A refusal is written to the audit log.
    """

    async def checker(
        request: Request, api_key: APIKeyInfo = Depends(get_current_api_key)
    ) -> APIKeyInfo:
        store = request.query_params.get("store", "default")
        uri = request.query_params.get("uri")
        granted_by = document_grant(api_key, permission)
        if not granted_by:
            audit(request, api_key, action, "refused", store, uri)
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Permission '{permission}' required",
            )
        try:
            require_store(api_key, store)
        except HTTPException:
            audit(request, api_key, action, "refused", store, uri)
            raise
        request.state.granted_by = granted_by
        return api_key

    return checker


async def optional_api_key(request: Request) -> Optional[APIKeyInfo]:
    """Extract API key if present, but don't require it

    Used for public endpoints that track usage if authenticated
    """
    auth_header = request.headers.get("Authorization", "")

    key = None

    if auth_header:
        parts = auth_header.split()
        if len(parts) == 2 and parts[0].lower() == "bearer":
            key = parts[1]

    if not key:
        key = request.headers.get("X-API-Key")

    if not key:
        return None

    address = client_address(request)
    refuse_guessing(address, key)
    config = Config.from_env()
    if config.oauth_enabled and is_jwt_format(key):
        oauth_info = validate_oauth_token(key, config=config)
        record_key(address, key, right=bool(oauth_info))
        if oauth_info:
            api_key_info = _oauth_to_api_key_info(oauth_info, config)
            _store_request_context(request, api_key_info, auth_type="oauth")
            return api_key_info
        return None

    try:
        key_manager = get_key_manager()
        api_key_info = key_manager.validate_key(key)
        record_key(address, key, right=bool(api_key_info))

        if api_key_info:
            _store_request_context(request, api_key_info, auth_type="api_key")
            return api_key_info
    except Exception as e:
        logger.debug("Error validating optional API key: %s", e)

    return None


def _oauth_to_api_key_info(oauth_info: OAuthTokenInfo, config: Config) -> APIKeyInfo:
    permissions = oauth_permissions(oauth_info, config)
    return APIKeyInfo(
        key_id=f"oauth:{oauth_info.subject}",
        name="oauth",
        user_id=oauth_info.subject,
        created_at=datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        last_used=None,
        is_active=True,
        rate_limit_per_minute=100,
        permissions=permissions,
    )


def _store_request_context(
    request: Request, api_key_info: APIKeyInfo, auth_type: str
) -> None:
    request.state.api_key_info = api_key_info
    request.state.request_context = RequestContext(
        api_key_id=api_key_info.id,
        user_id=api_key_info.user_id,
        key_name=api_key_info.name,
        permissions=api_key_info.permissions,
        rate_limit=api_key_info.rate_limit_per_minute,
        auth_type=auth_type,
    )
