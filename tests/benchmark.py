"""Compare checkouts on an isolated copy of the same SQLite input."""
import argparse
import asyncio
import hashlib
import sqlite3
import sys
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter


def measure(label, action):
    action()
    elapsed = []
    for _ in range(15):
        start = perf_counter()
        action()
        elapsed.append((perf_counter() - start) * 1000)
    print(f"{label}: {median(elapsed):.2f} ms")


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    parser.add_argument("--code", type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    sys.path.insert(0, str(args.code.resolve()))
    from keanomniscient.tui import Workspace

    with TemporaryDirectory() as temp:
        target = Path(temp) / "bench.sqlite3"
        with sqlite3.connect(args.database.resolve().as_uri() + "?mode=ro", uri=True) as src:
            with sqlite3.connect(target) as dest:
                src.backup(dest)
            dest.close()
        src.close()
        print(sys.version.split()[0], sqlite3.sqlite_version, hashlib.sha256(target.read_bytes()).hexdigest())
        app = Workspace(target)
        store = app.store
        print(store.doctor()["counts"])
        async with app.run_test(size=(120, 32)) as pilot:
            await pilot.pause()
            def refresh():
                app.courses = store.monitor_courses()
                app.events = store.monitor_events(app.courses)
                app.draw()

            measure("monitor refresh with history", refresh)
            measure("selected courses", store.monitor_courses)
            measure("latest 80", lambda: store.latest(limit=80))
            measure("CPS 1032", lambda: store.latest(limit=80, search="CPS 1032"))


if __name__ == "__main__":
    asyncio.run(main())
