"""Local collector and dashboard entry point for KeanOmniscient."""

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

from catalog import Catalog, CatalogError, REQUEST_GAP_SECONDS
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


def collect(store, catalog, args):
    scope = {key: sorted(set(getattr(args, key))) for key in ("terms", "subjects", "locations")}
    with collector_lock(store.path):
        store.abandon_incomplete()
        retry_at = store.retry_at()
        if retry_at:
            remaining = (datetime.fromisoformat(retry_at) - datetime.now(timezone.utc)).total_seconds()
            if remaining > 0:
                print(f"Catalog cooldown until {retry_at}", flush=True)
                sleep(remaining)
        round_number = 0
        failed = False
        while args.rounds == 0 or round_number < args.rounds:
            round_number += 1
            scan = store.start(scope)
            initial_requests = catalog.requests
            print(f"Scan {scan} - {scope}", flush=True)

            def progress(done, total, seen, expected):
                store.progress(scan, done, total, seen, expected, catalog.requests - initial_requests)
                if done in (1, total) or done % 10 == 0:
                    print(f"  Page {done}/{total} - {seen}/{expected} sections", flush=True)

            delay = args.interval
            try:
                rows, pages = catalog.scan(scope, progress)
                store.finish(scan, rows, pages, catalog.requests - initial_requests)
                print(f"  Saved {len(rows)} sections from {len(pages)} pages", flush=True)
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
                print(f"  Waiting {delay} seconds", flush=True)
                sleep(delay)
        return 1 if failed else 0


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
                self.json({"scans": store.scans(), "request_gap_seconds": REQUEST_GAP_SECONDS})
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
    serve = commands.add_parser("serve", help="open the loopback-only dashboard")
    serve.add_argument("--port", type=int, default=8765)
    commands.add_parser("catalog", help="list publicly searchable terms, subjects and locations")
    capture = commands.add_parser("collect", help="save one or more public catalog sweeps")
    capture.add_argument("--term", dest="terms", action="append", required=True, type=code)
    capture.add_argument("--subject", dest="subjects", action="append", default=[], type=code)
    capture.add_argument("--location", dest="locations", action="append", default=[], type=code)
    capture.add_argument("--rounds", type=int, default=1, help="number of sweeps, or 0 to continue until interrupted")
    capture.add_argument("--interval", type=int, default=900, help="seconds to wait after each sweep, minimum 120")
    args = parser.parse_args()
    if args.command == "collect" and (args.rounds < 0 or args.interval < 120):
        parser.error("--rounds must be nonnegative and --interval must be at least 120 seconds")
    if args.command == "serve" and not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    return args


def main():
    args = arguments()
    if args.command == "serve":
        store = Store(args.db.resolve())
        with ThreadingHTTPServer(("127.0.0.1", args.port), handler_for(store)) as server:
            print(f"KeanOmniscient - http://127.0.0.1:{args.port}", flush=True)
            server.serve_forever()
        return 0

    catalog = Catalog()
    try:
        if args.command == "catalog":
            print(json.dumps(catalog.options(), indent=2, ensure_ascii=False))
            return 0
        return collect(Store(args.db.resolve()), catalog, args)
    except CatalogError as exc:
        print(str(exc), flush=True)
        return 1
    finally:
        catalog.close()


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(130) from None
