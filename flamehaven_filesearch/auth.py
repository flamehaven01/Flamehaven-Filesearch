"""
API Key Authentication & Management for FLAMEHAVEN FileSearch v1.2.0

Provides:
- API key generation and validation
- SQLite-based key storage with hashing
- Per-key metadata (permissions, rate limits)
"""

import hashlib
import json
import logging
import os
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from abc import ABC, abstractmethod
from pathlib import Path
from typing import List, Optional, Tuple

import jwt

from .encryption import encryption_service
from .oauth import log_wrong_audience, oauth_has_admin, token_info

logger = logging.getLogger(__name__)


def default_db_path(root: Path) -> str:
    """Database under the folder the package is in, or under the working directory

    An installed package lies in site-packages, which is replaced with the
    environment, so only a source checkout keeps its keys beside the package. A
    database that an earlier version left there is still used.
    """
    beside_package = root / "data" / "flamehaven.db"
    if (root / "pyproject.toml").exists() or beside_package.exists():
        return str(beside_package)
    return str(Path.cwd() / "data" / "flamehaven.db")


# Override with the FLAMEHAVEN_DB_PATH env var
_DEFAULT_DB_PATH: str = os.getenv(
    "FLAMEHAVEN_DB_PATH", default_db_path(Path(__file__).resolve().parent.parent)
)


class KeyDatabaseError(RuntimeError):
    """The key database cannot be read, so nothing is known about the key"""


class APIKeyInfo:
    """API Key information (without secret)"""

    def __init__(
        self,
        key_id: str,
        name: str,
        user_id: str,
        created_at: str,
        last_used: Optional[str],
        is_active: bool,
        rate_limit_per_minute: int,
        permissions: List[str],
        expires_at: Optional[str] = None,
    ):
        self.id = key_id
        self.name = name
        self.user_id = user_id
        self.created_at = created_at
        self.last_used = last_used
        self.is_active = is_active
        self.rate_limit_per_minute = rate_limit_per_minute
        self.permissions = permissions
        self.expires_at = expires_at

    def to_dict(self) -> dict:
        """Convert to dict (safe for API responses)"""
        return {
            "id": self.id,
            "name": self.name,
            "user_id": self.user_id,
            "created_at": self.created_at,
            "last_used": self.last_used,
            "is_active": self.is_active,
            "rate_limit_per_minute": self.rate_limit_per_minute,
            "permissions": self.permissions,
            "expires_at": self.expires_at,
        }


