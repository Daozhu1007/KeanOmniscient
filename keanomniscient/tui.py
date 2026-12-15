"""A single course monitor with a transactional course picker."""
from collections import Counter, deque
import sqlite3
from threading import Event

from rich.text import Text
from textual import on
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import Button, Input, Label, Static

from catalog import CatalogError, PAGE_SIZE, utcnow
from omniscient import CollectorBusy
from store import Store
from .i18n import Translator
from .presentation import activity_text, course_table, local_time
from .queries import age_seconds
from .screens import Action, CoursePicker


class ScrollableRows(VerticalScroll):
    def allow_focus(self):
        # Tab only visits a read-only block when there is more to scroll to.
        return self.max_scroll_y > 0


class Workspace(App):
    TITLE = "KeanOmniscient"
    CSS_PATH = "terminal.tcss"
    ENABLE_COMMAND_PALETTE = False
    BINDINGS = [
        Binding("ctrl+c", "interrupt", priority=True),
        Binding("ctrl+q", "quit", priority=True),
        Binding("ctrl+l", "language"),
        Binding("left", "move_control(-1)", show=False),
        Binding("right", "move_control(1)", show=False),
    ]

    def __init__(self, path, *, lang="en", sample=False):
        super().__init__(ansi_color=True)
        self.theme = "ansi-dark"
        self.t = Translator(lang)
        self.store = Store(path)
        self.sample = sample
        if sample:
            from .samples import SampleCatalog, sample_selection

            sample_selection(self.store)
            self.monitor = SampleCatalog(self.store)
        else:
            from .collector_ui import Monitor

            self.monitor = Monitor(self.store)
        self.last_term, self.seconds = self.store.monitor_settings()
        self.courses = self.store.monitor_courses()
        self.events = self.store.monitor_events(self.courses)
        self.notes = deque(maxlen=20)
        self.unavailable = set()
        self.stop_request = None
        self.exit_after_stop = False
        self.state = "Offline sample" if sample else "Ready"
        self.problem = ""
        self.checked = None
        self.ready = False

    def compose(self) -> ComposeResult:
        with Vertical(id="main"):
            with Horizontal(id="masthead"):
                yield Label(self.TITLE, id="brand")
                yield Static("", id="state")
            with Horizontal(id="controls"):
                yield Action("", id="toggle", compact=True)
                yield Action("", id="edit", compact=True)
                yield Label("", id="interval-label")
                yield Action("", id="interval", compact=True)
                yield Input(id="seconds", type="integer", compact=True, max_length=5)
            yield Static("", id="problem", markup=False)
            yield Label("", id="courses-label", classes="heading")
            yield Static("", id="columns")
            with ScrollableRows(id="courses"):
                yield Static("", id="course-rows")
            yield Label("", id="activity-label", classes="heading")
            with ScrollableRows(id="activity"):
                yield Static("", id="activity-rows")
            with Horizontal(id="footer"):
                yield Label("", id="last")
                yield Label("", id="count")

    def on_mount(self):
        self.main = self.query_one("#main")
        self.toggle = self.query_one("#toggle", Button)
        self.edit = self.query_one("#edit", Button)
        self.interval_button = self.query_one("#interval", Button)
        self.editor = self.query_one("#seconds", Input)
        self.ready = True
        self.layout_monitor()
        self.relabel()
        self.set_interval(1, self.show_time)
        self.focus_default()

    def on_resize(self):
        if self.ready:
            self.layout_monitor()
            self.draw()

    def layout_monitor(self):
        self.main.set_class(self.size.height < 27, "short")
        self.main.set_class(self.size.width < 80, "narrow")

    def focus_default(self):
        (self.edit if self.toggle.disabled else self.toggle).focus()

    def action_move_control(self, step):
        controls = [b for b in (self.toggle, self.edit, self.interval_button) if not b.disabled]
        if self.focused in controls:
            controls[(controls.index(self.focused) + step) % len(controls)].focus()

    def relabel(self):
        self.edit.label = self.t("Edit Courses")
        self.main.query_one("#interval-label", Label).update(self.t("Interval"))
        self.main.query_one("#courses-label", Label).update(self.t("Courses"))
        self.main.query_one("#activity-label", Label).update(self.t("Activity"))
        self.interval_button.label = f"{self.seconds}s"
        self.interval_button.disabled = self.sample
        self.refresh_state()
        self.draw()

    def refresh_state(self):
        t = self.t
        running = self.stop_request is not None
        self.toggle.label = t("Stop" if running else "Start")
        self.toggle.disabled = self.sample or not self.courses or self.state == "Stopping"
        self.toggle.set_class(running, "running")
        color = {"Running": "green", "Cooldown": "yellow", "Stopping": "yellow",
                 "Stopped": "red", "Offline sample": "cyan"}.get(self.state, "dim")
        self.main.query_one("#state", Static).update(Text("●  " + t(self.state), style=color))
        warning = self.main.query_one("#problem", Static)
        warning.display = bool(self.problem)
        warning.update(t.error(self.problem))
        self.show_time()

    def draw(self):
        width = min(self.size.width, 116) - (4 if self.size.width < 80 else 8)
        width = max(54, width - 1)
        count = len(self.courses)
        header, body = course_table(self.courses, width, self.t, self.unavailable)
        columns = self.main.query_one("#columns", Static)
        columns.display = bool(count)
        columns.update(header)
        course_box = self.main.query_one("#courses")
        height = max(1, min(count, (self.size.height - 12) // 2))
        course_box.styles.height = height
        self.main.query_one("#course-rows", Static).update(body)
        names = Counter(r["name"] for r in self.courses)
        entries = sorted([*self.notes, *self.events], key=lambda e: e["observed_at"], reverse=True)
        changes = activity_text(entries, width, self.t, {k for k, n in names.items() if n > 1})
        activity = self.main.query_one("#activity")
        lines = self.main.query_one("#activity-rows", Static)
        if lines.content != changes:
            y = activity.scroll_y
            old_height = lines.size.height
            lines.update(changes)
            if y:
                self.call_after_refresh(lambda: activity.scroll_to(
                    y=max(0, y + lines.size.height - old_height), animate=False))
        key = "{n} course" if count == 1 else "{n} courses"
        self.main.query_one("#count", Label).update(self.t(key).format(n=count))

    def show_time(self):
        t = self.t
        running = self.stop_request is not None and self.state in ("Starting", "Running")
        if running and self.checked:
            elapsed = int(age_seconds(self.checked))
            if elapsed < 60:
                remain = max(0, self.seconds - elapsed)
                label = (t("Last checked {n}s ago · next check in {m}s").format(n=elapsed, m=remain)
                         if remain else t("Last checked {n}s ago · checking…").format(n=elapsed))
            else:
                label = t("Last checked") + "  " + local_time(self.checked)
        elif self.checked:
            elapsed = int(age_seconds(self.checked))
            label = (t("Last checked {n}s ago").format(n=elapsed) if elapsed < 60
                     else t("Last checked") + "  " + local_time(self.checked))
        elif self.stop_request is not None:
            label = t("Waiting for the first check…")
        else:
            last = max((r.get("observed_at") or "" for r in self.courses), default="")
            label = (t("Last checked") + "  " + local_time(last) if last else
                     t("Enter to start") if self.courses else t("Enter to select courses"))
        self.main.query_one("#last", Label).update(Text(label, style="dim"))

    def action_language(self):
        if self.screen is self.screen_stack[0]:
            self.t = Translator("zh" if self.t.lang == "en" else "en")
            self.relabel()

    @on(Button.Pressed, "#interval")
    def change_interval(self):
        self.interval_button.display = False
        self.editor.display = True
        self.editor.value = str(self.seconds)
        self.editor.focus()
        self.editor.select_all()

    def hide_editor(self):
        self.interval_button.display = True
        self.editor.display = False

    @on(Input.Submitted, "#seconds")
    def save_interval(self):
        value = self.editor.value
        if not value.isascii() or not value.isdecimal() or int(value) < 5:
            self.notify(self.t("Enter at least 5 seconds."), severity="warning")
            self.editor.select_all()
            return
        try:
            self.store.save_interval(int(value))
        except sqlite3.Error as error:
            self.notify(str(error), severity="error", markup=False)
            return
        self.seconds = int(value)
        self.interval_button.label = f"{self.seconds}s"
        self.hide_editor()
        self.focus_default()
        self.monitor.reschedule()

    @on(Input.Blurred, "#seconds")
    def discard_edit(self):
        self.hide_editor()

    def key_escape(self):
        if self.editor.display:
            self.hide_editor()
            self.interval_button.focus()

    @on(Button.Pressed, "#edit")
    def edit_courses(self):
        self.push_screen(CoursePicker(self.courses, self.last_term), self.selection_changed)

    def selection_changed(self, saved):
        if saved:
            self.last_term, self.seconds = self.store.monitor_settings()
            self.courses = self.store.monitor_courses()
            self.events = self.store.monitor_events(self.courses)
            self.unavailable.clear()
            self.checked = None
            if self.stop_request is not None:
                if self.courses:
                    self.monitor.reschedule()
                else:
                    self.stop()
            self.refresh_state()
            self.draw()
        self.focus_default()

    @on(Button.Pressed, "#toggle")
    def toggle_monitor(self):
        if self.stop_request is not None:
            self.stop()
        elif self.courses and not self.sample:
            self.stop_request = Event()
            self.checked = None
            self.problem = ""
            self.state = "Starting"
            self.refresh_state()
            self.run_worker(self.run_monitor(), name="monitor")

    def note(self, message):
        self.notes.appendleft({"observed_at": utcnow(), "message": message})

    def monitor_update(self, state, *, problem="", checked=None, unavailable=None, changed=False):
        if not self.is_running or self.stop_request is None or self.stop_request.is_set():
            return
        if self.state == "Starting":
            self.note("Monitoring started")
        if (checked and self.checked and not changed and not unavailable and not self.unavailable
                and state == self.state and not self.problem and len(self.courses) <= PAGE_SIZE):
            self.checked = checked
            self.show_time()
            return
        self.state, self.problem = state, problem
        first_check = checked and not self.checked
        if checked:
            self.checked = checked
            self.courses = self.store.monitor_courses()
        if unavailable is not None:
            self.unavailable = unavailable
        if changed or first_check:
            self.events = self.store.monitor_events(self.courses)
        self.refresh_state()
        self.draw()

    async def run_monitor(self):
        try:
            await self.monitor.run(self.stop_request, self.monitor_update)
            self.state, self.problem = "Ready", ""
        except (CatalogError, CollectorBusy, sqlite3.Error, OSError) as error:
            self.state, self.problem = "Stopped", str(error)
        finally:
            self.stop_request = None
        if not self.is_running:
            return
        self.note("Monitoring stopped")
        self.refresh_state()
        self.draw()
        if self.exit_after_stop:
            self.exit()
        elif self.screen is self.screen_stack[0] and not self.editor.display:
            self.focus_default()

    def stop(self):
        self.stop_request.set()
        self.monitor.reschedule()
        self.state = "Stopping"
        self.refresh_state()

    def action_interrupt(self):
        if self.stop_request is not None:
            self.stop()
        else:
            self.exit()

    def action_quit(self):
        if self.stop_request is None:
            self.exit()
        else:
            self.exit_after_stop = True
            self.stop()

    async def on_unmount(self):
        if self.stop_request is not None:
            self.stop_request.set()
        if not self.sample:
            self.monitor.reschedule()
            async with self.monitor.gate:
                self.monitor.close()
