# Deployment

## Single machine with Docker Compose

```bash
cp backend/.env.example .env      # at minimum: SECRET_KEY (long random string)
docker compose up --build -d
docker compose logs backend | grep -A12 "Seeded accounts"   # one-time passwords, first start only
```

| URL | Service |
|---|---|
| https://localhost | command dashboard (dispatchers, admins) |
| https://field.localhost | field PWA (citizens, responders) |
| https://localhost/api, /socket.io, /uploads, /health | backend |

Services: `backend` (gunicorn + gevent-websocket, one worker), `worker` (dispatch daemon with torch
and the ResQNet allocator), `redis` (Socket.IO message queue between the two), `dashboard`, `pwa`
(Next.js standalone), `caddy` (TLS, local CA for `localhost`), `backup` (daily `sqlite3 .backup`,
14 days kept in `./backups`). Data lives in the `resqnet-data` volume.

Status: `docker compose config` validates. The images have **not** been built in the environment
that produced this repository (no Docker daemon there); build once before a demo.

### Routing (optional)

```bash
mkdir osrm-data && cd osrm-data
curl -LO https://download.geofabrik.de/asia/india/western-zone-latest.osm.pbf
docker run -t -v $PWD:/data ghcr.io/project-osrm/osrm-backend osrm-extract -p /opt/car.lua /data/western-zone-latest.osm.pbf
docker run -t -v $PWD:/data ghcr.io/project-osrm/osrm-backend osrm-partition /data/western-zone-latest.osrm
docker run -t -v $PWD:/data ghcr.io/project-osrm/osrm-backend osrm-customize /data/western-zone-latest.osrm
mv western-zone-latest.osrm* . && for f in western-zone-latest.osrm*; do mv "$f" "${f/western-zone-latest/region}"; done
cd .. && docker compose --profile routing up -d
```

Without OSRM the PWA uses straight-line distance and bearing. Do not use the public OSRM demo
server for anything beyond development.

## External services

| Variable | Needed for | Without it |
|---|---|---|
| `GEMINI_API_KEY` | photo verification, voice bot | photos stay `unverified` until a dispatcher reviews them; voice bot returns 503 |
| `ELEVENLABS_API_KEY` | voice replies | text-only replies |
| `TWILIO_AUTH_TOKEN` + `TRUST_PROXY=1` | SMS webhook signature check | SMS webhook rejects everything (fails closed) |
| `IOT_DEVICE_KEY` | Raspberry Pi gateway | each node must use its own key from `POST /api/iot/configs` |
| `MATCHER_CKPT_PATH` | ResQNetMatcher (needs the `ml` torch extra in the backend's environment) | Gemini only |
| `IRD_CKPT_PATH` | recapture model | only the recycled-image check runs |

Point Twilio's webhook at `https://<host>/api/sms/webhook`. Register mesh gateway phones with
`POST /api/mesh/devices` (dispatcher) and IoT nodes with `POST /api/iot/configs` (admin); both return
a secret once.

## Operations

* Health: `GET /health` (checks the DB and schema version). The Dockerfile has a HEALTHCHECK.
* Logs: JSON lines on stdout (API and worker).
* Retention: run `scripts/retention.py` nightly (cron or a scheduled container).
* Upgrades: `init_db()` migrates the schema on start; back up the DB first.
* Scaling: one API process. See [capacity.md](capacity.md) before adding a second one.
