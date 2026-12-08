"""Validation helpers shared across the service."""
import secrets
from typing import Optional, Union

from app.config import settings
from app.constants import constants as const
from app.constants import messages as msg


def secret_matches(provided: Optional[str], configured: Optional[str]) -> bool:
    """True when both are set and equal; constant-time, and safe for non-ASCII bytes."""
    if not provided or not configured:
        return False
    return secrets.compare_digest(
        provided.encode("utf-8", "surrogateescape"),
        configured.encode("utf-8", "surrogateescape"),
    )


def to_media_id(source_id: Optional[str]) -> Union[int, str]:
    """Commons uses the Media id as source_id: an all-digit id becomes an int, any other stays a string."""
    source_id = (source_id or "").strip()
    # isascii: isdigit() is also true for digits like "²", which int() rejects
    return int(source_id) if source_id.isascii() and source_id.isdigit() else source_id


def check_required_env_variables() -> None:
    """Raise if a variable in const.REQUIRED_ENV_VARIABLES is empty."""
    missing = [
        f"{name} ({message})"
        for name, message in const.REQUIRED_ENV_VARIABLES.items()
        if not str(getattr(settings, name, "") or "").strip()
    ]
    if missing:
        raise RuntimeError(msg.ENV_VARIABLES_MISSING.format(missing="; ".join(missing)))


def is_url_host_allowed(host: str) -> bool:
    """True when MARKDOWN_URL_ALLOWED_HOSTS is "*" or lists this host (exact match, any case).

    An empty MARKDOWN_URL_ALLOWED_HOSTS allows no host, so URL uploads are refused.
    """
    allowed_hosts = []
    for allowed_host in settings.MARKDOWN_URL_ALLOWED_HOSTS.split(","):
        if allowed_host.strip():
            allowed_hosts.append(allowed_host.strip().lower())

    if "*" in allowed_hosts:
        return True
    return host.lower() in allowed_hosts
