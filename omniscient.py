"""Command line entry point: collect, pulse, watch, inspect and render KeanOmniscient."""

import argparse
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
from time import sleep
from urllib.parse import parse_qs, urlsplit

from catalog import (Catalog, CatalogError, DEFAULT_REQUEST_GAP_SECONDS,
                     MIN_REQUEST_GAP_SECONDS, Page)
from store import Store


ROOT = Path(__file__).resolve().parent
DEFAULT_DB = ROOT / "data" / "observations.sqlite3"
STATIC = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
}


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
            raise SystemExit("A collector is already running for this database") from None
        yield


def cooldown(store, scope_key):
    retry_at = store.retry_at(scope_key)
    if not retry_at:
        return
    remaining = (datetime.fromisoformat(retry_at) - datetime.now(timezone.utc)).total_seconds()
    if remaining > 0:
        print(f"Catalog cooldown until {retry_at}", flush=True)
        sleep(remaining)


def scope_of(args):
    return {key: sorted(set(getattr(args, key))) for key in ("terms", "subjects", "locations")}


def page_meta_stub(rows):
    return {"total_items": len(rows), "total_pages": 1, "page_size": len(rows), "current_page": 1,
            "open_sections": None, "open_and_waitlisted": None, "facets": {}}


def collect(store, catalog, args):
    scope = scope_of(args)
    key = store.scope_key(scope)
    with collector_lock(store.path):
        store.abandon_incomplete(stale_seconds=max(600, args.gap * 30))
        cooldown(store, key)
        round_number = 0
        failed = False
        while args.rounds == 0 or round_number < args.rounds:
            round_number += 1
            scan = store.start(scope)
            baseline = store.baseline_ids(scope, scan)
            seen = set()
            initial_requests = catalog.requests
            events = 0
            print(f"Sweep {scan} - {scope}", flush=True)

            def progress(number, total, rows_seen, expected):
                if number in (1, total) or number % 10 == 0:
                    print(f"  page {number}/{total} - {rows_seen}/{expected} sections", flush=True)

            def on_page(page):
                nonlocal events
                events += store.record_page(scan, page, baseline, seen, catalog.requests - initial_requests)
                for anomaly in page.anomalies:
                    print(f"  anomaly {anomaly.section_id} {anomaly.field}: {anomaly.reason}", flush=True)

            delay = args.interval
            try:
                rows, pages, anomalies = catalog.scan(scope, progress, on_page)
                missing = store.finish(scan, pages, catalog.requests - initial_requests, baseline, seen)
                print(f"  saved {len(rows)} sections / {len(pages)} pages / {events + missing} events"
                      + (f" / {len(anomalies)} anomalies" if anomalies else ""), flush=True)
                failed = False
            except CatalogError as exc:
                delay = max(args.interval, exc.retry_after, 300)
                retry_at = None
                if not exc.halt or exc.retry_after:
                    retry_at = (datetime.now(timezone.utc) + timedelta(seconds=delay)).isoformat(timespec="milliseconds")
                store.fail(scan, str(exc), catalog.requests - initial_requests, retry_at)
                print(f"  {exc}" + (f" - cooldown until {retry_at}" if retry_at else ""), flush=True)
                failed = True
                if exc.halt:
                    break
            except KeyboardInterrupt:
                store.fail(scan, "Collector stopped", catalog.requests - initial_requests)
                raise
            if args.rounds == 0 or round_number < args.rounds:
                print(f"  waiting {delay} seconds", flush=True)
                sleep(delay)
        return 1 if failed else 0


def pulse(store, catalog, args):
    scope = scope_of(args)
    key = store.scope_key(scope)
    with collector_lock(store.path):
        store.abandon_incomplete(stale_seconds=max(600, args.gap * 30))
        cooldown(store, key)
        round_number = 0
        failed = False
        while args.rounds == 0 or round_number < args.rounds:
            round_number += 1
            scan = store.start(scope, kind="pulse")
            try:
                page, _ = catalog.pulse(scope)
                store.record_pulse(scan, scope, page)
                meta = page.meta
                print(f"pulse {scan} - {scope} - items={meta['total_items']} "
                      f"open={meta['open_sections']} open+waitlist={meta['open_and_waitlisted']} "
                      f"rtt={page.timing['rtt_ms']}ms", flush=True)
                failed = False
            except CatalogError as exc:
                delay = max(args.interval, exc.retry_after, 300)
                retry_at = None
                if not exc.halt or exc.retry_after:
                    retry_at = (datetime.now(timezone.utc) + timedelta(seconds=delay)).isoformat(timespec="milliseconds")
                store.fail(scan, str(exc), catalog.requests, retry_at)
                print(f"  {exc}", flush=True)
                failed = True
                if exc.halt:
                    break
            if args.rounds == 0 or round_number < args.rounds:
                sleep(args.interval)
        return 1 if failed else 0


