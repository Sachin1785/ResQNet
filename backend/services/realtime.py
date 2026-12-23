"""One place to emit Socket.IO events, from the API process or from the dispatch worker.

Audiences map to rooms that clients are put into on (authenticated) connect:

    dispatch    dispatchers and admins
    responders  responders
    citizens    citizens
    user_<id>   one user
    incident_<id>  members authorised for that incident's chat

* In the API process `init(socketio)` is called and events go straight out.
* In another process (the worker) events go through Redis when REDIS_URL is set
  (Flask-SocketIO message queue), otherwise via `POST /internal/emit` with a shared secret.

Always call `emit` *after* the DB commit.
"""
import logging
import os

import requests

from config import Config

log = logging.getLogger(__name__)

ROOM_DISPATCH = "dispatch"
ROOM_RESPONDERS = "responders"
ROOM_CITIZENS = "citizens"

AUDIENCES = {
    "staff": [ROOM_DISPATCH],
    "ops": [ROOM_DISPATCH, ROOM_RESPONDERS],
    "all": [ROOM_DISPATCH, ROOM_RESPONDERS, ROOM_CITIZENS],
}

_socketio = None
_queue_emitter = None
_sent = []  # last events, for tests and /internal debugging
_SENT_MAX = 200


def init(socketio):
    global _socketio
    _socketio = socketio


def role_room(role):
    if role in ("dispatcher", "admin"):
        return ROOM_DISPATCH
    if role == "responder":
        return ROOM_RESPONDERS
    return ROOM_CITIZENS


def user_room(user_id):
    return f"user_{user_id}"


def incident_room(incident_id):
    return f"incident_{incident_id}"


def _targets(audience, room):
    if room is not None:
        return room
    return AUDIENCES.get(audience, AUDIENCES["ops"])


def emit(event, data, audience="ops", room=None):
    to = _targets(audience, room)
    _sent.append((event, data, to))
    del _sent[:-_SENT_MAX]
    try:
        if _socketio is not None:
            _socketio.emit(event, data, to=to)
            return True
        return _emit_external(event, data, to)
    except Exception:  # never let a notification failure break a request
        log.exception("emit failed", extra={"event": event})
        return False


def _emit_external(event, data, to):
    global _queue_emitter
    if Config.REDIS_URL:
        if _queue_emitter is None:
            from flask_socketio import SocketIO

            _queue_emitter = SocketIO(message_queue=Config.REDIS_URL)
        _queue_emitter.emit(event, data, to=to)
        return True
    url = os.getenv("INTERNAL_EMIT_URL", "http://localhost:5000/internal/emit")
    if not Config.INTERNAL_EMIT_SECRET:
        log.warning("no REDIS_URL or INTERNAL_EMIT_SECRET; dropping event %s", event)
        return False
    resp = requests.post(
        url,
        json={"event": event, "data": data, "to": to},
        headers={"X-Internal-Secret": Config.INTERNAL_EMIT_SECRET},
        timeout=2,
    )
    return resp.ok


def sent_events(name=None):
    return [e for e in _sent if name is None or e[0] == name]


def clear_sent():
    _sent.clear()
