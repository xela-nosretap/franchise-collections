# Franchise Collections --- Project Specification

## 1. Project overview

Build a small, focused Docker application called **Plex Franchise
Manager**.

Its purpose is to maintain a Plex movie collection for each configured account, for example:

`Continue Watching - Franchises`

The collection should contain the next eligible unwatched film from each
franchise collection in the user's Plex Movies library.

The application should use the Plex API to read collections and
account-specific viewing status, then update each account's output
collection. Plex webhooks trigger updates when relevant playback
events occur. Scheduled reconciliation catches missed changes.

This document is the initial product and technical specification for
implementation in Codex. Where Plex API or PlexAPI behaviour is
uncertain, verify it against current documentation and/or a safe test
before implementing destructive operations.

## 2. User requirements and agreed behaviour

### 2.1 Source collections

- Discover franchise collections automatically from the configured
  Plex Movies library.
- Treat each eligible Plex collection as a potential franchise.
- Read the movies that belong to each collection.
- Do not modify the source collections.
- Do not assume every collection in the library is a franchise;
  support the exclusion label described below.
- Ignore the application's own output collection so it is never
  treated as a source franchise.

### 2.2 Excluding collections

The user will manually apply a Plex collection label:

`ignoreFranchises`

If a collection has this label, skip it completely.

Requirements:

- The label is applied to the **collection**, not to individual
  movies.
- Match the configured label consistently. Prefer case-insensitive
  comparison after trimming whitespace, unless Plex's label semantics
  require a different approach.
- Make the label configurable in `config.yaml`.
- Allow an optional additional exclusion label per account. The global
  label excludes collections for all accounts, while the account label
  excludes them only for that account.
- Adding or removing the label in Plex should take effect on the next
  refresh without editing configuration or restarting the container.
- Log skipped collections and the reason.

Example: - `Harry Potter` --- process. - `Halloween` --- process. -
`Friday the 13th` --- process. - `Marvel` with label `ignoreFranchises`
--- skip, because it is an umbrella collection containing films from
multiple distinct franchises.

### 2.3 Eligibility and recommendation rules

For each eligible source collection:

1.  Read its movies and determine their intended viewing order.
2.  Read watched status for the configured Plex account.
3.  If **none** of the films in the collection have been watched, the
    franchise must not appear in the output.
4.  If at least one film has been watched, identify the **first
    unwatched film in the franchise's viewing order**.
5.  Add that one film to the account's output collection.
6.  If every film has been watched, the franchise contributes no
    recommendation.

Important ordering example:

- Films 1 and 2 watched; film 3 unwatched → recommend film 3.
- Films 1 and 3 watched; film 2 unwatched → recommend film 2, because
  it is the first unwatched film in the configured order.
- No films watched → recommend nothing.
- All films watched → recommend nothing.

Do not interpret this as "the film immediately after the
highest-numbered watched film". The required rule is the first unwatched
film in the ordered collection, provided at least one film in that
collection is watched.

### 2.4 One output collection per account

Create and maintain one output collection per account, for example

`Continue Watching - Franchises`

- Each contains at most one recommended movie per eligible source
  franchise.
- It is intended to appear as one row/section on the Plex homepage.
- Do not create a separate output collection or homepage row for each
  franchise.
- Preserve the output collection when there are temporarily no
  recommendations; empty it rather than deleting it.
- Support opt-in Home promotion through PlexAPI's managed hub visibility
  method, then verify the result in the intended Plex client/account.
- Do not change the membership of any other collection when
  synchronising the output.

### 2.5 Account support

- Use explicitly configured Plex accounts with unique output collection names.
- Watched status must be account-specific.
- Do not accidentally use a server-wide, administrator-default, or
  combined-user watched state.
- Share collection structure across accounts and retain viewing state per account.
- Queue updates by account and serialize Plex updates.

### 2.6 Ordering

Support these ordering modes:

- `release_date`: sort by original release date, with deterministic
  tie-breaking.
- `title`: sort alphabetically.
- `custom`: explicit movie order defined in configuration for a named
  collection.

