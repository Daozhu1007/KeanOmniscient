"""Plain text snapshots and interactive terminal dispatch."""

from datetime import datetime, timezone
import json
import shutil
import sqlite3
import sys
import unicodedata

from store import Store, age_seconds


TAG_LABEL = {
    "occupied_up": "OCC+", "occupied_down": "OCC-", "capacity_up": "CAP+",
    "capacity_down": "CAP-", "no_seats": "FULL", "seats_returned": "OPEN",
    "status": "STAT", "waitlist": "WAIT", "listed": "NEW", "missing": "GONE",
    "updated": "UPD", "pulse_open_up": "PULSE+", "pulse_open_down": "PULSE-", "pulse_open": "PULSE",
    "pulse_listing_up": "LIST+", "pulse_listing_down": "LIST-", "pulse_listing": "LIST",
    "pulse_wait_up": "WAIT+", "pulse_wait_down": "WAIT-", "pulse_wait": "WAIT?",
    "pulse_listings": "PULSE#",
}
def wlen(text):
    return sum(2 if unicodedata.east_asian_width(char) in ("W", "F") else 1 for char in text)


def fit(text, width):
    text = str(text)
    width = max(1, width)
    if wlen(text) <= width:
        return text + " " * (width - wlen(text))
    out, used = [], 0
    for char in text:
        step = 2 if unicodedata.east_asian_width(char) in ("W", "F") else 1
        if used + step > width - 1:
            break
        out.append(char)
        used += step
    return "".join(out) + "…" + " " * (width - used - 1)


def rule(label, width):
    left = f"── {label} "
    return left + "─" * max(0, width - wlen(left))


def fmt_age(seconds):
    if seconds is None:
        return "--"
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m"
    if seconds < 86400:
        return f"{seconds // 3600}h{(seconds % 3600) // 60:02d}m"
    return f"{seconds // 86400}d"


def fmt_num(value):
    return "—" if value is None else f"{value:,}"


def spark(values, width=12):
    if not values:
        return " " * width
    values = values[-width:]
    low, high = min(values), max(values)
    blocks = "▁▂▃▄▅▆▇█"
    if high == low:
        return blocks[3] * len(values)
    return "".join(blocks[min(7, int((value - low) / (high - low) * 7))] for value in values)


def event_detail(event):
    parts = []
    for field, label in (("enrolled", "occ"), ("available", "av"), ("capacity", "cap"),
                         ("waitlisted", "wl"), ("status", "st"), ("seat_counts", "seats")):
        pair = event["changes"].get(field)
        if pair:
            before, after = pair
            if field == "enrolled" and event.get("delta"):
                parts.append(f"{label} {before}→{after} ({event['delta']:+d})")
            else:
                parts.append(f"{label} {before}→{after}")
        if len(parts) >= 2:
            break
    if not parts and not event["changes"] and event["tags"]:
        parts.append("catalog pulse changed")
    return " ".join(parts)


def scope_label(scope):
    return "/".join(scope.get("terms", []) or ["ALL"]) + (
        "·" + ",".join(scope.get("subjects", [])) if scope.get("subjects") else "")


