"""Bearer-token authentication and role-based access control.

The API is a local/LAN emergency dispatch service, so authentication is
deliberately self-contained and fail-closed:

* ``CLAMOR_ADMIN_TOKEN``       -> role ``admin`` (dispatcher / full operator)
* ``CLAMOR_RESPONDER_TOKEN``   -> role ``responder`` (read-mostly operational)
* ``CLAMOR_CIVILIAN_TOKENS``   -> JSON object mapping bearer token to user_id,
                                  e.g. ``{"<long-random-token>": 42}``

No credentials are built in.  If no tokens are configured every protected
endpoint refuses requests with HTTP 503 instead of silently running open.
Use long random values (for example ``python -c "import secrets;
print(secrets.token_urlsafe(48))"``) and keep them out of Git.
"""
from __future__ import annotations

import hmac
import json
import logging
import os
from dataclasses import dataclass
from typing import Callable

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

logger = logging.getLogger(__name__)

ROLE_ADMIN = "admin"
ROLE_RESPONDER = "responder"
ROLE_CIVILIAN = "civilian"
VALID_ROLES = {ROLE_ADMIN, ROLE_RESPONDER, ROLE_CIVILIAN}

_bearer = HTTPBearer(auto_error=False)


@dataclass(frozen=True)
class Principal:
    role: str
    subject: str
    user_id: int | None = None

    @property
    def is_admin(self) -> bool:
        return self.role == ROLE_ADMIN

    @property
    def is_operator(self) -> bool:
        return self.role in {ROLE_ADMIN, ROLE_RESPONDER}


class AuthConfigurationError(RuntimeError):
    """Raised when configured token environment variables are malformed."""


def _clean_token(value: str | None) -> str:
    return (value or "").strip()


def _load_tokens() -> list[tuple[str, Principal]]:
    """Read configured bearer tokens from the environment.

    Parsed on each request so operators (and tests) can rotate tokens without
    importing private module state.  Token values are compared in constant time.
    """
    entries: list[tuple[str, Principal]] = []

    admin_token = _clean_token(os.getenv("CLAMOR_ADMIN_TOKEN"))
    if admin_token:
        entries.append(
            (admin_token, Principal(role=ROLE_ADMIN, subject="admin"))
        )

    responder_token = _clean_token(os.getenv("CLAMOR_RESPONDER_TOKEN"))
    if responder_token:
        entries.append(
            (responder_token, Principal(role=ROLE_RESPONDER, subject="responder"))
        )

    civilian_raw = (os.getenv("CLAMOR_CIVILIAN_TOKENS") or "").strip()
    if civilian_raw:
        try:
            civilian_data = json.loads(civilian_raw)
        except ValueError as exc:
            raise AuthConfigurationError(
                "CLAMOR_CIVILIAN_TOKENS must be a JSON object mapping tokens to user IDs."
            ) from exc
        if not isinstance(civilian_data, dict):
            raise AuthConfigurationError(
                "CLAMOR_CIVILIAN_TOKENS must be a JSON object mapping tokens to user IDs."
            )
        for raw_token, raw_user_id in civilian_data.items():
            token = _clean_token(raw_token) if isinstance(raw_token, str) else ""
            if not token:
                continue
            if (
                isinstance(raw_user_id, bool)
                or not isinstance(raw_user_id, int)
                or not 1 <= raw_user_id <= 65535
            ):
                raise AuthConfigurationError(
                    "Every civilian token must map to an integer user_id between 1 and 65535."
                )
            entries.append(
                (
                    token,
                    Principal(
                        role=ROLE_CIVILIAN,
                        subject=f"user:{raw_user_id}",
                        user_id=raw_user_id,
                    ),
                )
            )

    # Reject ambiguous configuration where one bearer secret maps to multiple
    # roles/identities instead of silently choosing one of them.
    seen: set[str] = set()
    for token, _principal in entries:
        if token in seen:
            raise AuthConfigurationError(
                "Configured bearer tokens must be unique across all roles."
            )
        seen.add(token)

    return entries


def auth_is_configured() -> bool:
    try:
        return bool(_load_tokens())
    except AuthConfigurationError:
        return True  # configured but malformed -> fail closed with 503


def _configured_entries() -> list[tuple[str, Principal]]:
    try:
        entries = _load_tokens()
    except AuthConfigurationError as exc:
        logger.error("Authentication configuration error: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    if not entries:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                "API authentication is not configured. Set CLAMOR_ADMIN_TOKEN "
                "(and any responder/civilian tokens) in the backend environment."
            ),
        )
    return entries


def _match_principal(
    entries: list[tuple[str, Principal]], token: str
) -> Principal | None:
    supplied = token.encode("utf-8")
    matched: Principal | None = None
    for candidate, principal in entries:
        if hmac.compare_digest(candidate.encode("utf-8"), supplied):
            matched = principal
    return matched


def _unauthorized(detail: str = "Invalid or missing bearer token") -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


def get_current_principal(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
) -> Principal:
    entries = _configured_entries()
    if credentials is None or (credentials.scheme or "").lower() != "bearer":
        raise _unauthorized()
    principal = _match_principal(entries, credentials.credentials)
    if principal is None:
        raise _unauthorized()
    return principal


def authenticate_authorization_header(value: str | None) -> Principal:
    """Authenticate a raw Authorization header value (used by HTML routes)."""
    entries = _configured_entries()
    scheme, _, token = (value or "").partition(" ")
    token = token.strip()
    if scheme.lower() != "bearer" or not token:
        raise _unauthorized()
    principal = _match_principal(entries, token)
    if principal is None:
        raise _unauthorized()
    return principal


def require_roles(*roles: str) -> Callable[[Principal], Principal]:
    allowed = set(roles)

    def dependency(
        principal: Principal = Depends(get_current_principal),
    ) -> Principal:
        if principal.role not in allowed:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Insufficient permissions for this operation",
            )
        return principal

    return dependency


require_admin = require_roles(ROLE_ADMIN)
require_operator = require_roles(ROLE_ADMIN, ROLE_RESPONDER)
require_authenticated = get_current_principal


def is_operator(principal: Principal) -> bool:
    return principal.role in {ROLE_ADMIN, ROLE_RESPONDER}


def ensure_user_scope(principal: Principal, user_id: int, *, not_found: bool = False) -> None:
    """Allow admins/responders to act for any user; civilians only themselves."""
    if is_operator(principal):
        return
    if principal.role == ROLE_CIVILIAN and principal.user_id == user_id:
        return
    raise HTTPException(
        status_code=status.HTTP_404_NOT_FOUND if not_found else status.HTTP_403_FORBIDDEN,
        detail="You do not have access to this user's data",
    )
