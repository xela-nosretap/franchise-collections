# Franchise Collections

Maintains one Plex movie collection containing the next eligible unwatched movie from each started franchise collection.

## Setup

1. Copy `.env.example` to `.env` and set `PLEX_TOKEN` to a Plex token belonging to the account whose watched state should drive recommendations. Set `WEBHOOK_SECRET` to a long random value.
2. Edit `config.yaml` with your Plex server URL and Movies library. The token is deliberately account scoped: `isWatched` is evaluated in the Plex session opened with this token.
3. Keep `settings.dry_run: true` for initial use. Start with `docker compose up` and review the plan in the newest `logs/franchise-manager YYYY-MM-DD N.log` file. The startup log lists Plex users and IDs to help configure `accounts[].user_id`.
4. Verify the recommendations and Plex account context, then set `dry_run: false` to enable collection updates.

The initial version supports exactly one enabled account. `accounts[].token_env` selects the account token. Set `accounts[].user_id` to filter webhook events by Plex account ID. For a managed Home user, use a token/session verified for that managed user; this app does not switch Home users itself.

The configured `minimum_collection_size` is an eligibility threshold. It defaults to 2; set it to 1 to include singleton collections. Collections with the configured `ignore_collection_label` are skipped after trimming and case-insensitive comparison.

The combined output is ordered by the most recent account watch activity in each franchise: a franchise's latest Plex `lastViewedAt` among its watched films ranks it ahead of older franchises. Franchises without a Plex watch timestamp sort last; ties are alphabetical. `max_collection_items` caps the total output membership, retaining recommendations from the most recently watched franchises first. Set it to `null` for no item cap. Existing config files using the older `max_changes` key use that value as the cap automatically.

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

The receiver acknowledges promptly and queues work. A single in-process worker debounces bursts and serializes Plex updates. Startup queues a refresh; Plex connection attempts use bounded retries. `/health` reports process health and the most recent Plex connectivity/error state.

## Safety and collection visibility

Writes are disabled by default. Before a write, the app finishes the source scan, validates watched state and ordering, selects at most `max_collection_items` recommendations, and computes the membership diff. It only adds/removes movies through the named output collection. Scan failures leave the existing collection unchanged. The output collection is never deleted. A write run creates it if missing, including when no recommendations exist; PlexAPI requires a seed movie for creating a regular collection, so the app removes that seed immediately when it needs to create an empty collection.

The app can publish the output row to the Plex Home screen through PlexAPI's managed-hub visibility API. Set `settings.publish_home: true`; the setting is false by default and only applies when `dry_run` is false. Verify the result in the intended Plex client/account after the first write. PlexAPI exposes this through `collection.visibility().promoteHome()` and also supports Recommended/Shared visibility controls; only Home visibility is used here.

## Container and logs

```sh
cp .env.example .env
docker compose up --build -d
docker compose logs -f
```

Port 9123 is exposed on the Docker host; restrict it with host firewall or reverse-proxy rules. `./logs` is persistent. Each application/container start opens a new UTC-dated numbered log file, for example `franchise-manager 2026-12-16 1.log`; subsequent starts that same day use `2`, `3`, and so on. Files dated more than 30 days ago are removed at startup. A running container keeps writing to its startup file across webhook-triggered refreshes. Credentials are not intentionally logged. Uvicorn access logging is disabled so the secret webhook URL is not written to access logs.

Each startup and each accepted refresh request performs a fresh Plex scan of source collections, their members, labels, and account watched state. That keeps collection label and membership edits visible on the next refresh. The application does not cache this source data in YAML: a daily snapshot could miss changes made before the next refresh. The queue coalesces bursts of webhook events; consider caching only if scan duration becomes a measured problem, with an explicit invalidation path for manual refreshes and collection changes.

## Current verification limits

The implementation uses PlexAPI's account-token session for collection reads, each movie's `isWatched` property, and `lastViewedAt` ordering. Confirm these account-specific values against the actual server before disabling dry-run. Also verify collection creation/removal and homepage visibility on a disposable collection before production writes. Plex webhook scrobble is playback-threshold based, not a general watched-state change event.
