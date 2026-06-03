# HTTP Service

The `plex-jellyfin-matcher` HTTP service is the runtime
companion to the Python library. It exposes the matching
engine over a tiny REST API so a Jellyfin plugin (or any
other client) can drive matches without inlining the
Python codebase.

The service is deliberately small. It uses Python's
standard library `http.server` (no FastAPI, no uvicorn,
no extra runtime dep beyond Python 3.11+). For most
deployments the right shape is:

```
┌────────────┐         ┌──────────────────┐
│  Jellyfin  │ ──────► │ plex-matcher svc │ ─────► TMDB
│  plugin    │  HTTP   │  (this)          │ ─────► OMDb
└────────────┘         └──────────────────┘
```

## Endpoints

### `GET /health`

Liveness probe. Returns `200 {"status": "ok"}`. The Jellyfin
plugin uses this to check the service is up.

### `GET /version`

Returns the running package version.

```json
{ "version": "0.1.0" }
```

### `POST /match`

Match a single media file.

**Request body** (`application/json`):

```json
{
  "file_path": "/media/movies/The.Dark.Knight.2008.1080p.BluRay.x264.mkv",
  "tmdb_api_key": "optional-override",
  "omdb_api_key": "optional-override"
}
```

| Field           | Type   | Notes                                   |
|-----------------|--------|-----------------------------------------|
| `file_path`     | string | Absolute path to the file.              |
| `tmdb_api_key`  | string | Per-request override; else env var.     |
| `omdb_api_key`  | string | Per-request override; else env var.     |
| `tvdb_api_key`  | string | Per-request override; else env var.     |
| `tvdb_pin`      | string | Per-request override; else env var.     |

**Response** (`200`):

```json
{
  "kind": "AUTO_MATCH",
  "query": { "title": "The Dark Knight", "year": 2008, ... },
  "winner": { ... },
  "winner_score": { "total": 0.97, ... },
  "alternatives": [],
  "threshold": 0.94
}
```

For an episode query the `query` dict also carries the parsed
episode metadata (available through the CLI too):

```json
{
  "kind": "AUTO_MATCH",
  "query": {
    "media_type": 4,
    "title": "Bob's Burgers",
    "year": 2011,
    "season": 5,
    "episode": 1,
    "episode_title": "Work Hard or Die Trying, Girl"
  },
  "winner": { "title": "Bob's Burgers", ... },
  ...
}
```

If no candidate clears the 0.94 threshold the response has
`kind: "NO_MATCH"` with a human-readable `reason` and the
best candidate(s) in `alternatives`:

```json
{
  "kind": "NO_MATCH",
  "query": { "title": "The Dark Knight", "year": 2008, ... },
  "reason": "no candidate met the weak threshold",
  "alternatives": [{ "candidate": {...}, "score": {...} }]
}
```

If every source is down: `503` with `{"failures": [...]}`.
You should treat this as "try again later" rather than
"no match".

### `POST /match-folder`

Match every regular file in a folder. Same body as `/match`
except `path` is a directory; each child file is matched
independently and the results are returned as a list.

**Response** (`200`):

```json
{
  "results": [
    { "kind": "match", "query": {...}, "winner": {...} },
    { "kind": "no_match", "query": {...}, "ranked_alternatives": [...] }
  ]
}
```

Per-file failures (e.g. permission denied) are reported
inline as `{"kind": "error", "path": "...", "error": "..."}`.

### `POST /library/metadata/matches`

Plex-compatible endpoint. Same body shape as the Plex
Custom Metadata Provider API:

```json
{
  "type": 1,
  "title": "The Dark Knight",
  "year": 2008,
  "filename": "The.Dark.Knight.2008.mkv",
  "lang": "en-US",
  "guid": "optional-imdb-or-tmdb",
  "manual": false,
  "includeAdult": false,
  "hash": "optional-file-hash"
}
```

| `type` | Meaning             |
|--------|---------------------|
| `1`    | movie               |
| `2`    | show                |
| `3`    | season              |
| `4`    | episode             |

For **episode** lookups (``type=4``) the caller may
optionally send the season/episode numbers and per-episode
title. These are echoed back in the response and serve as a
confirmation signal for the C# plugin:

```json
{
  "type": 4,
  "title": "Bob's Burgers",      # show name (not episode name)
  "year": 2011,
  "season": 5,
  "episode": 1,
  "episodeTitle": "Work Hard or Die Trying, Girl",
  "filename": "Bob's.Burgers.S05E01.mkv"
}
```

**Response** (`200`) — movie:

```json
{
  "MediaContainer": {
    "size": 1,
    "Metadata": [{
      "title": "The Dark Knight",
      "year": 2008,
      "guid": "tv.plex.agents.movie://tmdb/155",
      "score": 95,
      "source": "tmdb",
      "sourceId": "155",
      "duration": 9120000,
      "summary": "Batman raises the stakes in his war on crime...",
      "Genre":  [{"tag": "Action"}, {"tag": "Crime"}],
      "Role":   [{"tag": "Christian Bale"}, {"tag": "Heath Ledger"}],
      "Director": [{"tag": "Christopher Nolan"}],
      "Collection": [{"tag": "The Dark Knight Trilogy"}]
    }]
  }
}
```

