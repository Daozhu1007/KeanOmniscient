"""Serialize the course picker and monitoring on one interruptible guest session."""
import asyncio
from contextlib import ExitStack, nullcontext
from datetime import datetime, timezone
from threading import Event
from time import monotonic

from catalog import CatalogError, MonitorCatalog, PAGE_SIZE
from omniscient import CollectorBusy, collector_lock, failure_delay, observe, retry_stamp
from .queries import parse_time


class Monitor:
    def __init__(self, store):
        self.store = store
        self.catalog = MonitorCatalog()
        self.gate = asyncio.Lock()
        self.wake = asyncio.Event()
        self.cancel_batch = Event()
        self.active = False
        self.denied = None
        self.term_cache = []
        self.closing = Event()
        self.last_batch_id = None
        self.next_check = None

    def reschedule(self):
        self.cancel_batch.set()
        self.wake.set()

    def close(self):
        self.closing.set()
        self.reschedule()
        self.catalog.close()

    def cooldown(self):
        deadline = parse_time(self.store.retry_at())
        if deadline and deadline > datetime.now(timezone.utc):
            return deadline
        return None

    def failure(self, exc):
        self.catalog.headers = None
        if exc.halt and self.active:
            self.denied = exc
            self.reschedule()
        if not exc.halt or exc.retry_after:
            return retry_stamp(failure_delay(0, exc))
        return None

    async def call(self, cancel, operation, *args):
        """Caller holds the gate. Never run requests or their retry waits on the UI thread."""
        def pause(seconds):
            if self.closing.is_set() or cancel.wait(seconds):
                raise InterruptedError

        self.catalog.pause = pause
        pause(0)
        # A cancelled asyncio worker doesn't cancel an in-flight requests call.
        # Keep the gate and the database lock until that thread leaves the session.
        task = asyncio.create_task(asyncio.to_thread(operation, *args))
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            cancel.set()
            try:
                await task
            except InterruptedError:
                pass
            raise

    async def lookup(self, cancel, operation, *args):
        async with self.gate:
            with nullcontext() if self.active else collector_lock(self.store.path):
                if self.denied:
                    raise self.denied
                if deadline := self.cooldown():
                    raise CatalogError(f"Catalog cooldown until {deadline.astimezone():%H:%M:%S}")
                before = self.catalog.requests
                try:
                    return await self.call(cancel, operation, *args)
                except CatalogError as exc:
                    until = self.failure(exc)
                    if until:
                        scope = {"terms": list(args[:1]), "subjects": [], "locations": []}
                        scan = self.store.start(scope, kind="lookup")
                        self.store.fail(scan, str(exc), self.catalog.requests - before, until)
                        if self.active:
                            self.reschedule()
                    raise

    async def terms(self, cancel):
        if not self.term_cache:
            self.term_cache = await self.lookup(cancel, self.catalog.terms)
        return self.term_cache

    async def search(self, term, keyword, cancel):
        return await self.lookup(cancel, self.catalog.search, term, keyword)

    async def run_plan(self, plan, stop):
        """Give the CLI scheduler exclusive use of the same paced guest client."""
        def collect():
            try:
                return observe(self.store, self.catalog, plan, pause=self.catalog.pause,
                               emit=lambda message: None)
            except CollectorBusy as error:
                # CollectorBusy derives from SystemExit in the CLI. A child
                # asyncio task must not propagate SystemExit to the event loop.
                raise CatalogError(str(error)) from error

        async with self.gate:
            try:
                if await self.call(stop, collect):
                    raise CatalogError("At least one channel is required")
            except InterruptedError:
                if not stop.is_set():
                    raise
            finally:
                # Sweeps replace guest cookies. The next picker must renew its token.
                self.catalog.headers = None

    def poll(self, entries):
        """Persist one batch. A partial response is not evidence that a class disappeared."""
        scope = {"terms": sorted({row["term"] for row in entries}), "subjects": [], "locations": []}
        before = self.catalog.requests
        scan = self.store.start(scope, kind="watch")
        try:
            resolved = []
            for row in entries:
                if not row["section_id"]:
                    # A pre-upgrade CLI watch may have no observation from which to get its ID.
                    matches = self.catalog.search(row["term"], row["name"])
                    if len(matches) != 1 or matches[0]["name"] != row["name"]:
                        continue
                    row = matches[0]
                    self.store.bind_watch(row)
                resolved.append(row)
            page = self.catalog.section_batch(resolved) if resolved else None
            seen = set()
            requests = self.catalog.requests - before
            changes = self.store.record_page(scan, page, None, seen, requests) if page else 0
            self.store.finish(scan, [page.timing] if page else [], requests, None, seen, rows_total=len(entries))
            self.last_batch_id = scan
            missing = {(r["name"], r["term"]) for r in entries} - {
                (r["name"], r["term"]) for r in resolved if r["section_id"] in seen}
            return page.timing["observed_at"] if page else None, missing, changes
        except InterruptedError:
            self.store.cancel(scan, self.catalog.requests - before)
            raise
        except CatalogError as exc:
            until = retry_stamp(failure_delay(0, exc)) if not exc.halt or exc.retry_after else None
            self.store.fail(scan, str(exc), self.catalog.requests - before, until)
            raise
        except BaseException:
            self.store.fail(scan, "Collector stopped", self.catalog.requests - before)
            raise

    async def wait(self, seconds):
        if seconds > 0:
            try:
                await asyncio.wait_for(self.wake.wait(), seconds)
            except asyncio.TimeoutError:
                pass

    async def run(self, stop, notify):
        # Hold the process lock even while resting between requests or cooling down.
        # An already-open picker may still be completing its last lookup on startup.
        with ExitStack() as resources:
            async with self.gate:
                if stop.is_set():
                    return
                resources.enter_context(collector_lock(self.store.path))
                self.store.abandon_incomplete(stale_seconds=600)
                self.active = True
            try:
                await self.loop(stop, notify)
            finally:
                async with self.gate:
                    self.active = False
                    self.denied = None

    async def loop(self, stop, notify):
        unavailable = set()
        notify("Running")
        while not stop.is_set():
            if self.denied:
                raise self.denied
            self.wake.clear()
            self.cancel_batch = Event()
            if deadline := self.cooldown():
                notify("Cooldown", problem=f"Catalog cooldown until {deadline.astimezone():%H:%M:%S}")
                await self.wait((deadline - datetime.now(timezone.utc)).total_seconds())
                continue
            started = monotonic()
            self.next_check = None
            rows = self.store.monitor_courses()
            if not rows:
                return
            unavailable.intersection_update((row["name"], row["term"]) for row in rows)
            for offset in range(0, len(rows), PAGE_SIZE):
                batch = rows[offset:offset + PAGE_SIZE]
                async with self.gate:
                    if stop.is_set() or self.wake.is_set() or self.cooldown():
                        break
                    try:
                        checked, missing, changes = await self.call(self.cancel_batch, self.poll, batch)
                    except InterruptedError:
                        break
                    except CatalogError as exc:
                        self.failure(exc)
                        if exc.halt:
                            raise
                        break
                # Edits may arrive during a request. Publish any committed changes
                # before switching to the new selection on the next iteration.
                unavailable.difference_update((row["name"], row["term"]) for row in batch)
                unavailable.update(missing)
                if self.wake.is_set():
                    unavailable.intersection_update((r["name"], r["term"]) for r in self.store.monitor_courses())
                elif offset + PAGE_SIZE >= len(rows):
                    _, interval = self.store.monitor_settings()
                    self.next_check = max(started + interval, self.catalog.last_request + self.catalog.gap)
                notify("Running", checked=checked, unavailable=unavailable.copy(), changed=bool(changes),
                       problem="Some sections were not returned. Last known values shown." if unavailable else "")
            else:
                if stop.is_set():
                    return
                if self.next_check is not None:
                    await self.wait(self.next_check - monotonic())
