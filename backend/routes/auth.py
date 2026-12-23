import sqlite3

from flask import Blueprint, jsonify, request

from auth.decorators import current_user, public, require_auth
from auth.security import (
    TokenError,
    bearer_from_header,
    decode_token,
    hash_password,
    issue_tokens,
    revoke,
    verify_password,
)
from database import db
from extensions import limiter
from utils.timeutil import utcnow_iso

auth_bp = Blueprint("auth", __name__)

MIN_PASSWORD = 8


def _user_payload(user, personnel_id=None):
    return {
        "id": user["id"],
        "username": user["username"],
        "name": user["name"],
        "role": user["role"],
        "email": user["email"],
        "phone": user["phone"],
        "personnel_id": personnel_id,
    }


def _personnel_id(conn, user_id):
    row = conn.execute("SELECT id FROM personnel WHERE user_id = ?", (user_id,)).fetchone()
    return row["id"] if row else None


@auth_bp.route("/auth/login", methods=["POST"])
@public("login")
@limiter.limit("10 per minute")
def login():
    data = request.get_json(silent=True) or {}
    username = (data.get("username") or "").strip()
    password = data.get("password") or ""
    if not username or not password:
        return jsonify(success=False, error="Username and password required"), 400
    with db() as conn:
        user = conn.execute(
            "SELECT * FROM users WHERE username = ? AND status = 'active'", (username,)
        ).fetchone()
        if not user or not verify_password(user["password_hash"], password):
            return jsonify(success=False, error="Invalid credentials"), 401
        conn.execute("UPDATE users SET last_login = ? WHERE id = ?", (utcnow_iso(), user["id"]))
        conn.commit()
        pid = _personnel_id(conn, user["id"])
    tokens = issue_tokens(user, pid)
    # `token` kept for older clients; new clients use access_token/refresh_token.
    return jsonify(success=True, token=tokens["access_token"], **tokens, user=_user_payload(user, pid))


@auth_bp.route("/auth/refresh", methods=["POST"])
@public("token refresh; requires a valid refresh token")
@limiter.limit("30 per minute")
def refresh():
    data = request.get_json(silent=True) or {}
    token = data.get("refresh_token") or bearer_from_header(request.headers.get("Authorization"))
    try:
        claims = decode_token(token, expected_type="refresh")
    except TokenError:
        return jsonify(success=False, error="unauthorized"), 401
    with db() as conn:
        user = conn.execute(
            "SELECT * FROM users WHERE id = ? AND status = 'active'", (claims["user_id"],)
        ).fetchone()
        if not user:
            return jsonify(success=False, error="unauthorized"), 401
        pid = _personnel_id(conn, user["id"])
    revoke(claims)  # refresh tokens are single use (rotation)
    tokens = issue_tokens(user, pid)
    return jsonify(success=True, token=tokens["access_token"], **tokens, user=_user_payload(user, pid))


@auth_bp.route("/auth/register", methods=["POST"])
@public("citizen self-registration; role is always citizen")
@limiter.limit("5 per minute")
def register_citizen():
    data = request.get_json(silent=True) or {}
    username = (data.get("username") or "").strip()
    password = data.get("password") or ""
    name = (data.get("name") or "").strip()
    if not username or not name or len(password) < MIN_PASSWORD:
        return jsonify(success=False, error=f"username, name and a password of at least {MIN_PASSWORD} characters are required"), 400
    try:
        with db() as conn:
            cur = conn.execute(
                "INSERT INTO users (username, password_hash, name, role, email, phone) VALUES (?, ?, ?, 'citizen', ?, ?)",
                (username, hash_password(password), name, data.get("email"), data.get("phone")),
            )
            conn.commit()
            user = conn.execute("SELECT * FROM users WHERE id = ?", (cur.lastrowid,)).fetchone()
    except sqlite3.IntegrityError:
        return jsonify(success=False, error="Username already exists"), 409
    tokens = issue_tokens(user)
    return jsonify(success=True, token=tokens["access_token"], **tokens, user=_user_payload(user)), 201


@auth_bp.route("/auth/logout", methods=["POST"])
@require_auth()
def logout():
    data = request.get_json(silent=True) or {}
    if data.get("refresh_token"):
        try:
            revoke(decode_token(data["refresh_token"], expected_type="refresh"))
        except TokenError:
            pass
    return jsonify(success=True, message="Logged out")


@auth_bp.route("/auth/me", methods=["GET"])
@require_auth()
def me():
    claims = current_user()
    with db() as conn:
        user = conn.execute("SELECT * FROM users WHERE id = ?", (claims["user_id"],)).fetchone()
        if not user:
            return jsonify(success=False, error="User not found"), 404
        pid = _personnel_id(conn, user["id"])
    return jsonify(success=True, user={**_user_payload(user, pid), "status": user["status"]})


@auth_bp.route("/auth/users", methods=["GET"])
@require_auth(["admin"])
def list_users():
    role = request.args.get("role")
    with db() as conn:
        sql = "SELECT id, username, name, role, email, phone, status, created_at, last_login FROM users"
        rows = conn.execute(sql + (" WHERE role = ?" if role else ""), ((role,) if role else ())).fetchall()
    users = [dict(r) for r in rows]
    return jsonify(success=True, users=users, count=len(users))


@auth_bp.route("/auth/register-responder", methods=["POST"])
@require_auth(["admin"])
def register_responder():
    data = request.get_json(silent=True) or {}
    for field in ("username", "password", "name", "personnel_role"):
        if not data.get(field):
            return jsonify(success=False, error=f"Missing required field: {field}"), 400
    if len(data["password"]) < MIN_PASSWORD:
        return jsonify(success=False, error=f"password must be at least {MIN_PASSWORD} characters"), 400
    try:
        with db() as conn:
            cur = conn.execute(
                "INSERT INTO users (username, password_hash, name, role, email, phone) VALUES (?, ?, ?, 'responder', ?, ?)",
                (data["username"], hash_password(data["password"]), data["name"], data.get("email"), data.get("phone")),
            )
            user_id = cur.lastrowid
            pcur = conn.execute(
                "INSERT INTO personnel (user_id, name, role, status) VALUES (?, ?, ?, 'available')",
                (user_id, data["name"], data["personnel_role"]),
            )
            conn.commit()
    except sqlite3.IntegrityError:
        return jsonify(success=False, error="Username already exists"), 409
    return jsonify(success=True, user_id=user_id, personnel_id=pcur.lastrowid, message="Responder registered"), 201


@auth_bp.route("/auth/change-password", methods=["POST"])
@require_auth()
def change_password():
    data = request.get_json(silent=True) or {}
    new = data.get("new_password") or ""
    if len(new) < MIN_PASSWORD:
        return jsonify(success=False, error=f"password must be at least {MIN_PASSWORD} characters"), 400
    claims = current_user()
    with db() as conn:
        user = conn.execute("SELECT * FROM users WHERE id = ?", (claims["user_id"],)).fetchone()
        if not user or not verify_password(user["password_hash"], data.get("current_password") or ""):
            return jsonify(success=False, error="current password is wrong"), 403
        conn.execute("UPDATE users SET password_hash = ? WHERE id = ?", (hash_password(new), user["id"]))
        conn.commit()
    return jsonify(success=True)
