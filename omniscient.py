"""Command line entry point: collect, pulse, watch, inspect and render KeanOmniscient."""

import argparse
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
import json
from math import isfinite
import os
from pathlib import Path
import re
import sqlite3
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from urllib.parse import parse_qs, urlsplit

from catalog import (Catalog, CatalogError, DEFAULT_REQUEST_GAP_SECONDS,
                     MIN_REQUEST_GAP_SECONDS, Page)
from store import Store
from keanomniscient.i18n import Translator
from keanomniscient.scheduler import INTERVALS as OBSERVATION_INTERVALS, run_channels


ROOT = Path(__file__).resolve().parent
DEFAULT_DB = ROOT / "data" / "observations.sqlite3"
STATIC = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
}


def default_db():
    if configured := os.environ.get("KEANOMNISCIENT_DB"):
        return Path(configured).expanduser()
    if (ROOT / "pyproject.toml").is_file():
        return DEFAULT_DB
    from platformdirs import user_data_path

    return user_data_path("KeanOmniscient", appauthor=False) / DEFAULT_DB.name


class CollectorBusy(SystemExit):
    pass


@contextmanager
def collector_lock(db_path):
    with db_path.with_name(db_path.name + ".lock").open("a+b") as file:
        try:
            if os.name == "nt":
                import msvcrt

                file.seek(0)
                msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise CollectorBusy("A collector is already running for this database") from None
        yield


def report(message):
    print(message, flush=True)


def cooldown(store, *, pause=None, emit=report):
    """Honour a server cooldown regardless of the scope that triggered it.

    The catalog rate limit belongs to the host/session, not to a search scope;
    using the newest retry_at of every scan also stops a scope switch from
    sidestepping a cooldown earned by another channel.
    """
    retry_at = store.retry_at()
    if not retry_at:
        return
    remaining = (datetime.fromisoformat(retry_at) - datetime.now(timezone.utc)).total_seconds()
    if remaining > 0:
        emit(f"Catalog cooldown until {retry_at}")
        (pause or sleep)(remaining)


def scope_of(args):
    return {key: sorted(set(getattr(args, key))) for key in ("terms", "subjects", "locations")}


def page_meta_stub(rows):
    return {"total_items": len(rows), "total_pages": 1, "page_size": len(rows), "current_page": 1,
            "open_sections": None, "open_and_waitlisted": None, "facets": {}}


def failure_delay(interval, exc):
    """Never retry a rejected catalog sooner than five minutes."""
    return max(interval, exc.retry_after, 300)


def retry_stamp(delay):
    return (datetime.now(timezone.utc) + timedelta(seconds=delay)).isoformat(timespec="milliseconds")


def collect_round(store, catalog, scope, interval, *, emit=report):
    """One sweep. Returns (failed, next delay); never manages locks or gaps."""
    scan = store.start(scope)
    seen = set()
    initial_requests = catalog.requests
    events = 0
    emit(f"Sweep {scan} - {scope}")

    def progress(number, total, rows_seen, expected):
        if number in (1, total) or number % 10 == 0:
            emit(f"  page {number}/{total} - {rows_seen}/{expected} sections")

    def on_page(page):
        nonlocal events
        events += store.record_page(scan, page, baseline, seen, catalog.requests - initial_requests)
        for anomaly in page.anomalies:
            emit(f"  anomaly {anomaly.section_id} {anomaly.field}: {anomaly.reason}")

    try:
        baseline = store.baseline_ids(scope, scan)
        rows, pages, anomalies = catalog.scan(scope, progress, on_page)
        missing = store.finish(scan, pages, catalog.requests - initial_requests, baseline, seen)
        emit(f"  saved {len(rows)} sections / {len(pages)} pages / {events + missing} events"
             + (f" / {len(anomalies)} anomalies" if anomalies else ""))
        return 0, interval
    except CatalogError as exc:
        delay = failure_delay(interval, exc)
        retry_at = retry_stamp(delay) if (not exc.halt or exc.retry_after) else None
        store.fail(scan, str(exc), catalog.requests - initial_requests, retry_at)
        if exc.halt:
            raise
        emit(f"  {exc}" + (f" - cooldown until {retry_at}" if retry_at else ""))
        return 1, delay
    except BaseException:
        # Any unexpected failure must not leave a scan stuck in 'running'.
        store.fail(scan, "Collector stopped", catalog.requests - initial_requests)
        raise


