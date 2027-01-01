"""Python 3.8 to 3.10 get no newer version than this one: say so."""

import ipaddress
import logging
import os
import platform
import sys

logger = logging.getLogger(__name__)

WARNING = (
    "FLAMEHAVEN FileSearch {version} is the last one for Python {python}. It gets no "
    "fixes, and neither do some of the packages it needs; pip does not say so. Use "
    "Python 3.11 or newer and install flamehaven-filesearch again. See "
    "https://github.com/flamehaven01/Flamehaven-Filesearch/blob/main/SECURITY.md"
)


def _old() -> bool:
    return sys.version_info < (3, 11)


def warn(version: str) -> None:
    if not _old():
        return
    logger.warning(WARNING.format(version=version, python=platform.python_version()))


def _only_this_computer(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def refuse_public_server(host: str) -> None:
    """Stop, unless only this computer reaches the server or it is wanted so."""
    wanted = os.getenv("FLAMEHAVEN_ALLOW_UNSUPPORTED_PYTHON", "").strip().lower()
    if not _old() or _only_this_computer(host) or wanted in {"1", "true", "yes", "on"}:
        return
    raise SystemExit(
        f"Not started: on Python {platform.python_version()} this server gets no "
        f"security fixes, and HOST={host} opens it to other computers.\n"
        "  - Use Python 3.11 or newer (recommended), or\n"
        "  - set HOST=127.0.0.1 to use it on this computer only, or\n"
        "  - set FLAMEHAVEN_ALLOW_UNSUPPORTED_PYTHON=1 to start it all the same."
    )
