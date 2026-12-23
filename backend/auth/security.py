"""Password hashing and JWT access/refresh tokens (HS256)."""
import uuid
from datetime import timedelta

import jwt
from werkzeug.security import check_password_hash, generate_password_hash

from config import Config
from database import db
from utils.timeutil import iso, utcnow

ALGORITHM = "HS256"


class TokenError(Exception):
    pass


def hash_password(password):
    return generate_password_hash(password, method=Config.PASSWORD_HASH_METHOD)


def verify_password(password_hash, password):
    if not password_hash or not password:
        return False
    return check_password_hash(password_hash, password)


def _encode(claims, lifetime):
    now = utcnow()
    payload = dict(claims)
    payload.update({"iat": now, "exp": now + lifetime, "jti": uuid.uuid4().hex})
    return jwt.encode(payload, Config.SECRET_KEY, algorithm=ALGORITHM), payload


def user_claims(user, personnel_id=None):
    return {
        "sub": str(user["id"]),
        "role": user["role"],
        "name": user["name"],
        "username": user["username"],
        "pid": personnel_id,
    }


def issue_tokens(user, personnel_id=None):
    claims = user_claims(user, personnel_id)
    access, _ = _encode({**claims, "type": "access"}, timedelta(minutes=Config.JWT_ACCESS_MINUTES))
    refresh, _ = _encode({**claims, "type": "refresh"}, timedelta(days=Config.JWT_REFRESH_DAYS))
    return {
        "access_token": access,
        "refresh_token": refresh,
        "token_type": "Bearer",
        "expires_in": Config.JWT_ACCESS_MINUTES * 60,
    }


def decode_token(token, expected_type="access"):
    if not token:
        raise TokenError("missing token")
    try:
        claims = jwt.decode(token, Config.SECRET_KEY, algorithms=[ALGORITHM])
    except jwt.PyJWTError as exc:
        raise TokenError(str(exc)) from exc
    if claims.get("type") != expected_type:
        raise TokenError("wrong token type")
    if expected_type == "refresh" and is_revoked(claims["jti"]):
        raise TokenError("token revoked")
    claims["user_id"] = int(claims["sub"])
    return claims


def is_revoked(jti):
    with db() as conn:
        return conn.execute("SELECT 1 FROM revoked_tokens WHERE jti = ?", (jti,)).fetchone() is not None


def revoke(claims):
    with db() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO revoked_tokens (jti, expires_at) VALUES (?, ?)",
            (claims["jti"], iso(_exp(claims))),
        )
        conn.execute("DELETE FROM revoked_tokens WHERE expires_at < ?", (iso(utcnow()),))
        conn.commit()


def _exp(claims):
    from datetime import datetime, timezone

    return datetime.fromtimestamp(claims["exp"], tz=timezone.utc)


def bearer_from_header(header_value):
    if not header_value:
        return None
    parts = header_value.split(None, 1)
    if len(parts) == 2 and parts[0].lower() == "bearer":
        return parts[1].strip()
    return None
