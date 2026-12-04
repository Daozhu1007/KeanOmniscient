"""Offline checks for the observer and terminal workspace. Run: python verify.py

Every check uses a temporary SQLite file and stubbed catalog replies; no network
requests are made and no production data is touched.
"""

from asyncio import run
from datetime import datetime, timedelta, timezone
from io import StringIO
from pathlib import Path
from runpy import run_module
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

import omniscient
from catalog import Catalog, CatalogError, Page, Reply, utcnow
from omniscient import page_meta_stub
from store import Store


def check(name, condition, detail=""):
    print(("PASS " if condition else "FAIL ") + name + (f" - {detail}" if detail else ""))
    if not condition:
        raise SystemExit(1)


def row(section_id, observed_at, **overrides):
    values = dict(section_id=section_id, term="2027SPW", term_name="Spring", course="CPS*3962",
                  name=section_id, title="Title", location="WKU", location_name="WKU",
                  status="Open", seat_counts="reported", enrolled=1, available=19,
                  capacity=20, waitlisted=0, observed_at=observed_at)
    values.update(overrides)
    return values


def page(number, rows, meta=None):
    return Page(number, rows, {"page": number, "rows": len(rows), "observed_at": utcnow(),
                               "rtt_ms": 1}, meta or page_meta_stub(rows))


def pulse_page(observed_at, items, opened, waitlisted):
    meta = page_meta_stub([])
    meta.update(total_items=items, total_pages=1, open_sections=opened,
                open_and_waitlisted=waitlisted)
    return Page(1, [], {"observed_at": observed_at, "rtt_ms": 1, "page": 1, "rows": 0}, meta)


async def verify_terminal(db, scope, t0, t1):
    from rich.console import Console
    from textual.command import CommandPalette
    from textual.widgets import Button

    from keanomniscient.screens import Details, ObservationForm, local_time
    from keanomniscient.tui import Workspace

    app = Workspace(db)
    store = app.store
    with patch("requests.Session.request") as request:
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.press("/")
            check("slash discovers commands", isinstance(app.screen, CommandPalette))
            await pilot.press("escape", "enter")
            check("Enter opens section history", isinstance(app.screen, Details))
            output = StringIO()
            Console(file=output, width=90).print(app.screen.body)
            written = store.events(section="A", limit=1)[0]["created_at"]
            check("history renders all three event timestamps",
                  all(local_time(stamp, full=True) in output.getvalue() for stamp in (t0, t1, written)))
            await pilot.press("escape")

            scan = store.start(scope)
            store.record_page(scan, page(1, [row("B", utcnow())]), None, set(), 1)
            store.finish(scan, [], 1, None, set())
            await pilot.press("f5")
            table = app.query_one("#section-table")
            check("refresh keeps the selected section", table.selected_key() == "A" and table.cursor_row == 1)

            await pilot.press("2", "3", "4")
            check("keyboard view switches keep the requested tab", app.query_one("#views").active == "collector")
            await pilot.click("#start-collection")
            await pilot.pause()
            check("collection settings open", isinstance(app.screen, ObservationForm))
            submit = app.screen.query_one("#submit-plan", Button)
            check("collection form fits an 80×24 terminal", 0 < submit.region.height and submit.region.bottom <= 24)
            check("launch and configuration send no catalog requests", request.call_count == 0)

            scan = store.start(scope, kind="pulse")
            future = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(timespec="milliseconds")
            store.fail(scan, "429", 1, future)
            with patch.object(omniscient, "cooldown", wraps=omniscient.cooldown) as cooldown:
                submit.press()
                for _ in range(40):
                    if cooldown.called:
                        break
                    await pilot.pause(0.05)
                check("collection reached cooldown", cooldown.called, app.collector_result)
                try:
                    with omniscient.collector_lock(db):
                        check("collection holds the database lock during cooldown", False)
                except omniscient.CollectorBusy:
                    check("collection holds the database lock during cooldown", True)
            await pilot.press("ctrl+c")
            for _ in range(40):
                if app.collector is None:
                    break
                await pilot.pause(0.05)
            with omniscient.collector_lock(db):
                check("stop releases the lock without bypassing cooldown",
                      request.call_count == 0 and app.collector is None and store.retry_at() == future)


