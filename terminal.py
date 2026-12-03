"""A high-density observation terminal for KeanOmniscient.

Reads SQLite directly, so it keeps working while a collector runs in another
process.  Two output modes: an interactive full-screen terminal, and a plain
single-frame snapshot for logs, CI and screenshots without ANSI support.
"""

from datetime import datetime, timezone
import json
import os
import queue
import shutil
import sys
import threading
import time
import unicodedata

from store import Store, age_seconds


SGR = {
    "reset": "\x1b[0m", "dim": "\x1b[2m", "bold": "\x1b[1m", "reverse": "\x1b[7m",
    "cyan": "\x1b[36m", "green": "\x1b[32m", "red": "\x1b[31m",
    "amber": "\x1b[33m", "blue": "\x1b[34m", "magenta": "\x1b[35m",
}
TAG_LABEL = {
    "occupied_up": "OCC+", "occupied_down": "OCC-", "capacity_up": "CAP+",
    "capacity_down": "CAP-", "no_seats": "FULL", "seats_returned": "OPEN",
    "status": "STAT", "waitlist": "WAIT", "listed": "NEW", "missing": "GONE",
    "updated": "UPD", "pulse_open_up": "PULSE+", "pulse_open_down": "PULSE-", "pulse_open": "PULSE",
    "pulse_listing_up": "LIST+", "pulse_listing_down": "LIST-", "pulse_listing": "LIST",
    "pulse_wait_up": "WAIT+", "pulse_wait_down": "WAIT-", "pulse_wait": "WAIT?",
    "pulse_listings": "PULSE#",
}
TAG_COLOR = {
    "occupied_up": "green", "seats_returned": "green", "capacity_up": "green", "pulse_open_up": "green",
    "pulse_listing_up": "green", "pulse_wait_up": "green",
    "occupied_down": "red", "no_seats": "red", "capacity_down": "red", "pulse_open_down": "red",
    "pulse_listing_down": "red", "pulse_wait_down": "red",
    "listed": "cyan", "pulse_listings": "cyan", "missing": "amber", "status": "magenta",
    "pulse_open": "amber", "pulse_wait": "amber", "pulse_listing": "amber",
}
SORTS = ("seen", "name", "occupancy", "available")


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


def event_color(event):
    for tag in event["tags"]:
        if tag in TAG_COLOR:
            return TAG_COLOR[tag]
    return None


def scope_label(scope):
    return "/".join(scope.get("terms", []) or ["ALL"]) + (
        "·" + ",".join(scope.get("subjects", [])) if scope.get("subjects") else "")


def enable_ansi():
    if os.name == "nt":
        try:
            import ctypes

            handle = ctypes.windll.kernel32.GetStdHandle(-11)
            mode = ctypes.c_uint32()
            ctypes.windll.kernel32.GetConsoleMode(handle, ctypes.byref(mode))
            ctypes.windll.kernel32.SetConsoleMode(handle, mode.value | 0x0004)
        except Exception:
            pass


