"""Plain text output and interactive terminal dispatch."""
import json
import shutil
import sqlite3
import sys

from rich.cells import set_cell_size

from store import Store
from keanomniscient.i18n import Translator
from keanomniscient.presentation import change_lines, event_label, fmt_num, local_time, scope_title, seats


class Snapshot:
    def __init__(self, path, *, lang="en", sample=False):
        self.store = Store(path)
        self.t = Translator(lang)
        self.sample = sample
        self.width, self.height = shutil.get_terminal_size((120, 32))

    def frame(self):
        t, store = self.t, self.store
        state = store.state()
        total, events = store.event_page(limit=max(4, min(15, self.height // 3)))
        _, sections = store.latest(limit=4)
        watches = {(r["name"], r["term"]) for r in store.watchlist()}
        source = t("Offline sample" if self.sample else "Local history")
        lines = [
            f"KeanOmniscient   {source}   {store.path.name}",
            f"{t('Covered')} {state['sections']:,}   {t('Seen ≤30m')} {state['recent']['sections']:,}   "
            f"{t('Ever seen')} {state['cumulative']['sections']:,}   {t('Changes')} {total:,}",
            f"{t('Seat counts from sections')}   {t('Has seats')} {state['open']:,}   "
            f"{t('Full')} {state['full']:,}   {t('Unknown')} {state['unknown']:,}",
            "", f"{t('Changes')}   /   {t('Local receipt time')}",
        ]
        for row in events:
            detail = "  ".join(change_lines(row, t))
            lines.append(f"{local_time(row['observed_at'])}  {row['name']:<18}  {event_label(row, t).plain}  {detail}")
        if not events:
            lines.append(t("No changes yet") if sections else
                         t("No data yet. Run keanomniscient in a terminal to select courses."))
        if state["pulses"]:
            lines.extend(["", t("Raw catalog counts. OpenSections is not a seat count.")])
            for pulse in state["pulses"][:3]:
                key = pulse["scope_key"]
                lines.append(f"{scope_title(json.loads(key))}  TotalItems {fmt_num(pulse['total_items'])}  "
                             f"OpenSections {fmt_num(pulse['open_sections'])}  "
                             f"Open+Wait {fmt_num(pulse['open_and_waitlisted'])}")
        lines.extend(["", f"{t('Sections')}   /   {t('Latest')}"])
        for row in sections:
            star = "*" if (row["name"], row["term"]) in watches else " "
            status = t("Missing") if row["missing"] else row["status"]
            available = "—" if row["missing"] else fmt_num(row["available"])
            lines.append(f"{star}{row['name']:<17} {row['term']:<8} {t('Available')} {available}  "
                         f"{t('Enrl/Cap')} {seats(row,t)}  {t('Wait')} {fmt_num(row['waitlisted'])}  {status}")
        lines.extend(["", t("Coverage")])
        for scope in state["coverage"][:3]:
            lines.append(f"{local_time(scope['finished_at'],full=True)}  {scope_title(scope['scope'])}  "
                         f"{t('Sections')} {scope['sections']:,}")
        lines.extend(["", t("Collector")])
        for scan in store.scans(limit=3):
            lines.append(f"#{scan['id']}  {t.channel(scan['kind'])}  {t(scan['status'])}  "
                         f"{t('Requests')} {scan['requests']}  {t('Events')} {scan['events']}  "
                         f"{t.error(scan['error'] or '')}")
        return [set_cell_size(line, self.width).rstrip() for line in lines]


def main(path, once=False, *, lang="en", sample=False):
    interactive = not once and sys.stdin.isatty() and sys.stdout.isatty()
    if interactive:
        from keanomniscient.tui import Workspace
    try:
        view = Workspace(path, lang=lang, sample=sample) if interactive else Snapshot(path, lang=lang, sample=sample)
    except (OSError, sqlite3.Error) as error:
        print(f"{Translator(lang)('Could not open')} {path}: {error}", file=sys.stderr)
        return 1
    if interactive:
        view.run()
    else:
        if hasattr(sys.stdout, "reconfigure") and not sys.stdout.isatty():
            sys.stdout.reconfigure(encoding="utf-8")
        print("\n".join(view.frame()))
    return 0


if __name__ == "__main__":
    from omniscient import default_db

    raise SystemExit(main(default_db().resolve()))
