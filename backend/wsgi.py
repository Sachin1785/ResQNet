"""Production entry point: gunicorn -k geventwebsocket.gunicorn.workers.GeventWebSocketWorker -w 1 wsgi:app

One worker only: Socket.IO session state is per process unless REDIS_URL is set.
"""
from gevent import monkey

monkey.patch_all()

from app import app, initialize_app, socketio  # noqa: E402

initialize_app()
__all__ = ["app", "socketio"]
