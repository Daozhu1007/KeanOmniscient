"""Targeted guest requests, repeat polling and SQLite compatibility."""
import asyncio
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from catalog import (ADVANCED_SEARCH, SEARCH_CRITERIA, CatalogError, MonitorCatalog,
                     Reply, course_keyword, course_matches, utcnow)
from keanomniscient.collector_ui import Monitor
from keanomniscient.queries import parse_time
from omniscient import collector_lock
from store import Store
from verify import page, row


def listing(ids, *, total=None, index=1):
    count = len(ids) if total is None else total
    sections = [dict(Id=str(sid), TermId="2027SPW", CourseName="CPS*3320",
                     SectionNameDisplay=f"CPS*3320*W{sid:02}", AreSeatCountsAvailable=True,
                     Available=0, Enrolled=24, Capacity=24) for sid in ids]
    return dict(Sections=sections, TotalItems=count, CurrentPageIndex=index, PageSize=30,
                TotalPages=(count+29)//30, TypeOfSearchResultView="SectionListing")


def reply(data):
    return Reply(SimpleNamespace(headers={}, json=lambda: data), utcnow(), utcnow(), 10)


def choice(i):
    return row(str(i), utcnow(), course="CPS*3320", name=f"CPS*3320*W{i:02}")


class MonitorTests(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "test.sqlite3"
        block = patch("requests.Session.request", side_effect=AssertionError("Unexpected network"))
        self.request = block.start()
        self.addCleanup(block.stop)

    def tearDown(self):
        self.request.assert_not_called()

    def test_keyword_and_numeric_course_search(self):
        self.assertEqual(course_keyword(" cps "), "CPS")
        self.assertEqual(course_keyword("MATH"), "MATH")
        self.assertTrue(course_matches(choice(1), "CPS"))
        self.assertFalse(course_matches(choice(1), "CP"))
        self.assertFalse(course_matches(choice(1), "MATH"))
        self.assertFalse(course_keyword("CPS*"))
        for value in ("CPS 3320", "cps3320", "CPS*3320", "CPS-3320"):
            self.assertEqual(course_keyword(value), "CPS*3320")
        for value in ("CPS*3320*W01", "cps-3320-w01", "CPS3320W01"):
            self.assertEqual(course_keyword(value), "CPS*3320*W01")
        self.assertTrue(course_matches(choice(1), "3320"))
        self.assertFalse(course_matches(choice(1), "1"))
        self.assertFalse(course_matches(choice(1), "CPS*3320*W02"))
        self.assertFalse(course_keyword("  "))

    def test_subject_filter_on_every_page_and_across_terms(self):
        client = MonitorCatalog()
        self.addCleanup(client.close)
        client.guest_headers = Mock(return_value={"guest": "test"})
        last = listing([31], total=31, index=2)
        last["Sections"][0].update(CourseName="CPS*4488", SectionNameDisplay="CPS*4488*W01")
        math = listing([32])
        math["Sections"][0].update(TermId="2027SP", CourseName="MATH*1010", SectionNameDisplay="MATH*1010*01")
        client.request = Mock(side_effect=[
            reply(listing(range(1, 31), total=31)), reply(last), reply(math),
        ])
        found = client.search("2027SPW", " cps ")
        self.assertEqual([r["section_id"] for r in found], [str(i) for i in range(1, 32)])
        other, = client.search("2027SP", "MATH")
        self.assertEqual((other["term"], other["course"]), ("2027SP", "MATH*1010"))
        queries = [call.kwargs["json"] for call in client.request.call_args_list]
        self.assertEqual([(q["terms"], q["subjects"], q["pageNumber"]) for q in queries], [
            (["2027SPW"], ["CPS"], 1), (["2027SPW"], ["CPS"], 2), (["2027SP"], ["MATH"], 1),
        ])
        for query in queries:
            self.assertNotIn("keyword", query)

    def test_exact_queries_filter_other_numbers_subjects_and_sections(self):
        client = MonitorCatalog()
        self.addCleanup(client.close)
        client.guest_headers = Mock(return_value={"guest": "test"})
        mixed = listing([1, 2, 3, 4])
        mixed["Sections"][2].update(CourseName="MATH*3320", SectionNameDisplay="MATH*3320*W01")
        mixed["Sections"][3].update(CourseName="CPS*33201", SectionNameDisplay="CPS*33201*W01")
        client.request = Mock(return_value=reply(mixed))
        for query, ids in (("3320", ["1", "2", "3"]), ("CPS3320", ["1", "2"]), ("CPS*3320*W01", ["1"])):
            rows = client.search("2027SPW", query)
            self.assertEqual([r["section_id"] for r in rows], ids)
            criteria = client.request.call_args.kwargs["json"]
            self.assertEqual(criteria["keyword"], course_keyword(query))
            self.assertEqual(criteria["subjects"], [])

    def test_guest_session_pagination_and_exact_ids(self):
        client = MonitorCatalog()
        self.addCleanup(client.close)
        client.guest_headers = Mock(return_value={"guest": "test"})
        client.request = Mock(side_effect=[
            reply({"Terms": [{"Item1": "2027SPW", "Item2": "Spring 2027 Wenzhou"}]}),
            reply(listing(range(1, 31), total=31)), reply(listing([31], total=31, index=2)),
            reply(listing([31, 1])), reply(listing([19])),
        ])
        self.assertEqual(client.terms(), [("2027SPW", "Spring 2027 Wenzhou")])
        found = client.search("2027SPW", "CPS*3320")
        self.assertEqual(len(found), 31)
        pair = [found[0], found[-1]]
        result = client.section_batch(pair)
        self.assertEqual({r["section_id"] for r in result.rows}, {"1", "31"})
        calls = client.request.call_args_list
        self.assertEqual(calls[0].args, ("GET", ADVANCED_SEARCH))
        self.assertEqual(calls[1].args, ("POST", SEARCH_CRITERIA))
        self.assertEqual(calls[1].kwargs["json"]["keyword"], "CPS*3320")
        self.assertEqual(calls[2].kwargs["json"]["pageNumber"], 2)
        self.assertEqual(calls[3].kwargs["json"]["sectionIds"], ["1", "31"])
        self.assertNotIn("keyword", calls[3].kwargs["json"])
        with self.assertRaises(CatalogError):
            client.section_batch(pair)
        for invalid in ([], found, [found[0], found[0]]):
            with self.assertRaises(ValueError):
                client.section_batch(invalid)
        client.guest_headers.assert_called_once()

    def test_single_lock_and_30_per_batch(self):
        store = Store(self.path)
        store.save_selection([choice(i) for i in range(1, 63)], "2027SPW")
        monitor = Monitor(store)
        self.addCleanup(monitor.close)
        calls = []

        def fetch(entries):
            calls.append([r["section_id"] for r in entries])
            return page(1, [choice(int(sid)) for sid in calls[-1]])

        monitor.catalog.section_batch = fetch
        stop = Event()

        def notify(state, **updates):
            if len(calls) == 3:
                stop.set()
                monitor.reschedule()

        asyncio.run(asyncio.wait_for(monitor.run(stop, notify), 3))
        self.assertEqual(list(map(len, calls)), [30, 30, 2])
        self.assertEqual(set(sum(calls, [])), {str(i) for i in range(1, 63)})
        self.assertEqual(store.doctor()["counts"]["observations"], 62)
        with collector_lock(self.path):
            self.assertFalse(store.scans()[0]["events"])

    def test_unreturned_section_is_not_empty_or_missing(self):
        store = Store(self.path)
        store.save_selection([choice(1), choice(2)], "2027SPW")
        monitor = Monitor(store)
        self.addCleanup(monitor.close)
        monitor.catalog.section_batch = Mock(side_effect=[page(1, [choice(1), choice(2)]), page(1, [choice(1)])])
        monitor.poll(store.monitor_courses())
        last = store.monitor_courses()
        _, missing, count = monitor.poll(last)
        self.assertEqual(count, 0)
        self.assertEqual(missing, {("CPS*3320*W02", "2027SPW")})
        self.assertEqual(store.monitor_courses()[1]["available"], 19)
        self.assertFalse(store.events())

    def test_legacy_watch_upgrade_and_resolution(self):
        with sqlite3.connect(self.path) as conn:
            conn.execute("""CREATE TABLE watchlist(name TEXT, term TEXT, note TEXT,
                         added_at TEXT, PRIMARY KEY(name,term))""")
            conn.execute("INSERT INTO watchlist VALUES ('CPS*3320*W01','2027SPW','keep','old')")
        store = Store(self.path)
        monitor = Monitor(store)
        self.addCleanup(monitor.close)
        monitor.catalog.search = Mock(return_value=[choice(1)])
        monitor.catalog.section_batch = Mock(side_effect=lambda r: page(1, [choice(1)]))
        for _ in range(2):
            monitor.poll(store.monitor_courses())
        monitor.catalog.search.assert_called_once_with("2027SPW", "CPS*3320*W01")
        store.save_selection(store.monitor_courses(), "2027SPW")
        entry, = store.watchlist()
        self.assertEqual((entry["note"], entry["added_at"], entry["target_id"]), ("keep", "old", "1"))
        self.assertEqual(store.doctor()["integrity"], "ok")

    def test_retry_after_gates_both_picker_and_monitor(self):
        store = Store(self.path)
        store.save_selection([choice(1)], "2027SPW")
        monitor = Monitor(store)
        self.addCleanup(monitor.close)
        monitor.catalog.section_batch = Mock(side_effect=CatalogError("HTTP 429", retry_after=650))
        stop = Event()

        def notify(state, **updates):
            if state == "Cooldown":
                stop.set()
                monitor.reschedule()

        async def run():
            await asyncio.wait_for(monitor.run(stop, notify), 2)
            with self.assertRaisesRegex(CatalogError, "cooldown"):
                await monitor.terms(Event())

        asyncio.run(run())
        self.assertGreater((parse_time(store.retry_at()) - datetime.now(timezone.utc)).total_seconds(), 640)
        self.assertEqual(store.scans()[0]["status"], "error")
        monitor.catalog.section_batch.assert_called_once()

    def test_denied_lookup_stops_active_monitor(self):
        store = Store(self.path)
        store.save_selection([choice(1)], "2027SPW")
        monitor = Monitor(store)
        self.addCleanup(monitor.close)
        monitor.catalog.section_batch = Mock(return_value=page(1, [choice(1)]))
        monitor.catalog.search = Mock(side_effect=CatalogError("HTTP 403", halt=True))

        async def run():
            checked = asyncio.Event()

            def notify(state, **updates):
                if updates.get("checked"):
                    checked.set()

            task = asyncio.create_task(monitor.run(Event(), notify))
            await asyncio.wait_for(checked.wait(), 2)
            with self.assertRaises(CatalogError):
                await monitor.search("2027SPW", "CPS*3320", Event())
            with self.assertRaisesRegex(CatalogError, "403"):
                await asyncio.wait_for(task, 2)

        asyncio.run(run())
        monitor.catalog.section_batch.assert_called_once()
        self.assertFalse(monitor.active)

    def test_lookup_backoff_snapshot_and_recovery(self):
        store = Store(self.path)
        store.save_selection([choice(1)], "2027SPW")
        monitor = Monitor(store)
        self.addCleanup(monitor.close)
        monitor.catalog.terms = Mock(side_effect=CatalogError("Catalog connection failed"))
        monitor.catalog.section_batch = Mock(return_value=page(1, [choice(1)]))
        states = []
        stop = Event()

        def notify(state, **updates):
            states.append(state)
            if state == "Cooldown":
                monitor.catalog.section_batch.assert_not_called()
            if updates.get("checked"):
                stop.set()
                monitor.reschedule()

        async def run():
            with self.assertRaisesRegex(CatalogError, "connection failed"):
                await monitor.terms(Event())
            self.assertTrue(monitor.cooldown())
            # Advance the saved deadline after the monitor enters its cooldown.
            async def expire(seconds):
                self.assertGreater(seconds, 290)
                with store.connection() as conn:
                    conn.execute("UPDATE scans SET retry_at = ? WHERE kind='lookup'", (utcnow(),))

            monitor.wait = expire
            await asyncio.wait_for(monitor.run(stop, notify), 2)

        asyncio.run(run())
        self.assertEqual(states, ["Running", "Cooldown", "Running"])
        monitor.catalog.section_batch.assert_called_once()
        self.assertEqual(store.scans()[0]["status"], "ok")

    def test_stop_during_request_spacing_is_not_an_error(self):
        store = Store(self.path)
        store.save_selection([choice(1)], "2027SPW")
        monitor = Monitor(store)
        self.addCleanup(monitor.close)
        stop = Event()
        waiting = Event()

        def batch(rows):
            waiting.set()
            monitor.catalog.pause(10)
            self.fail("A cancelled batch must not fetch the next page")

        monitor.catalog.section_batch = batch

        async def run():
            task = asyncio.create_task(monitor.run(stop, lambda *a, **kw: None))
            self.assertTrue(await asyncio.to_thread(waiting.wait, 2))
            stop.set()
            monitor.reschedule()
            await asyncio.wait_for(task, 2)

        asyncio.run(run())
        record, = store.scans()
        self.assertEqual(record["status"], "cancelled")
        self.assertFalse(record["error"])
        self.assertIsNone(store.retry_at())
        self.assertFalse(store.events())