def main():
    with TemporaryDirectory() as folder:
        db = Path(folder) / "verify.sqlite3"
        store = Store(db)
        scope = {"terms": ["2027SPW"], "subjects": ["CPS"], "locations": []}
        now = datetime.now(timezone.utc)
        t0 = (now - timedelta(minutes=5)).isoformat(timespec="milliseconds")
        t1 = (now - timedelta(minutes=1)).isoformat(timespec="milliseconds")

        # 1. Filter after ranking: a section that is now full must not appear as open.
        scan = store.start(scope)
        store.record_page(scan, page(1, [row("A", t0, available=8)]), None, set(), 1)
        store.finish(scan, [], 1, None, set())
        scan = store.start(scope)
        store.record_page(scan, page(2, [row("A", t1, available=0, status="Waitlisted")]), None, set(), 1)
        store.finish(scan, [], 1, None, set())
        _, open_rows = store.latest(seat="open")
        _, full_rows = store.latest(seat="full")
        check("latest filters after ranking", not open_rows and len(full_rows) == 1
              and full_rows[0]["available"] == 0)

        # 2. Pulse emits for an open+waitlist-only change, with direction tags.
        first = store.start(scope, kind="pulse")
        second = store.start(scope, kind="pulse")
        store.record_pulse(first, scope, pulse_page(t0, 10, 5, 5), 2)
        count = store.record_pulse(second, scope, pulse_page(t1, 10, 5, 6), 2)
        pulse_catalog = SimpleNamespace(requests=7)

        def pulse_with_retry(scope):
            pulse_catalog.requests += 3
            return pulse_page(utcnow(), 10, 5, 6), {}

        pulse_catalog.pulse = pulse_with_retry
        failed, _ = omniscient.pulse_round(store, pulse_catalog, scope, 300)
        events = store.events(section="")
        wait_events = [event for event in store.events(limit=20) if "SCOPE PULSE" in event["name"]]
        latest_pulse_event = wait_events[0] if wait_events else None
        check("pulse detects waitlist-only change", count == 1 and len(events) >= 1)
        check("pulse tags have direction", latest_pulse_event is not None
              and "pulse_wait_up" in latest_pulse_event["tags"]
              and "open_and_waitlisted" in latest_pulse_event["changes"])
        latest_pulse, changed_pulse = store.scans(limit=2)
        check("pulse event count is real", changed_pulse["events"] == 1 and latest_pulse["events"] == 0)
        check("pulse stores actual requests", failed == 0 and latest_pulse["requests"] == 3)

        # 3. A cooldown earned in one scope gates every channel.
        other = {"terms": ["2027SP"], "subjects": [], "locations": []}
        future = (datetime.now(timezone.utc) + timedelta(seconds=42)).isoformat(timespec="milliseconds")
        blocked = store.start(other, kind="pulse")
        store.fail(blocked, "429", 1, future)
        check("cooldown is global", store.retry_at() == future
              and store.retry_at(store.scope_key(scope)) is None)
        slept = []
        original_sleep = omniscient.sleep
        omniscient.sleep = slept.append
        try:
            omniscient.cooldown(store)
        finally:
            omniscient.sleep = original_sleep
        check("cooldown actually sleeps", 30 < slept[0] <= 42, f"{slept[0]:.1f}s")

        # 4. A section repeated on a later page is rejected before commit.
        class DuplicateCatalog(Catalog):
            def guest_headers(self, scope):
                return {}

            def fetch_page(self, scope, headers, number, strict=True):
                meta = page_meta_stub([])
                meta.update(total_pages=2, total_items=2, page_size=1, current_page=number)
                return page(number, [row("A", utcnow())], meta)

        try:
            list(DuplicateCatalog().iter_pages(scope))
            duplicate_ok = False
        except CatalogError as exc:
            duplicate_ok = "twice across pages" in str(exc)
        check("cross-page duplicate rejected", duplicate_ok)

        # 5. watch uses one token request plus one per section, and keeps anomalies.
        class WatchCatalog(Catalog):
            def __init__(self):
                super().__init__()
                self.requests = 0

            def guest_headers(self, scope):
                self.requests += 1
                return {}

            def request(self, method, url, **kwargs):
                self.requests += 1
                source = {"Id": "B", "TermId": "2027SPW", "CourseName": "CPS*3962",
                          "SectionNameDisplay": "B", "AreSeatCountsAvailable": True,
                          "Enrolled": "bad", "Available": 3, "Capacity": 20}
                reply = Reply.__new__(Reply)
                reply.response = SimpleNamespace(headers={}, json=lambda: {"Sections": [source]})
                reply.started_at = reply.observed_at = utcnow()
                reply.elapsed_ms = 1
                return reply

        watch_catalog = WatchCatalog()
        result = watch_catalog.watch([("B", "2027SPW"), ("C", "2027SPW")])
        check("watch request budget", watch_catalog.requests == 3 and len(result) == 2)
        check("watch keeps anomalies", result[0][4] and result[0][4][0].reason == "invalid_integer")

        # 6. observe drives both channels with one catalog and no extra requests.
        with store.connection() as conn:
            conn.execute("UPDATE scans SET retry_at = NULL")
        store.watch_add("B", "2027SPW")
        observed = []
        catalog = SimpleNamespace(gap=5.0)
        original_pulse = omniscient.pulse_round
        original_watch = omniscient.watch_round
        calls = []

        def fake_pulse(store_arg, catalog_arg, scope_arg, interval, *, emit):
            check("observe uses the experiment pulse scope", scope_arg == scope)
            observed.append(("pulse", catalog_arg, interval))
            return 0, interval

        def fake_watch(store_arg, catalog_arg, interval, *, emit):
            observed.append(("watch", catalog_arg, interval))
            return 0, interval

        clock = [1000.0]

        def breaking_sleep(seconds):
            clock[0] += seconds
            calls.append(seconds)
            if len(calls) >= 3:
                raise KeyboardInterrupt

        original_monotonic = omniscient.monotonic
        omniscient.pulse_round = fake_pulse
        omniscient.watch_round = fake_watch
        omniscient.sleep = breaking_sleep
        omniscient.monotonic = lambda: clock[0]
        try:
            try:
                omniscient.observe(store, catalog, SimpleNamespace(
                    terms=["2027SPW"], subjects=["CPS"], locations=[],
                    sweep_interval=0, pulse_interval=300, watch_interval=120, gap=5))
            except KeyboardInterrupt:
                pass
        finally:
            omniscient.pulse_round = original_pulse
            omniscient.watch_round = original_watch
            omniscient.sleep = original_sleep
            omniscient.monotonic = original_monotonic
        check("observe shares one catalog", [item[0] for item in observed] == ["pulse", "watch"]
              and all(item[1] is catalog for item in observed), str(observed))

        # 7. Ctrl+C finalizes an active scan, closes the session and releases the lock.
        cli = ["omniscient.py", "--db", str(db)]
        with (
            patch("sys.argv", [*cli, "observe", "--term", "2027SPW"]),
            patch("requests.Session.request", side_effect=KeyboardInterrupt),
            patch("requests.Session.close") as close,
        ):
            try:
                run_module("omniscient", run_name="__main__")
            except SystemExit as exc:
                exit_code = exc.code
            else:
                exit_code = None
        interrupted = store.scans(limit=1)[0]
        with omniscient.collector_lock(db):
            check("observe exits cleanly on Ctrl+C", exit_code == 130 and close.call_count == 1
                  and interrupted["status"] == "error" and interrupted["error"] == "Collector stopped"
                  and not store.state()["running"])

        # 8. An access denial ends every continuous mode after the failed request.
        for command, options, kind in (
            ("collect", ["--term", "2027SPW", "--rounds", "0"], "sweep"),
            ("pulse", ["--term", "2027SPW", "--rounds", "0"], "pulse"),
            ("watch", ["--poll", "--rounds", "0"], "watch"),
            ("observe", ["--term", "2027SPW"], "sweep"),
        ):
            headers = {"Retry-After": "60"} if command == "observe" else {}
            reply = SimpleNamespace(status_code=403, headers=headers)
            with (
                patch("sys.argv", [*cli, command, *options]),
                patch("requests.Session.request", return_value=reply) as request,
                patch.object(omniscient, "sleep", side_effect=AssertionError("waited after access denial")),
            ):
                exit_code = omniscient.main()
            rejected = store.scans(limit=1)[0]
            check(f"{command} stops on HTTP 403", exit_code == 1 and request.call_count == 1
                  and rejected["kind"] == kind and rejected["status"] == "error"
                  and rejected["requests"] == 1 and rejected["error"] == "Public catalog HTTP 403"
                  and bool(rejected["retry_at"]) == bool(headers))

        run(verify_terminal(db, scope, t0, t1))

    print("all deterministic checks passed")


if __name__ == "__main__":
    main()
