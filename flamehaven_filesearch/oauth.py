"""
OAuth2/OIDC token validation helpers for FLAMEHAVEN FileSearch.
"""

import logging
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

import jwt

from .config import Config

logger = logging.getLogger(__name__)


@dataclass
class OAuthTokenInfo:
    subject: str
    roles: List[str]
    scopes: List[str]
    issuer: Optional[str]
    audience: Optional[str]
    claims: Dict[str, Any]


_jwks_client = None
_jwks_client_url = None


def is_jwt_format(token: str) -> bool:
    return token.count(".") == 2


def _get_jwks_client(jwks_url: str) -> jwt.PyJWKClient:
    global _jwks_client, _jwks_client_url
    if _jwks_client is None or _jwks_client_url != jwks_url:
        _jwks_client = jwt.PyJWKClient(jwks_url)
        _jwks_client_url = jwks_url
    return _jwks_client


def _normalize_list(value: Any) -> List[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [item for item in value.replace(",", " ").split() if item]
    if isinstance(value, list):
        return [str(item) for item in value if str(item)]
    return []


def validate_oauth_token(
    token: str, config: Optional[Config] = None
) -> Optional[OAuthTokenInfo]:
    config = config or Config.from_env()
    if not config.oauth_enabled:
        return None
    if not token or not is_jwt_format(token):
        return None

    audience = config.oauth_audience or None
    payload = None

    # Without an audience PyJWT refuses every token that names one (RFC 7519, 4.1.3)
    try:
        if config.oauth_jwt_secret:
            payload = jwt.decode(
                token,
                config.oauth_jwt_secret,
                algorithms=["HS256"],
                audience=audience,
                issuer=config.oauth_issuer,
            )
        elif config.oauth_jwks_url:
            client = _get_jwks_client(config.oauth_jwks_url)
            signing_key = client.get_signing_key_from_jwt(token)
            payload = jwt.decode(
                token,
                signing_key.key,
                algorithms=["RS256", "RS384", "RS512"],
                audience=audience,
                issuer=config.oauth_issuer,
            )
        else:
            return None
    except jwt.InvalidAudienceError as e:
        log_wrong_audience(token, audience, "OAUTH_AUDIENCE")
        logger.debug("OAuth token validation failed: %s", e)
        return None
    except Exception as e:
        logger.debug("OAuth token validation failed: %s", e)
        return None

    return token_info(payload, config.oauth_audience)


def log_wrong_audience(token: str, expected: Optional[str], setting: str) -> None:
    """Say why a token with a right signature is refused, and what would accept it."""
    found = jwt.decode(token, options={"verify_signature": False}).get("aud")
    if expected:
        logger.warning("Token refused: it is for %r, not for %s", found, setting)
    else:
        logger.warning(
            "Token refused: it is for %r, and %s is not set. If that name stands for "
            "this server, set %s to it.",
            found,
            setting,
            setting,
        )


def token_info(
    payload: Dict[str, Any], audience: Optional[str] = None
) -> OAuthTokenInfo:
    """Subject, roles and scopes of a token that was already verified."""
    subject = (
        payload.get("sub")
        or payload.get("preferred_username")
        or payload.get("email")
        or "oauth-user"
    )
    roles = []
    for key in ("roles", "role", "groups", "permissions"):
        roles.extend(_normalize_list(payload.get(key)))
    scopes = _normalize_list(payload.get("scope")) + _normalize_list(payload.get("scp"))

    return OAuthTokenInfo(
        subject=subject,
        roles=sorted(set(roles)),
        scopes=sorted(set(scopes)),
        issuer=payload.get("iss"),
        audience=audience,
        claims=payload,
    )


def oauth_permissions(
    oauth_info: OAuthTokenInfo, config: Optional[Config] = None
) -> List[str]:
    config = config or Config.from_env()
    permissions: List[str] = []

    scope_map = {
        "filesearch:search": "search",
        "filesearch:upload": "upload",
        "filesearch:stores": "stores",
        "filesearch:admin": "admin",
        # Only with the prefix: other programs also name a scope "documents:read"
        "filesearch:documents:read": "documents:read",
        "filesearch:documents:delete": "documents:delete",
    }

    for scope in oauth_info.scopes:
        normalized = scope.strip().lower()
        if normalized in scope_map:
            permissions.append(scope_map[normalized])
        elif normalized.startswith("filesearch:store:"):
            # limits the token to a store; names of stores are case-sensitive
            permissions.append(scope.strip()[len("filesearch:") :])
        elif normalized in {"search", "upload", "stores", "admin"}:
            permissions.append(normalized)

    admin_roles = {role.strip().lower() for role in config.oauth_required_roles}
    for role in oauth_info.roles:
        role_norm = role.strip().lower()
        if role_norm in admin_roles:
            permissions.append("admin")

    return sorted(set(permissions))


def oauth_has_admin(
    oauth_info: OAuthTokenInfo, config: Optional[Config] = None
) -> bool:
    config = config or Config.from_env()
    perms = oauth_permissions(oauth_info, config)
    return "admin" in perms
