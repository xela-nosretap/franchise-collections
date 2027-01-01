# Franchise Collections

Maintains a Plex movie collection for each configured user, containing the next eligible unwatched movie from each franchise they have started.

## Setup

1. Copy `.env.example` to `.env` and set `PLEX_TOKEN` to the server owner's Plex token. Set `WEBHOOK_SECRET` to a long random value.
2. Edit `config.yaml` with your Plex server URL and Movies library. The app uses the owner connection to switch to each configured account for viewing data.
3. Start with each account's `dry_run: true`. The startup log lists server account IDs under `PLEX SERVER ACCOUNTS`.
4. Review each account's plan in `logs/franchise-manager YYYY-MM-DD.log`, then set its `dry_run: false` to enable updates.

Each enabled account needs a Plex server `user_id` and a unique `output_collection`. Collection membership is shared across the library, so each user needs a separate collection name. Verify the viewing state and Home visibility before enabling writes.

For the server owner, set `user_id: 1`. On the first refresh the app uses the owner's token to look up the Plex.tv account ID and accepts either ID in webhooks. If Plex.tv is unavailable, local refreshes can continue and the lookup retries on the next refresh. An explicit `plex_user_id` overrides discovery.

```yaml
accounts:
  - name: Alex
    user_id: 1
    output_collection: Continue Watching - Franchises - Alex
    sort_title: "01 Continue Watching - Franchises - Alex"
    dry_run: true
    max_collection_items: 10
    publish_home: false
  - name: Sam
    user_id: 234567
    output_collection: Continue Watching - Franchises - Sam
    dry_run: true
    max_collection_items: 5
    publish_home: false
```

The optional per-account `sort_title` sets the Plex collection's sort title. When omitted or empty, the app uses the collection name. Existing collections are updated on the next sync when `dry_run` is false. Dry runs log the planned change.

The configured `minimum_collection_size` is an eligibility threshold. It defaults to 2; set it to 1 to include singleton collections. Collections with the configured `ignore_collection_label` are skipped after trimming and case-insensitive comparison.

The global `settings.ignore_collection_label` applies to every account. An account may also set `ignore_collection_label` to exclude additional source collections for that account only. For example, set `ignore_collection_label: ignoreForAlex` on Alex's account and apply the `ignoreForAlex` label to collections in Plex. Both labels use trimmed, case-insensitive matching. Omitting the account label leaves only the global exclusion in effect.

The account's `max_collection_items` caps its output. Set it to `null` for no item cap.

Each sync log shows `QUALIFYING MOVIES` and `SELECTED MOVIES`. Selected rows are marked `ADD` or `KEEP`. A separate `MEMBERSHIP CHANGES` section lists removals and additions.

## Webhooks and manual refresh

Configure Plex to send webhooks to `http(s)://HOST:9123/webhook/plex/<WEBHOOK_SECRET>`. Plex delivers multipart form data with JSON in the `payload` field. Only `media.scrobble` for movie items triggers a refresh; TV, music, and other media scrobbles are ignored. Ignored webhooks are logged at `DEBUG` with the reason. If `plex.library_id` is set, movie scrobbles from other library sections are ignored too. Plex defines scrobble as playback beyond 90%; manual watched/unwatched changes should use the manual endpoint:

```sh
curl -X POST http://HOST:9123/refresh -H 'X-Refresh-Token: YOUR_WEBHOOK_SECRET'
```

Both endpoints require the secret. Keep this service on a trusted network or behind a reverse proxy with suitable access controls. Do not publish the webhook URL or secret. Plex webhooks require Plex Pass for the server owner/admin, are configured per Plex account, and may not cover manual watch-state edits.

The receiver queues the affected account and movie. One worker combines bursts by account and processes updates serially. Events arriving during a refresh remain pending. Startup and manual refreshes reconcile all enabled accounts. Failed accounts are queued again after a delay. `/health` reports connectivity and, for each enabled account, its status (`ok`, `error` or `pending`), last successful refresh (UTC) and current error. The overall `status` is `degraded` while any account has an error. It always returns HTTP 200 so that a Plex outage does not mark the container unhealthy.

