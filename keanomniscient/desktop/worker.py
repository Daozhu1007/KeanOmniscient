"""One Qt worker owns the public session, its asyncio loop and all SQLite access."""
import asyncio
from contextlib import nullcontext
from dataclasses import dataclass
from queue import SimpleQueue
from threading import Event

from PyQt6.QtCore import QThread, pyqtSignal

from omniscient import CollectorBusy, collector_lock
from store import Store
from ..collector_ui import Monitor


@dataclass
class Selection:
    rows: list
    term: str
    interval: int
    events: list


@dataclass
class Batch:
    rows: list
    received: list
    events: list
    unavailable: set
    checked: str | None
    due: float | None


class ObserverThread(QThread):
    loaded = pyqtSignal(object)
    saved = pyqtSignal(object)
    interval_saved = pyqtSignal(int)
    lookup_done = pyqtSignal(int, object, str)
    history_done = pyqtSignal(int, object, str)
    running = pyqtSignal()
    batch = pyqtSignal(object)
    cooldown = pyqtSignal(object, str)
    stopped = pyqtSignal(str)
    failed = pyqtSignal(str, str)

    def __init__(self, path, parent=None):
        super().__init__(parent)
        self.path = path
        self.commands = SimpleQueue()

    def send(self, command, *args):
        # QThread objects live on the caller's thread. Never touch asyncio
        # primitives or the requests session from a Qt signal handler.
        self.commands.put((command, args))

    def run(self):
        asyncio.run(self._serve())

    async def _serve(self):
        self.monitor = self.store = None
        self.poll_task = None
        self.lookup_tasks = set()
        self.cancel_lookup = Event()
        self.stop = Event()
        try:
            while True:
                command, args = await asyncio.to_thread(self.commands.get)
                if command == "close":
                    break
                try:
                    if command == "open":
                        await self._open()
                    elif command == "lookup":
                        self.cancel_lookup.set()
                        self.cancel_lookup = Event()
                        task = asyncio.create_task(self._lookup(self.cancel_lookup, *args))
                        self.lookup_tasks.add(task)
                        task.add_done_callback(self.lookup_tasks.discard)
                    elif command == "cancel":
                        self.cancel_lookup.set()
                    elif command == "save":
                        self._save(*args)
                    elif command == "interval":
                        self._interval(*args)
                    elif command == "history":
                        self._history(*args)
                    elif command == "start" and not self._polling():
                        self.stop = Event()
                        self.poll_task = asyncio.create_task(self._poll())
                    elif command == "stop":
                        self._stop()
                except (CollectorBusy, Exception) as exc:
                    self.failed.emit(command, str(exc))
        finally:
            self.cancel_lookup.set()
            self._stop()
            # An HTTP request already on the wire must finish before we release
            # its session, collector lock or temporary database.
            await asyncio.gather(*self.lookup_tasks)
            if self.poll_task:
                await self.poll_task
            if self.monitor:
                self.monitor.close()

    def _polling(self):
        return self.poll_task is not None and not self.poll_task.done()

    def _stop(self):
        self.stop.set()
        if self.monitor:
            self.monitor.reschedule()

    async def _open(self):
        if self._polling():
            raise ValueError("Stop monitoring first.")
        self.cancel_lookup.set()
        await asyncio.gather(*self.lookup_tasks)
        if not self.monitor:
            self.monitor = Monitor(Store(self.path))
        self.store, self.source = self.monitor.store, self.monitor
        self.loaded.emit(self._selection(self.store))

    @staticmethod
    def _selection(store):
        rows = store.monitor_courses()
        term, interval = store.monitor_settings()
        return Selection(rows, term, max(5, interval), store.monitor_events(rows, limit=50))

    async def _lookup(self, cancel, token, term, keyword):
        try:
            if term:
                rows = await self.source.search(term, keyword, cancel)
            else:
                rows = await self.source.terms(cancel)
            if not cancel.is_set():
                self.lookup_done.emit(token, rows, "")
        except (CollectorBusy, Exception) as exc:
            if not cancel.is_set():
                self.lookup_done.emit(token, [], str(exc))

    def _edit_lock(self):
        # Our own active monitor or in-flight search already holds this lock.
        if self.monitor.active or self.monitor.gate.locked():
            return nullcontext()
        return collector_lock(self.store.path)

    def _save(self, rows, term):
        self.cancel_lookup.set()
        with self._edit_lock():
            self.store.save_selection(rows, term)
        if self._polling():
            if not rows:
                self._stop()
            else:
                self.monitor.reschedule()
        self.saved.emit(self._selection(self.store))

    def _interval(self, seconds):
        with self._edit_lock():
            self.store.save_interval(max(5, seconds))
        self.interval_saved.emit(seconds)
        if self._polling():
            self.monitor.reschedule()

    def _history(self, token, section_id, offset, size):
        try:
            rows = self.store.section_history(section_id, limit=size + 1, offset=offset)
            self.history_done.emit(token, rows, "")
        except Exception as exc:
            self.history_done.emit(token, [], str(exc))

    async def _poll(self):
        problem = ""
        try:
            await self.monitor.run(self.stop, self._notify)
        except (CollectorBusy, Exception) as exc:
            problem = str(exc)
        self.stopped.emit(problem)

    def _notify(self, state, *, problem="", checked=None, unavailable=None, changed=False):
        if state == "Cooldown":
            self.cooldown.emit(self.monitor.cooldown(), self.store.cooldown_reason() or problem)
        elif unavailable is None:
            self.running.emit()
        else:
            # Fetch only this commit's events. A historical event should never
            # be re-announced when the user adds a section or starts again.
            scan = self.monitor.last_batch_id
            with self.store.connection() as conn:
                received = self.store.observations(conn, scan)
                events = [self.store.event_dict(row) for row in conn.execute(
                    "SELECT * FROM events WHERE scan_id=? ORDER BY id", (scan,))] if changed else []
            self.batch.emit(Batch(self.store.monitor_courses(), received, events,
                                  unavailable, checked, self.monitor.next_check))