**Response** (`200`) — episode:

The match is at the **show** level (the service has no
episode-level candidates from TMDB/OMDb). The parsed
season/episode/episode title from the request are echoed
back in the metadata entry so the C# plugin can confirm
the match:

```json
{
  "MediaContainer": {
    "size": 1,
    "Metadata": [{
      "title": "Bob's Burgers",
      "year": 2011,
      "guid": "tv.plex.agents.series://tmdb/42281",
      "score": 96,
      "source": "tmdb",
      "sourceId": "42281",
      "season": 5,
      "episode": 1,
      "episodeTitle": "Work Hard or Die Trying, Girl",
      "Guid": [{"id": "tv.plex.agents.tmdb://42281"}]
    }]
  }
}
```

`duration` is in **milliseconds** (Plex convention). Empty
results (no candidate cleared threshold) return `size: 0`
and an empty `Metadata` array — this is the Plex
convention for "no match, try the next agent."

## Running

### Standalone (development)

```bash
python -m plex_matcher.service_main \
    --host 127.0.0.1 \
    --port 8765 \
    --tmdb-api-key "$TMDB_API_KEY" \
    --omdb-api-key "$OMDB_API_KEY" \
    --tvdb-api-key "$TVDB_API_KEY" \
    --tvdb-pin "$TVDB_PIN" \
    --verbose
```

CLI flags:

| Flag                | Env var                     | Default          | Notes                |
|---------------------|-----------------------------|------------------|----------------------|
| `--host`            | `PLEX_MATCHER_HOST`         | `127.0.0.1`      | Bind address.        |
| `--port`            | `PLEX_MATCHER_PORT`         | `8765`           | TCP port.            |
| `--config`          | (file path)                 | (none)           | TOML/JSON config.    |
| `--tmdb-api-key`    | `PLEX_MATCHER_TMDB_API_KEY` | (empty)          | TMDB v3 key.         |
| `--omdb-api-key`    | `PLEX_MATCHER_OMDB_API_KEY` | (empty)          | OMDb key.            |
| `--tvdb-api-key`    | `TVDB_API_KEY`              | (empty)          | TVDB v4 API key.     |
| `--tvdb-pin`        | `TVDB_PIN`                  | (empty)          | TVDB v4 PIN.         |
| `--verbose`         | (flag)                      | off              | Wire-level logging.  |

### systemd unit

```ini
# /etc/systemd/system/plex-matcher.service
[Unit]
Description=plex-jellyfin-matcher
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=plex-matcher
Group=plex-matcher
WorkingDirectory=/opt/plex-jellyfin-matcher
Environment="PLEX_MATCHER_TMDB_API_KEY=..."
Environment="PLEX_MATCHER_OMDB_API_KEY=..."
Environment="TVDB_API_KEY=..."
Environment="TVDB_PIN=..."
ExecStart=/usr/bin/python3 -m plex_matcher.service_main
Restart=on-failure
RestartSec=5

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now plex-matcher
sudo systemctl status plex-matcher
curl http://127.0.0.1:8765/health
```

### Docker

A reference Dockerfile is not yet shipped. The pattern is:

```dockerfile
FROM python:3.12-slim
WORKDIR /app
COPY . .
RUN pip install --no-cache-dir .
EXPOSE 8765
CMD ["python", "-m", "plex_matcher.service_main", "--host", "0.0.0.0", "--port", "8765"]
```

Run:

```bash
docker build -t plex-matcher .
docker run -d --name plex-matcher \
  -p 8765:8765 \
  -e PLEX_MATCHER_TMDB_API_KEY=... \
  -e PLEX_MATCHER_OMDB_API_KEY=... \
  -e TVDB_API_KEY=... \
  -e TVDB_PIN=... \
  plex-matcher
```

## Wire-level details

- **Content-Type**: all POSTs must send `application/json`.
- **Body size limit**: 64 KiB. Larger requests get `413`.
- **Concurrency**: the service uses `ThreadingHTTPServer`,
  one request per thread. For 10+ simultaneous scanners,
  consider running multiple instances behind a reverse proxy.
- **Auth**: none. Bind to `127.0.0.1` (default) and rely on
  the host firewall. If you need remote access, put it
  behind a reverse proxy with TLS + basic auth.
- **Logging**: each request logs `method path status bytes`.
  With `--verbose` it also logs the request/response body
  (truncated to 1 KiB).

## See also

- [`docs/ARCHITECTURE.md`](../docs/ARCHITECTURE.md) §11 — Phase 4 design.
- [`docs/BINARY-RE.md`](../docs/BINARY-RE.md) — Why the service
  exists (Plex's matching lives in their cloud; this is a
  Plex-equivalent, not a Plex clone).
- [`jellyfin-plugin/README.md`](../jellyfin-plugin/README.md) — the
  Jellyfin plugin that calls this service.