## Safety and collection visibility

Writes are disabled by default. Before a write, the app finishes the source scan, validates watched state, selects at most `max_collection_items` recommendations, and computes the membership diff. It only adds/removes movies through the named output collection. Scan failures leave the existing collection unchanged. The output collection is never deleted. A write run creates it if missing, including when no recommendations exist; PlexAPI requires a seed movie for creating a regular collection, so the app removes that seed immediately when it needs to create an empty collection.

The app can request Home promotion for an account's output row by setting `publish_home: true` when its `dry_run` is false. PlexAPI exposes Home and shared Home visibility, and individual user visibility may depend on the server's permissions and behavior. Verify the result in the intended Plex client and account after the first write.

## Container and logs

```sh
cp .env.example .env
docker compose up --build -d
docker compose logs -f
```

Set `PUID` and `PGID` in the Compose project’s `.env` to the numeric user and
group IDs that own the mounted files. Compose uses these values for the
container’s `user` setting. The example values are `10001` for both.

Port 9123 is exposed on the Docker host. `./logs` is persistent. The app writes one log file per UTC date, for example `franchise-manager 2026-12-16.log`. Restarts append to the same day's file. The `franchise-data` Docker volume stores the SQLite database across container replacements.

The first log entry on a new UTC day opens that day's file. Cleanup runs at startup and on daily rollover. `retention_days: 3` keeps today and the previous two UTC dates.

Credentials (`PLEX_TOKEN`, `WEBHOOK_SECRET`, `X-Plex-Token` query values, and `/webhook/plex/<secret>` paths) are always scrubbed from log output. Set `logging.redact: true` to additionally redact Plex user/account IDs, account names, `server_uuid`, `library_section_id`, `rating_key`/`media_key`, and `/library/metadata/<id>` paths (useful when sharing logs for troubleshooting). Leave it `false` during initial setup so `PLEX SERVER ACCOUNTS` shows the IDs to copy into `config.yaml`.

For an existing SQLite file that the container can read but cannot write, set
`cache.recover_readonly_database: true` to opt into a startup recovery. The app
creates a SQLite backup beside the database and replaces the original with a
writable snapshot. This requires a writable parent directory and a single app
instance using the database. Recovery stops if SQLite sidecar files are present
or the database changes during the snapshot. Keep the backup until you have
confirmed the app works. The default is `false`.

The shared collection structure is cached in memory. When a full refresh occurs after the TTL, the app reads the structure again. A movie scrobble after the TTL updates the output from the cached structure first, then queues a refresh that reads the structure again. If it changed, all accounts are reconciled. SQLite stores watched status and the last viewed time for each account and movie. A movie scrobble refreshes that movie's state for the affected account. Startup, manual refreshes and scheduled reconciliation read the account's library view to catch missed events and manual watch changes.

If a source movie is absent from an account's library listing, the app checks it individually. Movies still unavailable are logged under `UNAVAILABLE MOVIE` with their titles and rating keys. Franchises containing them are skipped and logged. Synchronization pauses if it would remove an existing output item from a skipped franchise. Full reconciliation checks availability again.

```yaml
cache:
  database: /app/data/franchise-manager.db
  collection_ttl_minutes: 60
  reconcile_interval_minutes: 1440
```

The TTL is checked when work runs. The reconciliation interval schedules a full refresh even when no webhooks arrive. Set both values in minutes.

## Development

GitHub runs these checks on every push to `main`. A new image is published only if they all pass. Use Python 3.12 to run them locally:

```sh
pip install -r requirements-dev.txt
ruff check .
mypy
python -m pytest
```

## Current verification limits

The app reads `isWatched` and `lastViewedAt` in each switched account's Plex session. Confirm these values against your server before disabling dry-run. A missing timestamp sorts last. Plex webhook scrobble is playback-threshold based and may miss manual watched changes. Collection visibility and Home promotion can vary by account and server permissions.
