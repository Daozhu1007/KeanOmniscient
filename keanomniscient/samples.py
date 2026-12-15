"""Two independent extracts of public records, never a copy of a user's DB."""
from importlib.resources import files
import json

from store import Store, SECTION_FIELDS, EVENT_FIELDS

# Only these fields can enter an extract. No session, watchlist or raw responses.
COLUMNS = {
    "scans": ("id", "scope", "kind", "started_at", "finished_at", "status", "pages_done",
              "pages_total", "rows_seen", "rows_total", "requests", "events", "heartbeat_at"),
    "observations": ("scan_id", *SECTION_FIELDS),
    "events": ("id", *EVENT_FIELDS),
    "pulses": ("id", "scan_id", "scope", "observed_at", "total_items", "open_sections",
               "open_and_waitlisted", "facets", "rtt_ms"),
}


def load_sample(path, name="cps"):
    """Populate a new, disposable database. Never merge independent experiments."""
    if name not in ("cps", "dec3") or path.exists():
        raise ValueError("Select a bundled sample and a new database path")
    asset = files("keanomniscient").joinpath("samples", name + ".json")
    data = json.loads(asset.read_text(encoding="utf-8"))
    with Store(path).connection() as conn:
        for table, fields in COLUMNS.items():
            columns, *rows = data[table]
            if columns != list(fields):
                raise ValueError(f"Unexpected sample schema for {table}")
            marks = ", ".join("?" for _ in fields)
            conn.executemany(f"INSERT INTO {table} ({', '.join(fields)}) VALUES ({marks})", rows)


def sample_selection(store):
    """Choose examples only inside the disposable interactive sample."""
    terms = store.observed_terms()
    names = ("CPS*4488*01", "CPS*3498*01", "CPS*5801*01") if "2027SP" in terms else (
        "CPS*1032*W14", "CPS*1032*W01", "CPS*3320*W01")
    rows = [row for name in names for row in store.find_sections(name)]
    if rows:
        store.save_selection(rows, rows[0]["term"])


class SampleCatalog:
    """An offline picker using exactly the courses present in the extract."""

    def __init__(self, store):
        self.rows = store.latest(limit=1000, sort="name")[1]

    async def terms(self, cancel):
        return list({r["term"]: r["term_name"] for r in self.rows}.items())

    async def search(self, term, keyword, cancel):
        from catalog import course_matches

        return [row for row in self.rows if row["term"] == term and course_matches(row, keyword)]
