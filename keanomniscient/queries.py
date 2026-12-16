"""Read models used by the CLI, web view and terminal. All queries are local."""
from datetime import datetime, timedelta, timezone
import json
import re


# The original observer populated observed_at with the previous observation
# for missing events. Their created_at already holds the sweep finish time.
EVENT_TIME = """CASE WHEN e.tags = '["missing"]' THEN e.created_at ELSE e.observed_at END"""
MISSING = """EXISTS (SELECT 1 FROM events m WHERE m.section_id=o.section_id
                   AND m.tags='["missing"]' AND m.scan_id>o.scan_id)"""
LATEST = """o.scan_id = (SELECT prev.scan_id FROM observations prev
            WHERE prev.section_id=o.section_id
            ORDER BY prev.observed_at DESC, prev.scan_id DESC LIMIT 1)"""
COVERED = """SELECT DISTINCT section_id FROM observations WHERE scan_id IN
             (SELECT MAX(id) FROM scans WHERE kind='sweep' AND status='ok' GROUP BY scope)"""
EVENT_FILTERS = {
    "seats_returned": ("tags", "seats_returned"), "no_seats": ("tags", "no_seats"),
    "waitlist": ("changes", "waitlisted"), "capacity": ("changes", "capacity"),
    "status": ("changes", "status"), "enrolled": ("changes", "enrolled"),
    "available": ("changes", "available"), "listed": ("tags", "listed"),
    "missing": ("tags", "missing"),
}


def search_clause(search, alias):
    """Recognize a course first so 'CPS 3320' cannot match section ID 33320."""
    value = search.strip().upper()
    code = re.fullmatch(r"([A-Z]{2,10})[ *-]*(\d{3,5})(?:[ *-]*([A-Z][A-Z0-9]*|[0-9]{1,3}))?", value)
    if code:
        subject, number, section = code.groups()
        course = f"{subject}*{number}"
        if section:
            return f"{alias}.name = ? COLLATE NOCASE", [course + "*" + section]
        return f"{alias}.course = ? COLLATE NOCASE", [course]
    fields = [f"{alias}.name", f"{alias}.section_id", f"{alias}.course"]
    if alias == "e":
        fields.append("""(SELECT title FROM observations t WHERE t.section_id=e.section_id
                      AND t.scan_id<=e.scan_id ORDER BY t.observed_at DESC,t.scan_id DESC LIMIT 1)""")
    else:
        fields.append("o.title")
    words = list(dict.fromkeys(value.split()))
    if len(words) > 128:  # Keep pasted text below SQLite expression and parameter limits.
        return "0", []
    part = "(" + " OR ".join(f"instr(upper({field}), ?)" for field in fields) + ")"
    return " AND ".join([part] * len(words)), [w for w in words for _ in fields]


def parse_time(value):
    if not value:
        return None
    try:
        stamp = datetime.fromisoformat(value)
        return stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def age_seconds(value, now=None):
    moment = parse_time(value)
    if moment is None:
        return None
    return max(0, int(((now or datetime.now(timezone.utc)) - moment).total_seconds()))


