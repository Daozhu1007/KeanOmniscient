"""Dialogs for editing observation settings and inspecting records."""

import argparse
import json
from types import SimpleNamespace

from rich.console import Group
from rich.table import Table
from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Label, Static

from catalog import DEFAULT_REQUEST_GAP_SECONDS
from omniscient import OBSERVATION_INTERVALS, code, validate_observation
from store import parse_time
from terminal import fmt_num


def local_time(value, *, full=False):
    moment = parse_time(value)
    if moment is None:
        return "—"
    display = "%Y-%m-%d %H:%M:%S %z" if full else "%m-%d %H:%M"
    return moment.astimezone().strftime(display)


def scope_title(scope):
    return " · ".join(", ".join(scope[key]) for key in ("terms", "subjects", "locations")
                      if scope.get(key)) or "All scopes"


def seats(row):
    if row["seat_counts"] == "unlimited":
        return "Unlimited"
    return f"{fmt_num(row['enrolled'])}/{fmt_num(row['capacity'])}"


def event_changes(event):
    if event["changes"]:
        return ", ".join(f"{field.replace('_', ' ')} {before if before is not None else '—'}"
                         f" → {after if after is not None else '—'}"
                         for field, (before, after) in event["changes"].items())
    return ", ".join(tag.replace("_", " ") for tag in event["tags"])


def event_times(event):
    return "\n".join(f"{label:<10}{local_time(event.get(key), full=True)}" for label, key in (
        ("Observed", "observed_at"), ("Previous", "previous_at"), ("Written", "created_at")
    ))


def section_body(section, history, events):
    table = Table("Observed (local)", "Source", "Enrolled/Cap", "Avail.", "Wait", "Status", "Scope",
                  box=None, padding=(0, 1))
    for row in history:
        source = f"{row['kind']} #{row['scan_id']}"
        if row["scan_status"] != "ok":
            source += f" ({row['scan_status']})"
        table.add_row(local_time(row["observed_at"], full=True), source, seats(row),
                      fmt_num(row["available"]), fmt_num(row["waitlisted"]), Text(row["status"] or "—"),
                      Text(scope_title(json.loads(row["scope"]))))
    recent = [Text(f"{event_changes(event)}\n{event_times(event)}\n") for event in events]
    if not recent:
        recent = [Text("No changes recorded for this section.", style="dim")]
    return Group(
        Text(section["title"], style="bold"),
        Text(f"{section['term']} · {section['location_name'] or section['location'] or 'Location unknown'}"
             f" · Section ID {section['section_id']}\n"),
        Text("Observation history", style="bold"),
        table,
        Text("\nRecent changes", style="bold"),
        *recent,
    )


def pulse_body(pulse, series):
    table = Table("Observed (local)", "Listings", "Open", "Open + waitlisted", box=None)
    for sample in reversed(series):
        table.add_row(local_time(sample["observed_at"], full=True), fmt_num(sample["total_items"]),
                      fmt_num(sample["open_sections"]), fmt_num(sample["open_and_waitlisted"]))
    facets = json.loads(pulse["facets"])
    return Group(table, Text("\nLatest facet counts", style="bold"),
                 Text(json.dumps(facets, ensure_ascii=False, indent=2) if facets else "No facet counts reported."))


class Dialog(ModalScreen):
    BINDINGS = [Binding("escape", "close", "Back")]

    def action_close(self):
        self.dismiss()

    @on(Button.Pressed, "#close-dialog")
    def close_dialog(self):
        self.dismiss()


class Details(Dialog):
    def __init__(self, title, body, *, action=None, confirm=False):
        super().__init__()
        self.heading = title
        self.body = body
        self.action_label = action
        self.confirm = confirm

    def compose(self) -> ComposeResult:
        classes = "dialog confirm-dialog" if self.confirm else "dialog"
        with Vertical(classes=classes):
            yield Label(self.heading, classes="dialog-title", markup=False)
            with VerticalScroll(classes="dialog-body", can_focus=True):
                yield Static(self.body, markup=False)
            with Horizontal(classes="dialog-actions"):
                if self.action_label:
                    yield Button(self.action_label, id="detail-action",
                                 variant="error" if self.confirm else "primary", compact=True)
                yield Button("Cancel" if self.confirm else "Back", id="close-dialog", compact=True)

    def on_mount(self):
        if self.confirm:
            self.query_one("#close-dialog").focus()

    @on(Button.Pressed, "#detail-action")
    def accept(self):
        self.dismiss(True)


