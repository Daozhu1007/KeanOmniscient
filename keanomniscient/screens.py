"""The only secondary screen: an editable copy of the selected courses."""
import sqlite3
from threading import Event

from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.content import Content
from textual.containers import Horizontal, Vertical
from textual.events import Key
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Label, OptionList, Select, Static

from catalog import CatalogError, course_keyword
from omniscient import CollectorBusy
from .presentation import fit


class Action(Button):
    """Keep the keyboard target visible on monochrome terminals too."""

    def get_content_width(self, container, viewport):
        return super().get_content_width(container, viewport) + 2

    def render(self):
        return Content(f"[{self.label.plain}]") if self.has_focus else self.label


class CourseChoices(OptionList):
    BINDINGS = [Binding("space", "select", show=False)]


class CoursePicker(ModalScreen):
    BINDINGS = [Binding("escape", "cancel", show=False)]

    def __init__(self, rows, term):
        super().__init__()
        self.selected = {(r["name"], r["term"]): r for r in rows}
        self.last_term = term
        self.results = []
        self.terms = []
        self.request = Event()
        self.term_request = Event()
        self.loading_terms = False
        self.search_pending = False
        self.showing_selected = True

    def compose(self) -> ComposeResult:
        t = self.app.t
        with Vertical(id="picker"):
            yield Label(t("Select Courses"), id="picker-title")
            with Horizontal(classes="form-row"):
                yield Label(t("Term"))
                yield Select([(t("Loading terms…"), "")], id="term", allow_blank=False,
                             compact=True, disabled=True)
            with Horizontal(classes="form-row"):
                yield Label(t("Course"))
                yield Input(placeholder="CPS3320", compact=True, max_length=40, id="search")
                yield Action(t("Search"), id="find", compact=True)
            yield Static("", id="feedback", markup=False)
            yield CourseChoices(id="matches", compact=True, markup=False)
            yield Label(t("↑↓ Move   Space Select   Tab Next   Esc Cancel"), id="picker-help")
            with Horizontal(id="picker-actions"):
                yield Action(t("Confirm"), id="confirm", compact=True)
                yield Action(t("Cancel"), id="cancel", compact=True)
                yield Label("", id="selected-count")

    def on_mount(self):
        self.term_select = self.query_one("#term", Select)
        self.search = self.query_one("#search", Input)
        self.choices = self.query_one(CourseChoices)
        self.show_selection()
        self.search.focus()
        self.load_terms()

    def on_unmount(self):
        self.request.set()
        self.term_request.set()

    def key_up(self, event: Key):
        if self.search.has_focus and not self.term_select.disabled:
            event.stop()
            self.term_select.focus()

    def key_down(self, event: Key):
        if self.search.has_focus and self.results:
            event.stop()
            self.choices.focus()

    def feedback(self, text="", *, error=False):
        label = self.query_one("#feedback", Static)
        label.set_class(error, "error")
        label.update(text)

    def load_terms(self):
        self.loading_terms = True
        self.term_request.set()
        self.term_request = Event()
        self.app.run_worker(self.fetch(self.term_request), name="terms")

    async def fetch(self, cancel, term=None, keyword=None):
        try:
            if term is None:
                items = await self.app.monitor.terms(cancel)
            else:
                items = await self.app.monitor.search(term, keyword, cancel)
        except InterruptedError:
            return
        except (CatalogError, CollectorBusy, sqlite3.Error, OSError) as exc:
            if not cancel.is_set() and self.is_mounted:
                self.feedback(self.app.t.error(exc) + " · " + self.app.t("Search to retry"), error=True)
                if term is None:
                    self.loading_terms = False
                    self.term_select.set_options([(self.app.t("Unavailable"), "")])
            return
        if cancel.is_set() or not self.is_mounted:
            return
        if term is None:
            self.loading_terms = False
            self.terms = items
            code = self.last_term if self.last_term in dict(items) else items[0][0]
            with self.term_select.prevent(Select.Changed):
                self.term_select.set_options([(Text(label), key) for key, label in items])
                self.term_select.value = code
            self.term_select.disabled = False
            self.last_term = code
            if self.search_pending:
                self.search_pending = False
                self.find()
            elif self.search.value.strip():
                self.feedback(self.app.t("Press Enter to search"))
            else:
                self.show_selection()
        else:
            self.show_rows(items)
            if items:
                self.feedback()
                self.choices.focus()
            else:
                self.feedback(self.app.t("No matching sections in this term."))
                self.search.focus()

    @on(Select.Changed, "#term")
    def term_changed(self, event):
        if not event.value or event.value == self.last_term:
            return
        self.last_term = event.value
        self.request.set()
        self.show_selection()
        self.search.focus()
        if self.search.value.strip():
            self.feedback(self.app.t("Press Enter to search"))

    @on(Input.Changed, "#search")
    def search_changed(self):
        self.request.set()
        self.search_pending = False
        if not self.search.value.strip():
            self.show_selection()
        else:
            self.show_rows([])
            self.feedback(self.app.t("Press Enter to search"))

    @on(Button.Pressed, "#find")
    @on(Input.Submitted, "#search")
    def find(self):
        if not self.terms:
            self.search_pending = bool(self.search.value.strip())
            self.feedback(self.app.t("Loading terms…"))
            if not self.loading_terms:
                self.load_terms()
            return
        if not self.search.value.strip():
            self.show_selection()
            return
        keyword = course_keyword(self.search.value)
        if not keyword:
            self.feedback(self.app.t("Enter a course number like CPS3320."), error=True)
            return
        self.request.set()
        self.request = Event()
        self.feedback(self.app.t("Searching…"))
        self.app.run_worker(self.fetch(self.request, self.last_term, keyword), name="search")

    def show_selection(self):
        self.show_rows(list(self.selected.values()), selected=True)
        self.feedback(self.app.t("Selected courses") if self.selected else
                      self.app.t("Enter a course number to find sections."))

    def show_rows(self, rows, *, selected=False):
        self.results = rows
        self.showing_selected = selected
        self.choices.disabled = not rows
        self.choices.set_options([self.prompt(row) for row in rows])
        if rows:
            self.choices.highlighted = 0
        self.update_count()

    def prompt(self, row):
        checked = (row["name"], row["term"]) in self.selected
        mark = Text(" [✓] " if checked else " [ ] ", style="bold bright_green" if checked else "dim")
        mark.append(fit(row["name"], 17), style="bold" if checked else "")
        if self.showing_selected:
            mark.append(fit(row["term"], 10))
        available = max(10, min(self.app.size.width - 11, 70) - mark.cell_len)
        title = row["title"] or ""
        mark.append(fit(title, available).rstrip() if title else "")
        return mark

    def update_count(self):
        self.query_one("#selected-count", Label).update(self.app.t("{n} selected").format(n=len(self.selected)))

    @on(OptionList.OptionSelected, "#matches")
    def toggle(self, event):
        if event.option_index >= len(self.results):
            return
        row = self.results[event.option_index]
        key = (row["name"], row["term"])
        if key in self.selected:
            del self.selected[key]
        else:
            self.selected[key] = row
        self.choices.replace_option_prompt_at_index(event.option_index, self.prompt(row))
        self.update_count()

    @on(Button.Pressed, "#cancel")
    def action_cancel(self):
        self.dismiss()

    @on(Button.Pressed, "#confirm")
    def confirm(self):
        try:
            self.app.store.save_selection(self.selected.values(), self.last_term)
        except sqlite3.Error as exc:
            self.feedback(self.app.t.error(exc), error=True)
            return
        self.dismiss(True)
