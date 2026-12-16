"""GUI regression tests. Only temporary SQLite stores and stubbed catalog replies."""
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic
import unittest
from unittest.mock import patch

from catalog import CatalogError, MonitorCatalog, utcnow
from omniscient import collector_lock
from store import Store
from verify import page, row

HAS_QT = bool(find_spec("PyQt6") and find_spec("qfluentwidgets"))
if HAS_QT:
    from PyQt6.QtCore import Qt
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import QApplication
    from qfluentwidgets import RoundMenu, Theme, setTheme
    import desktop
    from keanomniscient.desktop.dialogs import CoursePicker, Dialog, History
    from keanomniscient.desktop.window import MonitorWindow


def section(i=1, term="2027SPW", available=0):
    return row(str(i), utcnow(), name=f"CPS*3320*W{i:02}", term=term, course="CPS*3320",
               capacity=24, available=available, enrolled=24 - available,
               status="Open" if available else "Closed")


@unittest.skipUnless(HAS_QT, "Install requirements-desktop.txt to exercise Qt")
class DesktopTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        setTheme(Theme.DARK, save=False)

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "observations.sqlite3"
        self.store = Store(self.path)
        self.network = self.enter_patch(patch("requests.Session.request", side_effect=AssertionError("Network")))
        self.terms = self.enter_patch(patch.object(MonitorCatalog, "terms", return_value=[
            ("2027SPW", "Spring Wenzhou"), ("2027SP", "Spring")]))
        self.search = self.enter_patch(patch.object(MonitorCatalog, "search", return_value=[section()]))
        self.poll = self.enter_patch(patch.object(MonitorCatalog, "section_batch",
                                                side_effect=lambda records: page(1, [section()])))
        original_open = Dialog.open

        def hidden_open(dialog):
            dialog.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
            original_open(dialog)

        self.enter_patch(patch.object(Dialog, "open", hidden_open))
        self.addCleanup(self.network.assert_not_called)

    def enter_patch(self, patcher):
        value = patcher.start()
        self.addCleanup(patcher.stop)
        return value

    def wait(self, check, timeout=5):
        deadline = monotonic() + timeout
        while not check():
            if monotonic() >= deadline:
                self.fail(f"Timed out at line {check.__code__.co_firstlineno}: {self.window.log.toPlainText()}")
            QTest.qWait(15)

    def launch(self, *, populated=False):
        if populated:
            self.store.save_selection([section()], "2027SPW")
        w = self.window = MonitorWindow(self.path)
        w.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        w.show()
        self.addCleanup(self.close, w)
        self.wait(lambda: not w.loading)
        return w

    def close(self, w):
        if w.worker.isRunning():
            w.close()
            self.wait(lambda: not w.worker.isRunning())
            QTest.qWait(25)

    def picker(self):
        w = self.window
        (w.edit if w.rows else w.add).click()
        dialog = w.findChild(CoursePicker)
        self.wait(lambda: not dialog.loading_terms)
        return dialog

    def save(self, dialog):
        dialog.ok.click()
        self.wait(lambda: self.window.findChild(CoursePicker) is None)

    def test_edit_subjects_keeps_picks_and_distinguishes_terms(self):
        w = self.launch(populated=True)
        d = self.picker()
        math = dict(section(2), course="MATH*3320", name="MATH*3320*W01")
        other_term = dict(section(3, "2027SP"), name=section()["name"])
        self.search.side_effect = [[section()], [math], [other_term]]
        for query, term, checked in ((" cps ", "2027SPW", True), ("MATH", "2027SPW", False),
                                     ("CPS", "2027SP", False)):
            d.terms.setCurrentIndex(d.terms.findData(term))
            d.search.setText(query)
            d.find.click()
            self.wait(lambda: d.find.isEnabled())
            self.search.assert_called_with(term, query.strip().upper())
            self.assertEqual(d.table.rowCount(), 1)
            self.assertEqual(d.table.item(0, 0).checkState() == Qt.CheckState.Checked, checked)
            if not checked:
                d.toggle(0)
        d.review.click()
        self.assertEqual(len(d.rows), 3)
        self.save(d)
        self.assertEqual({(r["name"], r["term"]) for r in w.rows},
                         {("CPS*3320*W01", "2027SPW"), ("MATH*3320*W01", "2027SPW"),
                          ("CPS*3320*W01", "2027SP")})

    def test_picker_persistence_cancel_and_restart(self):
        w = self.launch()
        self.assertTrue(w.add.isVisible())
        self.assertFalse(w.start.isEnabled())
        self.terms.assert_not_called()
        d = self.picker()
        self.search.side_effect = [[section()], [section(2, "2027SP")]]
        for i in (0, 1):
            d.terms.setCurrentIndex(i)
            d.search.setText("CPS3320")
            QTest.keyClick(d.search, Qt.Key.Key_Return)
            self.wait(lambda: d.find.isEnabled() and len(d.rows) == 1)
            QTest.mouseClick(d.table.viewport(), Qt.MouseButton.LeftButton,
                             pos=d.table.visualItemRect(d.table.item(0, 0)).center())
        d.review.click()
        self.assertEqual(len(d.rows), 2)
        self.save(d)
        self.assertEqual(len(w.rows), 2)
        w.interval.setValue(1)
        self.assertEqual(w.interval.value(), 5)
        w.interval.setValue(15)
        d = self.picker()
        d.toggle(0)
        QTest.keyClick(d, Qt.Key.Key_Escape)
        self.assertEqual(len(w.rows), 2)
        w.change_language()
        self.close(w)
        w = self.launch()
        self.assertEqual(w.t.lang, "en")
        self.assertEqual(w.term, "2027SP")
        self.assertEqual(w.interval.value(), 15)
        self.assertEqual(len(w.rows), 2)
        w.start.click()
        self.wait(lambda: bool(w.last))
        w.stop.click()
        self.wait(lambda: not w.busy)
        self.assertEqual(self.poll.call_count, 1)

    def test_changes_history_and_removing_last_while_running(self):
        self.poll.side_effect = [page(1, [section()]), page(1, [section(available=1)])]
        w = self.launch(populated=True)
        w.start.click()
        self.wait(lambda: w.last is not None)
        self.assertFalse(w.start.isEnabled())
        self.assertTrue(w.stop.isEnabled())
        self.assertIsNotNone(w.due)
        w.interval.setValue(10)
        self.wait(lambda: "余位 0 → 1" in w.log.toPlainText())
        self.assertEqual(w.log.toPlainText().count("余位 0 → 1"), 1)
        self.assertIn("Closed → Open", w.log.toPlainText())
        w.clear.click()
        self.assertEqual(len(self.store.events()), 1)
        w.history.click()
        h = w.findChild(History)
        self.wait(lambda: h.table.rowCount() == 2)
        self.assertEqual(h.table.item(0, 1).text(), "1 / 24")
        h.accept()
        d = self.picker()
        d.toggle(0)
        self.save(d)
        self.wait(lambda: not w.busy)
        self.assertFalse(w.rows)
        self.assertEqual(self.store.watchlist(), [])
        with collector_lock(self.path):
            self.assertEqual(len(self.store.section_history("1")), 2)

    def test_menu_contains_only_language_switch(self):
        w = self.launch(populated=True)
        seen = []

        def capture(menu, *args):
            seen.append([action.text() for action in menu.actions() if not action.isSeparator()])

        with patch.object(RoundMenu, "exec", capture):
            w._menu()
            w.change_language()
            w._menu()
        self.assertEqual(seen, [["English"], ["简体中文"]])

    def test_busy_cooldown_and_rejected_access(self):
        w = self.launch(populated=True)
        with collector_lock(self.path):
            w.start.click()
            self.wait(lambda: w.state == "Stopped")
            self.assertIn("采集进程", w.log.toPlainText())
            self.poll.assert_not_called()
        self.poll.side_effect = CatalogError("Public catalog HTTP 403", halt=True)
        w.start.click()
        self.wait(lambda: w.state == "Stopped")
        self.assertIn("403", w.log.toPlainText())
        self.poll.side_effect = CatalogError("Public catalog HTTP 429", retry_after=600)
        w.start.click()
        self.wait(lambda: w.state == "Cooldown")
        self.assertIn("429", w.log.toPlainText())
        self.assertIsNotNone(self.store.retry_at())
        w.stop.click()
        self.wait(lambda: not w.busy)
        w.start.click()
        self.wait(lambda: w.state == "Cooldown")
        self.assertEqual(self.poll.call_count, 2)

    def test_partial_batch_retains_last_value_and_recovers(self):
        self.poll.side_effect = [page(1, [section()]), page(1, []), page(1, [section()])]
        w = self.launch(populated=True)
        w.start.click()
        self.wait(lambda: bool(w.last))
        w.interval.setValue(11)
        self.wait(lambda: bool(w.unavailable))
        self.assertEqual(w.table.item(0, 3).text(), "0 / 24")
        self.assertEqual(w.table.item(0, 6).text(), "未返回")
        self.assertIn("CPS*3320*W01", w.log.toPlainText())
        w.interval.setValue(12)
        self.wait(lambda: not w.unavailable)
        self.assertEqual(w.table.item(0, 6).text(), "Closed")
        self.assertFalse(self.store.events())

    def test_batches_share_a_deadline_and_log_only_their_own_changes(self):
        def respond(records):
            return page(1, [section(int(r["section_id"]), available=int(self.poll.call_count > 2))
                            for r in records])

        self.store.save_selection([section(i) for i in range(1, 33)], "2027SPW")
        self.poll.side_effect = respond
        w = self.launch()
        w.start.click()
        self.wait(lambda: w.due is not None)
        self.assertEqual(len(w.seen), 32)
        self.assertEqual([len(c.args[0]) for c in self.poll.call_args_list], [30, 2])
        w.interval.setValue(10)
        self.wait(lambda: w.log.toPlainText().count("余位 0 → 1") == 32)
        self.assertEqual(len(self.store.events()), 32)
        w.stop.click()
        self.wait(lambda: not w.busy)
        w.start.click()
        self.wait(lambda: w.due is not None)
        self.assertEqual(w.log.toPlainText().count("余位 0 → 1"), 32)

    def test_search_errors_retry_and_stale_response(self):
        self.terms.side_effect = [CatalogError("Public catalog HTTP 403", halt=True), [("2027SPW", "Spring")]]
        w = self.launch()
        d = self.picker()
        self.assertIn("403", d.feedback.text())
        waiting, release = Event(), Event()
        self.addCleanup(release.set)

        def delayed(term, keyword):
            waiting.set()
            release.wait(3)
            return [section()]

        self.search.side_effect = delayed
        d.search.setText("CPS3320")
        d.find.click()
        self.wait(waiting.is_set)
        d.search.setText("CPS1234")
        release.set()
        self.search.side_effect = CatalogError("Catalog connection failed (Timeout)")
        d.find.click()
        self.wait(lambda: d.find.isEnabled())
        self.assertIn("Timeout", d.feedback.text())
        self.assertEqual(d.rows, [])
        d.reject()
        self.assertFalse(w.rows)

    def test_close_during_request_waits_for_lock_and_keeps_ui_responsive(self):
        waiting, release = Event(), Event()

        def slow(rows):
            waiting.set()
            release.wait(3)
            return page(1, [section()])

        self.poll.side_effect = slow
        w = self.launch(populated=True)
        self.addCleanup(release.set)
        w.start.click()
        self.wait(waiting.is_set)
        w.close()
        QTest.qWait(60)
        self.assertTrue(w.worker.isRunning())
        self.assertFalse(w.start.isEnabled())
        release.set()
        self.wait(lambda: not w.worker.isRunning())
        with collector_lock(self.path):
            self.assertEqual(self.store.scans()[0]["status"], "ok")

    def test_scroll_and_clear(self):
        w = self.launch()
        for i in range(75):
            w.log.write(f"check {i}")
        QTest.qWait(100)
        bar = w.log.verticalScrollBar()
        self.assertGreater(bar.maximum(), 0)
        self.assertEqual(bar.value(), bar.maximum())
        bar.setValue(0)
        w.log.write("keep position")
        self.assertEqual(bar.value(), 0)
        w.clear.click()
        self.assertFalse(w.log.toPlainText())

    def test_exe_database_path(self):
        root = self.path.parent
        (root / "dist").mkdir()
        (root / "keanomniscient").mkdir()
        (root / "pyproject.toml").touch()
        with (patch("sys.frozen", True, create=True),
              patch("sys.executable", str(root / "dist" / "KeanOmniscient.exe")),
              patch.dict("os.environ", {"KEANOMNISCIENT_DB": ""})):
            self.assertEqual(desktop.database_path(), root / "data" / "observations.sqlite3")
            with patch.dict("os.environ", {"KEANOMNISCIENT_DB": str(self.path)}):
                self.assertEqual(desktop.database_path(), self.path)
