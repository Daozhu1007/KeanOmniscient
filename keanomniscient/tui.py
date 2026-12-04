"""Keyboard-first Textual workspace for the local catalog observer."""

from datetime import datetime, timezone
from functools import partial
import json
import sqlite3
from threading import Event
from types import SimpleNamespace

from rich.text import Text
from textual import on
from textual.app import App, ComposeResult, SystemCommand
from textual.binding import Binding
from textual.containers import Horizontal
from textual.message import Message
from textual.theme import Theme
from textual.widgets import Button, DataTable, Footer, Input, Label, RichLog, Select, Static, TabbedContent, TabPane, Tabs
from textual.worker import Worker, WorkerState

from catalog import Catalog, CatalogError
from omniscient import CollectorBusy, OBSERVATION_INTERVALS, collector_lock, observe, scope_of
from store import Store, parse_time
from terminal import fmt_num

from .screens import (Details, ObservationForm, WatchForm, event_changes, event_times,
                      local_time, pulse_body, scope_title, seats, section_body)


PAGE_SIZE = 80
SEAT_FILTERS = (("Any seat", ""), ("Open", "open"), ("Full", "full"), ("Unknown", "unknown"))
SECTION_SORTS = (("Newest", "seen"), ("By name", "name"), ("Enrolled", "occupancy"), ("By seats", "available"))


class RecordTable(DataTable):
    def __init__(self, table_id, *column_titles):
        super().__init__(id=table_id, cursor_type="row", zebra_stripes=True, fixed_columns=1)
        self.column_titles = column_titles
        self.contents = []

    def on_mount(self):
        self.add_columns(*self.column_titles)

    def selected_key(self):
        if self.row_count:
            return self.coordinate_to_cell_key(self.cursor_coordinate).row_key.value
        return None

    def replace(self, contents, *, preserve=True):
        if contents == self.contents:
            if not preserve:
                self.move_cursor(row=0, column=0)
            return
        anchor = self.selected_key() if preserve else None
        index = self.cursor_row if preserve else 0
        self.clear()
        for key, cells in contents:
            self.add_row(*(Text(str(cell)) for cell in cells), key=key)
        self.contents = contents
        if contents:
            positions = {key: position for position, (key, _) in enumerate(contents)}
            self.move_cursor(row=positions.get(anchor, min(index, len(contents) - 1)), column=0)


class CollectionStopped(Exception):
    pass


class CollectorLine(Message):
    def __init__(self, line):
        super().__init__()
        self.line = line


