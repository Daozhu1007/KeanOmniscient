"""Shared, read-only formatting for Textual and plain snapshots."""
from datetime import datetime

from rich.cells import cell_len, set_cell_size

from rich.text import Text

from .queries import parse_time


def local_time(value, *, full=False):
    moment = parse_time(value)
    if moment is None:
        return "—"
    return moment.astimezone().strftime("%Y-%m-%d %H:%M:%S %z" if full else "%m-%d %H:%M")


def fmt_num(value):
    return "—" if value is None else f"{value:,}"


def scope_title(scope):
    return " · ".join(", ".join(scope[key]) for key in ("terms", "subjects", "locations")
                      if scope.get(key)) or "—"


def seats(row, t):
    if row["seat_counts"] == "unlimited":
        return t("Unlimited")
    return f"{fmt_num(row['enrolled'])}/{fmt_num(row['capacity'])}"


# Prioritize a seat crossing, but never discard other changes in the detail.
TAGS = (
    ("seats_returned", "+", "Seats back", "#80d7a1"),
    ("no_seats", "−", "Now full", "#ff9b98"),
    ("listed", "+", "Listed", "#80d7a1"),
    ("missing", "−", "Missing", "#ff9b98"),
    ("capacity_up", "↑", "Capacity", "#9fbfff"),
    ("capacity_down", "↓", "Capacity", "#9fbfff"),
    ("waitlist", "~", "Waitlist", "#f3c381"),
    ("status", "~", "Status", "#9fbfff"),
    ("occupied_down", "↓", "Enrolled", "#62d8c3"),
    ("occupied_up", "↑", "Enrolled", "#62d8c3"),
)


def event_label(event, t):
    for tag, marker, label, color in TAGS:
        if tag in event["tags"]:
            return Text(f"{marker} {t(label)}", style=color)
    return Text("~ " + t("Updated"))


def change_lines(event, t):
    changes = event["changes"]
    if "missing" in event["tags"]:
        yield t("Not in the latest complete sweep of this scope.")
    if "listed" in event["tags"]:
        yield t("Returned by this sweep.")
    fields = dict.fromkeys(("available", "enrolled", "waitlisted", "status", "capacity", *changes))
    for key in fields:
        if key in changes:
            before, after = changes[key]
            title = "Waitlist" if key == "waitlisted" else key.replace("_", " ").capitalize()
            yield f"{t(title)}  {before if before is not None else '—'} → {after if after is not None else '—'}"


def fit(value, width):
    """Align columns by terminal cells, including CJK labels."""
    text = str(value or "—")
    if cell_len(text) > width:
        text = set_cell_size(text, width - 1) + "…"
    return set_cell_size(text, width)


def course_table(rows, width, t, unavailable):
    heading = Text()
    body = Text()
    if not rows:
        return heading, Text(t("Select courses to start monitoring."), style="dim")
    # Reserve the right columns for counts and the catalog's verbatim status.
    gap = 2 if width >= 70 else 1
    status_width = min(19, max(11, width // 6))
    left = width - 10 - 5 - status_width - 4 * gap
    name_width = max(10, min(left - 8, round(left * .46)))
    term_width = max(6, left - name_width)
    widths = (name_width, term_width, 10, 5, status_width)

    def line(text, values, styles):
        for index, (value, size, style) in enumerate(zip(values, widths, styles)):
            if index:
                text.append(" " * gap)
            text.append(fit(value, size), style=style)

    line(heading, [t(k) for k in ("Section", "Term", "Seats", "Wait", "Status")], ["dim"] * 5)
    for index, row in enumerate(rows):
        if index:
            body.append("\n")
        term = row["term_name"]
        if cell_len(term) > term_width:
            term = term.replace(" Wenzhou", " W")
        if cell_len(term) > term_width:
            term = row["term"]
        available = row.get("available")
        counts = row.get("seat_counts")
        capacity = fmt_num(row.get("capacity"))
        count = f"{fmt_num(available)}/{capacity}" if counts == "reported" else "—"
        if counts == "unlimited":
            count = t("Unlimited")
        status = row.get("status") or "—"
        color = "" if available is None else ("green" if available > 0 else "red")
        status_color = {"Waitlisted": "yellow", "Open": "green", "Closed": "red"}.get(status, "")
        if row.get("missing") or (row["name"], row["term"]) in unavailable:
            status = t("Stale" if row.get("observed_at") else "Unavailable")
            status_color, color = "yellow", "dim"
        line(body, (row["name"], term, count, fmt_num(row.get("waitlisted")), status),
             ("bold", "", color, "", status_color))
    return heading, body


def activity_text(events, width, t, ambiguous=()):
    """One timestamp per change, with the values of every changed field."""
    text = Text()
    if not events:
        return Text(t("No changes yet"), style="dim")
    name_size = max(22 if ambiguous else 15, min(24, width // 4))
    today = datetime.now().astimezone().date()
    date = None
    fields = ("available", "enrolled", "capacity", "waitlisted", "status")
    for index, event in enumerate(events):
        moment = parse_time(event["observed_at"])
        if index:
            text.append("\n\n")
        if moment:
            moment = moment.astimezone()
            if moment.date() != today and date != moment.date():
                text.append(moment.strftime("%Y-%m-%d") + "\n", style="dim")
            date = moment.date()
        text.append(moment.strftime("%H:%M:%S") + "  " if moment else "—         ", style="dim")
        if "message" in event:
            text.append(t(event["message"]), style="dim")
            continue
        name = event["name"]
        if name in ambiguous:
            name += " " + event["term"]
        text.append(fit(name, name_size) + "  ", style="bold")
        indent = " " * (12 + name_size)
        if "missing" in event["tags"]:
            text.append(t("Missing"), style="yellow")
            continue
        changes = event["changes"]
        if not changes:
            text.append(t("Listed"))
        for i, key in enumerate(k for k in dict.fromkeys((*fields, *changes)) if k in changes):
            before, after = changes[key]
            if i:
                text.append("\n" + indent)
            label = {"available": "Seats", "waitlisted": "Waitlist"}.get(key, key.replace("_", " ").capitalize())
            text.append(fit(t(label), 10) + " ", style="dim")
            color = ""
            if key == "available" and after is not None:
                color = "bold green" if after > 0 else "bold red"
            elif key == "waitlisted":
                color = "yellow"
            text.append(str(before if before is not None else "—") + " → ")
            text.append(str(after if after is not None else "—"), style=color)
    return text
