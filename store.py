"""Persist observations as they arrive and keep one history per section.

The old design treated a whole sweep as the unit of truth.  Here each catalog
page is committed immediately: rows are real observations with their own
response time, and a section event is written the moment its new value differs
from the last value seen for that same section -- regardless of which scope
produced that last value.  Complete sweeps are still recorded for coverage and
for "missing" events, but they are no longer a barrier to visibility.
"""

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
import sqlite3

from catalog import utcnow
from keanomniscient.queries import CatalogQueries, age_seconds, parse_time


SECTION_FIELDS = (
    "section_id", "term", "term_name", "course", "name", "title", "location", "location_name",
    "status", "seat_counts", "enrolled", "available", "capacity", "waitlisted", "observed_at",
)
CHANGE_FIELDS = (
    "enrolled", "available", "capacity", "waitlisted", "status", "seat_counts",
    "name", "course", "title", "location", "location_name", "term", "term_name",
)
EVENT_FIELDS = (
    "scan_id", "section_id", "term", "name", "course", "location", "observed_at",
    "previous_at", "tags", "changes", "delta", "created_at",
)


def change_tags(changes, old, new):
    tags = []
    for field, lower, higher in (("enrolled", "occupied_down", "occupied_up"),
                                 ("capacity", "capacity_down", "capacity_up")):
        if field in changes and old.get(field) is not None and new.get(field) is not None:
            tags.append(higher if new[field] > old[field] else lower)
    if "available" in changes and old.get("available") is not None and new.get("available") is not None:
        if old["available"] > 0 >= new["available"]:
            tags.append("no_seats")
        elif old["available"] <= 0 < new["available"]:
            tags.append("seats_returned")
    if "status" in changes:
        tags.append("status")
    if "waitlisted" in changes:
        tags.append("waitlist")
    if not tags:
        tags.append("updated")
    return tags


def compare(previous, current, finished_at):
    """Legacy sweep comparison, still used by the existing read-only web view."""
    old_rows = {row["section_id"]: row for row in previous}
    new_rows = {row["section_id"]: row for row in current}
    events = []
    for section_id in old_rows.keys() | new_rows.keys():
        old = old_rows.get(section_id)
        new = new_rows.get(section_id)
        if old is None or new is None:
            changes = {}
            tags = ["listed" if old is None else "missing"]
        else:
            changes = {key: [old[key], new[key]] for key in CHANGE_FIELDS if old[key] != new[key]}
            tags = change_tags(changes, old, new) if changes else []
            if not changes:
                continue
        events.append({
            "section": new or old,
            "before_at": old["observed_at"] if old else None,
            "observed_at": new["observed_at"] if new else finished_at,
            "tags": tags,
            "changes": changes,
        })
    return sorted(events, key=lambda event: (event["observed_at"], event["section"]["name"]), reverse=True)


