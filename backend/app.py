"""ResQNet API server.

Run:   uv run python app.py            (gevent, Socket.IO on :5000)
Prod:  gunicorn -k geventwebsocket.gunicorn.workers.GeventWebSocketWorker -w 1 app:app
"""
import os

if __name__ == "__main__" and os.getenv("RESQNET_NO_GEVENT") != "1":
    from gevent import monkey  # must run before anything imports socket/threading

    monkey.patch_all()

import hmac  # noqa: E402
import logging  # noqa: E402

from flask import Flask, abort, jsonify, request, send_from_directory  # noqa: E402
from flask_cors import CORS  # noqa: E402
from flask_socketio import SocketIO  # noqa: E402
from werkzeug.middleware.proxy_fix import ProxyFix  # noqa: E402

from auth.decorators import public  # noqa: E402
from config import Config  # noqa: E402
from database import db, init_db, seed_sample_data  # noqa: E402
from extensions import limiter  # noqa: E402
from logging_setup import configure_logging  # noqa: E402,F401
from services import realtime  # noqa: E402


def _async_mode():
    try:
        from gevent import monkey

        if monkey.is_module_patched("socket"):
            return "gevent"
    except ImportError:
        pass
    return "threading"


def create_app():
    app = Flask(__name__)
    app.config.from_object(Config)
    app.config["RATELIMIT_ENABLED"] = Config.RATELIMIT_ENABLED
    Config.init_app(app)
    if Config.TRUST_PROXY:
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
    CORS(app, origins=Config.CORS_ORIGINS, supports_credentials=True)
    limiter.init_app(app)

    from routes.ai import ai_bp
    from routes.alerts import alerts_bp
    from routes.analytics import analytics_bp
    from routes.auth import auth_bp
    from routes.communications import comms_bp
    from routes.incidents import incidents_bp
    from routes.iot import iot_bp
    from routes.notifications import notifications_bp
    from routes.personnel import personnel_bp
    from routes.resources import resources_bp
    from routes.sms import sms_bp
    from routes.sos_mesh import sos_mesh_bp
    from routes.voice_bot import voice_bot_bp

    for bp in (auth_bp, incidents_bp, personnel_bp, alerts_bp, comms_bp, analytics_bp, notifications_bp,
               resources_bp, sos_mesh_bp, sms_bp, iot_bp, voice_bot_bp, ai_bp):
        app.register_blueprint(bp, url_prefix="/api")

    import services.verification  # noqa: F401  registers the verify_attachment job handler

    @app.route("/")
    @public("service banner")
    def index():
        return jsonify(message="ResQNet API", version="2.0.0", health="/health", api="/api")

    @app.route("/health")
    @public("liveness/readiness probe")
    def health():
        try:
            with db() as conn:
                conn.execute("SELECT 1 FROM incidents LIMIT 1").fetchall()
                version = conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0]
            return jsonify(status="healthy", database="connected", schema_version=version)
        except Exception as exc:
            logging.getLogger(__name__).error("health check failed: %s", exc)
            return jsonify(status="unhealthy", database="error"), 503

    @app.route("/uploads/<path:filename>")
    @public("signed URL; the sig query parameter is checked")
    def serve_upload(filename):
        from services.serialize import check_upload_signature

        if not check_upload_signature(filename, request.args.get("sig", "")):
            abort(403)
        return send_from_directory(Config.UPLOAD_FOLDER, filename)

    @app.route("/internal/emit", methods=["POST"])
    @public("worker -> API event bridge; shared secret")
    def internal_emit():
        secret = Config.INTERNAL_EMIT_SECRET
        given = request.headers.get("X-Internal-Secret", "")
        if not secret or not hmac.compare_digest(secret, given):
            abort(403)
        body = request.get_json(silent=True) or {}
        if not body.get("event"):
            abort(400)
        realtime.emit(body["event"], body.get("data", {}), room=body.get("to") or realtime.AUDIENCES["ops"])
        return jsonify(success=True)

    return app


app = create_app()
socketio = SocketIO(
    app,
    cors_allowed_origins=Config.CORS_ORIGINS,
    async_mode=_async_mode(),
    message_queue=Config.REDIS_URL,
)
realtime.init(socketio)

import sockets  # noqa: E402

sockets.register(socketio)
app.broadcast_event = lambda name, data, room=None: realtime.emit(name, data, room=room)


def initialize_app():
    from iot_database import init_iot_db
    from services import jobs

    init_db()
    seed_sample_data()
    init_iot_db()
    jobs.recover_stale()
    if Config.JOB_WORKER_ENABLED:
        socketio.start_background_task(jobs.worker_loop, socketio.sleep)
    logging.getLogger(__name__).info(
        "backend initialised", extra={"cors": Config.CORS_ORIGINS, "async_mode": socketio.async_mode}
    )


if __name__ == "__main__":
    configure_logging()
    initialize_app()
    socketio.run(app, host=os.getenv("HOST", "0.0.0.0"), port=int(os.getenv("PORT", "5000")),
                 debug=Config.FLASK_DEBUG, allow_unsafe_werkzeug=Config.ENV != "production")
