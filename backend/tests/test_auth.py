import time

import jwt

from config import Config
from tests.conftest import SEED_PASSWORD, login, query


def test_login_returns_jwt_and_hash_is_stored(client):
    body = login(client, "user1")
    assert body["user"]["role"] == "dispatcher"
    claims = jwt.decode(body["access_token"], Config.SECRET_KEY, algorithms=["HS256"])
    assert claims["type"] == "access" and claims["role"] == "dispatcher"
    row = query("SELECT * FROM users WHERE username = 'user1'")[0]
    assert "password" not in row
    assert row["password_hash"].startswith(("scrypt:", "pbkdf2:"))
    assert SEED_PASSWORD not in row["password_hash"]


def test_bad_password_and_unknown_user(client):
    assert client.post("/api/auth/login", json={"username": "user1", "password": "nope"}).status_code == 401
    assert client.post("/api/auth/login", json={"username": "ghost", "password": "x"}).status_code == 401
    assert client.post("/api/auth/login", json={}).status_code == 400


def test_responder_token_carries_personnel_id(client):
    body = login(client, "responder1")
    assert body["user"]["personnel_id"] is not None
    claims = jwt.decode(body["access_token"], Config.SECRET_KEY, algorithms=["HS256"])
    assert claims["pid"] == body["user"]["personnel_id"]


def test_refresh_rotates_and_old_refresh_is_rejected(client):
    body = login(client, "user1")
    r = client.post("/api/auth/refresh", json={"refresh_token": body["refresh_token"]})
    assert r.status_code == 200
    assert r.get_json()["access_token"]
    again = client.post("/api/auth/refresh", json={"refresh_token": body["refresh_token"]})
    assert again.status_code == 401


def test_access_token_cannot_be_used_as_refresh(client):
    body = login(client, "user1")
    assert client.post("/api/auth/refresh", json={"refresh_token": body["access_token"]}).status_code == 401


def test_logout_revokes_refresh(client):
    body = login(client, "user1")
    h = {"Authorization": f"Bearer {body['access_token']}"}
    assert client.post("/api/auth/logout", json={"refresh_token": body["refresh_token"]}, headers=h).status_code == 200
    assert client.post("/api/auth/refresh", json={"refresh_token": body["refresh_token"]}).status_code == 401


def test_expired_and_forged_tokens_rejected(client):
    now = int(time.time())
    expired = jwt.encode({"sub": "1", "role": "admin", "type": "access", "name": "x", "exp": now - 10, "iat": now - 100,
                          "jti": "a"}, Config.SECRET_KEY, algorithm="HS256")
    forged = jwt.encode({"sub": "1", "role": "admin", "type": "access", "name": "x", "exp": now + 100, "iat": now,
                         "jti": "b"}, "wrong-key-wrong-key-wrong-key-123", algorithm="HS256")
    for tok in (expired, forged, "garbage"):
        assert client.get("/api/auth/me", headers={"Authorization": f"Bearer {tok}"}).status_code == 401


def test_register_forces_citizen_role(client):
    r = client.post("/api/auth/register", json={"username": "evil", "password": "Long-enough-1", "name": "E", "role": "admin"})
    assert r.status_code == 201
    assert r.get_json()["user"]["role"] == "citizen"
    assert client.post("/api/auth/register", json={"username": "evil", "password": "Long-enough-1", "name": "E"}).status_code == 409
    assert client.post("/api/auth/register", json={"username": "short", "password": "x", "name": "E"}).status_code == 400


def test_change_password(client):
    body = login(client, "responder2")
    h = {"Authorization": f"Bearer {body['access_token']}"}
    assert client.post("/api/auth/change-password", json={"current_password": "bad", "new_password": "New-Pass-999"}, headers=h).status_code == 403
    assert client.post("/api/auth/change-password", json={"current_password": SEED_PASSWORD, "new_password": "New-Pass-999"}, headers=h).status_code == 200
    login(client, "responder2", "New-Pass-999")


def test_register_responder_is_admin_only(client, headers):
    body = {"username": "r9", "password": "Resp-Pass-99", "name": "R9", "personnel_role": "Paramedic"}
    assert client.post("/api/auth/register-responder", json=body, headers=headers("user1")).status_code == 403
    r = client.post("/api/auth/register-responder", json=body, headers=headers("admin"))
    assert r.status_code == 201 and r.get_json()["personnel_id"]
