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


def parse_time(value):
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def age_seconds(value, now=None):
    moment = parse_time(value)
    if moment is None:
        return None
    return max(0, int(((now or datetime.now(timezone.utc)) - moment).total_seconds()))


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
            """)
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
            ids = [row["section_id"] for row in page.rows]
            last = {}
            if ids:
                placeholders = ",".join("?" for _ in ids)
                for row in conn.execute(f"""SELECT * FROM (SELECT o.*, ROW_NUMBER() OVER (
                                              PARTITION BY section_id ORDER BY observed_at DESC, scan_id DESC) rn
                                              FROM observations o WHERE section_id IN ({placeholders}))
                                            WHERE rn = 1""", ids):
                    last[row["section_id"]] = dict(row)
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
                        self._insert_event(conn, scan, row, row["observed_at"], ["missing"], {}, None, finished_at)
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

    def record_pulse(self, scan, scope, page, requests):
        """Store one aggregate sample and emit an event for every changed counter.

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

    # -- read models -------------------------------------------------------

    def scans(self, limit=None):
        with self.connection() as conn:
            sql = """SELECT id, scope, kind, status, started_at, finished_at, pages_done, pages_total,
                            rows_seen, rows_total, requests, events, error, retry_at, heartbeat_at
                     FROM scans ORDER BY id DESC"""
            if limit:
                sql += " LIMIT ?"
                rows = conn.execute(sql, (limit,))
            else:
                rows = conn.execute(sql)
            return [self.scan_dict(row) for row in rows]

    @staticmethod
    def scan_dict(scan):
        result = dict(scan)
        result["scope"] = json.loads(scan["scope"])
        return result

    def events(self, limit=200, since=None, section=None, tags=None):
        sql = "SELECT * FROM events WHERE 1=1"
        params = []
        if since:
            sql += " AND observed_at > ?"
            params.append(since)
        if section:
            sql += " AND section_id = ?"
            params.append(section)
        if tags:
            wanted = set(tags)
            rows = [self.event_dict(row) for row in conn_rows(self, sql + " ORDER BY observed_at DESC, id DESC", params)]
            return [row for row in rows if wanted.intersection(row["tags"])][:limit]
        sql += " ORDER BY observed_at DESC, id DESC LIMIT ?"
        params.append(limit)
        with self.connection() as conn:
            return [self.event_dict(row) for row in conn.execute(sql, params)]

    def latest(self, limit=500, offset=0, search="", term="", location="", seat="", sort="seen"):
        clauses = []
        params = []
        if term:
            clauses.append("term = ?")
            params.append(term)
        if location:
            clauses.append("location = ?")
            params.append(location)
        if seat == "open":
            clauses.append("available > 0")
        elif seat == "full":
            clauses.append("available <= 0")
        elif seat == "unknown":
            clauses.append("available IS NULL")
        if search:
            words = search.upper().split()
            for word in words:
                clauses.append("(UPPER(name) LIKE ? OR UPPER(title) LIKE ? OR UPPER(section_id) LIKE ? OR UPPER(course) LIKE ?)")
                params.extend([f"%{word}%"] * 4)
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        order = {
            "seen": "observed_at DESC",
            "name": "name ASC",
            "occupancy": "enrolled DESC",
            "available": "available ASC",
        }.get(sort, "observed_at DESC")
        # Rank first, filter second.  Filtering history before picking the latest
        # row made a section that is now full appear as its last open observation.
        ranked = """SELECT * FROM (SELECT o.*, ROW_NUMBER() OVER (
                       PARTITION BY section_id ORDER BY observed_at DESC, scan_id DESC) rn
                    FROM observations o) WHERE rn = 1"""
        with self.connection() as conn:
            total = conn.execute(f"SELECT COUNT(*) FROM ({ranked}){where}", params).fetchone()[0]
            rows = conn.execute(f"SELECT * FROM ({ranked}){where} ORDER BY {order}, section_id LIMIT ? OFFSET ?",
                                (*params, limit, offset))
            return total, [dict(row) for row in rows]

    def section_history(self, section_id, limit=200):
        with self.connection() as conn:
            rows = conn.execute("""SELECT o.*, s.scope, s.kind, s.status AS scan_status
                                   FROM observations o JOIN scans s ON s.id = o.scan_id
                                   WHERE o.section_id = ? ORDER BY o.observed_at DESC, o.scan_id DESC LIMIT ?""",
                                (section_id, limit))
            return [dict(row) for row in rows]

    def find_sections(self, name, limit=30):
        with self.connection() as conn:
            rows = conn.execute("""SELECT section_id, name, title, term, location FROM (
                                      SELECT o.*, ROW_NUMBER() OVER (PARTITION BY section_id
                                             ORDER BY observed_at DESC) rn FROM observations o)
                                   WHERE rn = 1 AND (UPPER(name) LIKE ? OR UPPER(section_id) LIKE ?)
                                   ORDER BY name LIMIT ?""", (f"%{name.upper()}%", f"%{name.upper()}%", limit))
            return [dict(row) for row in rows]

    def delta_for(self, section_id, limit=12):
        with self.connection() as conn:
            rows = conn.execute("""SELECT tags, changes, delta, observed_at, previous_at, created_at FROM events
                                   WHERE section_id = ? ORDER BY observed_at DESC, id DESC LIMIT ?""",
                                (section_id, limit))
            return [self.event_dict(row) for row in rows]

    def state(self, fresh_seconds=1800):
        """Report discovery, visibility, freshness and coverage as separate facts.

        The latest row per section is a historical inventory: a class that once
        appeared never leaves it.  Visibility comes from the newest successful
        sweep of each scope; freshness is measured on that visible inventory.
        """
        now = datetime.now(timezone.utc)
        cutoff = (now - timedelta(seconds=fresh_seconds)).isoformat(timespec="milliseconds")
        with self.connection() as conn:
            all_rows = [dict(row) for row in conn.execute("""SELECT * FROM (
                            SELECT o.*, ROW_NUMBER() OVER (PARTITION BY section_id
                                   ORDER BY observed_at DESC, scan_id DESC) rn FROM observations o)
                            WHERE rn = 1""")]
            sweep_rows = [dict(row) for row in conn.execute("""SELECT s.id, s.scope, s.finished_at,
                            s.rows_total, s.pages_done, s.pages_total,
                            (SELECT COUNT(*) FROM observations o WHERE o.scan_id = s.id) AS sections
                         FROM scans s WHERE s.kind = 'sweep' AND s.status = 'ok' AND s.id = (
                            SELECT MAX(id) FROM scans s2 WHERE s2.kind = 'sweep'
                              AND s2.status = 'ok' AND s2.scope = s.scope)
                         ORDER BY s.finished_at DESC""")]
            visible_ids = set()
            for sweep in sweep_rows:
                visible_ids.update(row[0] for row in conn.execute(
                    "SELECT section_id FROM observations WHERE scan_id = ?", (sweep["id"],)))
            recent_ids = {row[0] for row in conn.execute(
                "SELECT DISTINCT section_id FROM observations WHERE observed_at >= ?", (cutoff,))}
            pulses = [dict(row) for row in conn.execute("""SELECT p.*, s.scope AS scope_key FROM pulses p
                        JOIN scans s ON s.id = p.scan_id
                        WHERE p.id IN (SELECT MAX(id) FROM pulses GROUP BY scope) ORDER BY p.observed_at DESC""")]
            running = [self.scan_dict(row) for row in conn.execute(
                "SELECT id, scope, kind, started_at, pages_done, pages_total, rows_seen, requests, heartbeat_at FROM scans WHERE status = 'running' ORDER BY id")]
            last_event = conn.execute("SELECT observed_at FROM events ORDER BY observed_at DESC, id DESC LIMIT 1").fetchone()
            events_hour = conn.execute("SELECT COUNT(*) FROM events WHERE observed_at > ?",
                                       ((now - timedelta(hours=1)).isoformat(timespec="milliseconds"),)).fetchone()[0]
            anomaly_count = conn.execute("SELECT COUNT(*) FROM anomalies").fetchone()[0]
        latest_by_id = {row["section_id"]: row for row in all_rows}
        visible_rows = [latest_by_id[sid] for sid in visible_ids if sid in latest_by_id]

        def tally(rows):
            opened = sum(1 for row in rows if row["available"] is not None and row["available"] > 0)
            full = sum(1 for row in rows if row["available"] is not None and row["available"] <= 0)
            return {"sections": len(rows), "open": opened, "full": full, "unknown": len(rows) - opened - full,
                    "unlimited": sum(1 for row in rows if row["seat_counts"] == "unlimited"),
                    "enrolled": sum(row["enrolled"] or 0 for row in rows),
                    "capacity": sum(row["capacity"] or 0 for row in rows),
                    "waitlisted": sum(row["waitlisted"] or 0 for row in rows)}

        by_term = {}
        by_location = {}
        for row in visible_rows:
            term = by_term.setdefault(row["term"], {"term": row["term"], "sections": 0, "open": 0, "full": 0})
            term["sections"] += 1
            if row["available"] is not None:
                term["open" if row["available"] > 0 else "full"] += 1
            place = by_location.setdefault(row["location"] or "?", {"location": row["location"],
                "name": row["location_name"], "sections": 0, "open": 0, "full": 0})
            place["sections"] += 1
            if row["available"] is not None:
                place["open" if row["available"] > 0 else "full"] += 1
        ages = [value for value in (age_seconds(row["observed_at"], now) for row in visible_rows)
                if value is not None]
        history_ages = [value for value in (age_seconds(row["observed_at"], now) for row in all_rows)
                        if value is not None]
        coverage = [{"scope": json.loads(sweep["scope"]), "scope_key": sweep["scope"],
                     "scan_id": sweep["id"], "finished_at": sweep["finished_at"],
                     "age": age_seconds(sweep["finished_at"], now), "sections": sweep["sections"],
                     "rows_total": sweep["rows_total"], "pages": f"{sweep['pages_done']}/{sweep['pages_total']}"}
                    for sweep in sweep_rows]
        visible = tally(visible_rows)
        return {
            # `sections` and the flat counters keep the legacy read-only view working.
            "sections": visible["sections"], "open": visible["open"], "full": visible["full"],
            "unknown": visible["unknown"], "enrolled": visible["enrolled"],
            "capacity": visible["capacity"], "waitlisted": visible["waitlisted"],
            "covered": visible, "recent": {"sections": len(recent_ids), "window_seconds": fresh_seconds},
            "cumulative": tally(all_rows), "historic_only": len(all_rows) - len(visible_rows),
            "coverage": coverage,
            "newest_age": min(ages) if ages else None, "oldest_age": max(ages) if ages else None,
            "history_oldest_age": max(history_ages) if history_ages else None,
            "by_term": sorted(by_term.values(), key=lambda item: -item["sections"]),
            "by_location": sorted(by_location.values(), key=lambda item: -item["sections"])[:10],
            "pulses": pulses, "running": running,
            "last_event_at": last_event[0] if last_event else None,
            "events_hour": events_hour, "anomalies": anomaly_count,
        }

    def pulse_series(self, scope_key, limit=24):
        with self.connection() as conn:
            rows = conn.execute("""SELECT observed_at, total_items, open_sections, open_and_waitlisted
                                   FROM pulses WHERE scope = ? ORDER BY observed_at DESC LIMIT ?""",
                                (scope_key, limit))
            return [dict(row) for row in reversed(list(rows))]

    def watchlist(self):
        with self.connection() as conn:
            return [dict(row) for row in conn.execute("SELECT * FROM watchlist ORDER BY name, term")]

    def observed_terms(self):
        with self.connection() as conn:
            return [row[0] for row in conn.execute(
                "SELECT DISTINCT term FROM observations WHERE term <> '' ORDER BY term DESC")]

    def watched_sections(self):
        with self.connection() as conn:
            rows = conn.execute("""SELECT * FROM (
                        SELECT w.*, o.section_id, o.available, o.waitlisted, o.observed_at,
                               ROW_NUMBER() OVER (PARTITION BY w.name, w.term
                                   ORDER BY o.observed_at DESC, o.scan_id DESC) AS rank
                        FROM watchlist w LEFT JOIN observations o ON o.name = w.name AND o.term = w.term
                    ) WHERE rank = 1 ORDER BY name, term""")
            return [dict(row) for row in rows]

    def watch_add(self, name, term):
        with self.connection() as conn:
            conn.execute("INSERT OR REPLACE INTO watchlist(name, term, note, added_at) VALUES (?, ?, '', ?)",
                         (name, term, utcnow()))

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


def conn_rows(store, sql, params):
    with store.connection() as conn:
        return list(conn.execute(sql, params))
