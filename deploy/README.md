# Launching ApplyMate on a server

One Docker image runs three services (`docker-compose.yml`):

| Service | What it does |
|---|---|
| `caddy`  | Public HTTPS on ports 80/443; free certificates from Let's Encrypt, renewed automatically |
| `web`    | The dashboard (login required, HTTPS-only cookies, rate-limited login and sign-up) |
| `worker` | Fetches jobs every 6 h (`FETCH_EVERY_HOURS`), checks links, sends alerts, takes a daily backup |

All personal data (database, logins, profiles, resumes, backups) lives on the `state` volume, never in the image.

## What you need
- A Linux server with Docker (any VPS: 2 vCPU / 2–4 GB RAM / 20 GB disk is plenty), with ports 80 and 443 open.
  It must have a **local disk** for the volume (SQLite should not sit on a network file system).
- A domain name whose DNS `A` record points at the server's IP.

## First launch
```sh
git clone <your repo> applymate && cd applymate
cp deploy/server.env.example deploy/server.env
nano deploy/server.env          # set APPLYMATE_DOMAIN, APPLYMATE_SECRET_KEY, and APPLYMATE_ALLOW_SIGNUP=1 for now
docker compose up -d --build
docker compose exec worker applymate fetch      # first fetch right away (~2 h); later runs are automatic
```
Open `https://<your domain>/signup` and create your own account (upload your resume there).
If the site should stay invite-only, set `APPLYMATE_ALLOW_SIGNUP=0` afterwards and run `docker compose up -d`;
extra logins for existing profiles: `docker compose exec web applymate user add <username> --profile <profile_id>`.

Health check: `https://<your domain>/healthz`.

## Everyday commands
```sh
docker compose logs -f worker                 # watch fetching
docker compose exec web applymate health      # board health report
git pull && docker compose up -d --build      # update to a new version
```

## Backups and restore
The worker writes `/state/data/backups/applymate-YYYYmmdd-HHMMSS.tar.gz` once a day and keeps 14
(`APPLYMATE_BACKUP_KEEP`). Copy them off the server regularly, e.g.:
```sh
docker compose cp worker:/state/data/backups ./deploy/backups
```
Take one on demand with `docker compose exec worker applymate backup`.

To restore: stop the stack, unpack a backup into the volume, start again:
```sh
docker compose down
docker run --rm -v applymate_state:/state -v "$PWD/deploy/backups":/b alpine \
  sh -c 'cd /state && rm -f data/applymate.db-wal data/applymate.db-shm && tar xzf /b/<file>.tar.gz'
docker compose up -d
```

## Hosts this works on unchanged
Any VPS with Docker (DigitalOcean, Hetzner, Linode, AWS Lightsail, OVH: OVH and DigitalOcean have
Canadian regions). Platform services (Fly.io, Railway, Render) also run the image: use one web
process plus one worker process, attach a persistent volume at `/state`, set the same environment
variables, and skip Caddy (the platform provides HTTPS).

## Settings read from the environment
| Variable | Meaning |
|---|---|
| `APPLYMATE_HOSTED=1` | login required, listen on all interfaces, HTTPS-only cookies (set by compose) |
| `APPLYMATE_STATE_DIR` | where data, profiles, logs and `users.yaml` live (`/state` in the image) |
| `APPLYMATE_SECRET_KEY` | required; signs login sessions |
| `APPLYMATE_ALLOW_SIGNUP` | `1` open sign-up, `0` admin-created accounts only (default when hosted) |
| `APPLYMATE_PORT` | web port (default 8000) |
| `APPLYMATE_TRUSTED_PROXIES` | addresses allowed to set `X-Forwarded-For` (compose sets `*`, the web port is private) |
| `APPLYMATE_BACKUP_KEEP` | daily backups to keep (default 14; `0` turns them off) |