Custom ordering must override the default ordering for that collection.

Use stable Plex identifiers (for example, rating key or another verified
stable item identifier) for matching where possible. Avoid relying only
on display titles because titles can be duplicated or changed.

For custom order, choose a maintainable configuration format. Prefer
stable Plex identifiers if they can be obtained conveniently; otherwise
support exact titles with clear validation and warnings for ambiguous
matches. Do not silently guess when a custom entry matches zero or
multiple films.

Some franchises have alternate timelines, reboots, or unusual
release/viewing orders. The custom-order mechanism must allow the user
to specify the intended sequence.

Order each output collection by each franchise's most recent
watched activity for the configured account, newest first. Use the latest
`lastViewedAt` among that franchise's watched films; missing timestamps
sort last, with deterministic franchise-title tie-breaking.

### 2.7 Logging

- Write logs to a persistent mounted directory.
- Rotate logs daily.
- Retain logs for 30 days and automatically remove older rotated
  files.
- Keep the current log file.
- Include timestamp, severity, and useful context such as collection
  and movie names.
- Support at least `INFO`, `WARNING`, and `ERROR` levels.
- Log startup, webhook receipt, ignored events, refresh start/end,
  source collections scanned/skipped, recommendations calculated,
  collection changes, and errors.
- Do not log Plex tokens, webhook secrets, or other credentials.

Keep logs in persistent storage and retain files for 30 days. Create one
file per UTC day (for example, `franchise-manager 2026-12-16.log`) and append
to it across application restarts. Remove expired files at startup and
on daily rollover. Recognize older numbered log files for retention.

## 3. Event-driven operation

The application should be event-driven, not schedule-driven.

### 3.1 Plex webhook receiver

Provide an HTTP endpoint for Plex webhooks, for example:

`POST /webhook/plex`

Plex should call this endpoint when relevant events occur.

Use Plex's webhook event payload to identify the event and, where
possible, the account and media item. Treat the webhook as a
**trigger**, not the sole source of truth: on a relevant event, retrieve
current viewing status from Plex before calculating recommendations.

Investigate current Plex webhook documentation and verify: - Which event
is emitted when a movie is considered watched/scrobbled. - The exact
event names and payload shape. - Whether Plex webhook delivery is
available under the user's Plex Pass/server configuration. - Whether the
webhook is multipart/form-data and how FastAPI should parse it. -
Whether events are delivered for the required clients and playback
scenarios.

The likely primary event to investigate is `media.scrobble`. Do not
assume event names, thresholds, or payload fields without checking
current documentation and a real test.

### 3.2 Event handling policy

Initial intended behaviour:

- Watched/completed playback event: queue a refresh.
- Playback started, paused, resumed, or stopped: ignore unless testing
  shows a specific event is needed to maintain correct watched status.
- Library changes: optionally refresh if a suitable supported webhook
  event is available and useful.
- Unknown event: acknowledge safely, log at an appropriate level, and
  do not run a full refresh.

Do not run a full Plex scan synchronously inside the webhook request.
Acknowledge the request promptly, then queue the work.

### 3.3 Queueing, debounce, and concurrency

Implement a lightweight in-process queue or equivalent mechanism; do not
add Redis or a database unless a demonstrated requirement emerges.

Requirements:

- Debounce bursts of relevant webhook events so multiple events close
  together cause one refresh.
- Prevent two refresh operations from modifying the output collection
  concurrently.
- Coalesce events received while a refresh is already running into a
  subsequent refresh, rather than losing them.
- Make updates idempotent: running the same refresh repeatedly should
  result in the same output membership.
- Log queued, coalesced, started, completed, and failed refreshes.
- A process restart may lose queued work; this is acceptable if a full
  refresh runs on startup.

### 3.4 Startup refresh

Run one full refresh when the application starts and Plex connectivity
is available.

If Plex is temporarily unavailable: - Do not empty or alter the existing
output collection. - Log the connection failure. - Use bounded
retry/backoff or allow a manual refresh after connectivity is
restored. - Do not introduce a permanent periodic polling loop.

