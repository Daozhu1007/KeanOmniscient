"""Exercise the actual Textual screen and modal. No catalog access is permitted."""
import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import Mock, patch

from textual.widgets import Input

from catalog import CatalogError, course_matches, utcnow
from keanomniscient.samples import load_sample
from keanomniscient.screens import CoursePicker
from keanomniscient.tui import Workspace
from omniscient import collector_lock
from store import Store
from verify import page


def screen_text(app):
    return "\n".join(line.text for line in app.screen._compositor.render_strips())


async def wait_for(pilot, ready):
    for _ in range(80):
        if ready():
            return
        await pilot.pause(.025)
    raise AssertionError("Timed out waiting for the monitor")


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = Path(folder.name) / "monitor.sqlite3"
        source = self.db.with_name("sample.sqlite3")
        load_sample(source)
        self.catalog = Store(source).latest(limit=300, sort="name")[1]
        self.wenzhou = [r for r in self.catalog if r["term"] == "2027SPW" and r["course"] == "CPS*3320"]
        block = patch("requests.Session.request", side_effect=AssertionError("Unexpected network"))
        self.request = block.start()
        self.addCleanup(block.stop)

    def tearDown(self):
        self.request.assert_not_called()

    def workspace(self, lang="en"):
        app = Workspace(self.db, lang=lang)
        api = app.monitor.catalog
        api.terms = Mock(return_value=[("2027SP", "Spring 2027"), ("2027SPW", "Spring 2027 Wenzhou")])
        api.search = Mock(side_effect=lambda term, keyword: [
            r for r in self.catalog if r["term"] == term and course_matches(r, keyword)])
        api.section_batch = Mock(side_effect=self.batch)
        return app

    def batch(self, entries):
        ids = {r["section_id"] for r in entries}
        now = utcnow()
        return page(1, [dict(row, observed_at=now) for row in self.catalog if row["section_id"] in ids])

    def test_sample_keyboard_matrix(self):
        load_sample(self.db)
        for lang in ("en", "zh"):
            for size in ((64, 22), (80, 24), (120, 32), (160, 46)):
                with self.subTest(lang=lang, size=size):
                    asyncio.run(self.browse(size, lang))

    def test_monitor_keyboard_matrix(self):
        async def run(size, lang):
            self.db = self.db.with_name(f"{lang}-{size[0]}.sqlite3")
            app = self.workspace(lang)
            async with app.run_test(size=size) as pilot:
                self.assertIs(app.focused, app.edit)
                await pilot.press("enter")
                await wait_for(pilot, lambda: bool(app.screen.terms))
                await pilot.press("up", "enter", "down", "enter")
                self.assertEqual(app.screen.last_term, "2027SPW")
                await pilot.press(*"CPS3320", "enter")
                await wait_for(pilot, lambda: app.screen.choices.has_focus)
                await pilot.press("space", "down", "down", "space")
                self.assertIn(app.t("{n} selected").format(n=2), screen_text(app))
                await pilot.press("tab", "enter")
                self.assertIs(app.focused, app.toggle)
                await pilot.press("left", "enter", "7", "enter")
                self.assertEqual(app.seconds, 7)
                await pilot.press("enter")
                await wait_for(pilot, lambda: app.checked)
                await pilot.pause()
                for text in ("CPS*3320*W01", "CPS*3320*W03", "0/24", "Closed",
                             app.t("Running"), app.t("Stop"), app.t("Monitoring started"),
                             app.t("{n} courses").format(n=2)):
                    self.assertIn(text, screen_text(app))
                self.assertLessEqual(app.query_one("#footer").region.bottom, size[1])
                await pilot.press("ctrl+c")
                await wait_for(pilot, lambda: app.stop_request is None)
                self.assertIs(app.focused, app.toggle)
                await pilot.press("ctrl+c")

        for lang in ("en", "zh"):
            for size in ((64, 22), (80, 24), (120, 32), (160, 46)):
                with self.subTest(lang=lang, size=size):
                    asyncio.run(run(size, lang))

    async def browse(self, size, lang):
        app = Workspace(self.db, lang=lang, sample=True)
        async with app.run_test(size=size) as pilot:
            await pilot.pause()
            self.assertTrue(app.toggle.disabled)
            self.assertIs(app.focused, app.edit)
            self.assertFalse(app.editor.display)
            self.assertIn(app.t("Edit Courses"), screen_text(app))
            self.assertIn("CPS*4488*01", screen_text(app))
            self.assertNotIn("33306", screen_text(app))
            self.assertLessEqual(app.query_one("#footer").region.bottom, size[1])
            await pilot.press("enter")
            await pilot.pause()
            self.assertIsInstance(app.screen, CoursePicker)
            self.assertIsInstance(app.focused, Input)
            self.assertLessEqual(app.screen.query_one("#confirm").region.bottom, size[1])
            await pilot.press(*"4488", "enter")
            await pilot.pause()
            self.assertIs(app.focused, app.screen.choices)
            self.assertEqual(len(app.screen.results), 3)
            self.assertNotIn("33306", screen_text(app))
            await pilot.press("space", "down", "space")
            self.assertNotIn(("CPS*4488*01", "2027SP"), app.screen.selected)
            self.assertIn(("CPS*4488*02", "2027SP"), app.screen.selected)
            await pilot.press("escape", "ctrl+l")
            self.assertEqual(app.t.lang, "en" if lang == "zh" else "zh")
            self.assertIn("CPS*4488*01", [r["name"] for r in app.courses])

    def test_first_launch_select_across_terms_and_restart(self):
        async def first():
            app = self.workspace()
            async with app.run_test(size=(64, 22)) as pilot:
                self.assertIs(app.focused, app.edit)
                self.assertTrue(app.toggle.disabled)
                app.monitor.catalog.terms.assert_not_called()
                await pilot.press("enter")
                await wait_for(pilot, lambda: bool(app.screen.terms))
                await pilot.press(*"cps4488", "enter")
                await wait_for(pilot, lambda: app.screen.choices.has_focus)
                await pilot.press("space", "shift+tab", "shift+tab", "shift+tab")
                self.assertIs(app.focused, app.screen.term_select)
                await pilot.press("enter", "down", "enter")
                self.assertEqual(app.screen.last_term, "2027SPW")
                app.screen.search.value = "CPS 3320"
                await pilot.pause()
                await pilot.press("enter")
                await wait_for(pilot, lambda: app.screen.choices.has_focus)
                await pilot.press("space", "down", "down", "space", "tab", "enter")
                await pilot.pause()
                self.assertEqual(len(app.courses), 3)
                self.assertIs(app.focused, app.toggle)
                self.assertEqual(app.store.scans(), [])
                await pilot.press("tab", "tab", "enter", "8", "enter")
                self.assertEqual(app.seconds, 8)
                self.assertIs(app.focused, app.toggle)

        async def again():
            app = self.workspace()
            async with app.run_test(size=(80, 24)) as pilot:
                self.assertIs(app.focused, app.toggle)
                self.assertEqual((app.last_term, app.seconds), ("2027SPW", 8))
                await pilot.press("enter")
                await wait_for(pilot, lambda: app.checked)
                api = app.monitor.catalog
                api.search.assert_not_called()
                api.terms.assert_not_called()
                selected = api.section_batch.call_args.args[0]
                self.assertEqual({r["name"] for r in selected},
                                 {"CPS*4488*01", "CPS*3320*W01", "CPS*3320*W03"})
                self.assertEqual(app.events, [])
                await pilot.press("ctrl+c")
                await wait_for(pilot, lambda: app.stop_request is None)
                with collector_lock(self.db):
                    self.assertFalse(app.store.state()["running"])
                await pilot.press("ctrl+c")

        asyncio.run(first())
        asyncio.run(again())

    def test_running_edits_changes_and_remove_all(self):
        Store(self.db).save_selection(self.wenzhou[:1], "2027SPW")

        async def run():
            app = self.workspace("zh")
            async with app.run_test(size=(120, 32)) as pilot:
                await pilot.press("enter")
                await wait_for(pilot, lambda: app.checked)
                self.assertEqual(len(app.notes), 1)
                self.wenzhou[0].update(available=1, enrolled=23, status="Open", waitlisted=1, capacity=25)
                app.monitor.reschedule()
                await wait_for(pilot, lambda: app.events)
                activity = app.query_one("#activity-rows").content.plain
                for text in ("0 → 1", "24 → 23", "24 → 25", "Closed → Open", "候补"):
                    self.assertIn(text, activity)
                app.monitor.reschedule()
                await wait_for(pilot, lambda: len(app.store.scans()) >= 3)
                self.assertEqual(len(app.events), 1)
                self.assertEqual(len(app.notes), 1)
                await pilot.press("tab", "enter")
                await wait_for(pilot, lambda: bool(app.screen.terms))
                await pilot.press(*"cps3320", "enter")
                await wait_for(pilot, lambda: app.screen.choices.has_focus)
                await pilot.press("down", "space", "tab", "enter")
                await wait_for(pilot, lambda: len(app.monitor.catalog.section_batch.call_args.args[0]) == 2)
                self.assertEqual(app.state, "Running")
                await pilot.resize_terminal(64, 22)
                await pilot.press("tab", "enter")
                await pilot.pause()
                self.assertEqual(len(app.screen.results), 2)
                await pilot.press("tab", "tab", "space", "down", "space", "tab", "enter")
                await wait_for(pilot, lambda: app.stop_request is None)
                self.assertFalse(app.courses)
                self.assertTrue(app.toggle.disabled)
                self.assertIs(app.focused, app.edit)

        asyncio.run(run())

    def test_search_errors_and_late_response(self):
        async def run():
            app = self.workspace()
            async with app.run_test() as pilot:
                await pilot.press("enter")
                await wait_for(pilot, lambda: bool(app.screen.terms))
                await pilot.press(*"9999", "enter")
                await pilot.pause()
                self.assertIn("No matching sections", screen_text(app))
                release = Event()
                started = Event()

                def slow_search(*args):
                    started.set()
                    release.wait(2)
                    return self.wenzhou

                app.monitor.catalog.search.side_effect = slow_search
                await pilot.press("enter")
                await wait_for(pilot, started.is_set)
                await pilot.press("escape")
                release.set()
                await pilot.pause()
                self.assertIs(app.focused, app.edit)
                self.assertFalse(app.courses)

        asyncio.run(run())

    def test_terminal_closed_while_monitoring(self):
        Store(self.db).save_selection(self.wenzhou[:1], "2027SPW")

        async def run():
            app = self.workspace()
            async with app.run_test(size=(64, 22)) as pilot:
                await pilot.press("enter")
                await wait_for(pilot, lambda: app.checked)
                await pilot.press("tab", "tab", "tab")
                self.assertIs(app.focused, app.toggle)
                # Closing the terminal can tear down the widgets before the worker exits.
            self.assertFalse(app.monitor.active)
            with collector_lock(self.db):
                self.assertFalse(app.store.state()["running"])

        asyncio.run(run())

    def test_access_refusal_and_database_busy(self):
        Store(self.db).save_selection(self.wenzhou[:1], "2027SPW")

        async def run():
            app = self.workspace()
            app.monitor.catalog.section_batch.side_effect = CatalogError("Public catalog HTTP 403", halt=True)
            async with app.run_test() as pilot:
                with collector_lock(self.db):
                    await pilot.press("enter")
                    await wait_for(pilot, lambda: app.state == "Stopped")
                    self.assertIn("already running", app.problem)
                await pilot.pause(.25)
                await pilot.press("enter")
                await wait_for(pilot, lambda: "403" in app.problem)
                self.assertIsNone(app.stop_request)
                app.monitor.catalog.section_batch.assert_called_once()
                self.assertEqual(app.store.scans()[0]["status"], "error")

        asyncio.run(run())