class Console:
    def __init__(self, path, color=True, width=None, height=None):
        self.store = Store(path)
        self.color = color
        size = shutil.get_terminal_size((132, 42))
        self.width = width or size.columns
        self.height = height or size.lines
        self.events = []
        self.state = {}
        self.rows = []
        self.total = 0
        self.selected = 0
        self.offset = 0
        self.table_offset = 0
        self.table_capacity = 1
        self.filter = ""
        self.term = ""
        self.sort = "seen"
        self.watching = set()
        self.mode = "normal"
        self.command = ""
        self.status = "READ ONLY · SQLITE"
        self.notice = ""
        self.updated = 0

    def paint(self, text, name):
        if not self.color or not name:
            return text
        return SGR[name] + text + SGR["reset"]

    def ensure_visible(self):
        """Keep the selected section inside the currently rendered table window."""
        capacity = max(1, self.table_capacity)
        self.selected = max(0, min(self.selected, max(0, len(self.rows) - 1)))
        if self.selected < self.table_offset:
            self.table_offset = self.selected
        elif self.selected >= self.table_offset + capacity:
            self.table_offset = self.selected - capacity + 1
        self.table_offset = max(0, min(self.table_offset, max(0, len(self.rows) - capacity)))

    def refresh(self, preserve=True):
        # The table is ordered by observation time by default.  Re-reading it
        # without an anchor silently moved the highlight to a different class.
        anchor = self.rows[self.selected]["section_id"] if preserve and self.selected < len(self.rows) else None
        self.state = self.store.state()
        self.events = self.store.events(limit=120)
        self.total, self.rows = self.store.latest(
            limit=60, offset=self.offset, search=self.filter, term=self.term, sort=self.sort)
        self.watching = {(item["name"], item["term"]) for item in self.store.watchlist()}
        if anchor is None:
            self.selected = 0
            self.table_offset = 0
        else:
            match = next((index for index, row in enumerate(self.rows)
                          if row["section_id"] == anchor), None)
            self.selected = match if match is not None else min(self.selected, max(0, len(self.rows) - 1))
        self.ensure_visible()
        self.updated = time.monotonic()

    # -- render ------------------------------------------------------------

    def header(self):
        now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ")
        left = " KO // OMNISCIENT  OBSERVATION TERMINAL"
        right = f"{now}  {self.status}"
        gap = max(1, self.width - wlen(left) - wlen(right))
        return self.paint(fit(left + " " * gap + right, self.width), "bold")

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
                  f"FILTER '{self.filter or 'ALL'}'  SORT {self.sort.upper()}  PAGE {self.offset // 60 + 1}")
        line1 = fit(first, self.width)
        line2 = fit(second, self.width)
        if state.get("oldest_age") and state["oldest_age"] > 3600:
            line2 = self.paint(line2, "amber")
        return [line1, line2]

    def coverage_lines(self):
        coverage = self.state.get("coverage", [])
        if not coverage:
            return [self.paint(fit("COVER  NONE  ·  run collect once to establish a sweep", self.width), "dim")]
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
            lines.append(self.paint(fit(body, width), event_color(event)))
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
            lines.append(self.paint(fit(body, width), "cyan"))
        if not pulses:
            lines.append(self.paint(fit("NO PULSE YET  ·  python omniscient.py pulse --term <CODE>", width), "dim"))
        while len(lines) < count:
            lines.append(" " * width)
        return lines

    def section_lines(self, count):
        widths = [24, 9, 14, 6, 6, 11, 9, 9]
        name_width = max(14, self.width - sum(widths[1:]) - len(widths) - 1)
        header = "".join(fit(text, width) for text, width in zip(
            ["NAME", "TERM", "OCC/CAP", "AV", "WL", "STATUS", "SEEN", "DELTA"], [name_width] + widths[1:]))
        header = self.paint(header, "bold")
        lines = [header]
        capacity = max(0, count - 1)
        self.table_capacity = max(1, capacity)
        self.ensure_visible()
        for index, row in enumerate(self.rows[self.table_offset:self.table_offset + capacity], start=self.table_offset):
            marker = ">" if index == self.selected else " "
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
            if index == self.selected:
                line = self.paint(line, "reverse")
            elif delta and delta > 0:
                line = self.paint(line, "green")
            elif delta and delta < 0:
                line = self.paint(line, "red")
            lines.append(fit(line, self.width))
        while len(lines) < count + 1:
            lines.append(" " * self.width)
        return lines

    def collector_lines(self, count):
        lines = []
        running = self.state.get("running", [])
        scans = self.store.scans(limit=count)
        for scan in scans:
            if scan["status"] == "running":
                state = f"PAGE {scan['pages_done']}/{scan.get('pages_total') or '?'}"
            else:
                state = scan["status"].upper()
            body = (f"{scan['id']:>5}  {fit(scope_label(scan['scope']), 30)}  {fit(scan['kind'], 6)}  "
                    f"{fit(state, 16)}  {fit(fmt_age(age_seconds(scan.get('heartbeat_at') or scan.get('finished_at'))), 7)}  "
                    f"REQ {scan['requests']:>4}  EV {scan['events']:>4}")
            lines.append(self.paint(fit(body, self.width), "green" if scan["status"] == "running" else None))
        while len(lines) < count:
            lines.append(" " * self.width)
        return lines

    def side_by_side(self, left, right, left_width):
        right_width = max(1, self.width - left_width - 1)
        return [a + "│" + fit(b, right_width) for a, b in zip(left, right)]

    def normal_frame(self):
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
        lines.append(rule(f"SECTIONS  {self.total:,} MATCHES  ·  ↑↓ SELECT  ENTER DETAIL  / FILTER", self.width))
        lines.extend(self.section_lines(table_height))
        lines.append(rule("COLLECTORS / HEALTH", self.width))
        lines.extend(self.collector_lines(collector_height))
        lines.append(rule("COMMAND", self.width))
        lines.append(fit(f">{self.command}" if self.mode == "command" else ">  " + (self.notice or "TYPE ? FOR KEYS"), self.width))
        lines.append(self.paint(fit("q QUIT · ? HELP · ↑↓ MOVE · ENTER DETAIL · / FILTER · 1-4 SORT · * WATCH · r REFRESH", self.width), "dim"))
        return lines

    def help_frame(self):
        lines = [self.header(), "═" * self.width, rule("KEYS AND COMMANDS", self.width)]
        content = [
            "q / ESC      quit                ?           close this help",
            "↑ / ↓        move selection      PgUp/PgDn   move one page",
            "ENTER        section detail      /           enter filter text",
            "1..4         sort seen/name/occupancy/available",
            "*            watch / unwatch selected section",
            "r            refresh local data now",
            "TIME         tape T=observed AGE=now; DETAIL shows previous + write time",
            ":sort NAME   change sort          :term CODE   filter one term",
            ":filter TEXT filter sections      :clear       reset filters",
            ":watch NAME  add watched section  :unwatch NAME remove it",
            ":q           quit",
            "",
            "Collectors run separately: collect / pulse / watch write to",
            "the same SQLite file; this terminal never sends catalog requests.",
        ]
        lines.extend(self.paint(fit(text, self.width), "cyan" if ":" in text[:4] else None) for text in content)
        while len(lines) < self.height - 1:
            lines.append(" " * self.width)
        lines.append(rule("PRESS ? TO RETURN", self.width))
        return lines

    def detail_frame(self):
        row = self.rows[self.selected] if self.selected < len(self.rows) else None
        lines = [self.header(), "═" * self.width, rule("SECTION DETAIL · UNIFIED HISTORY", self.width)]
        if row is None:
            lines.append(fit("No section selected.", self.width))
        else:
            lines.append(self.paint(fit(f"  {row['name']}   {row['title']}   {row['term_name']}   {row['location_name']}   ID {row['section_id']}", self.width), "bold"))
            lines.append(" " * self.width)
            lines.append(self.paint(fit("  TIME            OCC   CAP   AV   WL   STATUS   SCOPE", self.width), "dim"))
            history = self.store.section_history(row["section_id"], self.height - 16)
            for entry in history:
                body = (f"  {entry['observed_at'][:19]:<19}  {fmt_num(entry['enrolled']):>4}  "
                        f"{fmt_num(entry['capacity']):>4}  {fmt_num(entry['available']):>4}  "
                        f"{fmt_num(entry['waitlisted']):>4}  {fit(entry['status'] or '-', 9)}  {entry['scope']}")
                lines.append(self.paint(fit(body, self.width), "green" if entry["scan_status"] == "ok" else None))
            recent = self.store.delta_for(row["section_id"], 5)
            lines.append(" " * self.width)
            lines.append(rule("RECENT EVENTS · OBSERVED / PREVIOUS / WRITTEN", self.width))
            for event in recent:
                previous = event.get("previous_at")
                times = (f"  OBS {event['observed_at'][:19]}  "
                         f"PREV {previous[:19] if previous else '--'}  "
                         f"WRT {(event.get('created_at') or '')[:19]}")
                lines.append(self.paint(fit(times, self.width), "dim"))
                lines.append(self.paint(fit(f"  {'/'.join(event['tags']):<18}  {event_detail(event)}", self.width),
                                        event_color(event)))
        while len(lines) < self.height - 1:
            lines.append(" " * self.width)
        lines.append(rule("ENTER / ? TO RETURN", self.width))
        return lines

    def frame(self):
        if self.mode == "help":
            return self.help_frame()
        if self.mode == "detail":
            return self.detail_frame()
        return self.normal_frame()

    def draw(self):
        body = "\n".join(line.rstrip() for line in self.frame())
        sys.stdout.write("\x1b[?25l\x1b[H" + body + "\x1b[J")
        sys.stdout.flush()

    # -- input -------------------------------------------------------------

    def execute(self, text):
        self.notice = ""
        parts = text.strip().lstrip(":").split()
        if not parts:
            return False
        verb = parts[0].lower()
        if verb in ("q", "quit", "exit"):
            return False
        if verb == "help":
            self.mode = "help"
        elif verb == "sort" and len(parts) > 1 and parts[1] in SORTS:
            self.sort = parts[1]
            self.offset = 0
            self.refresh(preserve=False)
        elif verb == "term":
            self.term = parts[1] if len(parts) > 1 else ""
            self.offset = 0
            self.refresh(preserve=False)
        elif verb == "filter":
            self.filter = " ".join(parts[1:])
            self.offset = 0
            self.refresh(preserve=False)
        elif verb == "clear":
            self.filter = self.term = ""
            self.offset = 0
            self.refresh(preserve=False)
        elif verb == "watch" and len(parts) > 1:
            name = parts[1]
            term = self.term or (self.rows[self.selected]["term"] if self.rows else "")
            if term:
                self.store.watch_add(name, term)
                self.notice = f"watching {name} ({term})"
                self.refresh()
        elif verb == "unwatch" and len(parts) > 1:
            self.store.watch_remove(parts[1])
            self.notice = f"removed {parts[1]}"
            self.refresh()
        else:
            self.notice = f"unknown command: {verb}"
        return True

    def key(self, value):
        if self.mode == "help":
            if value in ("?", "q", "\x1b", "\n", "\r"):
                self.mode = "normal"
            return True
        if self.mode == "detail":
            if value in ("\n", "\r", "?", "q", "\x1b"):
                self.mode = "normal"
            return True
        if self.mode == "command":
            if value in ("\n", "\r"):
                self.mode = "normal"
                text, self.command = self.command, ""
                return self.execute(text)
            if value in ("\x7f", "\b"):
                self.command = self.command[:-1]
            elif value.isprintable():
                self.command += value
            return True
        if value == "q" or value == "\x1b":
            return False
        if value == "?":
            self.mode = "help"
        elif value == "/":
            self.mode = "command"
            self.command = "filter "
        elif value == ":":
            self.mode = "command"
            self.command = ""
        elif value == "UP":
            self.selected = max(0, self.selected - 1)
            self.ensure_visible()
        elif value == "DOWN":
            self.selected = min(max(0, len(self.rows) - 1), self.selected + 1)
            self.ensure_visible()
        elif value == "PGUP":
            self.offset = max(0, self.offset - 60)
            self.selected = 0
            self.refresh(preserve=False)
        elif value == "PGDN":
            if self.offset + 60 < self.total:
                self.offset += 60
                self.selected = 0
                self.refresh(preserve=False)
        elif value in ("\n", "\r"):
            self.mode = "detail"
        elif value == "*":
            row = self.rows[self.selected] if self.selected < len(self.rows) else None
            if row:
                key = (row["name"], row["term"])
                if key in self.watching:
                    self.store.watch_remove(row["name"], row["term"])
                    self.notice = f"unwatched {row['name']}"
                else:
                    self.store.watch_add(row["name"], row["term"])
                    self.notice = f"watching {row['name']}"
                self.refresh()
        elif value == "r":
            self.refresh()
            self.notice = "refreshed"
        elif value in ("1", "2", "3", "4"):
            self.sort = SORTS[int(value) - 1]
            self.offset = 0
            self.refresh(preserve=False)
        return True


