"""Persist complete catalog sweeps and compare like-for-like observations."""

from contextlib import contextmanager
import json
import sqlite3

from catalog import utcnow


SECTION_FIELDS = (
    "section_id", "term", "term_name", "course", "name", "title", "location", "location_name",
    "status", "seat_counts", "enrolled", "available", "capacity", "waitlisted", "observed_at",
)
CHANGE_FIELDS = (
    "enrolled", "available", "capacity", "waitlisted", "status", "seat_counts",
    "name", "course", "title", "location", "location_name", "term", "term_name",
)


def compare(previous, current, finished_at):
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
            if not changes:
                continue
            tags = []
            for field, lower, higher in (
                ("enrolled", "occupied_down", "occupied_up"),
                ("capacity", "capacity_down", "capacity_up"),
            ):
                if field in changes and old[field] is not None and new[field] is not None:
                    tags.append(higher if new[field] > old[field] else lower)
            if "available" in changes and old["available"] is not None and new["available"] is not None:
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
        events.append({
            "section": new or old,
            "before_at": old["observed_at"] if old else None,
            "observed_at": new["observed_at"] if new else finished_at,
            "tags": tags,
            "changes": changes,
        })
    return sorted(events, key=lambda event: (event["observed_at"], event["section"]["name"]), reverse=True)


class Store:
    def __init__(self, path):
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as conn:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS scans (
                    id INTEGER PRIMARY KEY,
                    scope TEXT NOT NULL,
                    started_at TEXT NOT NULL,
                    finished_at TEXT,
                    status TEXT NOT NULL,
                    pages_done INTEGER NOT NULL DEFAULT 0,
                    pages_total INTEGER,
                    rows_seen INTEGER NOT NULL DEFAULT 0,
                    rows_total INTEGER,
                    requests INTEGER NOT NULL DEFAULT 0,
                    error TEXT,
                    retry_at TEXT,
                    page_timings TEXT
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
            """)

    @contextmanager
    def connection(self):
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def abandon_incomplete(self):
        with self.connection() as conn:
            conn.execute("""
                UPDATE scans SET status = 'error', finished_at = ?, error = 'Collector interrupted'
                WHERE status = 'running'
            """, (utcnow(),))

    def retry_at(self):
        with self.connection() as conn:
            return conn.execute("SELECT MAX(retry_at) FROM scans").fetchone()[0]

    def start(self, scope):
        key = json.dumps(scope, sort_keys=True, separators=(",", ":"))
        with self.connection() as conn:
            result = conn.execute("""
                INSERT INTO scans(scope, started_at, status) VALUES (?, ?, 'running')
            """, (key, utcnow()))
            return result.lastrowid

    def progress(self, scan, pages_done, pages_total, rows_seen, rows_total, requests):
        with self.connection() as conn:
            conn.execute("""
                UPDATE scans SET pages_done = ?, pages_total = ?, rows_seen = ?, rows_total = ?, requests = ?
                WHERE id = ?
            """, (pages_done, pages_total, rows_seen, rows_total, requests, scan))

    def finish(self, scan, rows, pages, requests):
        columns = ", ".join(SECTION_FIELDS)
        placeholders = ", ".join("?" for _ in range(len(SECTION_FIELDS) + 1))
        with self.connection() as conn:
            conn.executemany(
                f"INSERT INTO observations(scan_id, {columns}) VALUES ({placeholders})",
                ((scan, *(row[key] for key in SECTION_FIELDS)) for row in rows),
            )
            conn.execute("""
                UPDATE scans SET status = 'ok', finished_at = ?, page_timings = ?, requests = ?
                WHERE id = ? AND status = 'running'
            """, (utcnow(), json.dumps(pages), requests, scan))

    def fail(self, scan, message, requests, retry_at=None):
        with self.connection() as conn:
            conn.execute("""
                UPDATE scans SET status = 'error', finished_at = ?, error = ?, requests = ?, retry_at = ?
                WHERE id = ? AND status = 'running'
            """, (utcnow(), message, requests, retry_at, scan))

    @staticmethod
    def scan_dict(scan):
        result = dict(scan)
        result["scope"] = json.loads(scan["scope"])
        if "page_timings" in result:
            result["page_timings"] = json.loads(scan["page_timings"] or "[]")
        return result

    def scans(self):
        with self.connection() as conn:
            results = conn.execute("""
                SELECT id, scope, status, started_at, finished_at, pages_done, pages_total,
                       rows_seen, rows_total, requests, error, retry_at
                FROM scans ORDER BY id
            """)
            return [self.scan_dict(row) for row in results]

    def frame(self, scan_id):
        with self.connection() as conn:
            scan = conn.execute("SELECT * FROM scans WHERE id = ? AND status = 'ok'", (scan_id,)).fetchone()
            if scan is None:
                return None
            previous = conn.execute("""
                SELECT id, started_at, finished_at FROM scans
                WHERE scope = ? AND status = 'ok' AND id < ? ORDER BY id DESC LIMIT 1
            """, (scan["scope"], scan_id)).fetchone()
            rows = self.observations(conn, scan_id)
            events = compare(self.observations(conn, previous["id"]), rows, scan["finished_at"]) if previous else []
        return {
            "scan": self.scan_dict(scan),
            "previous": dict(previous) if previous else None,
            "sections": rows,
            "events": events,
        }

    @staticmethod
    def observations(conn, scan_id):
        rows = conn.execute("SELECT * FROM observations WHERE scan_id = ?", (scan_id,))
        return [dict(row) for row in rows]

    def history(self, scan_id, section_id):
        with self.connection() as conn:
            rows = conn.execute("""
                SELECT s.id AS scan_id, s.finished_at, o.section_id, o.observed_at,
                       o.enrolled, o.available, o.capacity, o.waitlisted, o.status, o.seat_counts
                FROM scans s LEFT JOIN observations o ON o.scan_id = s.id AND o.section_id = ?
                WHERE s.scope = (SELECT scope FROM scans WHERE id = ? AND status = 'ok')
                  AND s.status = 'ok' AND s.id <= ?
                ORDER BY s.id
            """, (section_id, scan_id, scan_id))
            return [dict(row) for row in rows]