### 3.5 Manual refresh endpoint

Provide a protected endpoint, for example:

`POST /refresh`

It should queue a full refresh and return a clear response indicating
that the refresh was accepted/queued. It should not falsely report
completion before the work has completed.

This endpoint is required because Plex may not emit webhooks when the
user manually marks a film watched or unwatched in the Plex interface.

### 3.6 Health endpoint

Provide:

`GET /health`

It should return a simple health response suitable for a Docker health
check. Consider reporting application process health separately from
Plex connectivity so a temporary Plex outage does not necessarily cause
Docker to restart a healthy application repeatedly.

## 4. Security and network considerations

- Do not expose an unrestricted refresh endpoint.
- Protect the webhook endpoint using a configurable secret or another
  suitable validation mechanism, if compatible with Plex's webhook
  configuration and payload delivery.
- If Plex cannot send a custom authentication header, investigate a
  secret URL path, network-level restrictions, reverse-proxy
  authentication, or another appropriate method.
- Do not assume Plex supports arbitrary webhook headers.
- Keep Plex token and webhook secret in environment variables /
  `.env`, not committed configuration.
- Include `.env.example` with placeholder values only.
- Do not log secrets.
- Bind to an appropriate interface inside the container and document
  host/network exposure.
- Ensure Plex can reach the container's webhook port. If using a
  reverse proxy, document the required route and security controls.

## 5. Configuration

Use YAML for application configuration and environment variables for
secrets.

Illustrative initial configuration (final schema may be refined during
implementation):

```yaml
plex:
  url: http://192.168.8.219:32400
  token_env: PLEX_TOKEN
  library: Movies

accounts:
  - name: Primary
    enabled: true
    user_id: 1
    output_collection: Continue Watching - Franchises
    # sort_title: "01 Continue Watching - Franchises"
    dry_run: true
    max_collection_items: 10
    publish_home: false

cache:
  database: /app/data/franchise-manager.db
  collection_ttl_minutes: 60
  reconcile_interval_minutes: 1440

webhook:
  host: 0.0.0.0
  port: 9123
  secret_env: WEBHOOK_SECRET
  debounce_seconds: 5

settings:
  ignore_collection_label: ignoreFranchises
  minimum_collection_size: 2

ordering:
  default: release_date
  custom: {}

logging:
  level: INFO
  directory: /app/logs
  retention_days: 30
```

Notes: - This is a proposed schema, not a mandate to use unsupported
PlexAPI fields. - `dry_run` should default to `true` during initial
setup/testing. - Resolve `${ENV_VAR}` references safely if that style is
chosen, or use explicit `*_env` keys as above. - The library should be
configurable rather than hard-coded.

## 6. Docker project structure

Proposed project layout:

```text
franchise-collection/
├── Dockerfile
├── docker-compose.yml
├── .dockerignore
├── .env.example
├── .gitignore
├── config.yaml
├── requirements.txt
├── README.md
├── PROJECT_SPEC.md
├── app/
│   ├── __init__.py
│   ├── main.py
│   ├── api.py
│   ├── config.py
│   ├── plex_client.py
│   ├── collection_scanner.py
│   ├── watch_history.py
│   ├── franchise_engine.py
│   ├── ordering.py
│   ├── collection_manager.py
│   ├── refresh_service.py
│   └── logging_config.py
├── tests/
│   ├── test_franchise_engine.py
│   ├── test_ordering.py
│   ├── test_exclusions.py
│   ├── test_refresh_queue.py
│   └── ...
└── logs/
```

Keep the image small: - Use a suitable Python slim base image. - Install
only required runtime dependencies. - Use a non-root user where
practical. - Do not install compilers or build tools in the final image
unless genuinely required. - Use a `.dockerignore` to exclude logs,
secrets, local caches, and development files. Persist logs and the
SQLite viewing database in Docker volumes.

Likely dependencies: - `plexapi` - `fastapi` - `uvicorn` - `PyYAML` -
Any small multipart parsing dependency required by Plex's actual webhook
format.

