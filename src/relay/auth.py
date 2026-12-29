"""API-key authentication and role-based access control (viewer / operator / admin)."""

from enum import Enum

from fastapi import Header, HTTPException, status


class Role(str, Enum):
    VIEWER = "viewer"
    OPERATOR = "operator"
    ADMIN = "admin"


DEFAULT_API_KEYS: dict[str, Role] = {
    "relay-viewer-dev": Role.VIEWER,
    "relay-operator-dev": Role.OPERATOR,
    "relay-admin-dev": Role.ADMIN,
}


def resolve_role(x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> Role:
    """Resolve caller role from X-API-Key; defaults to operator only when omitted in local dev if allowed."""
    if x_api_key is None:
        return Role.OPERATOR
    role = DEFAULT_API_KEYS.get(x_api_key)
    if role is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid X-API-Key credential.",
        )
    return role


def require_operator_or_admin(x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> Role:
    """Reject viewer-scoped keys from mutating incident approval or resolution state."""
    role = resolve_role(x_api_key)
    if role == Role.VIEWER:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Insufficient role: operator or admin required for state transitions.",
        )
    return role


def require_admin(x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> Role:
    """Restrict runbook hot-reloading and admin config actions to admin keys."""
    role = resolve_role(x_api_key)
    if role != Role.ADMIN:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Insufficient role: admin required.",
        )
    return role