class CatalogQueries:
    """Mix into Store to share its connection factory and schema."""

    def overview(self):
        """Count all section events, independently of the current page and watchlist."""
        with self.connection() as conn:
            return dict(conn.execute("""
                SELECT (SELECT COUNT(*) FROM observations) AS records,
                       (SELECT MAX(observed_at) FROM observations) AS last_seen,
                       (SELECT MIN(observed_at) FROM observations) AS first_seen,
                       COUNT(*) AS changes, COUNT(DISTINCT section_id) AS changed,
                       COUNT(NULLIF(instr(tags, '"seats_returned"'),0)) AS seats_returned,
                       COUNT(NULLIF(instr(tags, '"no_seats"'),0)) AS no_seats,
                       COUNT(NULLIF(instr(changes, '"waitlisted"'),0)) AS waitlist,
                       COUNT(NULLIF(instr(changes, '"enrolled"'),0)) AS enrolled
                FROM events WHERE section_id<>''
            """).fetchone())

    def cooldown_reason(self):
        with self.connection() as conn:
            row = conn.execute("SELECT error FROM scans WHERE retry_at IS NOT NULL ORDER BY retry_at DESC LIMIT 1").fetchone()
            return row[0] if row and row[0] else ""

    def event_observation(self, event):
        with self.connection() as conn:
            row = conn.execute("SELECT * FROM observations WHERE scan_id=? AND section_id=?",
                               (event["scan_id"], event["section_id"])).fetchone()
            return dict(row) if row else None

    def covered_open(self):
        """A positive section-level Available field, independent of Pulse."""
        with self.connection() as conn:
            return conn.execute(f"""SELECT COUNT(*) FROM observations o WHERE o.available>0
                                 AND {LATEST} AND NOT {MISSING} AND o.section_id IN ({COVERED})""").fetchone()[0]

    def summary(self, fresh_seconds=1800):
        cutoff = (datetime.now(timezone.utc) - timedelta(seconds=fresh_seconds)).isoformat(timespec="milliseconds")
        with self.connection() as conn:
            return dict(conn.execute(f"""
                WITH covered AS ({COVERED})
                SELECT (SELECT COUNT(*) FROM covered c WHERE NOT EXISTS (
                            SELECT 1 FROM events m WHERE m.section_id=c.section_id AND m.tags='["missing"]'
                            AND m.scan_id > (SELECT MAX(scan_id) FROM observations WHERE section_id=c.section_id)
                       )) AS covered,
                       (SELECT COUNT(DISTINCT section_id) FROM observations WHERE observed_at>=?) AS recent,
                       (SELECT COUNT(DISTINCT section_id) FROM observations) AS cumulative,
                       (SELECT MAX(observed_at) FROM observations) AS last_seen,
                       (SELECT MAX(observed_at) FROM pulses) AS last_pulse,
                       (SELECT COUNT(*) FROM events WHERE section_id<>'') AS changes,
                       (SELECT COALESCE(MAX(id),0) FROM events WHERE section_id<>'') AS last_id,
                       (SELECT error FROM scans ORDER BY id DESC LIMIT 1) AS last_error
            """, (cutoff,)).fetchone())

    def coverage(self):
        with self.connection() as conn:
            rows = conn.execute("""SELECT s.id AS scan_id,s.scope,s.finished_at,
                                   s.pages_done,s.pages_total,
                                   (SELECT COUNT(*) FROM observations WHERE scan_id=s.id) AS sections
                                   FROM scans s WHERE s.id IN (SELECT MAX(id) FROM scans
                                   WHERE kind='sweep' AND status='ok' GROUP BY scope)
                                   ORDER BY s.finished_at DESC""")
            return [dict(row, scope_key=row["scope"], scope=json.loads(row["scope"]),
                         pages=f"{row['pages_done']}/{row['pages_total']}") for row in rows]

    def latest_pulses(self):
        with self.connection() as conn:
            return [dict(row) for row in conn.execute("""SELECT *,scope AS scope_key FROM pulses
                       WHERE id IN (SELECT MAX(id) FROM pulses GROUP BY scope) ORDER BY observed_at DESC""")]

    def event_page(self, *, limit=80, offset=0, search="", term="", kind="", since=None,
                   watched=False, through=None):
        """Return a count and a page of section events. A high-water ID pins a reading session."""
        predicates = ["e.section_id<>''"]
        params = []
        if through is not None:
            predicates.append("e.id<=?")
            params.append(through)
        if since:
            predicates.append(f"{EVENT_TIME}>=?")
            params.append(since)
        if term:
            predicates.append("e.term=?")
            params.append(term)
        if kind:
            column, key = EVENT_FILTERS[kind]
            predicates.append(f"instr(e.{column},?)")
            params.append(json.dumps(key))
        if search.strip():
            clause, args = search_clause(search, "e")
            predicates.append(clause)
            params.extend(args)
        if watched:
            predicates.append("EXISTS (SELECT 1 FROM watchlist w WHERE w.name=e.name AND w.term=e.term)")
        condition = " AND ".join(predicates)
        with self.connection() as conn:
            total = conn.execute(f"SELECT COUNT(*) FROM events e WHERE {condition}", params).fetchone()[0]
            rows = conn.execute(f"""SELECT e.*,s.kind,s.scope,s.status AS scan_status
                                  FROM events e JOIN scans s ON e.scan_id=s.id
                                  WHERE {condition} ORDER BY {EVENT_TIME} DESC,e.id DESC LIMIT ? OFFSET ?""",
                                (*params, limit, offset))
            return total, [self.event_dict(row) for row in rows]

    def latest(self, limit=500, offset=0, search="", term="", location="", seat="", sort="seen"):
        predicates = [LATEST]
        params = []
        for field, value in (("term", term), ("location", location)):
            if value:
                predicates.append(f"o.{field}=?")
                params.append(value)
        if seat == "missing":
            predicates.append(MISSING)
        elif seat in ("open", "full", "unknown"):
            predicates.extend([f"NOT {MISSING}", {
                "open": "o.available>0", "full": "o.available<=0",
                "unknown": "o.available IS NULL"}[seat]])
        if search.strip():
            clause, args = search_clause(search, "o")
            predicates.append(clause)
            params.extend(args)
        condition = " AND ".join(predicates)
        order = {"name": "o.name", "occupancy": "o.enrolled DESC",
                 "available": "o.available IS NULL,o.available"}.get(sort, "o.observed_at DESC")
        with self.connection() as conn:
            total = conn.execute(f"SELECT COUNT(*) FROM observations o WHERE {condition}", params).fetchone()[0]
            rows = conn.execute(f"""SELECT o.*, {MISSING} AS missing FROM observations o
                                  WHERE {condition} ORDER BY {order},o.section_id LIMIT ? OFFSET ?""",
                                (*params, limit, offset))
            return total, [dict(row) for row in rows]

    def watched_sections(self, search=""):
        search = re.sub(r"[ *-]+", "", search.upper())
        with self.connection() as conn:
            rows = conn.execute(f"""SELECT w.*,o.section_id,o.title,o.available,o.waitlisted,o.observed_at,
                                     o.status,o.seat_counts,{MISSING} AS missing,
                                     (SELECT {EVENT_TIME} FROM events e WHERE e.section_id=o.section_id
                                      ORDER BY {EVENT_TIME} DESC,e.id DESC LIMIT 1) AS changed_at
                                     FROM watchlist w LEFT JOIN observations o ON o.name=w.name
                                     AND o.term=w.term AND {LATEST}
                                     ORDER BY w.name,w.term,o.observed_at DESC""")
            unique = {}
            for row in rows:
                if search and not any(search in re.sub(r"[ *-]+", "", (row[key] or "").upper())
                                      for key in ("name", "term", "section_id", "title")):
                    continue
                unique.setdefault((row["name"], row["term"]), dict(row))
            return list(unique.values())

    # -- read models -------------------------------------------------------

    def scans(self, limit=None, offset=0):
        with self.connection() as conn:
            sql = """SELECT id, scope, kind, status, started_at, finished_at, pages_done, pages_total,
                            rows_seen, rows_total, requests, events, error, retry_at, heartbeat_at
                     FROM scans ORDER BY id DESC"""
            if limit:
                sql += " LIMIT ? OFFSET ?"
                rows = conn.execute(sql, (limit, offset))
            else:
                rows = conn.execute(sql)
            return [self.scan_dict(row) for row in rows]

    @staticmethod
    def scan_dict(scan):
        result = dict(scan)
        result["scope"] = json.loads(scan["scope"])
        return result

    def events(self, limit=200, since=None, section=None, tags=None):
        sql = "SELECT e.* FROM events e WHERE 1=1"
        params = []
        if since:
            sql += f" AND {EVENT_TIME} > ?"
            params.append(since)
        if section:
            sql += " AND section_id = ?"
            params.append(section)
        if tags:
            wanted = set(tags)
            rows = [self.event_dict(row) for row in self._rows(sql + f" ORDER BY {EVENT_TIME} DESC, id DESC", params)]
            return [row for row in rows if wanted.intersection(row["tags"])][:limit]
        sql += f" ORDER BY {EVENT_TIME} DESC, id DESC LIMIT ?"
        params.append(limit)
        with self.connection() as conn:
            return [self.event_dict(row) for row in conn.execute(sql, params)]

    def section_history(self, section_id, limit=200, offset=0):
        with self.connection() as conn:
            rows = conn.execute(f"""SELECT o.*, s.scope, s.kind, s.status AS scan_status, {MISSING} AS missing
                                   FROM observations o JOIN scans s ON s.id = o.scan_id
                                   WHERE o.section_id = ? ORDER BY o.observed_at DESC, o.scan_id DESC LIMIT ? OFFSET ?""",
                                (section_id, limit, offset))
            return [dict(row) for row in rows]

    def find_sections(self, name, limit=30):
        return self.latest(limit=limit, search=name, sort="name")[1]

    def delta_for(self, section_id, limit=12):
        return self.events(limit=limit, section=section_id)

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
            # A newer completed sweep can invalidate an older overlapping scope.
            visible_ids.difference_update(row[0] for row in conn.execute("""
                SELECT section_id FROM events m WHERE tags='["missing"]' AND m.scan_id >
                (SELECT MAX(scan_id) FROM observations WHERE section_id=m.section_id)"""))
            recent_ids = {row[0] for row in conn.execute(
                "SELECT DISTINCT section_id FROM observations WHERE observed_at >= ?", (cutoff,))}
            pulses = [dict(row) for row in conn.execute("""SELECT p.*, s.scope AS scope_key FROM pulses p
                        JOIN scans s ON s.id = p.scan_id
                        WHERE p.id IN (SELECT MAX(id) FROM pulses GROUP BY scope) ORDER BY p.observed_at DESC""")]
            running = [self.scan_dict(row) for row in conn.execute(
                "SELECT id, scope, kind, started_at, pages_done, pages_total, rows_seen, requests, heartbeat_at FROM scans WHERE status = 'running' ORDER BY id")]
            last_event = conn.execute(f"SELECT MAX({EVENT_TIME}) FROM events e").fetchone()
            events_hour = conn.execute(f"SELECT COUNT(*) FROM events e WHERE {EVENT_TIME} > ?",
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

    def monitor_courses(self):
        """Read one indexed observation per selection, including old name-only watches."""
        with self.connection() as conn:
            watched = conn.execute("SELECT * FROM watchlist ORDER BY name, term").fetchall()
            rows = []
            for entry in watched:
                key = entry["target_id"]
                if not key:
                    ids = conn.execute("""SELECT DISTINCT section_id FROM observations
                                       WHERE name=? AND term=? LIMIT 2""",
                                       (entry["name"], entry["term"])).fetchall()
                    if len(ids) == 1:
                        key = ids[0][0]
                last = conn.execute(f"""SELECT o.*, {MISSING} AS missing FROM observations o
                                     WHERE section_id=? AND term=?
                                     ORDER BY observed_at DESC,scan_id DESC LIMIT 1""",
                                    (key, entry["term"])).fetchone()
                row = dict(last) if last else {
                    "section_id": key, "term": entry["term"], "term_name": entry["term_label"] or entry["term"],
                    "title": entry["course_title"] or "", "observed_at": None,
                }
                row["name"] = entry["name"]
                rows.append(row)
            return rows

    def monitor_events(self, rows, limit=100):
        ids = [row["section_id"] for row in rows if row["section_id"]]
        if not ids:
            return []
        with self.connection() as conn:
            events = conn.execute(f"""SELECT e.* FROM events e
                                  WHERE section_id IN ({','.join('?' for _ in ids)})
                                  ORDER BY {EVENT_TIME} DESC, id DESC LIMIT ?""", (*ids, limit))
            return [self.event_dict(event) for event in events]

    def observed_terms(self):
        with self.connection() as conn:
            return [row[0] for row in conn.execute(
                "SELECT DISTINCT term FROM observations WHERE term <> '' ORDER BY term DESC")]

    def _rows(self, sql, params):
        with self.connection() as conn:
            return list(conn.execute(sql, params))