Pin compatible dependency versions once tested. Avoid unnecessary
frameworks and dependencies.

## 7. Collection synchronisation safety

This is a high-risk area and must be implemented conservatively.

Before enabling writes, verify the Plex API/PlexAPI methods for: -
Creating a collection if it does not exist. - Adding movies to an
existing collection. - Removing movies from the output collection
without removing them from the library or other collections. - Setting
the output collection's home visibility, if supported.

Rules: - Never delete source collections. - Never alter source
collection membership. - Never delete movie library items. - Never
remove a movie from any collection other than the application's own
output collection. - Do not delete the output collection when it becomes
empty. - If source scanning fails, Plex returns incomplete data, or an
account lookup fails, abort synchronisation and leave the existing
output unchanged. - Calculate the complete desired output set before
making any changes. - Compare desired membership with current output
membership and apply only the differences. - Log every addition and
removal. - Provide a dry-run report showing intended changes. - Apply a
configurable maximum output size; when eligible recommendations exceed
it, retain the recommendations from the most recently watched franchises
first.

For secondary accounts, `user_id` identifies the Plex server account and
webhook. An optional `plex_user_id` identifies the corresponding account
in the owner's Plex account directory when the IDs differ. Resolve the
directory user before switching sessions. Log both directories separately
and skip automatic retries for an absent directory account until the next
refresh.

Each account may specify `sort_title` for its output collection. When
omitted or empty, use the collection name. Apply changes to existing and
new output collections during synchronization, respecting dry-run mode.

## 8. Functional examples and acceptance criteria

### Example A: Basic progression

Harry Potter collection order: 1. Film 1 --- watched 2. Film 2 ---
watched 3. Film 3 --- unwatched 4. Film 4 --- unwatched

Expected output: Film 3 only.

### Example B: No watched films

Friday the 13th: - All films unwatched.

Expected output: no Friday the 13th recommendation.

### Example C: Non-consecutive viewing

Halloween collection order: 1. Film 1 --- watched 2. Film 2 ---
unwatched 3. Film 3 --- watched 4. Film 4 --- unwatched

Expected output: Film 2 only.

### Example D: Excluded umbrella collection

Marvel collection has the `ignoreFranchises` collection label.

Expected behaviour: Marvel is not scanned for recommendations,
regardless of its movies' watched status.

### Example E: All films watched

A franchise has every film marked watched.

Expected output: no recommendation from that franchise.

### Example F: Manual watched-status change

The user manually marks a movie watched or unwatched in Plex.

Expected behaviour: Plex may not send a webhook for this action. Calling
`POST /refresh` must recalculate the output correctly.

### Example G: Duplicate webhook delivery

Plex sends the same relevant webhook more than once.

Expected behaviour: no duplicate collection entries, no concurrent
synchronisation, and no unnecessary writes.

### Example H: Plex unavailable

Plex is offline during a refresh.

Expected behaviour: log the error and preserve the current output
collection unchanged.

### Example I: Empty result

No franchise currently qualifies.

Expected behaviour: empty the output collection but do not delete it or
its homepage configuration.

### Example J: Log retention

Rotated log files older than 30 days are removed automatically. Current
and more recent logs remain.

## 9. Testing strategy

Build and test in stages.

1.  **Plex read-only connectivity**
    - Connect to the configured server.
    - Locate the configured Movies library.
    - List collections and their members.
    - Inspect collection-level labels.
    - Retrieve watched status for the configured account.
    - Do not write to Plex.
2.  **Pure recommendation logic**
    - Test eligibility, first-unwatched selection, ordering, custom
      order, exclusions, empty collections, and fully watched
      collections using mocked data.
    - Keep business logic independent of PlexAPI so it can be tested
      without a server.
3.  **Webhook receiver**
    - Capture representative real Plex webhook payloads.
    - Test event parsing, account identification, invalid payloads,
      unknown events, and authentication.
    - Test debounce and concurrent event handling.
4.  **Dry-run synchronisation**
    - Calculate and report additions/removals without changing Plex.
    - Compare results with manually verified examples.