def repeating_rounds(store, catalog, args, run, *scope):
    t = Translator(args.lang)

    def emit(line):
        report(t.log(line))

    with collector_lock(store.path):
        store.abandon_incomplete(stale_seconds=max(600, args.gap * 30))
        round_number = 0
        failed = False
        while args.rounds == 0 or round_number < args.rounds:
            cooldown(store, emit=emit)
            round_number += 1
            failed, delay = run(store, catalog, *scope, args.interval, emit=emit)
            if args.rounds == 0 or round_number < args.rounds:
                emit(f"  waiting {delay} seconds")
                sleep(delay)
        return 1 if failed else 0


def collect(store, catalog, args):
    return repeating_rounds(store, catalog, args, collect_round, scope_of(args))


def pulse_round(store, catalog, scope, interval, *, emit=report):
    """One aggregate sample. Returns (failed, next delay)."""
    scan = store.start(scope, kind="pulse")
    initial_requests = catalog.requests
    try:
        page, _ = catalog.pulse(scope)
        requests = catalog.requests - initial_requests
        events = store.record_pulse(scan, scope, page, requests)
        meta = page.meta
        emit(f"pulse {scan} - {scope} - items={meta['total_items']} "
             f"open={meta['open_sections']} open+waitlist={meta['open_and_waitlisted']} "
             f"rtt={page.timing['rtt_ms']}ms events={events} requests={requests}")
        return 0, interval
    except CatalogError as exc:
        delay = failure_delay(interval, exc)
        retry_at = retry_stamp(delay) if (not exc.halt or exc.retry_after) else None
        store.fail(scan, str(exc), catalog.requests - initial_requests, retry_at)
        if exc.halt:
            raise
        emit(f"  {exc}" + (f" - cooldown until {retry_at}" if retry_at else ""))
        return 1, delay
    except BaseException:
        store.fail(scan, "Collector stopped", catalog.requests - initial_requests)
        raise


def pulse(store, catalog, args):
    return repeating_rounds(store, catalog, args, pulse_round, scope_of(args))


def watch_round(store, catalog, interval, *, emit=report):
    """One pass over the watchlist. Returns (failed, next delay)."""
    entries = [(item["name"], item["term"]) for item in store.watchlist()]
    terms = sorted({term for _, term in entries})
    scan = store.start({"terms": terms, "subjects": [], "locations": []}, kind="watch")
    seen = set()
    initial_requests = catalog.requests
    events = 0
    anomalies = 0
    found = 0
    try:
        for name, term, row, timing, row_anomalies in catalog.watch(entries):
            if row is None:
                emit(f"  {name} ({term}): not returned by the catalog")
                continue
            meta = page_meta_stub([row])
            meta["total_items"] = len(entries)
            page = Page(0, [row], timing, meta, row_anomalies)
            events += store.record_page(scan, page, None, seen, catalog.requests - initial_requests)
            anomalies += len(row_anomalies)
            found += 1
            emit(f"  {name}  enrolled={row['enrolled']} available={row['available']} "
                 f"at {timing['observed_at']}" + (f" anomalies={len(row_anomalies)}" if row_anomalies else ""))
        requests = catalog.requests - initial_requests
        store.finish(scan, [], requests, None, seen, rows_total=len(entries))
        emit(f"watch {scan} - {found}/{len(entries)} sections / {events} events / "
             f"{anomalies} anomalies / {requests} requests")
        return 0, interval
    except CatalogError as exc:
        delay = failure_delay(interval, exc)
        retry_at = retry_stamp(delay) if (not exc.halt or exc.retry_after) else None
        store.fail(scan, str(exc), catalog.requests - initial_requests, retry_at)
        if exc.halt:
            raise
        emit(f"  {exc}" + (f" - cooldown until {retry_at}" if retry_at else ""))
        return 1, delay
    except BaseException:
        store.fail(scan, "Collector stopped", catalog.requests - initial_requests)
        raise


