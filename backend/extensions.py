"""Shared Flask extensions."""
from flask import request
from flask_limiter import Limiter

from auth.security import TokenError, bearer_from_header, decode_token
from config import Config


def _rate_key():
    token = bearer_from_header(request.headers.get("Authorization"))
    if token:
        try:
            return f"user:{decode_token(token)['user_id']}"
        except TokenError:
            pass
    device = request.headers.get("X-Device-Id")
    if device:
        return f"device:{device}"
    return request.remote_addr or "unknown"


limiter = Limiter(key_func=_rate_key, storage_uri=Config.RATELIMIT_STORAGE_URI, default_limits=[])
