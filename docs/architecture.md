# KeanOmniscient architecture

[Home](../README.md)

KeanOmniscient watches the public KeanWISE section listing without signing in.
The desktop client is a single PyQt6 window backed by a Qt worker thread that
owns the asyncio loop, the HTTP session and every SQLite connection.

## Modules

| File | Responsibility |
| --- | --- |
| `desktop.py` | Windowed entry point, dark theme, application icon and database path resolution. |
| `keanomniscient/desktop/window.py` | Single-window presentation: table, controls, log, language switch, status timer and dialogs. |
| `keanomniscient/desktop/dialogs.py` | Course picker (term list, search, selection across searches and terms) and paged section history. |
| `keanomniscient/desktop/worker.py` | `ObserverThread`: one QThread running an asyncio command loop; bridges signals to the window. |
| `keanomniscient/desktop/ui.py` | Shared labels, colours, table helpers and bilingual `Text` translator. |
| `keanomniscient/desktop/log.py` | Append-only observation log with net-change formatting, copy, clear and auto-scroll. |
| `keanomniscient/collector_ui.py` | `Monitor`: serial request gate, lookup operations, batch polling loop, persisted cooldown handling. |
| `catalog.py` | Public catalog HTTP client: guest verification token, pagination, section search, targeted `sectionIds` batches, response normalization. |
| `store.py` | SQLite schema and write path: observations, change events, scans, annotations, watchlist. |
| `keanomniscient/queries.py` | Local read models used by the desktop app, CLI and web view. |
| `omniscient.py` | CLI commands (`collect`, `pulse`, `watch`, `observe`, `doctor`, `catalog`, `serve`) and collector lock. |

## Thread model

1. The GUI thread owns only widgets and presentation state. It never performs
   network or database work.
2. `ObserverThread` starts one `QThread`. Its `run()` method calls
   `asyncio.run(self._serve())`. Commands from the GUI arrive through a
   `SimpleQueue` (`open`, `lookup`, `cancel`, `save`, `interval`, `history`,
   `start`, `stop`, `close`). Results come back to the GUI thread as Qt signals.
3. A search or poll request is executed with `asyncio.to_thread` inside
   `Monitor.call`. The asyncio gate (`Monitor.gate`) keeps requests serial on one
   shared `requests.Session`. A cancelled request is allowed to finish before the
   gate, session or collector lock is released.
4. `Monitor.run` holds the database `.lock` file for the whole monitoring
   session, including waits and cooldowns. Searches while monitoring reuse the
   active lock; searches while idle take it briefly.
5. Stopping or closing signals `Event`s and wakes the monitor. The worker waits
   for in-flight requests, stops the asyncio task, closes the session and only
   then lets the window close.

## Monitoring workflow

1. `CoursePicker.load_terms()` asks `Monitor.terms()` for the public term list
   through `MonitorCatalog.terms()`.
2. `CoursePicker.submit()` normalizes the query with `course_keyword()` and
   sends a lookup. `MonitorCatalog.search()` applies term + subject or keyword
   filters, validates every returned row and filters with `course_matches()`.
3. Saving calls `Store.save_selection(rows, term)` in one transaction, storing
   the section ID, section name, term and title in `watchlist`.
4. `Monitor.loop()` reads the selection, splits it into batches of at most
   `PAGE_SIZE` (30) sections, and calls `Monitor.poll()` for each batch.
   `MonitorCatalog.section_batch()` sends one `sectionIds` request and validates
   that the response contains exactly the requested sections and terms.
5. `Monitor.poll()` opens a `watch` scan, writes normalized rows through
   `Store.record_page()`, and finishes with `Store.finish()`. `record_page()`
   compares each row with the newest stored observation for the same section
   and inserts an event with changed fields, direction tags and an enrollment
   delta. `finish()` records completed coverage; an omitted section is flagged
   stale in the UI, not treated as absent.
6. The worker emits `Batch` with the current rows, this batch's observations,
   this batch's events, unavailable sections, check time and next deadline. The
   window redraws the table and appends log lines via `ObservationLog.result()`.
7. Failed requests persist `retry_at` in `scans`. `Monitor.cooldown()` reads the
   newest deadline across all scans and pauses the loop; HTTP 403 (`halt=True`)
   stops monitoring and is shown in the log.

## Data model

SQLite tables are created and migrated by `Store.__init__`:

| Table | Key fields |
| --- | --- |
| `scans` | `id`, `scope` (JSON), `kind` (`sweep`/`pulse`/`watch`/`lookup`), `status`, `started_at`, `finished_at`, `requests`, `events`, `error`, `retry_at`, `heartbeat_at`. |
| `observations` | One row per `(scan_id, section_id)`: `term`, `course`, `name`, `title`, `location`, `status`, `seat_counts` (`reported`/`unlimited`/`unavailable`), `enrolled`, `available`, `capacity`, `waitlisted`, `observed_at`. |
| `events` | `scan_id`, `section_id`, `term`, `name`, `observed_at`, `previous_at`, `tags` (JSON), `changes` (JSON field → `[old, new]`), `delta`. |
| `pulses` | Scope-level aggregate readings from the CLI `pulse` channel. |
| `anomalies` | Suspicious numeric fields kept as `null` and recorded with a reason. |
| `watchlist` | Selected sections: `name`, `term`, `added_at`, `target_id`, `term_label`, `course_title`. |
| `monitor_settings` | `last_term` and `interval_seconds`. |

## Error handling

- `CatalogError` carries `retry_after` and `halt`. HTTP 403 and malformed
  responses halt; 408/429/5xx and connection failures are transient and schedule
  a cooldown of at least 300 seconds.
- Invalid counters are stored as `null` with an anomaly instead of creating a
  false change.
- `CollectorBusy` is raised when another collector holds the database lock.
- The worker catches exceptions per command and emits `failed(command, error)`.
  The picker shows lookup/save errors inline; the main window writes them to
  the observation log.
- Partial responses keep prior values; only complete, validated batches are
  committed as new observations.