class Workspace(App):
    TITLE = "KeanOmniscient"
    CSS_PATH = "terminal.tcss"
    COMMAND_PALETTE_DISPLAY = "Ctrl+P"
    BINDINGS = [
        Binding("slash", "command_palette", "Commands", key_display="/"),
        Binding("f2", "find_sections", "Search"),
        Binding("f5", "reload", "Refresh"),
        Binding("question_mark", "help", "Help", key_display="?"),
        Binding("q", "quit", "Quit"),
        Binding("ctrl+q", "quit", show=False, priority=True),
        Binding("ctrl+c", "interrupt", show=False, priority=True),
        Binding("1", "open_view('sections')", show=False),
        Binding("2", "open_view('activity')", show=False),
        Binding("3", "open_view('watchlist')", show=False),
        Binding("4", "open_view('collector')", show=False),
        Binding("asterisk", "toggle_watch", show=False),
    ]

    def __init__(self, path):
        super().__init__()
        self.store = Store(path)
        self.register_theme(Theme(
            name="kean", primary="#62d8c3", secondary="#89a8ce", accent="#9fbfff",
            background="#101821", surface="#182431", panel="#233447", foreground="#e4edf7",
            success="#80d7a1", warning="#f3c381", error="#ff9b98",
        ))
        self.theme = "kean"
        self.records = {}
        self.terms = []
        self.watched = set()
        self.section_page = 0
        self.search_timer = None
        self.ready = False
        self.settings = None
        self.stop_request = None
        self.collector: Worker | None = None
        self.collector_result = ""
        self.exit_after_stop = False
        self.external_collector = False

    def compose(self) -> ComposeResult:
        with Horizontal(id="masthead"):
            yield Label("KeanOmniscient", id="brand")
            database = Label(self.store.path.name, id="database-name", markup=False)
            database.tooltip = str(self.store.path)
            yield database
            yield Label("Idle", id="session-state")
            yield Button("Commands /", id="commands-button", compact=True)
        with TabbedContent(id="views", initial="sections"):
            with TabPane("Sections", id="sections"):
                with Horizontal(id="metrics"):
                    for metric, description in (
                        ("covered", "Unique sections in the latest complete sweeps"),
                        ("recent", "Unique sections observed in the last 30 minutes"),
                        ("cumulative", "Unique sections ever observed in this database"),
                        ("open-seats", "Covered sections whose latest observation has seats"),
                    ):
                        widget = Static("", id=metric)
                        widget.tooltip = description
                        yield widget
                with Horizontal(id="section-filters", classes="controls"):
                    yield Input(placeholder="Search sections", id="section-search", compact=True)
                    yield Select([("All terms", "")], value="", allow_blank=False, id="term-filter", compact=True)
                    yield Select(SEAT_FILTERS, value="", allow_blank=False, id="seat-filter", compact=True)
                    yield Select(SECTION_SORTS, value="seen", allow_blank=False, id="sort-filter", compact=True)
                yield RecordTable("section-table", "Section", "Term", "Avail.", "Enrl/Cap",
                                  "Wait", "Status", "Seen", "Title")
                yield Static("", id="section-empty", classes="empty")
                with Horizontal(classes="controls table-actions"):
                    yield Button("History", id="section-history", compact=True)
                    yield Button("Watch", id="toggle-watch", compact=True)
                    yield Button("Start collection", id="first-collection", variant="primary", compact=True)
                    yield Label("", id="section-count", classes="spacer")
                    yield Button("Prev", id="prev-page", compact=True)
                    yield Button("Next", id="next-page", compact=True)
            with TabPane("Activity", id="activity"):
                with TabbedContent(id="activity-views"):
                    with TabPane("Changes", id="events"):
                        yield RecordTable("event-table", "Observed (local)", "Section / scope", "Change")
                        yield Static("No changes recorded yet.", id="no-events", classes="empty")
                    with TabPane("Pulses", id="pulses"):
                        yield RecordTable("pulse-table", "Scope", "Listings", "Open", "Open + waitlisted",
                                          "Observed (local)")
                        yield Static("No pulse results yet. Enable Pulse under Collector.",
                                     id="no-pulses", classes="empty")
                    with TabPane("Coverage", id="coverage"):
                        yield RecordTable("coverage-table", "Scope", "Sections", "Last complete sweep (local)", "Run")
                        yield Static("No complete sweeps yet. Enable Sweep under Collector.",
                                     id="no-coverage", classes="empty")
                yield Label("Enter opens the selected change, pulse or sweep.", classes="table-hint")
            with TabPane("Watchlist", id="watchlist"):
                yield RecordTable("watch-table", "Section", "Term", "Avail.", "Wait", "Seen (local)", "Added (local)")
                yield Static("Add a section here or press * on a row in Sections.",
                             id="no-watch", classes="empty")
                with Horizontal(classes="controls table-actions"):
                    yield Button("Add section", id="add-watch", variant="primary", compact=True)
                    yield Button("Remove", id="remove-watch", compact=True)
                    yield Button("History", id="watch-history", compact=True)
            with TabPane("Collector", id="collector"):
                yield Static("", id="collector-summary", markup=False)
                with Horizontal(classes="controls table-actions"):
                    yield Button("Start collection", id="start-collection", variant="primary", compact=True)
                    yield Button("Stop", id="stop-collection", variant="warning", compact=True)
                    yield Button("Database check", id="doctor", compact=True)
                with TabbedContent(id="collector-views"):
                    with TabPane("Runs", id="runs"):
                        yield RecordTable("scan-table", "Run", "Channel", "Status", "Scope", "Progress",
                                          "Requests", "Events", "Started (local)")
                        yield Static("Runs appear here as soon as collection starts.", id="no-scans", classes="empty")
                    with TabPane("Session log", id="log"):
                        yield RichLog(id="collector-log", wrap=True, max_lines=200)
        yield Label("", id="database-error", markup=False)
        yield Footer(compact=True)

    def on_mount(self):
        self.ready = True
        self.refresh_workspace()
        self.set_interval(3, self.refresh_workspace)
        target = "#section-table" if self.records.get("section-table") else "#first-collection"
        self.query_one(target).focus()

    def on_unmount(self):
        if self.stop_request is not None:
            self.stop_request.set()

    def get_system_commands(self, screen):
        for title, description, callback in (
            ("Search sections", "Find a section by name, title or ID", self.action_find_sections),
            ("Sections", "Browse locally observed sections", partial(self.action_open_view, "sections")),
            ("Activity", "Read changes, scope pulses and sweep coverage", partial(self.action_open_view, "activity")),
            ("Watchlist", "Manage sections to poll", partial(self.action_open_view, "watchlist")),
            ("Add watched section", "Add a section by exact catalog name and term", self.add_watch),
            ("Collector", "View progress, recent runs and the session log", partial(self.action_open_view, "collector")),
            ("Start collection", "Configure scope and intervals", self.start_collection),
            ("Stop collection", "Stop the collector started in this workspace", self.stop_collection),
            ("Clear section filters", "Reset search, term, seats and sort", self.clear_filters),
            ("Refresh data", "Re-read the local database now", self.action_reload),
            ("Database check", "Inspect SQLite integrity and collector health", self.show_doctor),
            ("Help", "Show keys and data definitions", self.action_help),
            ("Quit", "Return to PowerShell", self.action_quit),
        ):
            yield SystemCommand(title, description, callback)

    def action_open_view(self, pane):
        views = self.query_one("#views", TabbedContent)
        if views.active != pane:
            self.screen.set_focus(views.query_one(Tabs))
            views.active = pane

    def action_find_sections(self):
        self.action_open_view("sections")
        self.call_after_refresh(self.query_one("#section-search", Input).focus)

    def action_reload(self):
        if self.refresh_workspace():
            self.notify("Local data refreshed.")

    def action_help(self):
        self.push_screen(Details("Keys and data", Text(
            "/ or Ctrl+P  Open the command menu\n"
            "1–4         Switch views\n"
            "F2          Search sections\n"
            "Enter       Open the highlighted record\n"
            "*           Toggle watch on the highlighted section\n"
            "Tab         Move between controls\n"
            "F5          Refresh local data\n"
            "Ctrl+C      Stop collection\n"
            "q / Ctrl+Q  Quit\n\n"
            "Covered counts come from the latest complete sweeps of each scope. "
            "Seen ≤30m counts recently observed sections. Ever seen includes the full local history.\n\n"
            "Timestamps show local receipt time. Available seats are the values reported by the catalog. "
            "A dash means a value is unavailable.\n\n"
            "For public term, subject and location codes, run keanomniscient catalog in PowerShell."
        )))

    def refresh_workspace(self):
        if not self.ready:
            return False
        error_label = self.query_one("#database-error", Label)
        try:
            self.read_collector_state()
            pane = self.query_one("#views", TabbedContent).active
            if pane == "sections":
                self.refresh_sections()
            elif pane == "activity":
                self.refresh_activity()
            elif pane == "watchlist":
                self.refresh_watchlist()
            elif pane == "collector":
                self.refresh_runs()
        except (sqlite3.Error, OSError) as error:
            error_label.update(f"Local database · {error}")
            error_label.display = True
            return False
        error_label.display = False
        return True

    @on(TabbedContent.TabActivated, "#views")
    def view_changed(self):
        self.refresh_workspace()

    def populate(self, table_id, rows, key_of, cells_of, *, preserve=True):
        records = {str(key_of(row)): row for row in rows}
        self.records[table_id] = records
        table = self.query_one(f"#{table_id}", RecordTable)
        table.replace([(key, cells_of(row)) for key, row in records.items()], preserve=preserve)
        table.display = bool(records)

    def selected_record(self, table_id, key=None):
        if key is None:
            key = self.query_one(f"#{table_id}", RecordTable).selected_key()
        return self.records.get(table_id, {}).get(key)

    def refresh_sections(self, *, preserve=True):
        state = self.store.state()
        metrics = (
            ("covered", state["covered"]["sections"], "Covered"),
            ("recent", state["recent"]["sections"], "Seen ≤30m"),
            ("cumulative", state["cumulative"]["sections"], "Ever seen"),
            ("open-seats", state["covered"]["open"], "Open · covered"),
        )
        for widget_id, count, title in metrics:
            self.query_one(f"#{widget_id}", Static).update(Text.assemble((fmt_num(count), "bold"), f"\n{title}"))
        term_filter = self.query_one("#term-filter", Select)
        terms = self.store.observed_terms()
        if self.terms != terms:
            previous = term_filter.value
            with term_filter.prevent(Select.Changed):
                term_filter.set_options([("All terms", ""), *((Text(term), term) for term in terms)])
                term_filter.value = previous if previous in terms else ""
            self.terms = terms
        filters = {
            "search": self.query_one("#section-search", Input).value.strip(),
            "term": term_filter.value,
            "seat": self.query_one("#seat-filter", Select).value,
            "sort": self.query_one("#sort-filter", Select).value,
        }
        total, rows = self.store.latest(limit=PAGE_SIZE, offset=self.section_page * PAGE_SIZE, **filters)
        pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
        if self.section_page >= pages:
            self.section_page = pages - 1
            _, rows = self.store.latest(limit=PAGE_SIZE, offset=self.section_page * PAGE_SIZE, **filters)
        self.watched = {(row["name"], row["term"]) for row in self.store.watchlist()}

        def section_cells(row):
            name = row["name"] + (" *" if (row["name"], row["term"]) in self.watched else "")
            return (name, row["term"], fmt_num(row["available"]), seats(row), fmt_num(row["waitlisted"]),
                    row["status"] or "—", local_time(row["observed_at"]), row["title"])

        self.populate("section-table", rows, lambda row: row["section_id"], section_cells, preserve=preserve)
        empty = self.query_one("#section-empty", Static)
        empty.display = not rows
        if not rows:
            empty.update("No sections match these filters." if state["cumulative"]["sections"] else
                         "No sections observed yet. Start a sweep to populate this view.")
        self.query_one("#section-history", Button).display = bool(rows)
        self.query_one("#toggle-watch", Button).display = bool(rows)
        self.query_one("#first-collection", Button).display = not state["cumulative"]["sections"]
        self.query_one("#section-count", Label).update(f"{total:,} sections  ·  {self.section_page + 1}/{pages}")
        self.query_one("#prev-page", Button).disabled = self.section_page == 0
        self.query_one("#next-page", Button).disabled = self.section_page >= pages - 1
        self.update_watch_label()

    @on(Input.Changed, "#section-search")
    def search_changed(self):
        if self.search_timer is not None:
            self.search_timer.stop()
        self.search_timer = self.set_timer(0.18, self.reset_section_page)

    @on(Input.Submitted, "#section-search")
    def search_submitted(self):
        if self.search_timer is not None:
            self.search_timer.stop()
        self.reset_section_page()
        if self.records["section-table"]:
            self.query_one("#section-table", RecordTable).focus()

    @on(Select.Changed, "#section-filters Select")
    def filter_changed(self):
        if self.ready:
            self.reset_section_page()

    def reset_section_page(self):
        self.section_page = 0
        self.refresh_sections(preserve=False)

    def clear_filters(self):
        self.action_open_view("sections")
        self.query_one("#section-search", Input).value = ""
        self.query_one("#term-filter", Select).value = ""
        self.query_one("#seat-filter", Select).value = ""
        self.query_one("#sort-filter", Select).value = "seen"
        self.reset_section_page()

    def change_page(self, step):
        self.section_page = max(0, self.section_page + step)
        self.refresh_sections(preserve=False)
        self.query_one("#section-table", RecordTable).focus()

    @on(DataTable.RowHighlighted, "#section-table")
    def row_highlighted(self):
        if self.ready:
            self.update_watch_label()

    def update_watch_label(self):
        row = self.selected_record("section-table")
        is_watched = row is not None and (row["name"], row["term"]) in self.watched
        self.query_one("#toggle-watch", Button).label = "Unwatch" if is_watched else "Watch"

    def refresh_activity(self):
        state = self.store.state()
        events = self.store.events(limit=120)
        pulses = state["pulses"]
        coverage = state["coverage"]
        self.populate("event-table", events, lambda row: row["id"], lambda row: (
            local_time(row["observed_at"]), row["name"], event_changes(row)))
        self.populate("pulse-table", pulses, lambda row: row["scope_key"], lambda row: (
            scope_title(json.loads(row["scope_key"])), fmt_num(row["total_items"]),
            fmt_num(row["open_sections"]), fmt_num(row["open_and_waitlisted"]), local_time(row["observed_at"])))
        self.populate("coverage-table", coverage, lambda row: row["scope_key"], lambda row: (
            scope_title(row["scope"]), fmt_num(row["sections"]), local_time(row["finished_at"]), f"#{row['scan_id']}"))
        self.query_one("#no-events").display = not events
        self.query_one("#no-pulses").display = not pulses
        self.query_one("#no-coverage").display = not coverage

    def refresh_watchlist(self):
        rows = self.store.watched_sections()
        self.populate("watch-table", rows, lambda row: json.dumps([row["term"], row["name"]]),
                      lambda row: (row["name"], row["term"], fmt_num(row["available"]), fmt_num(row["waitlisted"]),
                                   local_time(row["observed_at"]), local_time(row["added_at"])))
        self.query_one("#no-watch").display = not rows
        self.query_one("#remove-watch", Button).disabled = not rows
        self.query_one("#watch-history", Button).disabled = not rows

    def add_watch(self):
        self.action_open_view("watchlist")
        self.push_screen(WatchForm(), self.add_watch_result)

    def add_watch_result(self, value):
        if value is not None:
            self.set_watch(*value, enabled=True)

    def remove_watch(self):
        if row := self.selected_record("watch-table"):
            self.set_watch(row["name"], row["term"], enabled=False)

    def action_toggle_watch(self):
        if self.query_one("#views", TabbedContent).active != "sections":
            return
        if row := self.selected_record("section-table"):
            watched = {(item["name"], item["term"]) for item in self.store.watchlist()}
            self.set_watch(row["name"], row["term"], enabled=(row["name"], row["term"]) not in watched)

    def set_watch(self, name, term, *, enabled):
        try:
            if enabled:
                existing = {(item["name"], item["term"]) for item in self.store.watchlist()}
                if (name, term) not in existing:
                    self.store.watch_add(name, term)
            else:
                self.store.watch_remove(name, term)
        except sqlite3.Error as error:
            self.notify(str(error), title="Watchlist could not be updated", severity="error")
            return
        self.refresh_workspace()
        self.notify(f"{name} · {term}", title="Watching" if enabled else "Removed from watchlist", markup=False)

    def section_history(self, row):
        history = self.store.section_history(row["section_id"], limit=60)
        events = self.store.delta_for(row["section_id"], limit=15)
        self.push_screen(Details(row["name"], section_body(history[0], history, events)))

    def watch_history(self):
        if row := self.selected_record("watch-table"):
            if row["section_id"] is not None:
                self.section_history(row)
            else:
                self.notify("This section has no observations yet.", title=row["name"])

    @on(DataTable.RowSelected)
    def open_record(self, message):
        table_id = message.data_table.id
        row = self.selected_record(table_id, message.row_key.value)
        if row is None:
            return
        if table_id == "section-table":
            self.section_history(row)
        elif table_id == "watch-table":
            self.watch_history()
        elif table_id == "event-table":
            self.push_screen(Details(row["name"], Text(f"{event_changes(row)}\n\n{event_times(row)}")))
        elif table_id == "pulse-table":
            scope = row["scope_key"]
            self.push_screen(Details(scope_title(json.loads(scope)), pulse_body(row, self.store.pulse_series(scope))))
        elif table_id == "coverage-table":
            body = (
                f"{scope_title(row['scope'])}\n\n"
                f"Completed  {local_time(row['finished_at'], full=True)}\n"
                f"Sections   {fmt_num(row['sections'])}\n"
                f"Pages      {row['pages']}"
            )
            self.push_screen(Details(f"Sweep #{row['scan_id']}", Text(body)))
        elif table_id == "scan-table":
            self.show_scan(row)

    def show_selected_section(self):
        if row := self.selected_record("section-table"):
            self.section_history(row)

    def show_scan(self, scan):
        body = (
            f"{scope_title(scan['scope'])}\n{scan['status'].capitalize()}\n\n"
            f"Started    {local_time(scan['started_at'], full=True)}\n"
            f"Finished   {local_time(scan['finished_at'], full=True)}\n"
            f"Heartbeat  {local_time(scan['heartbeat_at'], full=True)}\n"
            f"Pages      {scan['pages_done']}/{fmt_num(scan['pages_total'])}\n"
            f"Rows       {scan['rows_seen']}/{fmt_num(scan['rows_total'])}\n"
            f"Requests   {scan['requests']}\n"
            f"Events     {scan['events']}"
        )
        if scan["error"]:
            body += f"\n\n{scan['error']}"
        if scan["retry_at"]:
            body += f"\nCooldown until {local_time(scan['retry_at'], full=True)}"
        self.push_screen(Details(f"{scan['kind'].capitalize()} #{scan['id']}", Text(body)))

    def read_collector_state(self):
        self.external_collector = False
        if self.collector is None and self.store.path.with_suffix(self.store.path.suffix + ".lock").exists():
            try:
                with collector_lock(self.store.path):
                    pass
            except CollectorBusy:
                self.external_collector = True

        retry_at = self.store.retry_at()
        retry_time = parse_time(retry_at)
        cooling = retry_time is not None and retry_time > datetime.now(timezone.utc)
        stopping = self.stop_request is not None and self.stop_request.is_set()
        if stopping:
            label, detail = "Stopping", "Finishing the current request or database write. The session will stop shortly."
        elif self.collector is not None:
            label, detail = "Collecting", ""
        elif self.external_collector:
            label, detail = "External collector", "A collector started outside this session owns this database."
        elif self.collector_result:
            label, detail = "Idle", self.collector_result
        else:
            label, detail = "Idle", "Start a sweep, scope pulse or watchlist poll."

        if cooling:
            label = "Cooldown" if not stopping else label
            detail = f"Catalog cooldown until {local_time(retry_at, full=True)}." + (f" {detail}" if detail else "")
        if self.collector is not None:
            plan = self.settings
            intervals = [f"{channel} {interval}s" for channel in OBSERVATION_INTERVALS
                         if (interval := getattr(plan, f"{channel}_interval"))]
            scope = scope_title(scope_of(plan)) if plan.sweep_interval or plan.pulse_interval else "Watchlist"
            schedule = f"{scope}  ·  {' / '.join(intervals)}  ·  {plan.gap:g}s request gap"
            detail = f"{detail}\n{schedule}" if detail else schedule
        self.query_one("#session-state", Label).update(label)
        self.query_one("#collector-summary", Static).update(detail)
        self.query_one("#start-collection", Button).disabled = self.collector is not None or self.external_collector
        self.query_one("#stop-collection", Button).disabled = self.collector is None or stopping

    def refresh_runs(self):
        scans = self.store.scans(limit=100)

        def run_cells(scan):
            if scan["kind"] == "pulse":
                progress = f"{fmt_num(scan['rows_total'])} listings"
            else:
                progress = f"{scan['rows_seen']}/{fmt_num(scan['rows_total'])} sections"
                if scan["kind"] == "sweep":
                    progress = f"{scan['pages_done']}/{fmt_num(scan['pages_total'])} pages · {progress}"
            return (f"#{scan['id']}", scan["kind"], scan["status"], scope_title(scan["scope"]), progress,
                    scan["requests"], scan["events"], local_time(scan["started_at"]))

        self.populate("scan-table", scans, lambda row: row["id"], run_cells)
        self.query_one("#no-scans").display = not scans

    def start_collection(self):
        self.action_open_view("collector")
        if self.collector is not None:
            self.notify("Stop the current collection to change its settings.")
            return
        self.read_collector_state()
        if self.external_collector:
            self.notify("Stop the collector in its own session before starting here.", title="Database in use")
            return
        watched = len(self.store.watchlist())
        settings = self.settings
        if settings is None:
            scope = next((scan["scope"] for scan in self.store.scans(limit=100)
                          if scan["kind"] in ("sweep", "pulse") and scan["status"] == "ok"), {})
            fields = {key: scope.get(key, []) for key in ("terms", "subjects", "locations")}
            intervals = {f"{channel}_interval": default for channel, (default, _) in OBSERVATION_INTERVALS.items()}
            settings = SimpleNamespace(**fields, **intervals)
        if not watched:
            settings = SimpleNamespace(**(vars(settings) | {"watch_interval": 0}))
        self.push_screen(ObservationForm(settings, watched), self.start_with_plan)

    def start_with_plan(self, plan):
        if plan is None or self.collector is not None:
            return
        self.settings = plan
        self.stop_request = Event()
        self.collector_result = ""
        self.query_one("#collector-views", TabbedContent).active = "runs"
        self.query_one("#collector-log", RichLog).write(Text("Starting collection"))
        self.collector = self.run_worker(partial(self.run_collection, plan, self.stop_request),
                                         thread=True, exit_on_error=False, name="collector")
        self.refresh_workspace()
        self.query_one("#stop-collection", Button).focus()

    def run_collection(self, plan, stop):
        def pause(seconds):
            if stop.wait(seconds):
                raise CollectionStopped

        def emit(line):
            self.post_message(CollectorLine(line))

        catalog = Catalog(gap=plan.gap, pause=pause)
        try:
            observe(self.store, catalog, plan, pause=pause, emit=emit)
            return "No channel could start. Check the watchlist and collection settings.", "error"
        except CollectionStopped:
            return "Collection stopped.", "information"
        except (CatalogError, CollectorBusy) as error:
            return str(error), "error"
        finally:
            catalog.close()

    def on_collector_line(self, message):
        self.query_one("#collector-log", RichLog).write(Text(message.line))

    @on(Worker.StateChanged)
    def collection_changed(self, event):
        if event.worker is not self.collector:
            return
        if event.state == WorkerState.SUCCESS:
            result, severity = event.worker.result
        elif event.state == WorkerState.ERROR:
            result, severity = f"Collection failed · {event.worker.error}", "error"
        else:
            return
        self.collector = self.stop_request = None
        self.collector_result = result
        self.query_one("#collector-log", RichLog).write(Text(result))
        self.refresh_workspace()
        if self.exit_after_stop:
            self.exit()
        else:
            self.notify(result, severity=severity, markup=False)

    def stop_collection(self):
        if self.stop_request is None:
            self.notify("No collection is running in this session.")
            return
        self.stop_request.set()
        self.refresh_workspace()

    def action_interrupt(self):
        if self.collector is not None:
            self.stop_collection()
        elif self.screen is self.screen_stack[0]:
            self.exit()

    def action_quit(self):
        if self.collector is None:
            self.exit()
        elif not self.exit_after_stop:
            self.push_screen(Details("Stop collection and quit?",
                                     "Any committed observations stay in the database.",
                                     action="Stop and quit", confirm=True), self.quit_after_collection)

    def quit_after_collection(self, confirmed):
        if confirmed:
            if self.collector is None:
                self.exit()
            else:
                self.exit_after_stop = True
                self.stop_collection()

    def show_doctor(self):
        try:
            report = self.store.doctor()
        except sqlite3.Error as error:
            self.notify(str(error), title="Database check failed", severity="error", markup=False)
            return
        stale = ", ".join(str(scan) for scan in report["stale_runs"]) or "None"
        counts = "\n".join(f"{table.capitalize():<16}{fmt_num(count)}" for table, count in report["counts"].items())
        body = (
            f"{self.store.path}\n\n"
            f"SQLite integrity    {report['integrity']}\n"
            f"Stale runs          {stale}\n"
            f"Cross-term IDs      {len(report['cross_term_ids'])}\n"
            f"Missing seat values {report['reported_null']}\n"
            f"Orphan events       {report['orphan_events']}\n\n{counts}"
        )
        self.push_screen(Details("Database check", Text(body)))

    @on(Button.Pressed)
    def button_pressed(self, message):
        action = {
            "commands-button": self.action_command_palette,
            "section-history": self.show_selected_section,
            "toggle-watch": self.action_toggle_watch,
            "first-collection": self.start_collection,
            "prev-page": partial(self.change_page, -1),
            "next-page": partial(self.change_page, 1),
            "add-watch": self.add_watch,
            "remove-watch": self.remove_watch,
            "watch-history": self.watch_history,
            "start-collection": self.start_collection,
            "stop-collection": self.stop_collection,
            "doctor": self.show_doctor,
        }.get(message.button.id)
        if action is not None:
            action()