def watch(store, catalog, args):
    t = Translator(args.lang)
    entries = store.watchlist()
    if args.list:
        for item in entries:
            print(f"{item['name']}\t{item['term']}\t{item['note']}\t{item['added_at']}")
        return 0
    if args.add:
        if not args.term:
            print(t("watch --add needs --term"), flush=True)
            return 1
        store.watch_add(args.add, args.term)
        print(f"{t('watching')} {args.add} ({args.term})")
        return 0
    if args.remove:
        store.watch_remove(args.remove, args.term)
        print(f"{t('removed')} {args.remove}")
        return 0
    if not entries:
        print(t("Watchlist is empty."), "keanomniscient watch --add 'CPS*1032*W01' --term 2027SPW")
        return 1
    return repeating_rounds(store, catalog, args, watch_round)


def observe(store, catalog, args, *, pause=None, emit=report, on_schedule=None):
    """Run all channels in one process with one session, budget and cooldown.

    Channels are serialised: the catalog gap is shared by a single Catalog
    instance, and the newest retry_at of any scan gates every channel.  No
    concurrency or shorter gap is used to make the system look faster.
    """
    scope = scope_of(args)
    entries = store.watchlist()
    channels = []
    if args.sweep_interval:
        channels.append(("sweep", args.sweep_interval, 0,
                         lambda: collect_round(store, catalog, scope, args.sweep_interval, emit=emit)))
    if args.pulse_interval:
        channels.append(("pulse", args.pulse_interval, 5,
                         lambda: pulse_round(store, catalog, scope, args.pulse_interval, emit=emit)))
    if args.watch_interval and entries:
        channels.append(("watch", args.watch_interval, 10,
                         lambda: watch_round(store, catalog, args.watch_interval, emit=emit)))
    elif args.watch_interval:
        emit("observe: watchlist is empty, watch channel disabled")
    if not channels:
        emit("observe needs at least one enabled channel")
        return 1
    emit(f"observe - gap {catalog.gap:.1f}s - "
         + " ".join(f"{name}/{interval}s" for name, interval, _, _ in channels))
    with collector_lock(store.path):
        store.abandon_incomplete(stale_seconds=max(600, args.gap * 30))
        run_channels(channels, clock=monotonic, wait=pause or sleep, cancel=pause, emit=emit,
                     check_cooldown=lambda: cooldown(store, pause=pause, emit=emit),
                     on_schedule=on_schedule)


