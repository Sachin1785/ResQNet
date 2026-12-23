"""Route guards. Every non-public route uses `@require_auth(...)`.

Public routes are marked with `@public` so the route-coverage test can tell an intentional
public endpoint from a forgotten guard.
"""
from functools import wraps

from flask import g, jsonify, request

from auth.security import TokenError, bearer_from_header, decode_token
from domain.states import ROLES, STAFF_ROLES

STAFF = STAFF_ROLES
OPS = ("responder",) + STAFF_ROLES  # responders + dispatch
ANY = ROLES


def require_auth(roles=None):
    allowed = tuple(roles) if roles else None

    def wrap(fn):
        @wraps(fn)
        def inner(*args, **kwargs):
            token = bearer_from_header(request.headers.get("Authorization"))
            try:
                claims = decode_token(token)
            except TokenError:
                return jsonify(success=False, error="unauthorized"), 401
            if allowed and claims["role"] not in allowed:
                return jsonify(success=False, error="forbidden"), 403
            g.user = claims
            return fn(*args, **kwargs)

        inner._auth_roles = allowed or ANY
        return inner

    return wrap


def public(reason):
    """Mark a route as intentionally public (it may still check a device/Twilio signature)."""

    def wrap(fn):
        fn._public_reason = reason
        return fn

    return wrap


def current_user():
    return getattr(g, "user", None)


def is_staff(claims=None):
    claims = claims or current_user()
    return bool(claims) and claims["role"] in STAFF_ROLES