5.  **Controlled write tests**
    - Create/update the output collection in a test library or with a
      small, reversible set of films.
    - Verify that other collections are unaffected.
    - Verify homepage visibility behaviour.
6.  **Docker deployment**
    - Build and run the container.
    - Verify startup refresh, health check, persistent logs, webhook
      reachability, restart behaviour, and 30-day log retention.
7.  **Live use**
    - Start with dry-run enabled.
    - Review logs and proposed membership.
    - Enable writes only after the user approves the results.

## 10. Development phases

### Phase 1 --- Verify Plex behaviour and read-only prototype

Confirm PlexAPI access to the library, collections, collection labels,
account-specific watched status, and webhook payload format. Document
any API limitations before committing to implementation details.

### Phase 2 --- Recommendation engine

Implement and unit-test collection eligibility, exclusions, ordering,
and first-unwatched selection.

### Phase 3 --- Webhook service

Implement FastAPI endpoints, webhook validation, event filtering,
debounce, queueing, concurrency protection, startup refresh, manual
refresh, and health check.

### Phase 4 --- Safe collection synchronisation

Implement dry-run output first, then create or update each account's
output collection with conservative failure handling.

### Phase 5 --- Docker packaging and documentation

Create the slim Docker image, Compose file, environment example,
persistent logs, daily rotation, and 30-day retention.

### Phase 6 --- Acceptance testing

Test against the user's Plex server with dry-run enabled, then perform
controlled writes and verify the Plex homepage row.

## 11. Explicit non-goals for the first version

Do not implement these unless requested later:

- Merged multi-user recommendations.
- A web-based administration UI.
- Redis or an external message broker.
- Separate homepage rows per franchise.
- Automatic creation or restructuring of source franchise collections.
- Automatic discovery of franchise relationships outside the user's
  existing Plex collections.
- Kometa integration as a runtime dependency.

## 12. Instructions for Codex

Before writing the full application:

1.  Inspect current Plex and PlexAPI documentation for all required
    read/write operations and webhook behaviour.
2.  Identify uncertainties, especially collection-level labels,
    account-specific watched status, webhook payload parsing, and
    homepage visibility.
3.  Produce a concise implementation plan and call out any unsupported
    assumptions.
4.  Implement the read-only prototype first.
5.  Add unit tests for the recommendation engine before enabling Plex
    writes.
6.  Keep the code modular but avoid overengineering.
7.  Do not silently invent API methods or assume a Plex endpoint exists.
8.  Do not make destructive changes to the user's Plex library or
    collections.
9.  Keep secrets out of source control and logs.
10. Update this document and the README if implementation decisions
    differ from the proposed design.

**Primary product outcome:** automatically maintained Plex collections
showing each user's next unwatched film from every franchise they have
started, excluding collections labelled `ignoreFranchises`.

## 13. Initial implementation decisions

- The server owner token connects to Plex. The app switches to each
  configured account for viewing state. Confirm that state against the
  live server before setting the account's `dry_run: false`.
- `minimum_collection_size` is treated as an explicit eligibility
  threshold; collections below it are skipped. Set it to `1` to include
  singleton collections.
- Webhook and manual refresh authentication share the configured
  `WEBHOOK_SECRET`: Plex webhooks use a secret URL path, while manual
  refresh uses `X-Refresh-Token` or a Bearer token. Webhook event logs
  omit the request path so the URL secret is not recorded.
- Home visibility can be enabled per account with `publish_home`; it uses
  PlexAPI's `collection.visibility().promoteHome()` and is off by default.
- Webhook refreshes are limited to `media.scrobble` events whose payload
  media type is `movie`. When `plex.library_id` is configured, events from
  other library sections are ignored too.
- Plex writes are disabled by default. `max_collection_items` caps output
  membership, prioritizing most recently watched franchises; membership
  diffs only affect the named output collection.
- Shared collection structure is cached until its configurable expiry.
  SQLite stores viewing state per account. Startup and scheduled
  reconciliation refresh all accounts, and manual refresh forces a
  fresh collection scan.