class ObservationForm(Dialog):
    def __init__(self, settings, watched):
        super().__init__()
        self.settings = settings
        self.watched = watched

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog form-dialog"):
            yield Label("Start collection", classes="dialog-title")
            with VerticalScroll(classes="dialog-body"):
                yield Label("Scope codes separated by commas", classes="field-note")
                for label, field, hint in (
                    ("Terms", "terms", "e.g. 2027SPW"),
                    ("Subjects", "subjects", "Any subject, or e.g. CPS"),
                    ("Locations", "locations", "Any location"),
                ):
                    with Horizontal(classes="form-row"):
                        yield Label(label)
                        yield Input(", ".join(getattr(self.settings, field)), placeholder=hint, id=field, compact=True)
                yield Label("Seconds between rounds. 0 disables a channel.", classes="field-note")
                for channel, (_, minimum) in OBSERVATION_INTERVALS.items():
                    with Horizontal(classes="form-row"):
                        yield Label(f"{channel.capitalize()} (≥{minimum}s)")
                        yield Input(str(getattr(self.settings, f"{channel}_interval")),
                                    type="integer", id=f"{channel}-interval", compact=True)
            yield Label(f"{self.watched} watched sections · {DEFAULT_REQUEST_GAP_SECONDS:g}s request gap",
                        classes="field-note")
            yield Label("", id="form-error", classes="form-error", markup=False)
            with Horizontal(classes="dialog-actions"):
                yield Button("Start", id="submit-plan", variant="primary", compact=True)
                yield Button("Cancel", id="close-dialog", compact=True)

    def on_mount(self):
        self.query_one("#terms", Input).focus()

    @on(Button.Pressed, "#submit-plan")
    def submit(self):
        scope = {}
        for field in ("terms", "subjects", "locations"):
            entry = self.query_one(f"#{field}", Input)
            try:
                scope[field] = [code(value) for value in entry.value.replace(",", " ").split()]
            except argparse.ArgumentTypeError:
                self.query_one("#form-error", Label).update(f"{field.capitalize()} must contain valid catalog codes.")
                entry.focus()
                return
        intervals = {}
        for channel in OBSERVATION_INTERVALS:
            entry = self.query_one(f"#{channel}-interval", Input)
            try:
                intervals[f"{channel}_interval"] = int(entry.value)
            except ValueError:
                self.query_one("#form-error", Label).update(f"Enter a whole number for {channel}.")
                entry.focus()
                return
        plan = SimpleNamespace(**scope, **intervals, gap=DEFAULT_REQUEST_GAP_SECONDS)
        try:
            validate_observation(plan)
            if plan.watch_interval and not self.watched:
                raise ValueError("Add a section to Watchlist or set Watch to 0.")
        except ValueError as error:
            self.query_one("#form-error", Label).update(str(error))
            return
        self.dismiss(plan)


class WatchForm(Dialog):
    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog form-dialog watch-dialog"):
            yield Label("Add to watchlist", classes="dialog-title")
            with VerticalScroll(classes="dialog-body"):
                with Horizontal(classes="form-row"):
                    yield Label("Section name")
                    yield Input(placeholder="e.g. CPS*3962*W01", id="watch-name", compact=True)
                with Horizontal(classes="form-row"):
                    yield Label("Term")
                    yield Input(placeholder="e.g. 2027SPW", id="watch-term", compact=True)
            yield Label("", id="watch-error", classes="form-error")
            with Horizontal(classes="dialog-actions"):
                yield Button("Add", id="submit-watch", variant="primary", compact=True)
                yield Button("Cancel", id="close-dialog", compact=True)

    @on(Button.Pressed, "#submit-watch")
    @on(Input.Submitted)
    def submit(self):
        name = self.query_one("#watch-name", Input).value.strip()
        if not name:
            self.query_one("#watch-error", Label).update("Enter the section name as it appears in the catalog.")
            return
        try:
            term = code(self.query_one("#watch-term", Input).value)
        except argparse.ArgumentTypeError:
            self.query_one("#watch-error", Label).update("Enter a valid term code.")
            return
        self.dismiss((name, term))
