"""Offline integration checks. All database writes go to disposable copies."""
from contextlib import redirect_stderr, redirect_stdout
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from io import StringIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import omniscient
from catalog import Catalog, CatalogError, Reply, number, utcnow
from keanomniscient.samples import load_sample
from keanomniscient.scheduler import run_channels
from store import Store, CHANGE_FIELDS
from verify import page, row

SCOPE = {"terms": ["2027SPW"], "subjects": ["CPS"], "locations": []}


class ObserverTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = Path(folder.name) / "test.sqlite3"
        block = patch("requests.Session.request", side_effect=AssertionError("Unexpected network request"))
        self.request = block.start()
        self.addCleanup(block.stop)

    def tearDown(self):
        self.request.assert_not_called()

    def sample(self, name="cps"):
        load_sample(self.db, name)
        return Store(self.db)

    def test_samples_match_observations(self):
        store = self.sample()
        self.assertEqual(store.doctor()["counts"]["observations"], 428)
        self.assertEqual(store.summary()["covered"], 272)
        old = {r["section_id"]: r for r in store.frame(4)["sections"]}
        new = {r["section_id"]: r for r in store.frame(12)["sections"]}
        self.assertEqual((len(old), len(new)), (272, 156))
        actual = {sid: {k: [old[sid][k], record[k]] for k in CHANGE_FIELDS if old[sid][k] != record[k]}
                  for sid, record in new.items()}
        total, events = store.event_page()
        self.assertEqual(total, 40)
        self.assertEqual({e["section_id"]: e["changes"] for e in events},
                         {sid: changes for sid, changes in actual.items() if changes})
        self.assertTrue(all(e["previous_at"] == old[e["section_id"]]["observed_at"] for e in events))
        self.assertEqual(store.event_page(kind="no_seats")[0], 5)
        count, reopened = store.event_page(kind="seats_returned")
        self.assertEqual(count, 2)
        self.assertEqual({e["name"]: store.event_observation(e)["status"] for e in reopened},
                         {"CPS*4488*01": "Open", "CPS*3498*01": "Waitlisted"})
        self.assertTrue(all(e["changes"]["available"] == [0, 1] for e in reopened))
        self.assertEqual(store.watchlist(), [])

    def test_pulse_is_independent(self):
        store = self.sample("dec3")
        self.assertEqual(store.doctor()["counts"]["observations"], 375)
        self.assertEqual(store.summary()["covered"], 119)
        self.assertEqual(store.covered_open(), 55)
        self.assertEqual(store.latest_pulses()[0]["open_sections"], 119)
        self.assertEqual(store.summary()["changes"], 1)
        event, = store.events()
        self.assertEqual(event["name"], "CPS*1032*W14")
        self.assertEqual(event["changes"]["available"], [14, 15])

    def test_search_and_filters(self):
        store = self.sample()
        for name in ("CPS3320", "cps 3320", "CPS*3320", "CPS-3320"):
            count, results = store.latest(search=name)
            self.assertEqual(count, 6)
            self.assertEqual({r["course"] for r in results}, {"CPS*3320"})
        self.assertEqual(store.latest(search="CPS-3320-W01")[0], 1)
        self.assertEqual(store.latest(search="CPS*3320", term="2027SPW")[0], 4)
        self.assertGreater(store.latest(search="Microcomputer Applications")[0], 0)
        self.assertEqual(store.latest(search="%")[0], 0)
        self.assertEqual(store.event_page(search="_")[0], 0)
        self.assertEqual(store.latest(search="31979")[1][0]["name"], "CPS*3320*01")
        self.assertEqual(store.event_page(term="2027SPW")[0], 0)
        self.assertEqual(store.event_page(since="2026-12-02")[0], 0)
        self.assertEqual(store.event_page(kind="waitlist")[0], 11)
        first = store.event_page(limit=10)[1]
        other = store.event_page(limit=10, offset=10)[1]
        self.assertEqual(first + other, store.event_page(limit=20)[1])
        self.assertEqual(store.event_page(through=10)[0], 10)
        self.assertEqual(store.event_page(watched=True)[0], 0)
        entry = ("CPS*4488*01", "2027SP")
        store.watch_add(*entry)
        added = store.watchlist()[0]["added_at"]
        store.watch_add(*entry)
        self.assertEqual(store.watchlist()[0]["added_at"], added)
        self.assertEqual(store.event_page(watched=True, search="cps4488")[0], 1)
        section = store.latest(search="CPS4488")[1][0]
        for query in (section["section_id"], section["title"], "CPS-4488"):
            self.assertEqual(store.watched_sections(query)[0]["name"], entry[0])
        self.assertEqual(store.watched_sections("cps 4488")[0]["changed_at"],
                         store.event_page(search="cps4488")[1][0]["observed_at"])
        store.watch_remove(*entry)
        self.assertEqual(store.event_page(watched=True)[0], 0)

    def test_missing_time_coverage_and_return(self):
        store = Store(self.db)
        then = "2026-01-01T00:00:00.000+00:00"
        for n, names in enumerate([["A", "B"], ["A"], ["A"]]):
            scan = store.start(SCOPE)
            seen = set()
            baseline = store.baseline_ids(SCOPE, scan)
            store.record_page(scan, page(1, [row(i, then) for i in names]), baseline, seen, 2)
            if n == 1:
                store.fail(scan, "interrupted", 2)
                self.assertEqual(store.events(), [])
                continue
            store.finish(scan, [], 2, baseline, seen)
        event, = store.events()
        self.assertEqual(event["tags"], ["missing"])
        self.assertEqual(event["observed_at"], store.scans(limit=1)[0]["finished_at"])
        self.assertEqual(event["previous_at"], then)
        with store.connection() as conn:
            self.assertEqual(conn.execute("SELECT observed_at FROM events").fetchone()[0], event["observed_at"])
            conn.execute("UPDATE events SET observed_at=previous_at")  # KO-02A on-disk representation
        self.assertEqual(Store(self.db).event_page()[1][0]["observed_at"], event["observed_at"])
        self.assertEqual(store.latest(seat="open")[0], 1)
        self.assertEqual(store.latest(seat="missing")[1][0]["section_id"], "B")
        self.assertTrue(store.section_history("B")[0]["missing"])
        self.assertEqual(store.state()["covered"]["sections"], 1)
        self.assertEqual(store.summary()["cumulative"], 2)
        self.assertEqual(store.summary()["recent"], 0)
        self.assertEqual(store.covered_open(), 1)
        scan = store.start(SCOPE, "watch")
        store.record_page(scan, page(1, [row("B", utcnow())]), None, set(), 2)
        store.finish(scan, [], 2, None, set())
        self.assertEqual(store.latest(seat="missing")[0], 0)
        self.assertFalse(store.section_history("B")[0]["missing"])
        self.assertEqual(store.latest(seat="open")[0], 2)
        self.assertEqual(store.covered_open(), 1)

    def test_progress_is_cumulative(self):
        class FakeCatalog(Catalog):
            def guest_headers(self, scope):
                return {}

            def fetch_page(self, scope, headers, number):
                start = (number - 1) * 30
                meta = dict(total_pages=4, total_items=119, page_size=30, current_page=number)
                return page(number, [row(str(i), utcnow()) for i in range(start, min(119, start+30))], meta)

        catalog = FakeCatalog()
        self.addCleanup(catalog.close)
        log = []
        store = Store(self.db)
        omniscient.collect_round(store, catalog, SCOPE, 300, emit=log.append)
        self.assertIn("page 4/4 - 119/119 sections", "\n".join(log))
        self.assertEqual(store.scans()[0]["rows_seen"], 119)

    def test_watch_partial_failure_commits_first_result(self):
        class BrokenWatch(Catalog):
            def guest_headers(self, scope):
                self.requests += 1
                return {}

            def request(self, method, url, **kwargs):
                self.requests += 1
                if self.requests == 3:
                    raise CatalogError("connection failed")
                source = {"Id": "001", "TermId": "2027SPW", "CourseName": "CPS*3962",
                          "SectionNameDisplay": "CPS*3962*W01", "AreSeatCountsAvailable": True,
                          "Enrolled": 19, "Available": 1, "Capacity": 20}
                response = SimpleNamespace(headers={}, json=lambda: {"Sections": [source]})
                return Reply(response, utcnow(), utcnow(), 2)

        store = Store(self.db)
        for name in ("CPS*3962*W01", "CPS*4150*W01"):
            store.watch_add(name, "2027SPW")
        catalog = BrokenWatch()
        self.addCleanup(catalog.close)
        failed, delay = omniscient.watch_round(store, catalog, 120, emit=lambda _: None)
        self.assertEqual((failed, delay), (1, 300))
        scan, = store.scans()
        self.assertEqual((scan["status"], scan["rows_seen"], scan["rows_total"], scan["requests"]),
                         ("error", 1, 2, 3))
        self.assertEqual(store.latest()[1][0]["available"], 1)
        self.assertTrue(store.retry_at())

    def test_bad_counters(self):
        for raw in ["--1", "1.5", -1, True, 1e40, "9" * 100]:
            anomalies = []
            self.assertIsNone(number(raw, "A", "enrolled", anomalies))
            self.assertTrue(anomalies)
        self.assertEqual(number(-1, "A", "available", [], signed=True), -1)

    def cli(self, *args):
        stdout, stderr = StringIO(), StringIO()
        with (patch("sys.argv", ["keanomniscient", *args]), redirect_stdout(stdout), redirect_stderr(stderr),
              patch.dict(os.environ, {"KEANOMNISCIENT_DB": str(self.db)})):
            try:
                result = omniscient.main()
            except SystemExit as exc:
                result = exc.code
        return result, stdout.getvalue(), stderr.getvalue()

    def test_offline_cli_isolation(self):
        for command in ("catalog", "observe", "collect", "pulse", "watch", "serve"):
            options = ["--term", "2027SPW"] if command in ("observe", "collect", "pulse") else []
            self.assertEqual(self.cli("--sample", command, *options)[0], 2)
        self.assertEqual(self.cli("--db", str(self.db), "--sample")[0], 2)
        self.assertEqual(self.cli("--lang", "invalid")[0], 2)
        self.assertIn("缺少必填参数", self.cli("--lang", "zh", "collect")[2])
        self.assertIn("禁止采集", self.cli("--lang", "zh", "--sample", "observe")[2])
        self.assertIn("离线样本", self.cli("--lang", "zh", "--sample", "term", "--once")[1])
        self.assertIn("Changes 40", self.cli("--sample", "term", "--once")[1])
        self.assertIn("OpenSections 119", self.cli("--sample-dec3", "term", "--once")[1])
        self.assertEqual(json.loads(self.cli("--sample-dec3", "doctor")[1])["counts"]["events"], 1)
        self.assertFalse(self.db.exists())

    def test_serial_schedule(self):
        now = [0]
        history, snapshots = [], []

        def wait(duration):
            now[0] += duration

        def run(name):
            history.append((name, now[0]))
            wait(7)
            return 0, 10

        def check_cooldown():
            if len(history) == 3:
                raise KeyboardInterrupt
            if len(history) == 1:
                now[0] = max(now[0], 12)

        tasks = [("sweep", 10, 0, lambda: run("sweep")), ("watch", 10, 5, lambda: run("watch"))]
        with self.assertRaises(KeyboardInterrupt):
            run_channels(tasks, clock=lambda: now[0], wait=wait, check_cooldown=check_cooldown,
                         emit=lambda line: None, on_schedule=snapshots.append)
        self.assertEqual(history, [("sweep", 0), ("watch", 12), ("sweep", 19)])
        self.assertEqual(snapshots[0], {"sweep": 0, "watch": 5})
        self.assertEqual(snapshots[3], {"sweep": 17, "watch": None})
        self.assertEqual(snapshots[-1], {"sweep": 36, "watch": 29})

    def test_legacy_loopback_view(self):
        store = self.sample()
        with ThreadingHTTPServer(("127.0.0.1", 0), omniscient.handler_for(store)) as server:
            worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
            worker.start()
            try:
                def read(path):
                    conn = HTTPConnection(*server.server_address, timeout=4)
                    try:
                        conn.request("GET", path)
                        reply = conn.getresponse()
                        self.assertEqual(reply.status, 200)
                        body = reply.read()
                        return json.loads(body) if path.startswith("/api/") else body
                    finally:
                        conn.close()

                for path in ("/", "/style.css", "/app.js"):
                    self.assertTrue(read(path))
                self.assertEqual(len(read("/api/scans")["scans"]), 2)
                self.assertEqual(read("/api/state")["sections"], 272)
                self.assertEqual(len(read("/api/events")["events"]), 40)
                self.assertEqual(len(read("/api/frame?scan=12")["sections"]), 156)
                self.assertEqual(read("/api/history?scan=12&section=31979")[0]["section_id"], "31979")
            finally:
                server.shutdown()
                worker.join()

    def test_legacy_database(self):
        import sqlite3
        with sqlite3.connect(self.db) as db:
            db.execute("""CREATE TABLE scans (id INTEGER PRIMARY KEY, scope TEXT, status TEXT,
                          started_at TEXT, finished_at TEXT, retry_at TEXT, pages_done INTEGER,
                          pages_total INTEGER, rows_seen INTEGER, rows_total INTEGER, requests INTEGER,
                          error TEXT, page_timings TEXT)""")
            db.execute("INSERT INTO scans(id, scope, status) VALUES (7, '{}', 'ok')")
        db.close()
        store = Store(self.db)
        self.assertEqual(store.scans()[0]["kind"], "sweep")
        self.assertEqual(store.frame(7)["sections"], [])
        self.assertEqual(store.doctor()["integrity"], "ok")

    def test_local_watch_commands(self):
        self.assertEqual(self.cli("watch", "--add", "  ", "--term", "2027sp")[0], 2)
        self.assertEqual(self.cli("watch", "--add", " cps*4488*01 ", "--term", "2027sp")[0], 0)
        self.assertIn("CPS*4488*01\t2027SP", self.cli("watch", "--list")[1])
        self.assertEqual(self.cli("watch", "--remove", "cps*4488*01")[0], 0)
        self.assertEqual(self.cli("watch", "--list")[1], "")
