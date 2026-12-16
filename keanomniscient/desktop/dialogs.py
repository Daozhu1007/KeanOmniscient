"""Course selection and paged history for the desktop client."""
from itertools import count

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QKeySequence, QShortcut
from PyQt6.QtWidgets import QDialog, QHBoxLayout, QPushButton, QVBoxLayout
from qfluentwidgets import (
    BodyLabel, ComboBox, FluentIcon as FIF, LineEdit, PrimaryPushButton, PushButton,
)

from catalog import course_keyword
from .ui import COURSE_HEADERS, MUTED, WARNING, cell, fill_courses, key, make_table, seats, stamp


# A late response from a closed dialog must not populate a new one.
request_ids = count(1)


class Dialog(QDialog):
    def __init__(self, owner, title):
        super().__init__(owner)
        self.t = owner.t
        self.worker = owner.worker
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle(self.t(title))
        self.setStyleSheet("QDialog { background-color: #272727 }")
        screen = owner.screen().availableGeometry()
        self.resize(min(940, screen.width() - 32), min(540, screen.height() - 48))
        self.layout_box = QVBoxLayout(self)
        self.layout_box.setContentsMargins(20, 20, 20, 20)
        self.layout_box.setSpacing(14)

    def open(self):
        # Enter in the search field must never confirm a partially edited list.
        for button in self.findChildren(QPushButton):
            button.setAutoDefault(False)
        super().open()


class CoursePicker(Dialog):
    def __init__(self, owner):
        super().__init__(owner, "Edit courses" if owner.rows else "Add courses")
        t = self.t
        self.selected = {key(row): row for row in owner.rows}
        self.last_term = owner.term
        self.loading_terms = False
        self.search_pending = False
        self.saving = False
        self.token = None
        self.rows = []

        line = QHBoxLayout()
        line.setSpacing(10)
        self.terms = ComboBox()
        self.terms.setAccessibleName(t("Term"))
        self.terms.setFixedWidth(245)
        self.terms.setPlaceholderText(t("Loading terms…"))
        self.search = LineEdit()
        self.search.setPlaceholderText(t("Course number, e.g. CPS3320"))
        self.search.setAccessibleName(t("Course"))
        self.search.setMaxLength(40)
        self.search.setClearButtonEnabled(True)
        self.find = PrimaryPushButton(FIF.SEARCH, t("Find"))
        line.addWidget(BodyLabel(t("Term")))
        line.addWidget(self.terms)
        line.addWidget(self.search, 1)
        line.addWidget(self.find)
        self.layout_box.addLayout(line)
        self.feedback = BodyLabel()
        self.feedback.setTextFormat(Qt.TextFormat.PlainText)
        self.feedback.setWordWrap(True)
        self.layout_box.addWidget(self.feedback)
        self.table = make_table([""] + [t(h) for h in COURSE_HEADERS], 2, self)
        self.table.setAccessibleName(t("Sections"))
        self.layout_box.addWidget(self.table, 1)
        buttons = QHBoxLayout()
        self.review = PushButton()
        self.ok = PrimaryPushButton(t("OK"))
        self.cancel = PushButton(t("Cancel"))
        self.ok.setMinimumWidth(98)
        self.cancel.setMinimumWidth(98)
        buttons.addWidget(self.review)
        buttons.addStretch()
        buttons.addWidget(self.ok)
        buttons.addWidget(self.cancel)
        self.layout_box.addLayout(buttons)

        self.search.returnPressed.connect(self.submit)
        self.search.textChanged.connect(self.edited)
        self.terms.currentIndexChanged.connect(self.term_changed)
        self.find.clicked.connect(self.submit)
        self.review.clicked.connect(self.show_selected)
        self.table.cellClicked.connect(self.toggle)
        QShortcut(QKeySequence(Qt.Key.Key_Space), self.table,
                  context=Qt.ShortcutContext.WidgetShortcut,
                  activated=lambda: self.toggle(self.table.currentRow()))
        self.ok.clicked.connect(self.save)
        self.cancel.clicked.connect(self.reject)
        self.worker.lookup_done.connect(self.results)
        self.worker.saved.connect(self.saved)
        self.worker.failed.connect(self.failed)
        self.finished.connect(self.on_close)
        self.show_selected()
        self.load_terms()
        self.search.setFocus()

    def say(self, message, error=False):
        self.feedback.setStyleSheet(f"color: {WARNING if error else MUTED}")
        self.feedback.setText(message)

    def load_terms(self):
        self.loading_terms = True
        self.terms.setEnabled(False)
        self.find.setEnabled(False)
        self.say(self.t("Loading terms…"))
        self.token = next(request_ids)
        self.worker.send("lookup", self.token, "", "")

    def edited(self):
        self.search_pending = False
        if not self.loading_terms:
            self.token = None
            self.worker.send("cancel")
            self.find.setEnabled(True)
        if not self.search.text().strip():
            self.show_selected()
        else:
            self.display([])
            if not self.loading_terms:
                self.say(self.t("Press Enter to search"))

    def term_changed(self):
        self.last_term = self.terms.currentData()
        self.edited()
        self.search.setFocus()

    def submit(self):
        if not self.terms.count():
            self.search_pending = bool(self.search.text().strip())
            if not self.loading_terms:
                self.load_terms()
            return
        if not self.find.isEnabled():
            return
        keyword = course_keyword(self.search.text())
        if not keyword:
            self.say(self.t("Enter a course number like CPS3320."), True)
            self.search.setFocus()
            return
        self.token = next(request_ids)
        self.find.setEnabled(False)
        self.say(self.t("Searching…"))
        self.worker.send("lookup", self.token, self.last_term, keyword)

    def results(self, token, rows, error):
        if token != self.token or self.saving:
            return
        self.token = None
        terms = self.loading_terms
        self.loading_terms = False
        self.find.setEnabled(True)
        if error or (terms and not rows):
            self.say(self.t.error(error or "No terms returned by the catalog")
                     + "  ·  " + self.t("Search to retry"), True)
            return
        if terms:
            self.terms.blockSignals(True)
            for code, label in rows:
                self.terms.addItem(label, userData=code)
            self.terms.setCurrentIndex(max(0, self.terms.findData(self.last_term)))
            self.last_term = self.terms.currentData()
            self.terms.blockSignals(False)
            self.terms.setEnabled(True)
            if self.search_pending:
                self.search_pending = False
                self.submit()
            elif self.search.text().strip():
                self.say(self.t("Press Enter to search"))
            else:
                self.show_selected()
        else:
            self.display(rows)
            if rows:
                self.say(self.t("Select sections to monitor. You can search again without losing your picks."))
            else:
                self.say(self.t("No matching sections in this term."))

    def show_selected(self):
        if self.search.text():
            self.search.clear()
            return
        self.display(list(self.selected.values()))
        if not self.loading_terms:
            self.say(self.t("Showing all selected sections. Uncheck to remove." if self.selected
                            else "Enter a course number to find sections."))

    def display(self, rows):
        self.rows = rows
        fill_courses(self.table, rows, self.t, checking=True)
        for i, row in enumerate(rows):
            item = cell(self.table, i, 0, "", tip=row["name"])
            item.setText("")
            # Use one toggle handler for the entire row, including its checkbox.
            item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            self.check(i)
        self.table.scrollToTop()
        self.update_count()

    def check(self, i):
        checked = key(self.rows[i]) in self.selected
        self.table.item(i, 0).setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)

    def toggle(self, i):
        if 0 <= i < len(self.rows):
            row = self.rows[i]
            if self.selected.pop(key(row), None) is None:
                self.selected[key(row)] = row
            self.check(i)
            self.update_count()

    def update_count(self):
        self.review.setText(self.t("Show selected ({n})", n=len(self.selected)))

    def save(self):
        self.saving = True
        self.setEnabled(False)
        self.say(self.t("Saving…"))
        self.worker.send("save", list(self.selected.values()), self.last_term)

    def saved(self, selection):
        if self.saving:
            self.accept()

    def failed(self, command, error):
        if command == "save":
            self.saving = False
            self.loading_terms = False
            self.find.setEnabled(True)
            self.setEnabled(True)
            self.say(self.t.error(error), True)

    def reject(self):
        if not self.saving:
            super().reject()

    def on_close(self):
        self.token = None
        self.worker.send("cancel")