def watch(store, catalog, args):
    entries = store.watchlist()
    if args.list:
        for item in entries:
            print(f"{item['name']}\t{item['term']}\t{item['note']}\t{item['added_at']}")
        return 0
    if args.add:
        if not args.term:
            print("watch --add needs --term", flush=True)
            return 1
        store.watch_add(args.add, args.term)
        print(f"watching {args.add} ({args.term})")
        return 0
    if args.remove:
        store.watch_remove(args.remove, args.term)
        print(f"removed {args.remove}")
        return 0
    if not entries:
        print("Watchlist is empty. Add one with: python omniscient.py watch --add 'CPS*1032*W01' --term 2027SPW")
        return 1
    with collector_lock(store.path):
        store.abandon_incomplete(stale_seconds=max(600, args.gap * 30))
        terms = sorted({item["term"] for item in entries})
        scope = {"terms": terms, "subjects": [], "locations": []}
        round_number = 0
        while args.rounds == 0 or round_number < args.rounds:
            round_number += 1
            scan = store.start(scope, kind="watch")
            seen = set()
            initial_requests = catalog.requests
            events = 0
            try:
                for item in entries:
                    for name, row, timing in catalog.watch([item["name"]], [item["term"]]):
                        if row is None:
                            print(f"  {name}: not returned by the catalog", flush=True)
                            continue
                        page = Page(0, [row], timing, page_meta_stub([row]))
                        events += store.record_page(scan, page, None, seen, catalog.requests - initial_requests)
                        print(f"  {name}  enrolled={row['enrolled']} available={row['available']} "
                              f"at {timing['observed_at']}", flush=True)
                store.finish(scan, [], catalog.requests - initial_requests, None, seen)
                print(f"watch {scan} - {len(seen)} sections / {events} events", flush=True)
            except CatalogError as exc:
                store.fail(scan, str(exc), catalog.requests - initial_requests)
                print(f"  {exc}", flush=True)
                if exc.halt:
                    return 1
            if args.rounds == 0 or round_number < args.rounds:
                sleep(args.interval)
        return 0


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
                self.reply((ROOT / "web" / name).read_bytes(), content_type)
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


def arguments():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB, help="local SQLite database")
    commands = parser.add_subparsers(dest="command", required=True)
    serve = commands.add_parser("serve", help="open the legacy loopback-only web view")
    serve.add_argument("--port", type=int, default=8765)
    commands.add_parser("catalog", help="list publicly searchable terms, subjects and locations")
    terminal = commands.add_parser("term", help="open the dense observation terminal")
    terminal.add_argument("--once", action="store_true", help="print one plain-text frame and exit")

    def scope_args(command, interval=900):
        command.add_argument("--term", dest="terms", action="append", required=True, type=code)
        command.add_argument("--subject", dest="subjects", action="append", default=[], type=code)
        command.add_argument("--location", dest="locations", action="append", default=[], type=code)
        command.add_argument("--rounds", type=int, default=1, help="cycles, or 0 to continue until interrupted")
        command.add_argument("--interval", type=int, default=interval, help="seconds between cycles")
        command.add_argument("--gap", type=float, default=DEFAULT_REQUEST_GAP_SECONDS,
                             help=f"minimum seconds between catalog requests (default {DEFAULT_REQUEST_GAP_SECONDS})")

    capture = commands.add_parser("collect", help="incremental section sweeps")
    scope_args(capture)
    beat = commands.add_parser("pulse", help="cheap scope-level aggregate polling")
    scope_args(beat, interval=60)
    watching = commands.add_parser("watch", help="maintain and poll a section watchlist")
    watching.add_argument("--add", metavar="NAME", help="section name to watch (use --term for its term)")
    watching.add_argument("--term", type=code)
    watching.add_argument("--remove")
    watching.add_argument("--list", action="store_true")
    watching.add_argument("--poll", action="store_true")
    watching.add_argument("--rounds", type=int, default=1)
    watching.add_argument("--interval", type=int, default=45)
    watching.add_argument("--gap", type=float, default=DEFAULT_REQUEST_GAP_SECONDS)
    doctor = commands.add_parser("doctor", help="check database and collector health")
    doctor.add_argument("--repair", action="store_true", help="mark stalled scans as failed")

    args = parser.parse_args()
    if args.command in ("collect", "pulse", "watch"):
        if args.rounds < 0 or args.interval < 1:
            parser.error("--rounds must be nonnegative and --interval must be positive")
        if args.gap < MIN_REQUEST_GAP_SECONDS:
            parser.error(f"--gap must be at least {MIN_REQUEST_GAP_SECONDS} seconds")
    if args.command == "serve" and not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    return args


def main():
    args = arguments()
    if args.command == "serve":
        store = Store(args.db.resolve())
        with ThreadingHTTPServer(("127.0.0.1", args.port), handler_for(store)) as server:
            print(f"KeanOmniscient web view - http://127.0.0.1:{args.port}", flush=True)
            server.serve_forever()
        return 0
    if args.command == "term":
        from terminal import main as terminal_main
        return terminal_main(args.db.resolve(), once=args.once)
    store = Store(args.db.resolve())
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
    except CatalogError as exc:
        print(str(exc), flush=True)
        return 1
    finally:
        catalog.close()
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(130) from None