def key_reader(sink):
    if os.name == "nt":
        import msvcrt

        arrows = {"H": "UP", "P": "DOWN", "I": "PGUP", "Q": "PGDN"}
        while True:
            char = msvcrt.getwch()
            if char in ("\x00", "\xe0"):
                sink.put(arrows.get(msvcrt.getwch(), ""))
            else:
                sink.put(char)
    else:
        import select

        while True:
            ready, _, _ = select.select([sys.stdin], [], [], 0.2)
            if ready:
                sink.put(sys.stdin.read(1))


def main(path, once=False):
    console = Console(path, color=False if once else sys.stdout.isatty())
    console.refresh()
    if once or not sys.stdout.isatty():
        for line in console.frame():
            print(line.rstrip())
        return 0
    enable_ansi()
    old = None
    if os.name != "nt":
        import termios

        try:
            old = termios.tcgetattr(sys.stdin.fileno())
            import tty

            tty.setcbreak(sys.stdin.fileno())
        except Exception:
            old = None
    sink = queue.Queue()
    threading.Thread(target=key_reader, args=(sink,), daemon=True).start()
    sys.stdout.write("\x1b[?1049h")
    try:
        console.draw()
        while True:
            try:
                value = sink.get(timeout=0.2)
                if value and not console.key(value):
                    break
                console.draw()
            except queue.Empty:
                pass
            if time.monotonic() - console.updated > 1.0:
                console.refresh()
                console.draw()
    finally:
        sys.stdout.write("\x1b[?25h\x1b[?1049l")
        if old is not None:
            import termios

            termios.tcsetattr(sys.stdin.fileno(), termios.TCSADRAIN, old)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(__import__("pathlib").Path("data/observations.sqlite3").resolve()))
