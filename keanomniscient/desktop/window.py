"""Single-window course monitor. The GUI owns presentation state only."""
from datetime import datetime, timezone
from math import ceil
from time import monotonic

from PyQt6.QtCore import QPoint, QSettings, QTimer, Qt
from PyQt6.QtGui import QKeySequence, QShortcut
from PyQt6.QtWidgets import QApplication, QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import (
    Action, BodyLabel, CheckBox, FluentIcon as FIF, FluentWidget, PrimaryPushButton,
    PushButton, RoundMenu, SimpleCardWidget, SpinBox, StrongBodyLabel, SubtitleLabel,
    TransparentPushButton, TransparentToolButton, VerticalSeparator,
)

from .dialogs import CoursePicker, History
from .log import ObservationLog
from .ui import (
    COURSE_HEADERS, INFO, MUTED, NEGATIVE, NORMAL, POSITIVE, WARNING,
    Text, fill_courses, key, make_table, stamp,
)
from .worker import ObserverThread


class MonitorWindow(FluentWidget):
    def __init__(self, path):
        super().__init__()
        self.setMicaEffectEnabled(False)
        self.setWindowTitle("KeanOmniscient")
        self.setWindowIcon(QApplication.windowIcon())
        self.titleBar.setIcon(self.windowIcon())
        self.setMinimumSize(790, 475)
        screen = self.screen().availableGeometry()
        self.resize(min(1000, screen.width()), min(690, screen.height()))
        self.move(screen.center() - self.rect().center())
        self.settings = QSettings(str(path.with_name("ko-settings.ini")), QSettings.Format.IniFormat)
        self.t = Text(self.settings.value("language", "zh"))
        self.rows = []
        self.unavailable = set()
        self.seen = set()
        self.term = ""
        self.state = "Ready"
        self.last = self.due = self.retry = None
        self.seconds = 5
        self.loading = self.closing = self.ready = False
        self._layout()
        self._translate()
        self.worker = ObserverThread(path, self)
        self.worker.loaded.connect(self._loaded)
        self.worker.saved.connect(self._saved)
        self.worker.interval_saved.connect(self._interval_saved)
        self.worker.running.connect(self._running)
        self.worker.batch.connect(self._batch)
        self.worker.cooldown.connect(self._cooldown)
        self.worker.stopped.connect(self._stopped)
        self.worker.failed.connect(self._failed)
        self.worker.finished.connect(self.close)
        self.worker.start()
        self.clock = QTimer(self)
        self.clock.timeout.connect(self._tick)
        self.clock.start(500)
        self.open_source()

    def _layout(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, self.titleBar.height() + 16, 24, 22)
        layout.setSpacing(12)
        heading = QHBoxLayout()
        heading.setSpacing(14)
        self.heading = SubtitleLabel()
        heading.addWidget(self.heading)
        heading.addStretch()
        self.state_label = StrongBodyLabel()
        self.last_label = BodyLabel()
        self.next_label = BodyLabel()
        self.more = TransparentToolButton(FIF.MORE)
        self.more.clicked.connect(self._menu)
        heading.addWidget(self.state_label)
        heading.addWidget(VerticalSeparator())
        heading.addWidget(self.last_label)
        heading.addWidget(VerticalSeparator())
        heading.addWidget(self.next_label)
        heading.addWidget(self.more)
        layout.addLayout(heading)
        self.last_label.setStyleSheet(f"color: {MUTED}")
        self.next_label.setStyleSheet(f"color: {MUTED}")
        self.next_label.setMinimumWidth(120)

        card = SimpleCardWidget()
        form = QVBoxLayout(card)
        form.setContentsMargins(18, 14, 18, 16)
        form.setSpacing(10)
        top = QHBoxLayout()
        self.courses = StrongBodyLabel()
        self.history = TransparentPushButton(FIF.HISTORY, "")
        self.history.clicked.connect(self.show_history)
        self.edit = PushButton(FIF.EDIT, "")
        self.edit.clicked.connect(self.edit_courses)
        top.addWidget(self.courses)
        top.addStretch()
        top.addWidget(self.history)
        top.addWidget(self.edit)
        form.addLayout(top)
        self.table = make_table(COURSE_HEADERS, 1, card)
        self.table.cellDoubleClicked.connect(self.show_history)
        self.table.setMinimumHeight(116)
        form.addWidget(self.table, 1)
        self.empty = QWidget()
        center = QVBoxLayout(self.empty)
        center.setAlignment(Qt.AlignmentFlag.AlignCenter)
        center.setSpacing(14)
        self.hint = BodyLabel()
        self.hint.setStyleSheet(f"color: {MUTED}")
        self.add = PrimaryPushButton(FIF.ADD, "")
        self.add.clicked.connect(self.edit_courses)
        center.addWidget(self.hint, 0, Qt.AlignmentFlag.AlignCenter)
        center.addWidget(self.add, 0, Qt.AlignmentFlag.AlignCenter)
        form.addWidget(self.empty, 1)

        controls = QHBoxLayout()
        controls.setSpacing(10)
        self.start = PrimaryPushButton(FIF.PLAY, "")
        self.stop = PushButton(FIF.PAUSE, "")
        self.start.clicked.connect(self.start_monitor)
        self.stop.clicked.connect(self.stop_monitor)
        self.interval_label = BodyLabel()
        self.interval = SpinBox()
        self.interval.setRange(5, 2147483647)
        self.interval.setFixedWidth(118)
        self.interval.setKeyboardTracking(False)
        self.interval.valueChanged.connect(self._interval_changed)
        self.unit = BodyLabel()
        controls.addWidget(self.start)
        controls.addWidget(self.stop)
        controls.addStretch()
        controls.addWidget(self.interval_label)
        controls.addWidget(self.interval)
        controls.addWidget(self.unit)
        form.addLayout(controls)
        layout.addWidget(card, 5)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.log_title = StrongBodyLabel()
        self.scroll = CheckBox()
        self.scroll.setChecked(True)
        self.copy = TransparentPushButton(FIF.COPY, "")
        self.clear = TransparentPushButton(FIF.BROOM, "")
        actions.addWidget(self.log_title)
        actions.addStretch()
        actions.addWidget(self.scroll)
        actions.addSpacing(8)
        actions.addWidget(self.copy)
        actions.addWidget(self.clear)
        layout.addLayout(actions)
        self.log = ObservationLog(self)
        self.log.setMinimumHeight(78)
        layout.addWidget(self.log, 4)
        self.scroll.toggled.connect(self.log.follow)
        self.copy.clicked.connect(self.log.copy_log)
        self.clear.clicked.connect(self.log.clear)
        self.log.textChanged.connect(self._log_controls)
        self._log_controls()
        QShortcut(QKeySequence("Ctrl+L"), self, activated=self.change_language)

    def _log_controls(self):
        present = not self.log.document().isEmpty()
        self.copy.setEnabled(present)
        self.clear.setEnabled(present)

    def _translate(self):
        t = self.t
        for widget, label in (
            (self.heading, "Course Monitor"), (self.edit, "Edit courses"), (self.history, "History"),
            (self.start, "Start monitoring"), (self.stop, "Stop monitoring"),
            (self.interval_label, "Check interval"),
            (self.unit, "seconds"), (self.log_title, "Observation log"), (self.scroll, "Auto-scroll"),
            (self.copy, "Copy"), (self.clear, "Clear"),
        ):
            widget.setText(t(label))
        self.table.setHorizontalHeaderLabels([t(h) for h in COURSE_HEADERS])
        self.table.setAccessibleName(t("Monitored sections"))
        self.log.setAccessibleName(t("Observation log"))
        self.copy.setToolTip(t("Copy selection or entire log"))
        self.clear.setToolTip(t("Clear the display only"))
        self.more.setAccessibleName(t("More"))
        self.more.setToolTip(t("More"))
        self.interval.setAccessibleName(t("Check interval"))
        self.interval.setToolTip(t("At least 5 seconds. Searches and server delays can extend the interval."))
        self._draw_rows()
        self._controls()

    def _menu(self):
        menu = RoundMenu(parent=self)
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        language = Action(FIF.LANGUAGE, "English" if self.t.lang == "zh" else "简体中文", menu)
        language.triggered.connect(self.change_language)
        menu.addAction(language)
        menu.exec(self.more.mapToGlobal(QPoint(self.more.width() - menu.width(), self.more.height())))

    def change_language(self):
        self.t = Text("en" if self.t.lang == "zh" else "zh")
        self.settings.setValue("language", self.t.lang)
        self._translate()

    @property
    def busy(self):
        return self.state in ("Starting", "Running", "Cooldown", "Stopping")

    def _controls(self):
        enabled = self.ready and not self.loading and not self.closing
        self.empty.setVisible(not self.rows)
        self.table.setVisible(bool(self.rows))
        for widget in (self.edit, self.history):
            widget.setVisible(bool(self.rows))
            widget.setEnabled(enabled and self.state != "Stopping")
        self.add.setEnabled(not self.loading and not self.closing and self.state != "Stopping")
        self.add.setText(self.t("Add courses" if self.ready else "Retry"))
        self.hint.setText(self.t("Loading…" if self.loading else "Add the sections you want to monitor."
                                if self.ready else "Cannot open database"))
        self.start.setEnabled(enabled and bool(self.rows) and not self.busy)
        self.stop.setEnabled(enabled and self.busy and self.state != "Stopping")
        self.interval.setEnabled(enabled and self.state != "Stopping")
        self.more.setEnabled(not self.loading and not self.closing)
        self._tick()

    def _tick(self):
        t = self.t
        state = self.state
        if self.closing:
            state = "Closing…"
        elif self.loading:
            state = "Loading…"
        if state == "Cooldown" and self.retry and self.retry <= datetime.now(timezone.utc):
            state = "Running"
        caption = "●  " + t(state)
        if self.state_label.text() != caption:
            color = {"Running": POSITIVE, "Cooldown": WARNING,
                     "Stopped": WARNING}.get(state, NORMAL)
            self.state_label.setStyleSheet(f"color: {color}")
            self.state_label.setText(caption)
        self.last_label.setText(f"{t('Last checked')}   {stamp(self.last)}")
        label, value = t("Next check"), "—"
        if state == "Cooldown" and self.retry:
            remaining = ceil((self.retry - datetime.now(timezone.utc)).total_seconds())
            label, value = t("Retry in"), f"{max(0, remaining)} s"
        elif state == "Running":
            remaining = ceil(self.due - monotonic()) if self.due else 0
            value = f"{remaining} s" if remaining > 0 else t("Checking…")
        self.next_label.setText(f"{label}   {value}")

    def _draw_rows(self):
        t = self.t
        self.courses.setText(f"{t('Monitored sections')}  ({len(self.rows)})")
        fill_courses(self.table, self.rows, t, unavailable=self.unavailable)

    def open_source(self):
        if self.busy or self.loading or self.closing:
            return
        self.loading = True
        self._controls()
        self.worker.send("open")

    def edit_courses(self):
        if self.ready:
            CoursePicker(self).open()
        else:
            self.open_source()

    def show_history(self):
        if self.rows and not self.loading and not self.closing:
            History(self).open()

    def _selection(self, selection):
        self.rows, self.term, self.seconds = selection.rows, selection.term, selection.interval
        self.unavailable.intersection_update(map(key, self.rows))
        self.last = max((row["observed_at"] for row in self.rows if row["observed_at"]), default=None)
        self.interval.blockSignals(True)
        self.interval.setValue(self.seconds)
        self.interval.blockSignals(False)
        self._draw_rows()
        self._controls()

    def _loaded(self, selection):
        self.loading, self.ready = False, True
        self.state = "Ready"
        self.unavailable.clear()
        self._selection(selection)
        self.log.clear()
        if self.rows:
            for event in reversed(selection.events):
                self.log.change(event, self.t, historical=True)
            self.log.write(self.t("Loaded {n} monitored sections.", n=len(self.rows)), MUTED)
            self.start.setFocus()
        else:
            self.add.setFocus()

    def _saved(self, selection):
        if self.busy and not selection.rows:
            self.state = "Stopping"
        self.due = None
        self._selection(selection)
        self.log.write(self.t("Updated selection. {n} sections.", n=len(self.rows)), INFO)

    def _failed(self, command, error):
        if command == "open":
            self.loading = False
        elif command == "interval":
            self.interval.blockSignals(True)
            self.interval.setValue(self.seconds)
            self.interval.blockSignals(False)
        self.log.write(self.t.error(error), NEGATIVE)
        self._controls()

    def _interval_changed(self, seconds):
        self.worker.send("interval", seconds)

    def _interval_saved(self, seconds):
        self.seconds = seconds
        self.due = None
        self.log.write(self.t("Interval set to {s}s.", s=seconds), MUTED)

    def start_monitor(self):
        if self.busy or not self.rows or self.closing or self.loading:
            return
        self.state = "Starting"
        self.due = self.retry = None
        self.seen.clear()
        self._controls()
        self.worker.send("start")

    def stop_monitor(self):
        if self.busy and self.state != "Stopping":
            self.state = "Stopping"
            self._controls()
            self.worker.send("stop")

    def _running(self):
        if self.state == "Starting":
            self.state = "Running"
            self.log.write(self.t("Monitoring {n} sections every {s}s.", n=len(self.rows), s=self.seconds), INFO)
            self._controls()

    def _batch(self, batch):
        if self.state != "Stopping":
            self.state = "Running"
        self.rows = batch.rows
        self.due = batch.due
        self.last = batch.checked or self.last
        for name, term in sorted(batch.unavailable - self.unavailable):
            self.log.write(f"{name}  {term}    " + self.t("Missing from this response. Showing last known values."),
                           WARNING)
        self.unavailable = batch.unavailable
        self.log.result(batch, self.t, self.seen)
        self._draw_rows()
        self._controls()

    def _cooldown(self, deadline, reason):
        if self.state != "Stopping":
            self.state = "Cooldown"
            if self.retry != deadline:
                text = self.t.error(reason)
                if deadline:
                    text += "    " + self.t("Retry at {time}", time=deadline.astimezone().strftime("%H:%M:%S"))
                self.log.write(text, WARNING)
            self.retry = deadline
            self._controls()

    def _stopped(self, problem):
        self.state = "Stopped" if problem else "Ready"
        if problem:
            self.log.write(self.t("Monitoring stopped. {error}", error=self.t.error(problem)), NEGATIVE)
        else:
            self.log.write(self.t("Monitoring stopped."), MUTED)
        self._controls()

    def closeEvent(self, event):
        if self.worker.isRunning():
            event.ignore()
            if not self.closing:
                self.closing = True
                self._controls()
                self.worker.send("close")
            return
        self.clock.stop()
        super().closeEvent(event)