class Snapshot:
    def __init__(self, path):
        self.store = Store(path)
        self.width, self.height = shutil.get_terminal_size((132, 42))
        self.state = self.store.state()
        self.events = self.store.events(limit=120)
        self.total, self.rows = self.store.latest(limit=60)
        self.watching = {(item["name"], item["term"]) for item in self.store.watchlist()}

    def header(self):
        now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ")
        left = " KO // OMNISCIENT  OBSERVATION TERMINAL"
        right = f"{now}  READ ONLY · SQLITE"
        gap = max(1, self.width - wlen(left) - wlen(right))
        return fit(left + " " * gap + right, self.width)

    def global_lines(self):
        state = self.state
        covered = state.get("covered", {})
        cumulative = state.get("cumulative", {})
        recent = state.get("recent", {})
        first = (f"COVERED {fmt_num(covered.get('sections'))}  LIVE {fmt_num(recent.get('sections'))}"
                 f"/{fmt_age(recent.get('window_seconds'))}  CUMUL {fmt_num(cumulative.get('sections'))}  "
                 f"OPEN {fmt_num(state.get('open'))}  FULL {fmt_num(state.get('full'))}  "
                 f"UNKNOWN {fmt_num(state.get('unknown'))}  OCC "
                 f"{fmt_num(state.get('enrolled'))}/{fmt_num(state.get('capacity'))}  "
                 f"WAIT {fmt_num(state.get('waitlisted'))}")
        second = (f"FRESH  INV NEWEST {fmt_age(state.get('newest_age'))}  OLDEST {fmt_age(state.get('oldest_age'))}  "
                  f"HISTORY OLDEST {fmt_age(state.get('history_oldest_age'))}  "
                  f"EVENTS/1H {state.get('events_hour', 0)}  ANOMALIES {state.get('anomalies', 0)}  "
                  "FILTER 'ALL'  SORT SEEN  PAGE 1")
        return [fit(first, self.width), fit(second, self.width)]

    def coverage_lines(self):
        coverage = self.state.get("coverage", [])
        if not coverage:
            return [fit("COVER  NONE  ·  run collect once to establish a sweep", self.width)]
        parts = [f"{scope_label(item['scope'])} sweep#{item['scan_id']} "
                 f"{fmt_num(item['sections'])}sec age {fmt_age(item['age'])}" for item in coverage[:3]]
        return [fit("COVER  " + "   ".join(parts), self.width)]

    def event_lines(self, count, width):
        lines = []
        for event in self.events[:count]:
            # T = local receipt time of the new catalog value; AGE = how long
            # ago.  The previous receipt and write times are in DETAIL.
            observed = event["observed_at"]
            stamp = observed[11:19] if len(observed) >= 19 else "--:--:--"
            tags = "/".join(TAG_LABEL.get(tag, tag.upper()) for tag in event["tags"])
            room = max(12, width - 52)
            body = (f"{stamp} {fmt_age(age_seconds(observed)):>5}  {fit(event['name'], 20)}  "
                    f"{fit(tags, 18)}  {fit(event_detail(event), room)}")
            lines.append(fit(body, width))
        while len(lines) < count:
            lines.append(" " * width)
        return lines

    def pulse_lines(self, count, width):
        lines = []
        pulses = self.state.get("pulses", [])
        for pulse in pulses[:count]:
            scope = pulse.get("scope_key", "{}")
            try:
                label = scope_label(json.loads(scope))
            except ValueError:
                label = scope[:18]
            series = self.store.pulse_series(scope, 12)
            open_values = [row["open_sections"] for row in series if row["open_sections"] is not None]
            body = (f"{fit(label, min(13, width // 3))} IT {fmt_num(pulse['total_items']):>5} "
                    f"OP {fmt_num(pulse['open_sections']):>5} "
                    f"{spark(open_values, 6)} {pulse['observed_at'][11:19]}")
            lines.append(fit(body, width))
        if not pulses:
            lines.append(fit("NO PULSE YET  ·  keanomniscient pulse --term <CODE>", width))
        while len(lines) < count:
            lines.append(" " * width)
        return lines

    def section_lines(self, count):
        widths = [24, 9, 14, 6, 6, 11, 9, 9]
        name_width = max(14, self.width - sum(widths[1:]) - len(widths) - 1)
        header = "".join(fit(text, width) for text, width in zip(
            ["NAME", "TERM", "OCC/CAP", "AV", "WL", "STATUS", "SEEN", "DELTA"], [name_width] + widths[1:]))
        lines = [header]
        for index, row in enumerate(self.rows[:max(0, count - 1)]):
            marker = ">" if index == 0 else " "
            key = (row["name"], row["term"])
            star = "*" if key in self.watching else " "
            history = self.store.delta_for(row["section_id"], 1)
            delta = history[0]["delta"] if history else None
            cells = [
                f"{marker}{star}{row['name']}", row["term"],
                "UNLIMITED" if row["seat_counts"] == "unlimited" else f"{fmt_num(row['enrolled'])}/{fmt_num(row['capacity'])}",
                fmt_num(row["available"]), fmt_num(row["waitlisted"]), row["status"] or "-",
                fmt_age(age_seconds(row["observed_at"])),
                f"{delta:+d}" if delta else "·",
            ]
            line = "".join(fit(cell, width) for cell, width in zip(cells, [name_width] + widths[1:]))
            lines.append(fit(line, self.width))
        while len(lines) < count + 1:
            lines.append(" " * self.width)
        return lines

    def collector_lines(self, count):
        lines = []
        scans = self.store.scans(limit=count)
        for scan in scans:
            if scan["status"] == "running":
                state = f"PAGE {scan['pages_done']}/{scan.get('pages_total') or '?'}"
            else:
                state = scan["status"].upper()
            body = (f"{scan['id']:>5}  {fit(scope_label(scan['scope']), 30)}  {fit(scan['kind'], 6)}  "
                    f"{fit(state, 16)}  {fit(fmt_age(age_seconds(scan.get('heartbeat_at') or scan.get('finished_at'))), 7)}  "
                    f"REQ {scan['requests']:>4}  EV {scan['events']:>4}")
            lines.append(fit(body, self.width))
        while len(lines) < count:
            lines.append(" " * self.width)
        return lines

    def side_by_side(self, left, right, left_width):
        right_width = max(1, self.width - left_width - 1)
        return [a + "│" + fit(b, right_width) for a, b in zip(left, right)]

    def frame(self):
        height = max(24, self.height)
        fixed = 13
        room = height - fixed
        tape_height = max(4, min(14, room // 2))
        table_height = max(3, room - tape_height - 4)
        collector_height = min(3, max(1, len(self.state.get("running", []))))
        lines = [self.header(), "═" * self.width]
        lines.extend(self.global_lines())
        lines.extend(self.coverage_lines())
        left_width = max(40, int(self.width * 0.62))
        right_width = max(1, self.width - left_width - 1)
        lines.append(rule("LIVE EVENT TAPE  T=observed AGE=now", left_width) + "┬" + rule("SCOPE PULSE", right_width))
        lines.extend(self.side_by_side(self.event_lines(tape_height, left_width),
                                       self.pulse_lines(tape_height, right_width), left_width))
        lines.append(rule(f"SECTIONS  {self.total:,} MATCHES  ·  LATEST LOCAL OBSERVATIONS", self.width))
        lines.extend(self.section_lines(table_height))
        lines.append(rule("COLLECTORS / HEALTH", self.width))
        lines.extend(self.collector_lines(collector_height))
        return lines


def main(path, once=False):
    interactive = not once and sys.stdin.isatty() and sys.stdout.isatty()
    if interactive:
        from keanomniscient.tui import Workspace

    try:
        terminal = Workspace(path) if interactive else Snapshot(path)
    except (OSError, sqlite3.Error) as error:
        print(f"Could not open {path}: {error}", file=sys.stderr)
        return 1
    if interactive:
        terminal.run()
    else:
        for line in terminal.frame():
            print(line.rstrip())
    return 0


if __name__ == "__main__":
    from omniscient import default_db

    raise SystemExit(main(default_db().resolve()))
