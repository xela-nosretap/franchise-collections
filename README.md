# Franchise Collections

Maintains a Plex movie collection for each configured user, containing the next eligible unwatched movie from each franchise they have started.

## Setup

1. Copy `.env.example` to `.env` and set `PLEX_TOKEN` to the server owner's Plex token. Set `WEBHOOK_SECRET` to a long random value.
2. Edit `config.yaml` with your Plex server URL and Movies library. The app uses the owner connection to switch to each configured account for viewing data.
3. Start with each account's `dry_run: true`. The startup log lists server account IDs under `PLEX SERVER ACCOUNTS`. When a secondary account is configured, `PLEX ACCOUNT DIRECTORY` also lists the IDs available through the owner's Plex account.
4. Review each account's plan in `logs/franchise-manager YYYY-MM-DD.log`, then set its `dry_run: false` to enable updates.

Each enabled account needs a Plex `user_id` and a unique `output_collection`. Use the server account ID for `user_id`; the app also uses it to match webhook events. The app uses ID 1 for the server owner. If the account directory lists a different ID, set `plex_user_id` to that account's directory ID. The app passes the resolved directory account to PlexAPI, including for managed users. If an account cannot be found, its refresh is skipped until the next refresh. Collection membership is shared across the library, so each user needs a separate collection name. Verify the viewing state and Home visibility before enabling writes.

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
    # Optional when the Plex account directory ID differs from user_id.
    # plex_user_id: 765432
    output_collection: Continue Watching - Franchises - Sam
    dry_run: true
    max_collection_items: 5
    publish_home: false
```

The optional per-account `sort_title` sets the Plex collection's sort title. When omitted or empty, the app uses the collection name. Existing collections are updated on the next sync when `dry_run` is false. Dry runs log the planned change.

The configured `minimum_collection_size` is an eligibility threshold. It defaults to 2; set it to 1 to include singleton collections. Collections with the configured `ignore_collection_label` are skipped after trimming and case-insensitive comparison.

The global `settings.ignore_collection_label` applies to every account. An account may also set `ignore_collection_label` to exclude additional source collections for that account only. For example, set `ignore_collection_label: ignoreForAlex` on Alex's account and apply the `ignoreForAlex` label to collections in Plex. Both labels use trimmed, case-insensitive matching. Omitting the account label leaves only the global exclusion in effect.

Each account's output is ordered by its most recent Plex `lastViewedAt` among the watched films in each franchise. Franchises without a watch timestamp sort last, with alphabetical ties. The account's `max_collection_items` caps its output. Set it to `null` for no item cap.

Each sync log shows a `QUALIFYING MOVIES` section with every eligible franchise recommendation, followed by `FINAL COLLECTION ORDER` with the capped, unique output list from first to last. Rows are marked `ADD` or `KEEP`; a separate `MEMBERSHIP CHANGES` section lists removals and additions.

## Ordering

The default order can be `release_date` or `title`. A collection-specific custom list overrides it:

```yaml
ordering:
  default: release_date
  custom:
    Halloween:
      - id:123456
      - 234567
      - "Halloween II"
```

Custom entries accept Plex rating keys as numbers or `id:<ratingKey>` strings, or exact titles. The custom list must identify every collection member once; missing, duplicate, and ambiguous entries abort the refresh instead of guessing.

## Webhooks and manual refresh

Configure Plex to send webhooks to `http(s)://HOST:9123/webhook/plex/<WEBHOOK_SECRET>`. Plex delivers multipart form data with JSON in the `payload` field. Only `media.scrobble` for movie items triggers a refresh; TV, music, and other media scrobbles are ignored. If `plex.library_id` is set, movie scrobbles from other library sections are ignored too. Plex defines scrobble as playback beyond 90%; manual watched/unwatched changes should use the manual endpoint:

```sh
curl -X POST http://HOST:9123/refresh -H 'X-Refresh-Token: YOUR_WEBHOOK_SECRET'
```

Both endpoints require the secret. Keep this service on a trusted network or behind a reverse proxy with suitable access controls. Do not publish the webhook URL or secret. Plex webhooks require Plex Pass for the server owner/admin, are configured per Plex account, and may not cover manual watch-state edits.

The receiver queues the affected account and movie. One worker combines bursts by account and processes updates in order. Events arriving during a refresh remain pending. Startup and manual refreshes reconcile all enabled accounts. Failed accounts are queued again after a delay. `/health` reports connectivity and the latest refresh error.

## Safety and collection visibility

Writes are disabled by default. Before a write, the app finishes the source scan, validates watched state and ordering, selects at most `max_collection_items` recommendations, and computes the membership diff. It only adds/removes movies through the named output collection. Scan failures leave the existing collection unchanged. The output collection is never deleted. A write run creates it if missing, including when no recommendations exist; PlexAPI requires a seed movie for creating a regular collection, so the app removes that seed immediately when it needs to create an empty collection.

The app can request Home promotion for an account's output row by setting `publish_home: true` when its `dry_run` is false. PlexAPI exposes Home and shared Home visibility, and individual user visibility may depend on the server's permissions and behavior. Verify the result in the intended Plex client and account after the first write.

## Container and logs

```sh
cp .env.example .env
docker compose up --build -d
docker compose logs -f
```

Port 9123 is exposed on the Docker host. `./logs` is persistent. The app writes one log file per UTC date, for example `franchise-manager 2026-12-16.log`. Restarts append to the same day's file. The `franchise-data` Docker volume stores the SQLite database across container replacements.

The first log entry on a new UTC day opens that day's file. Cleanup runs at startup and on daily rollover. `retention_days: 3` keeps today and the previous two UTC dates. Cleanup also removes expired numbered logs and the legacy `plex-franchise-manager.log` when its modification date has expired. Existing numbered logs are left in place until they expire.

For an existing SQLite file that the container can read but cannot write, set
`cache.recover_readonly_database: true` to opt into a startup recovery. The app
creates a SQLite backup beside the database and replaces the original with a
writable snapshot. This requires a writable parent directory and a single app
instance using the database. Recovery stops if SQLite sidecar files are present
or the database changes during the snapshot. Keep the backup until you have
confirmed the app works. The default is `false`.

The shared collection structure is cached in memory. When a refresh occurs after the TTL, the app reads the structure again. If it changed, all accounts are reconciled. SQLite stores watched status and the last viewed time for each account and movie. A movie scrobble refreshes that movie's state for the affected account. Startup, manual refreshes and scheduled reconciliation read the account's library view to catch missed events and manual watch changes.

If a source movie is absent from an account's library listing, the app checks it individually. Movies still unavailable are logged under `UNAVAILABLE MOVIE` with their titles and rating keys. Franchises containing them are skipped and logged. Synchronization pauses if it would remove an existing output item from a skipped franchise. Full reconciliation checks availability again.

```yaml
cache:
  database: /app/data/franchise-manager.db
  collection_ttl_minutes: 60
  reconcile_interval_minutes: 1440
```

The TTL is checked when work runs. The reconciliation interval schedules a full refresh even when no webhooks arrive. Set both values in minutes.

## Current verification limits

The app reads `isWatched` and `lastViewedAt` in each switched account's Plex session. Confirm these values against your server before disabling dry-run. A missing timestamp sorts last. Plex webhook scrobble is playback-threshold based and may miss manual watched changes. Collection visibility and Home promotion can vary by account and server permissions.