def handler_for(store):
    class DashboardHandler(BaseHTTPRequestHandler):
        def reply(self, body, content_type, status=200):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy", "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'")
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def json(self, value, status=200):
            self.reply(json.dumps(value, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8", status)

        def do_GET(self):
            url = urlsplit(self.path)
            if url.path in STATIC:
                name, content_type = STATIC[url.path]
                self.reply(files("keanomniscient").joinpath("web", name).read_bytes(), content_type)
                return
            if url.path == "/api/scans":
                self.json({"scans": store.scans(), "request_gap_seconds": DEFAULT_REQUEST_GAP_SECONDS})
                return
            if url.path == "/api/state":
                self.json(store.state())
                return
            if url.path == "/api/events":
                query = parse_qs(url.query)
                try:
                    limit = min(500, max(1, int(query.get("limit", ["100"])[0])))
                except ValueError:
                    self.json({"error": "Invalid limit"}, 400)
                    return
                self.json({"events": store.events(limit=limit, since=query.get("since", [None])[0])})
                return
            if url.path in ("/api/frame", "/api/history"):
                query = parse_qs(url.query)
                scan = query.get("scan", [""])[0]
                if not re.fullmatch(r"[1-9][0-9]{0,17}", scan):
                    self.json({"error": "Invalid scan"}, 400)
                    return
                if url.path == "/api/frame":
                    frame = store.frame(int(scan))
                    self.json(frame if frame is not None else {"error": "Scan not found"}, 200 if frame is not None else 404)
                else:
                    section = query.get("section", [""])[0]
                    if not section:
                        self.json({"error": "Missing section"}, 400)
                        return
                    self.json(store.history(int(scan), section))
                return
            self.json({"error": "Not found"}, 404)

        def log_message(self, format, *args):
            pass

    return DashboardHandler


def code(value):
    normalized = value.strip().upper()
    if not re.fullmatch(r"[A-Z0-9_/-]{1,24}", normalized):
        raise argparse.ArgumentTypeError("expected a catalog code")
    return normalized


def validate_observation(args):
    if not isfinite(args.gap) or args.gap < MIN_REQUEST_GAP_SECONDS:
        raise ValueError(f"--gap must be at least {MIN_REQUEST_GAP_SECONDS} seconds")
    if (args.sweep_interval or args.pulse_interval) and not args.terms:
        raise ValueError("Sweep and pulse need at least one term code")
    for channel, (_, minimum) in OBSERVATION_INTERVALS.items():
        interval = getattr(args, f"{channel}_interval")
        if interval != 0 and interval < minimum:
            raise ValueError(f"{channel.capitalize()} interval must be 0 or at least {minimum} seconds")
    if not (args.sweep_interval or args.pulse_interval or args.watch_interval):
        raise ValueError("Enable at least one channel")


def arguments():
    # Resolve the locale before argparse formats help or validation errors.
    preview = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    preview.add_argument("--lang", default="en")
    t = Translator(preview.parse_known_args()[0].lang)

    class LocalParser(argparse.ArgumentParser):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            for group in self._action_groups:
                group.title = t(group.title)
            self.description = t(self.description)
            self.epilog = t(self.epilog)

        def add_argument(self, *args, **kwargs):
            if kwargs.get("help"):
                kwargs["help"] = t.error(kwargs["help"])
            return super().add_argument(*args, **kwargs)

        def format_usage(self):
            text = super().format_usage()
            return text.replace("usage: ", "用法：") if t.lang == "zh" else text

        def format_help(self):
            text = super().format_help()
            return text.replace("usage: ", "用法：") if t.lang == "zh" else text

        def error(self, message):
            if t.lang == "zh":
                self.print_usage(sys.stderr)
                self.exit(2, f"{self.prog} 错误：{t.error(message)}\n")
            super().error(message)

    parser = LocalParser(description="KeanOmniscient public course catalog observer",
                                     epilog="Run without a command to open the interactive workspace.")
    parser.add_argument("--lang", choices=("en", "zh"), default="en", help="interface language")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--db", type=Path, help=t("local SQLite database"))
    source.add_argument("--sample", action="store_const", const="cps",
                        help=t("open the bundled CPS history offline in a temporary database"))
    source.add_argument("--sample-dec3", action="store_const", const="dec3", dest="sample",
                        help=t("open the independent December 3 experiment offline"))
    commands = parser.add_subparsers(dest="command")
    serve = commands.add_parser("serve", help=t("open the legacy loopback-only web view"))
    serve.add_argument("--port", type=int, default=8765)
    commands.add_parser("catalog", help=t("list publicly searchable terms, subjects and locations"))
    terminal = commands.add_parser("term", help=t("open the interactive workspace"))
    terminal.add_argument("--once", action="store_true", help="print one plain-text frame and exit")

    def scope_args(command, interval=900):
        command.add_argument("--term", dest="terms", action="append", required=True, type=code)
        command.add_argument("--subject", dest="subjects", action="append", default=[], type=code)
        command.add_argument("--location", dest="locations", action="append", default=[], type=code)
        command.add_argument("--rounds", type=int, default=1, help="cycles, or 0 to continue until interrupted")
        command.add_argument("--interval", type=int, default=interval, help="seconds between cycles")
        command.add_argument("--gap", type=float, default=DEFAULT_REQUEST_GAP_SECONDS,
                             help=f"minimum seconds between catalog requests (default {DEFAULT_REQUEST_GAP_SECONDS})")

    capture = commands.add_parser("collect", help=t("incremental section sweeps"))
    scope_args(capture)
    beat = commands.add_parser("pulse", help=t("cheap scope-level aggregate polling"))
    scope_args(beat, interval=60)
    watching = commands.add_parser("watch", help=t("maintain and poll a section watchlist"))
    watching.add_argument("--add", metavar="NAME", help="section name to watch (use --term for its term)")
    watching.add_argument("--term", type=code)
    watching.add_argument("--remove")
    watching.add_argument("--list", action="store_true")
    watching.add_argument("--poll", action="store_true")
    watching.add_argument("--rounds", type=int, default=1)
    watching.add_argument("--interval", type=int, default=45)
    watching.add_argument("--gap", type=float, default=DEFAULT_REQUEST_GAP_SECONDS)
    observer = commands.add_parser("observe", help=t("one serial process, one catalog session, shared cooldown"))
    observer.add_argument("--term", dest="terms", action="append", default=[], type=code)
    observer.add_argument("--subject", dest="subjects", action="append", default=[], type=code)
    observer.add_argument("--location", dest="locations", action="append", default=[], type=code)
    for channel, (default, minimum) in OBSERVATION_INTERVALS.items():
        observer.add_argument(f"--{channel}-interval", type=int, default=default,
                              help=f"seconds, minimum {minimum} (default {default}). 0 disables {channel}.")
    observer.add_argument("--gap", type=float, default=DEFAULT_REQUEST_GAP_SECONDS)
    doctor = commands.add_parser("doctor", help=t("check database and collector health"))
    doctor.add_argument("--repair", action="store_true", help="mark stalled scans as failed")

    args = parser.parse_args()
    if args.command == "watch":
        for option in ("add", "remove"):
            if (name := getattr(args, option)) is not None:
                if not name.strip():
                    parser.error(t("Enter the section name as it appears in the catalog."))
                setattr(args, option, name.strip().upper())
    if args.sample and args.command not in (None, "term", "doctor"):
        parser.error("Samples only support the workspace, term and doctor. Collection is disabled.")
    if args.command in ("collect", "pulse", "watch"):
        if args.rounds < 0 or args.interval < 1:
            parser.error("--rounds must be nonnegative and --interval must be positive")
        if not isfinite(args.gap) or args.gap < MIN_REQUEST_GAP_SECONDS:
            parser.error(f"--gap must be at least {MIN_REQUEST_GAP_SECONDS} seconds")
    if args.command == "observe":
        try:
            validate_observation(args)
        except ValueError as exc:
            parser.error(str(exc))
    if args.command == "serve" and not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    return args


def main():
    args = arguments()
    try:
        return run_command(args)
    except (OSError, sqlite3.Error, CollectorBusy) as error:
        print(Translator(args.lang).error(error), file=sys.stderr)
        return 1


def run_command(args):
    if args.sample:
        from keanomniscient.samples import load_sample

        with TemporaryDirectory(prefix="kean-") as folder:
            args.db = Path(folder) / (args.sample + ".sqlite3")
            load_sample(args.db, args.sample)
            return dispatch(args)
    args.db = (args.db or default_db()).expanduser().resolve()
    return dispatch(args)


def dispatch(args):
    if args.command == "serve":
        store = Store(args.db)
        with ThreadingHTTPServer(("127.0.0.1", args.port), handler_for(store)) as server:
            print(f"{Translator(args.lang)('KeanOmniscient web view')} - http://127.0.0.1:{args.port}", flush=True)
            server.serve_forever()
        return 0
    if args.command in (None, "term"):
        from terminal import main as terminal_main
        return terminal_main(args.db, once=getattr(args, "once", False), lang=args.lang, sample=bool(args.sample))
    store = Store(args.db)
    if args.command == "doctor":
        print(json.dumps(store.doctor(repair=args.repair), indent=2, ensure_ascii=False))
        return 0
    if args.command == "watch" and not (args.poll or args.add or args.remove or args.list):
        args.list = True
    catalog = Catalog(gap=getattr(args, "gap", DEFAULT_REQUEST_GAP_SECONDS))
    try:
        if args.command == "catalog":
            print(json.dumps(catalog.options(), indent=2, ensure_ascii=False))
            return 0
        if args.command == "collect":
            return collect(store, catalog, args)
        if args.command == "pulse":
            return pulse(store, catalog, args)
        if args.command == "watch":
            return watch(store, catalog, args)
        if args.command == "observe":
            t = Translator(args.lang)
            return observe(store, catalog, args, emit=lambda line: report(t.log(line)))
    except CatalogError as exc:
        print(Translator(args.lang).error(exc), flush=True)
        return 1
    finally:
        catalog.close()
    return 0


def cli():
    try:
        return main()
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(cli())