class APIKeyManager:
    """Manage API keys: generation, validation, storage"""

    def __init__(self, db_path: str = "./data/flamehaven.db"):
        """Initialize API key manager with database"""
        self.db_path = db_path
        self._ensure_db()

    def _ensure_db(self):
        """Ensure database and tables exist"""
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)

        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.cursor()

            # Create api_keys table
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS api_keys (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    key_hash TEXT NOT NULL UNIQUE,
                    user_id TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    last_used TEXT,
                    expires_at TEXT,
                    is_active BOOLEAN DEFAULT 1,
                    rate_limit_per_minute INTEGER DEFAULT 100,
                    permissions TEXT NOT NULL,
                    metadata TEXT,
                    created_at_unix REAL
                )
            """
            )

            # Create index for faster lookups
            cursor.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_api_keys_user_id
                ON api_keys(user_id)
            """
            )

            conn.commit()
            logger.info("API key database initialized at %s", self.db_path)

    @staticmethod
    def _hash_key(key: str) -> str:
        """Hash API key using SHA256"""
        return hashlib.sha256(key.encode()).hexdigest()

    @staticmethod
    def _generate_key_secret() -> str:
        """Generate random API key secret"""
        return f"sk_live_{uuid.uuid4().hex[:32]}"

    def generate_key(
        self,
        user_id: str,
        name: str,
        permissions: Optional[List[str]] = None,
        rate_limit_per_minute: int = 100,
        expires_in_days: Optional[int] = None,
        metadata: Optional[dict] = None,
    ) -> Tuple[str, str]:
        """
        Generate new API key

        Returns:
            (key_id, plain_key) - Plain key shown only once!
        """
        if permissions is None:
            permissions = ["upload", "search", "stores"]

        key_id = f"key_{uuid.uuid4().hex[:12]}"
        plain_key = self._generate_key_secret()
        key_hash = self._hash_key(plain_key)

        now = datetime.now(timezone.utc)
        created_at = now.isoformat().replace("+00:00", "Z")
        expires_at = None

        if expires_in_days is not None:
            expires_at = now + timedelta(days=expires_in_days)
            expires_at = expires_at.isoformat().replace("+00:00", "Z")

        safe_name = encryption_service.encrypt(name)
        safe_user_id = encryption_service.encrypt(user_id)
        safe_permissions = encryption_service.encrypt(json.dumps(permissions))

        try:
            enc_metadata = None
            if metadata:
                enc_metadata = encryption_service.encrypt(json.dumps(metadata))

            with sqlite3.connect(self.db_path) as conn:
                cursor = conn.cursor()
                cursor.execute(
                    """
                    INSERT INTO api_keys
                    (id, name, key_hash, user_id, created_at, expires_at,
                     rate_limit_per_minute, permissions, metadata, created_at_unix)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        key_id,
                        safe_name,
                        key_hash,
                        safe_user_id,
                        created_at,
                        expires_at,
                        rate_limit_per_minute,
                        safe_permissions,
                        enc_metadata,
                        now.timestamp(),
                    ),
                )
                conn.commit()

            logger.info("API key generated: %s (user=%s)", key_id, user_id)
            return key_id, plain_key

        except sqlite3.IntegrityError as e:
            logger.error("Failed to generate API key: %s", e)
            raise

    @staticmethod
    def _is_expired(expires_at: Optional[str]) -> bool:
        """True once expires_at (UTC) has passed, or if it cannot be read."""
        if not expires_at:
            return False
        try:
            # generate_key stores "...+00:00Z"
            limit = datetime.fromisoformat(expires_at.rstrip("Z"))
        except ValueError:
            logger.error("Unreadable key expiry, key refused: %r", expires_at)
            return True
        if limit.tzinfo is None:
            limit = limit.replace(tzinfo=timezone.utc)
        return datetime.now(timezone.utc) >= limit

    def validate_key(self, plain_key: str) -> Optional[APIKeyInfo]:
        """
        Validate API key and return metadata

        Returns:
            APIKeyInfo if valid and active, None otherwise

        Raises:
            KeyDatabaseError: the database cannot be read
        """
        key_hash = self._hash_key(plain_key)

        try:
            with sqlite3.connect(self.db_path) as conn:
                cursor = conn.cursor()
                cursor.execute(
                    """
                    SELECT id, name, user_id, created_at, last_used, is_active,
                           rate_limit_per_minute, permissions, expires_at
                    FROM api_keys
                    WHERE key_hash = ?
                    """,
                    (key_hash,),
                )

                row = cursor.fetchone()

                if not row:
                    return None

                (
                    key_id,
                    name,
                    user_id,
                    created_at,
                    last_used,
                    is_active,
                    rate_limit,
                    perms_json,
                    expires_at,
                ) = row

                # Normalize SQLite boolean (0/1) to Python bool
                is_active = bool(is_active)

                # Check if key is active
                if not is_active:
                    logger.warning("Attempted use of inactive key: %s", key_id)
                    return None

                if self._is_expired(expires_at):
                    logger.warning("Attempted use of expired key: %s", key_id)
                    return None

                # Update last_used timestamp
                self._touch_key(conn, key_id, last_used)

                return self._row_to_key_info(
                    (
                        key_id,
                        name,
                        user_id,
                        created_at,
                        last_used,
                        is_active,
                        rate_limit,
                        perms_json,
                        expires_at,
                    )
                )

        except sqlite3.Error as e:
            logger.error("Database error validating key: %s", e)
            raise KeyDatabaseError("API key database unavailable") from e

    @staticmethod
    def _touch_key(
        conn: sqlite3.Connection, key_id: str, last_used: Optional[str]
    ) -> None:
        """Note the time of use, to the minute: a write at each request is slow.

        A busy database is no reason to refuse the key.
        """
        now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        if last_used and last_used[:16] == now[:16]:
            return
        try:
            conn.execute("PRAGMA busy_timeout = 100")
            conn.execute(
                "UPDATE api_keys SET last_used = ? WHERE id = ?", (now, key_id)
            )
            conn.commit()
        except sqlite3.OperationalError as e:
            logger.warning("Could not note the use of key %s: %s", key_id, e)

    def revoke_key(self, key_id: str) -> bool:
        """Revoke API key"""
        try:
            with sqlite3.connect(self.db_path) as conn:
                cursor = conn.cursor()
                cursor.execute(
                    "UPDATE api_keys SET is_active = 0 WHERE id = ?",
                    (key_id,),
                )
                conn.commit()
                affected = cursor.rowcount

                if affected > 0:
                    logger.info("API key revoked: %s", key_id)
                    return True
                else:
                    logger.warning("API key not found for revocation: %s", key_id)
                    return False

        except sqlite3.Error as e:
            logger.error("Database error revoking key: %s", e)
            return False

    @staticmethod
    def _decode_permissions(perms_json: Optional[str]) -> List[str]:
        """Decrypt + parse permissions JSON; none if they cannot be read."""
        if not perms_json:
            return []
        try:
            return json.loads(encryption_service.decrypt(perms_json))
        except ValueError:
            logger.error("Unreadable key permissions; was FLAMEHAVEN_ENC_KEY changed?")
            return []

    @staticmethod
    def _row_to_key_info(row: tuple) -> "APIKeyInfo":
        """Convert a DB row from list_keys query to an APIKeyInfo instance."""
        (
            key_id,
            name,
            user,
            created_at,
            last_used,
            is_active,
            rate_limit,
            perms_json,
            expires_at,
        ) = row
        return APIKeyInfo(
            key_id=key_id,
            name=encryption_service.decrypt(name) or name,
            user_id=encryption_service.decrypt(user) or user,
            created_at=created_at,
            last_used=last_used,
            is_active=bool(is_active),
            rate_limit_per_minute=rate_limit,
            permissions=APIKeyManager._decode_permissions(perms_json),
            expires_at=expires_at,
        )

    def list_keys(self, user_id: str) -> List[APIKeyInfo]:
        """List all keys for user (without secret)"""
        try:
            with sqlite3.connect(self.db_path) as conn:
                cursor = conn.cursor()
                cursor.execute(
                    """
                    SELECT id, name, user_id, created_at, last_used, is_active,
                           rate_limit_per_minute, permissions, expires_at
                    FROM api_keys
                    ORDER BY created_at DESC
                    """
                )
                # user_id may be stored encrypted, so SQL cannot compare it
                keys = [self._row_to_key_info(row) for row in cursor.fetchall()]
                return [key for key in keys if key.user_id == user_id]

        except sqlite3.Error as e:
            logger.error("Database error listing keys: %s", e)
            return []


# Global instance
_key_manager: Optional[APIKeyManager] = None


def get_key_manager(db_path: Optional[str] = None) -> APIKeyManager:
    """Get or create API key manager singleton."""
    global _key_manager
    if _key_manager is None:
        _key_manager = APIKeyManager(db_path or _DEFAULT_DB_PATH)
    return _key_manager


def bootstrap_api_key(plain_key: str, name: str = "env-bootstrap") -> bool:
    """
    Ensure plain_key exists in the DB with full search/upload permissions.
    No-op if the key is already present. Called at server startup when
    FAS_API_KEY is set in env, so the configured key survives restarts. A key that
    was configured before and is not the configured one any more is removed.
    Returns True if inserted, False if already present.
    """
    mgr = get_key_manager()
    key_hash = mgr._hash_key(plain_key)
    try:
        with sqlite3.connect(mgr.db_path) as conn:
            replaced = conn.execute(
                "DELETE FROM api_keys WHERE substr(id, 1, 7) = 'key_bs_' "
                "AND key_hash <> ?",
                (key_hash,),
            ).rowcount
            if replaced:
                logger.info("[Bootstrap] Removed %d replaced API key(s)", replaced)
            if conn.execute(
                "SELECT id FROM api_keys WHERE key_hash = ?", (key_hash,)
            ).fetchone():
                return False
            key_id = f"key_bs_{key_hash[:12]}"
            now = datetime.now(timezone.utc)
            permissions = ["upload", "search", "stores"]
            conn.execute(
                "INSERT OR IGNORE INTO api_keys "
                "(id, name, key_hash, user_id, created_at, expires_at, "
                "rate_limit_per_minute, permissions, metadata, created_at_unix) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    key_id,
                    encryption_service.encrypt(name),
                    key_hash,
                    encryption_service.encrypt("bootstrap"),
                    now.isoformat().replace("+00:00", "Z"),
                    None,
                    0,  # no limit of its own, the *_RATE_LIMIT settings apply
                    encryption_service.encrypt(json.dumps(permissions)),
                    None,
                    now.timestamp(),
                ),
            )
            conn.commit()
        logger.info("[Bootstrap] API key '%s' inserted into %s", name, mgr.db_path)
        return True
    except sqlite3.Error as exc:
        logger.error("[Bootstrap] Failed to bootstrap API key: %s", exc)
        return False


class IAMProvider(ABC):
    """Pluggable IAM provider — subclass and implement validate_admin_token."""

    @abstractmethod
    def validate_admin_token(self, token: str) -> Optional[str]:
        """Return user_id if token is valid, else None."""
        ...


class NullIAMProvider(IAMProvider):
    """Default IAM provider: rejects all admin tokens (no external IAM configured)."""

    def validate_admin_token(self, token: str) -> Optional[str]:
        return None


_iam_provider: Optional[IAMProvider] = None


class OIDCIAMProvider(IAMProvider):
    """OIDC-based admin token validator (HS256 shared secret).

    The token must carry an admin role or scope, see oauth_permissions().
    """

    def __init__(self, secret: str, issuer: Optional[str], audience: Optional[str]):
        self.secret = secret
        self.issuer = issuer
        self.audience = audience

    def validate_admin_token(self, token: str) -> Optional[str]:
        try:
            payload = jwt.decode(
                token,
                self.secret,
                algorithms=["HS256"],
                audience=self.audience or None,
                issuer=self.issuer,
            )
            info = token_info(payload)
            if oauth_has_admin(info):
                return info.subject
            logger.warning("[OIDC] Token of %s has no admin role", info.subject)
            return None
        except jwt.InvalidAudienceError:
            log_wrong_audience(token, self.audience, "FLAMEHAVEN_OIDC_AUDIENCE")
            return None
        except Exception as exc:
            logger.debug("[OIDC] Token validation failed: %s", exc)
            return None


def get_iam_provider() -> IAMProvider:
    """Return IAM provider singleton."""
    global _iam_provider
    if _iam_provider is None:
        provider = os.getenv("FLAMEHAVEN_IAM_PROVIDER", "default").lower()
        if provider == "oidc":
            secret = os.getenv("FLAMEHAVEN_OIDC_SECRET")
            issuer = os.getenv("FLAMEHAVEN_OIDC_ISSUER")
            audience = os.getenv("FLAMEHAVEN_OIDC_AUDIENCE")
            if secret:
                _iam_provider = OIDCIAMProvider(secret, issuer, audience)
            else:
                logger.warning(
                    "OIDC provider selected but FLAMEHAVEN_OIDC_SECRET missing; "
                    "falling back to default IAM provider"
                )
                _iam_provider = NullIAMProvider()
        else:
            _iam_provider = NullIAMProvider()
    return _iam_provider
