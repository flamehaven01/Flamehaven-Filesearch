"""
Encryption utilities for Flamehaven Filesearch.

Provides optional Fernet encryption (AES-128-CBC with HMAC-SHA256) for sensitive
fields. If no key is provided, encryption is disabled but interfaces still work. A
key that cannot be used is an error, never a silent switch to plain text.
"""

import logging
import os
from typing import Optional

try:
    from cryptography.fernet import Fernet, InvalidToken

    _CRYPTO_AVAILABLE = True
except ImportError:  # pragma: no cover - fallback when cryptography missing
    _CRYPTO_AVAILABLE = False
    Fernet = None  # type: ignore
    InvalidToken = Exception  # type: ignore

logger = logging.getLogger(__name__)


class EncryptionService:
    """Wrapper around Fernet to encrypt/decrypt strings when enabled."""

    def __init__(self, key: Optional[str] = None):
        self._fernet = None
        self.enabled = False
        if not key:
            return
        if not _CRYPTO_AVAILABLE:
            raise RuntimeError(
                "FLAMEHAVEN_ENC_KEY is set but the cryptography package is missing"
            )
        try:
            self._fernet = Fernet(key.encode())
        except ValueError as exc:
            raise ValueError(
                "FLAMEHAVEN_ENC_KEY is not a valid Fernet key (32 bytes, url-safe "
                "base64)"
            ) from exc
        self.enabled = True

    @classmethod
    def from_env(cls, env_var: str = "FLAMEHAVEN_ENC_KEY") -> "EncryptionService":
        key = os.getenv(env_var)
        return cls(key)

    def encrypt(self, plaintext: str) -> str:
        if not self.enabled or self._fernet is None:
            return plaintext
        return self._fernet.encrypt(plaintext.encode()).decode()

    def decrypt(self, ciphertext: Optional[str]) -> Optional[str]:
        if ciphertext is None:
            return None
        if not self.enabled or self._fernet is None:
            return ciphertext
        try:
            return self._fernet.decrypt(ciphertext.encode()).decode()
        except InvalidToken:
            logger.warning("Failed to decrypt ciphertext; returning raw text")
            return ciphertext
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning("Decryption error: %s", exc)
            return ciphertext


# Global singleton for convenience
encryption_service = EncryptionService.from_env()
