"""Bearer-token (and session-cookie) auth shared by agent and server. No token configured means open (local testing only)."""
from __future__ import annotations

import hmac

from fastapi import Cookie, Header, HTTPException

SESSION_COOKIE = "nexus_session"


def _given(authorization: str | None, cookie_token: str | None = None) -> str:
    hdr = (authorization or "").removeprefix("Bearer ").strip()
    if hdr:
        return hdr
    return (cookie_token or "").strip()


def _is(given: str, token: str | None) -> bool:
    return bool(token) and hmac.compare_digest(given, token)


def classify_token(given: str, token: str | None, limited: str | None = None) -> str | None:
    """Return 'full', 'request', or None if invalid."""
    if not token:
        return "full"
    if _is(given, token):
        return "full"
    if _is(given, limited):
        return "request"
    return None


def require_token(token: str | None, limited: str | None = None):
    """Only the full token passes. `limited` (the request-only token) gets a 403 that says what it can't do."""
    def check(
        authorization: str | None = Header(default=None),
        nexus_session: str | None = Cookie(default=None),
    ) -> None:
        if not token:
            return
        given = _given(authorization, nexus_session)
        if _is(given, limited):
            raise HTTPException(status_code=403, detail="this token can only ask for jobs, and follow them")
        if not _is(given, token):
            raise HTTPException(status_code=401, detail="missing or wrong bearer token")
    return check


def require_either(token: str | None, limited: str | None = None):
    """Who is calling: "full", or "request" for the request-only token."""
    def check(
        authorization: str | None = Header(default=None),
        nexus_session: str | None = Cookie(default=None),
    ) -> str:
        role = classify_token(_given(authorization, nexus_session), token, limited)
        if role is None:
            raise HTTPException(status_code=401, detail="missing or wrong bearer token")
        return role
    return check