class Store(CatalogQueries):
    def __init__(self, path):
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as conn:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS scans (
                    id INTEGER PRIMARY KEY,
                    scope TEXT NOT NULL,
                    kind TEXT NOT NULL DEFAULT 'sweep',
                    started_at TEXT NOT NULL,
                    finished_at TEXT,
                    status TEXT NOT NULL,
                    pages_done INTEGER NOT NULL DEFAULT 0,
                    pages_total INTEGER,
                    rows_seen INTEGER NOT NULL DEFAULT 0,
                    rows_total INTEGER,
                    requests INTEGER NOT NULL DEFAULT 0,
                    events INTEGER NOT NULL DEFAULT 0,
                    error TEXT,
                    retry_at TEXT,
                    page_timings TEXT,
                    heartbeat_at TEXT
                );
                CREATE INDEX IF NOT EXISTS scans_scope ON scans(scope, status, id);
                CREATE TABLE IF NOT EXISTS observations (
                    scan_id INTEGER NOT NULL REFERENCES scans(id),
                    section_id TEXT NOT NULL,
                    term TEXT NOT NULL,
                    term_name TEXT NOT NULL,
                    course TEXT NOT NULL,
                    name TEXT NOT NULL,
                    title TEXT NOT NULL,
                    location TEXT NOT NULL,
                    location_name TEXT NOT NULL,
                    status TEXT NOT NULL,
                    seat_counts TEXT NOT NULL,
                    enrolled INTEGER,
                    available INTEGER,
                    capacity INTEGER,
                    waitlisted INTEGER,
                    observed_at TEXT NOT NULL,
                    PRIMARY KEY (scan_id, section_id)
                ) WITHOUT ROWID;
                CREATE INDEX IF NOT EXISTS observations_section_time ON observations(section_id, observed_at);
                CREATE INDEX IF NOT EXISTS observations_recent ON observations(observed_at,section_id);
                CREATE INDEX IF NOT EXISTS observations_watch ON observations(name,term);
                CREATE INDEX IF NOT EXISTS observations_course ON observations(course COLLATE NOCASE);
                CREATE INDEX IF NOT EXISTS observations_term ON observations(term, section_id);
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY,
                    scan_id INTEGER NOT NULL REFERENCES scans(id),
                    section_id TEXT NOT NULL,
                    term TEXT NOT NULL,
                    name TEXT NOT NULL,
                    course TEXT NOT NULL,
                    location TEXT NOT NULL,
                    observed_at TEXT NOT NULL,
                    previous_at TEXT,
                    tags TEXT NOT NULL,
                    changes TEXT NOT NULL,
                    delta INTEGER,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS events_time ON events(observed_at DESC, id DESC);
                CREATE INDEX IF NOT EXISTS events_missing ON events(section_id,scan_id) WHERE tags='["missing"]';
                CREATE INDEX IF NOT EXISTS events_section ON events(section_id, observed_at DESC);
                CREATE TABLE IF NOT EXISTS pulses (
                    id INTEGER PRIMARY KEY,
                    scan_id INTEGER NOT NULL REFERENCES scans(id),
                    scope TEXT NOT NULL,
                    observed_at TEXT NOT NULL,
                    total_items INTEGER,
                    open_sections INTEGER,
                    open_and_waitlisted INTEGER,
                    facets TEXT NOT NULL,
                    rtt_ms INTEGER
                );
                CREATE INDEX IF NOT EXISTS pulses_time ON pulses(observed_at DESC);
                CREATE TABLE IF NOT EXISTS anomalies (
                    id INTEGER PRIMARY KEY,
                    scan_id INTEGER NOT NULL REFERENCES scans(id),
                    section_id TEXT NOT NULL,
                    field TEXT NOT NULL,
                    value TEXT,
                    reason TEXT NOT NULL,
                    observed_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS anomalies_scan ON anomalies(scan_id);
                CREATE TABLE IF NOT EXISTS watchlist (
                    name TEXT NOT NULL,
                    term TEXT NOT NULL,
                    note TEXT NOT NULL DEFAULT '',
                    added_at TEXT NOT NULL,
                    PRIMARY KEY (name, term)
                );
                CREATE TABLE IF NOT EXISTS monitor_settings (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    last_term TEXT NOT NULL DEFAULT '',
                    interval_seconds INTEGER NOT NULL DEFAULT 5
                );
            """)
            watch_columns = {row["name"] for row in conn.execute("PRAGMA table_info(watchlist)")}
            for column in ("target_id", "term_label", "course_title"):
                if column not in watch_columns:
                    conn.execute(f"ALTER TABLE watchlist ADD COLUMN {column} TEXT")
            columns = {row["name"] for row in conn.execute("PRAGMA table_info(scans)")}
            for name, ddl in (("kind", "TEXT NOT NULL DEFAULT 'sweep'"),
                              ("events", "INTEGER NOT NULL DEFAULT 0"),
                              ("heartbeat_at", "TEXT")):
                if name not in columns:
                    conn.execute(f"ALTER TABLE scans ADD COLUMN {name} {ddl}")
            conn.execute("UPDATE scans SET kind = 'sweep' WHERE kind IS NULL OR kind = ''")

    @contextmanager
    def connection(self):
        conn = sqlite3.connect(self.path, timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    @staticmethod
    def scope_key(scope):
        return json.dumps(scope, sort_keys=True, separators=(",", ":"))

    @staticmethod
    def event_dict(row):
        result = dict(row)
        result["tags"] = json.loads(result["tags"])
        result["changes"] = json.loads(result["changes"])
        if "missing" in result["tags"]:
            result["observed_at"] = result["created_at"]
        return result

    # -- lifecycle ---------------------------------------------------------

    def abandon_incomplete(self, stale_seconds=None):
        now = utcnow()
        with self.connection() as conn:
            if stale_seconds is None:
                conn.execute("""UPDATE scans SET status = 'error', finished_at = ?, error = 'Collector interrupted'
                                WHERE status = 'running'""", (now,))
            else:
                cutoff = (datetime.now(timezone.utc) - timedelta(seconds=stale_seconds)).isoformat(timespec="milliseconds")
                conn.execute("""UPDATE scans SET status = 'error', finished_at = ?, error = 'Collector stalled'
                                WHERE status = 'running' AND (heartbeat_at IS NULL OR heartbeat_at < ?)""",
                             (now, cutoff))

    def retry_at(self, scope_key=None):
        with self.connection() as conn:
            if scope_key is None:
                return conn.execute("SELECT MAX(retry_at) FROM scans").fetchone()[0]
            return conn.execute("SELECT MAX(retry_at) FROM scans WHERE scope = ?", (scope_key,)).fetchone()[0]

    def start(self, scope, kind="sweep"):
        key = self.scope_key(scope)
        with self.connection() as conn:
            result = conn.execute("""INSERT INTO scans(scope, kind, started_at, status, heartbeat_at)
                                     VALUES (?, ?, ?, 'running', ?)""", (key, kind, utcnow(), utcnow()))
            return result.lastrowid

    def baseline_ids(self, scope, before):
        key = self.scope_key(scope)
        with self.connection() as conn:
            previous = conn.execute("""SELECT id FROM scans WHERE scope = ? AND kind = 'sweep'
                                       AND status = 'ok' AND id < ? ORDER BY id DESC LIMIT 1""",
                                    (key, before)).fetchone()
            if previous is None:
                return None
            return {row[0] for row in conn.execute("SELECT section_id FROM observations WHERE scan_id = ?",
                                                   (previous["id"],))}

    def heartbeat(self, scan, pages_done=None, pages_total=None, rows_total=None):
        with self.connection() as conn:
            conn.execute("""UPDATE scans SET heartbeat_at = ?, pages_done = COALESCE(?, pages_done),
                            pages_total = COALESCE(?, pages_total), rows_total = COALESCE(?, rows_total)
                            WHERE id = ? AND status = 'running'""",
                         (utcnow(), pages_done, pages_total, rows_total, scan))

    def _insert_event(self, conn, scan, section, previous_at, tags, changes, delta, created_at):
        conn.execute(f"INSERT INTO events({', '.join(EVENT_FIELDS)}) VALUES ({', '.join('?' for _ in EVENT_FIELDS)})", (
            scan, section.get("section_id", ""), section.get("term", ""), section.get("name", "SCOPE PULSE"),
            section.get("course", ""), section.get("location", ""), section.get("observed_at") or created_at,
            previous_at, json.dumps(tags, ensure_ascii=False), json.dumps(changes, ensure_ascii=False),
            delta, created_at,
        ))

    def record_page(self, scan, page, baseline_ids, seen_ids, requests):
        created_at = utcnow()
        with self.connection() as conn:
            for anomaly in page.anomalies:
                conn.execute("""INSERT INTO anomalies(scan_id, section_id, field, value, reason, observed_at)
                                VALUES (?, ?, ?, ?, ?, ?)""",
                             (scan, anomaly.section_id, anomaly.field, anomaly.value, anomaly.reason,
                              page.timing["observed_at"]))
            last = {}
            # A small batch may have weeks of 5-second history. Seek to each
            # section's newest observation instead of ranking its entire series.
            for row in page.rows:
                previous = conn.execute("""SELECT * FROM observations WHERE section_id=?
                                        ORDER BY observed_at DESC, scan_id DESC LIMIT 1""",
                                        (row["section_id"],)).fetchone()
                if previous:
                    last[row["section_id"]] = dict(previous)
            new_events = 0
            insert = f"INSERT INTO observations({', '.join(SECTION_FIELDS + ('scan_id',))}) VALUES ({', '.join('?' for _ in SECTION_FIELDS + ('scan_id',))})"
            for row in page.rows:
                conn.execute(insert, (*(row[key] for key in SECTION_FIELDS), scan))
                old = last.get(row["section_id"])
                changes = {}
                tags = []
                delta = None
                if old:
                    changes = {key: [old[key], row[key]] for key in CHANGE_FIELDS if old[key] != row[key]}
                    if changes:
                        tags = change_tags(changes, old, row)
                        if old["enrolled"] is not None and row["enrolled"] is not None:
                            delta = row["enrolled"] - old["enrolled"]
                if baseline_ids is not None and row["section_id"] not in baseline_ids and "listed" not in tags:
                    tags.append("listed")
                if tags:
                    self._insert_event(conn, scan, row, old["observed_at"] if old else None,
                                       tags, changes, delta, created_at)
                    new_events += 1
                seen_ids.add(row["section_id"])
            conn.execute("""UPDATE scans SET pages_done = ?, pages_total = ?, rows_seen = rows_seen + ?,
                            rows_total = ?, requests = ?, events = events + ?, heartbeat_at = ?
                            WHERE id = ? AND status = 'running'""",
                         (page.number, page.meta["total_pages"], len(page.rows), page.meta["total_items"],
                          requests, new_events, utcnow(), scan))
        return new_events

    def finish(self, scan, pages, requests, baseline_ids, seen_ids, rows_total=None):
        missing = 0
        finished_at = utcnow()
        with self.connection() as conn:
            if baseline_ids:
                absent = baseline_ids - seen_ids
                if absent:
                    placeholders = ",".join("?" for _ in absent)
                    latest = {}
                    for row in conn.execute(f"""SELECT * FROM (SELECT o.*, ROW_NUMBER() OVER (
                                                  PARTITION BY section_id ORDER BY observed_at DESC, scan_id DESC) rn
                                                  FROM observations o WHERE section_id IN ({placeholders}))
                                                WHERE rn = 1""", list(absent)):
                        latest[row["section_id"]] = dict(row)
                    for section_id, row in latest.items():
                        self._insert_event(conn, scan, dict(row, observed_at=finished_at),
                                           row["observed_at"], ["missing"], {}, None, finished_at)
                        missing += 1
            conn.execute("""UPDATE scans SET status = 'ok', finished_at = ?, page_timings = ?, requests = ?,
                            events = events + ?, heartbeat_at = ?, rows_total = COALESCE(?, rows_total)
                            WHERE id = ? AND status = 'running'""",
                         (finished_at, json.dumps(pages, ensure_ascii=False), requests, missing, finished_at,
                          rows_total, scan))
        return missing

    def fail(self, scan, message, requests, retry_at=None):
        with self.connection() as conn:
            conn.execute("""UPDATE scans SET status = 'error', finished_at = ?, error = ?, requests = ?,
                            retry_at = ?, heartbeat_at = ? WHERE id = ? AND status = 'running'""",
                         (utcnow(), message, requests, retry_at, utcnow(), scan))

    def cancel(self, scan, requests):
        now = utcnow()
        with self.connection() as conn:
            conn.execute("""UPDATE scans SET status = 'cancelled', finished_at = ?, requests = ?,
                            heartbeat_at = ? WHERE id = ? AND status = 'running'""",
                         (now, requests, now, scan))

    def record_pulse(self, scan, scope, page, requests):
        """Store one aggregate pulse reading and emit an event for every changed counter.

        All three counters are comparable, including open+waitlist (previously a
        silent change), and the event count written to the scan is the number of
        events actually inserted rather than "a previous pulse existed".
        """
        observed_at = page.timing["observed_at"]
        meta = page.meta
        key = self.scope_key(scope)
        with self.connection() as conn:
            previous = conn.execute("SELECT * FROM pulses WHERE scope = ? ORDER BY observed_at DESC LIMIT 1",
                                    (key,)).fetchone()
            conn.execute("""INSERT INTO pulses(scan_id, scope, observed_at, total_items, open_sections,
                            open_and_waitlisted, facets, rtt_ms) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                         (scan, key, observed_at, meta["total_items"],
                          meta["open_sections"], meta["open_and_waitlisted"],
                          json.dumps(meta["facets"], ensure_ascii=False), page.timing["rtt_ms"]))
            created_at = utcnow()
            new_events = 0
            if previous:
                changes = {field: [previous[field], meta[field]]
                           for field in ("total_items", "open_sections", "open_and_waitlisted")
                           if previous[field] != meta[field]}
                if changes:
                    tags = []
                    for field, stem in (("total_items", "pulse_listing"),
                                        ("open_sections", "pulse_open"),
                                        ("open_and_waitlisted", "pulse_wait")):
                        if field not in changes:
                            continue
                        before, after = changes[field]
                        if before is None or after is None or before == after:
                            tags.append(stem)
                        else:
                            tags.append(stem + ("_up" if after > before else "_down"))
                    section = {"section_id": "", "term": "", "name": "SCOPE PULSE", "course": "",
                               "location": "", "observed_at": observed_at}
                    self._insert_event(conn, scan, section, previous["observed_at"], tags, changes, None, created_at)
                    new_events = 1
            conn.execute("""UPDATE scans SET status = 'ok', finished_at = ?, requests = ?, heartbeat_at = ?,
                            rows_seen = ?, rows_total = ?, events = events + ? WHERE id = ? AND status = 'running'""",
                         (observed_at, requests, observed_at, len(page.rows), meta["total_items"], new_events, scan))
        return new_events

    def watch_add(self, name, term):
        with self.connection() as conn:
            conn.execute("INSERT OR IGNORE INTO watchlist(name, term, note, added_at) VALUES (?, ?, '', ?)",
                         (name, term, utcnow()))

    def monitor_settings(self):
        with self.connection() as conn:
            row = conn.execute("SELECT last_term, interval_seconds FROM monitor_settings").fetchone()
            return tuple(row) if row else ("", 5)

    def save_interval(self, seconds):
        with self.connection() as conn:
            conn.execute("""INSERT INTO monitor_settings(id, interval_seconds) VALUES (1, ?)
                         ON CONFLICT(id) DO UPDATE SET interval_seconds=excluded.interval_seconds""",
                         (seconds,))

    def save_selection(self, rows, term):
        """Commit the dialog as a unit. Keep notes and dates on existing CLI watches."""
        selected = {(r["name"], r["term"]): r for r in rows}
        with self.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            old = {tuple(r) for r in conn.execute("SELECT name, term FROM watchlist")}
            conn.executemany("DELETE FROM watchlist WHERE name=? AND term=?", old - selected.keys())
            conn.executemany("""INSERT INTO watchlist(name,term,added_at,target_id,term_label,course_title)
                             VALUES (?,?,?,?,?,?) ON CONFLICT(name,term) DO UPDATE SET
                             target_id=excluded.target_id, term_label=excluded.term_label,
                             course_title=excluded.course_title""",
                             [(name, code, utcnow(), row.get("section_id"), row.get("term_name"), row.get("title"))
                              for (name, code), row in selected.items()])
            conn.execute("""INSERT INTO monitor_settings(id, last_term) VALUES (1, ?)
                         ON CONFLICT(id) DO UPDATE SET last_term=excluded.last_term""", (term,))

    def bind_watch(self, row):
        """Resolve a name-only watch once, never substitute a different section for a pinned ID."""
        with self.connection() as conn:
            conn.execute("""UPDATE watchlist SET target_id=?, term_label=?, course_title=?
                         WHERE name=? AND term=? AND target_id IS NULL""",
                         (row["section_id"], row["term_name"], row["title"], row["name"], row["term"]))

    def watch_remove(self, name, term=None):
        with self.connection() as conn:
            if term:
                conn.execute("DELETE FROM watchlist WHERE name = ? AND term = ?", (name, term))
            else:
                conn.execute("DELETE FROM watchlist WHERE name = ?", (name,))

    def doctor(self, stale_seconds=600, repair=False):
        report = {}
        with self.connection() as conn:
            report["integrity"] = conn.execute("PRAGMA integrity_check").fetchone()[0]
            cutoff = (datetime.now(timezone.utc) - timedelta(seconds=stale_seconds)).isoformat(timespec="milliseconds")
            stale = [row["id"] for row in conn.execute("""SELECT id FROM scans WHERE status = 'running'
                         AND (heartbeat_at IS NULL OR heartbeat_at < ?)""", (cutoff,))]
            report["stale_runs"] = stale
            if repair and stale:
                conn.execute("""UPDATE scans SET status = 'error', finished_at = ?, error = 'Collector stalled'
                                WHERE status = 'running' AND (heartbeat_at IS NULL OR heartbeat_at < ?)""",
                             (utcnow(), cutoff))
            report["cross_term_ids"] = [dict(row) for row in conn.execute("""SELECT section_id,
                         COUNT(DISTINCT term) terms FROM observations GROUP BY section_id HAVING terms > 1 LIMIT 20""")]
            report["reported_null"] = conn.execute("""SELECT COUNT(*) FROM observations WHERE seat_counts = 'reported'
                         AND (enrolled IS NULL OR available IS NULL OR capacity IS NULL)""").fetchone()[0]
            report["anomalies"] = conn.execute("SELECT COUNT(*) FROM anomalies").fetchone()[0]
            report["orphan_events"] = conn.execute("""SELECT COUNT(*) FROM events e WHERE e.section_id <> ''
                         AND NOT EXISTS (SELECT 1 FROM observations o WHERE o.section_id = e.section_id)""").fetchone()[0]
            report["counts"] = {table: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                                for table in ("scans", "observations", "events", "pulses", "anomalies", "watchlist")}
        return report

    # -- legacy web view ---------------------------------------------------

    def frame(self, scan_id):
        with self.connection() as conn:
            scan = conn.execute("SELECT * FROM scans WHERE id = ? AND status = 'ok' AND kind = 'sweep'",
                                (scan_id,)).fetchone()
            if scan is None:
                return None
            previous = conn.execute("""SELECT id, started_at, finished_at FROM scans
                        WHERE scope = ? AND kind = 'sweep' AND status = 'ok' AND id < ? ORDER BY id DESC LIMIT 1""",
                                    (scan["scope"], scan_id)).fetchone()
            rows = self.observations(conn, scan_id)
            events = compare(self.observations(conn, previous["id"]), rows, scan["finished_at"]) if previous else []
        return {"scan": self.scan_dict(scan), "previous": dict(previous) if previous else None,
                "sections": rows, "events": events}

    @staticmethod
    def observations(conn, scan_id):
        return [dict(row) for row in conn.execute("SELECT * FROM observations WHERE scan_id = ?", (scan_id,))]

    def history(self, scan_id, section_id):
        with self.connection() as conn:
            rows = conn.execute("""SELECT s.id AS scan_id, s.finished_at, o.section_id, o.observed_at,
                       o.enrolled, o.available, o.capacity, o.waitlisted, o.status, o.seat_counts
                FROM scans s LEFT JOIN observations o ON o.scan_id = s.id AND o.section_id = ?
                WHERE s.scope = (SELECT scope FROM scans WHERE id = ? AND status = 'ok')
                  AND s.kind = 'sweep' AND s.status = 'ok' AND s.id <= ?
                ORDER BY s.id""", (section_id, scan_id, scan_id))
            return [dict(row) for row in rows]