class History(Dialog):
    PAGE = 100

    def __init__(self, owner):
        super().__init__(owner, "History")
        t = self.t
        self.course = ComboBox()
        self.course.setAccessibleName(t("Section"))
        for row in owner.rows:
            self.course.addItem(f"{row['name']}   ·   {row['term']}   {row.get('title') or ''}",
                                userData=row.get("section_id"))
        self.course.setCurrentIndex(max(0, owner.table.currentRow()))
        self.layout_box.addWidget(self.course)
        self.table = make_table([t(h) for h in ("Received", *COURSE_HEADERS[3:])], 0, self)
        self.layout_box.addWidget(self.table, 1)
        buttons = QHBoxLayout()
        self.status = BodyLabel()
        self.status.setWordWrap(True)
        self.previous = PushButton(t("Previous"))
        self.next = PushButton(t("Next"))
        close = PrimaryPushButton(t("Close"))
        buttons.addWidget(self.status, 1)
        buttons.addWidget(self.previous)
        buttons.addWidget(self.next)
        buttons.addWidget(close)
        self.layout_box.addLayout(buttons)
        self.previous.clicked.connect(lambda: self.fetch(self.page - 1))
        self.next.clicked.connect(lambda: self.fetch(self.page + 1))
        self.course.currentIndexChanged.connect(lambda: self.fetch(0))
        self.worker.history_done.connect(self.show_rows)
        close.clicked.connect(self.accept)
        self.fetch(0)

    def fetch(self, page):
        self.page = page
        self.token = next(request_ids)
        self.previous.setEnabled(False)
        self.next.setEnabled(False)
        self.status.setText(self.t("Loading…"))
        self.worker.send("history", self.token, self.course.currentData(), page * self.PAGE, self.PAGE)

    def show_rows(self, token, rows, error):
        if token != self.token:
            return
        self.previous.setEnabled(self.page > 0)
        self.next.setEnabled(len(rows) > self.PAGE)
        self.status.setText(error or (self.t("Page {n}", n=self.page + 1) if rows
                                      else self.t("No observations yet")))
        self.table.setRowCount(min(len(rows), self.PAGE))
        for i, row in enumerate(rows[:self.PAGE]):
            values = (stamp(row["observed_at"]), seats(row, self.t), row["enrolled"],
                      row["waitlisted"], row["status"])
            for j, value in enumerate(values):
                cell(self.table, i, j, value, center=j > 0)
        self.table.scrollToTop()
