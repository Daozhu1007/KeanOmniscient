"""Read the public KeanWISE Section Listing with a polite, observable request path.

The catalog fixed page size is 30 and the response carries scope-level aggregate
counts.  Both facts shape this module: a sweep is a sequence of small pages, and
a single page is enough for a cheap scope "pulse".  Section identity is checked
on every row; suspicious numeric fields are kept as null and recorded as an
anomaly instead of silently corrupting a comparison.
"""

from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from math import ceil
import re
from time import monotonic, sleep
from urllib.parse import urlencode

import requests


ORIGIN = "https://kean-ss.colleague.elluciancloud.com"
SEARCH = ORIGIN + "/Student/Courses/Search"
SEARCH_CRITERIA = ORIGIN + "/Student/Courses/PostSearchCriteria"
ADVANCED_SEARCH = ORIGIN + "/Student/Courses/GetCatalogAdvancedSearch"
PAGE_SIZE = 30
DEFAULT_REQUEST_GAP_SECONDS = 5.0
MIN_REQUEST_GAP_SECONDS = 1.0
SUBJECT_CODE = r"[A-Z]{2,10}"


def course_keyword(value):
    """Convert the forms shown in KeanWISE and on a timetable to catalog spelling."""
    value = value.strip().upper()
    if re.fullmatch(SUBJECT_CODE, value):
        return value
    match = re.fullmatch(
        rf"({SUBJECT_CODE})?"
        r"[ *-]*(\d{3,5})(?:[ *-]+([A-Z0-9]+)|([A-Z][A-Z0-9]*))?", value)
    if not match:
        return ""
    subject, number, section, suffix = match.groups()
    return "*".join(part for part in (subject, number, section or suffix) if part)


def course_matches(row, keyword):
    """Match a normalized keyword against the subject, course or full section name."""
    if re.fullmatch(SUBJECT_CODE, keyword):
        return row["course"].partition("*")[0].upper() == keyword
    parts = keyword.split("*")
    numbered = parts[0].isdecimal()
    field = "course" if len(parts) == (1 if numbered else 2) else "name"
    name = row[field].upper()
    return (name.partition("*")[2] if numbered else name) == keyword


def utcnow():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def search_url(scope):
    params = {"searchResultsView": "SectionListing"}
    for key in ("terms", "subjects", "locations"):
        if scope[key]:
            params[key] = ",".join(scope[key])
    return f"{SEARCH}?{urlencode(params)}"


class CatalogError(Exception):
    def __init__(self, message, *, retry_after=0, halt=False):
        super().__init__(message)
        self.retry_after = retry_after
        self.halt = halt


def retry_after_seconds(value):
    if not value:
        return 0
    if value.isascii() and value.isdecimal() and len(value) <= 12:
        return int(value)
    try:
        deadline = parsedate_to_datetime(value)
    except (TypeError, ValueError, OverflowError):
        return 0
    if deadline.tzinfo is None:
        deadline = deadline.replace(tzinfo=timezone.utc)
    return max(0, ceil((deadline - datetime.now(timezone.utc)).total_seconds()))


class VerificationToken(HTMLParser):
    value = None

    def handle_starttag(self, tag, attrs):
        if tag == "input":
            attrs = dict(attrs)
            if attrs.get("name") == "__RequestVerificationToken":
                self.value = attrs.get("value")


@dataclass
class Reply:
    response: requests.Response
    started_at: str
    observed_at: str
    elapsed_ms: int

    def json(self):
        try:
            data = self.response.json()
        except ValueError:
            raise CatalogError("The public catalog did not return JSON", halt=True) from None
        if not isinstance(data, dict):
            raise CatalogError("Unexpected public catalog response", halt=True)
        return data

    def timing(self, number, rows):
        headers = self.response.headers
        return {
            "page": number,
            "rows": rows,
            "requested_at": self.started_at,
            "observed_at": self.observed_at,
            "rtt_ms": self.elapsed_ms,
            "http_date": headers.get("Date"),
            "cache_control": headers.get("Cache-Control"),
            "age": headers.get("Age"),
        }


@dataclass
class Anomaly:
    section_id: str
    field: str
    value: str
    reason: str


@dataclass
class Page:
    number: int
    rows: list
    timing: dict
    meta: dict
    anomalies: list = field(default_factory=list)


def public_text(value):
    return value.strip() if isinstance(value, str) else ""


def number(value, section_id, name, anomalies, *, signed=False):
    """Coerce a catalog counter; never let a malformed value become a fake delta."""
    raw = value
    parsed = None
    if type(value) is int:
        parsed = value
    elif isinstance(value, str) and re.fullmatch(r"[+-]?[0-9]{1,18}", value.strip()):
        parsed = int(value.strip())
        anomalies.append(Anomaly(section_id, name, value[:80], "string_integer"))
    elif isinstance(value, float) and value.is_integer():
        parsed = int(value)
        anomalies.append(Anomaly(section_id, name, str(value), "float_integer"))
    if parsed is not None:
        if not -(2**63) <= parsed < 2**63:
            anomalies.append(Anomaly(section_id, name, str(raw)[:80], "invalid_integer"))
            return None
        if parsed < 0 and not signed:
            anomalies.append(Anomaly(section_id, name, str(raw)[:80], "negative_value"))
            return None
        return parsed
    if raw is not None:
        anomalies.append(Anomaly(section_id, name, str(raw)[:80], "invalid_integer"))
    return None


def counter(data, key):
    value = data.get(key)
    return value.get("Count") if isinstance(value, dict) else None


def facets(data, key):
    result = {}
    values = data.get(key)
    if isinstance(values, list):
        for item in values:
            if isinstance(item, dict) and item.get("Value") is not None:
                result[str(item["Value"])] = item.get("Count")
    return result


def page_meta(data):
    return {
        "total_items": number(data.get("TotalItems"), "scope", "TotalItems", []),
        "total_pages": number(data.get("TotalPages"), "scope", "TotalPages", []),
        "page_size": number(data.get("PageSize"), "scope", "PageSize", []),
        "current_page": number(data.get("CurrentPageIndex"), "scope", "CurrentPageIndex", []),
        "open_sections": counter(data, "OpenSections"),
        "open_and_waitlisted": counter(data, "OpenAndWaitlistedSections"),
        "facets": {
            "subjects": facets(data, "Subjects"),
            "locations": facets(data, "Locations"),
            "terms": facets(data, "TermFilters"),
            "levels": facets(data, "AcademicLevels"),
        },
    }


def normalize_section(section, observed_at, scope):
    if not isinstance(section, dict):
        raise CatalogError("Unexpected section row", halt=True)
    anomalies = []

    section_id = public_text(section.get("Id"))
    term = public_text(section.get("TermId"))
    course = public_text(section.get("CourseName"))
    name = public_text(section.get("SectionNameDisplay"))
    location = public_text(section.get("LocationCode"))
    if not section_id or not name or not course or term not in scope["terms"]:
        raise CatalogError("Section identity or term did not match the search", halt=True)
    if scope["subjects"] and course.split("*", 1)[0] not in scope["subjects"]:
        raise CatalogError("Section subject did not match the search", halt=True)
    if scope["locations"] and location not in scope["locations"]:
        raise CatalogError("Section location did not match the search", halt=True)

    if section.get("HasUnlimitedSeats") is True:
        seat_counts = "unlimited"
    elif section.get("AreSeatCountsAvailable") is True:
        seat_counts = "reported"
    else:
        seat_counts = "unavailable"
    reported = seat_counts == "reported"
    result = {
        "section_id": section_id,
        "term": term,
        "term_name": public_text(section.get("TermDisplay")) or term,
        "course": course,
        "name": name,
        "title": public_text(section.get("SectionTitleDisplay")),
        "location": location,
        "location_name": public_text(section.get("LocationDisplay")) or location,
        "status": public_text(section.get("AvailabilityStatus")),
        "seat_counts": seat_counts,
        "enrolled": number(section.get("Enrolled"), section_id, "enrolled", anomalies) if reported else None,
        "available": number(section.get("Available"), section_id, "available", anomalies, signed=True) if reported else None,
        "capacity": number(section.get("Capacity"), section_id, "capacity", anomalies) if reported else None,
        "waitlisted": number(section.get("Waitlisted"), section_id, "waitlisted", anomalies) if reported else None,
        "observed_at": observed_at,
    }
    if reported and any(result[key] is None for key in ("enrolled", "available", "capacity")):
        anomalies.append(Anomaly(section_id, "seat_counts", seat_counts, "reported_but_incomplete"))
    if reported and result["capacity"] and result["enrolled"] is not None:
        if result["available"] is not None and abs(result["available"]) > result["capacity"] * 4:
            anomalies.append(Anomaly(section_id, "available", str(result["available"]), "available_far_beyond_capacity"))
    return result, anomalies


class Catalog:
    def __init__(self, gap=DEFAULT_REQUEST_GAP_SECONDS, *, pause=None):
        self.session = requests.Session()
        self.session.trust_env = False
        self.session.headers["User-Agent"] = "KeanOmniscient/0.3 (public course catalog observer)"
        self.gap = max(MIN_REQUEST_GAP_SECONDS, float(gap))
        self.pause = pause or sleep
        self.last_request = float("-inf")
        self.requests = 0

    def close(self):
        self.session.close()

    def request(self, method, url, **kwargs):
        response = None
        for attempt in range(3):
            self.pause(max(0, self.last_request + self.gap - monotonic()))
            self.last_request = monotonic()
            self.requests += 1
            started_at = utcnow()
            try:
                response = self.session.request(method, url, timeout=(8, 30), allow_redirects=False, **kwargs)
                break
            except requests.exceptions.RequestException as exc:
                if attempt == 2:
                    raise CatalogError(f"Catalog connection failed ({type(exc).__name__})") from None
                self.pause(2 * (attempt + 1))
        observed_at = utcnow()
        elapsed_ms = round((monotonic() - self.last_request) * 1000)
        status = response.status_code
        if status != 200:
            retry_after = retry_after_seconds(response.headers.get("Retry-After"))
            transient = status in (408, 429) or 500 <= status < 600
            raise CatalogError(f"Public catalog HTTP {status}", retry_after=retry_after, halt=not transient)
        return Reply(response, started_at, observed_at, elapsed_ms)

    def guest_headers(self, scope):
        url = search_url(scope)
        self.session.cookies.clear()
        reply = self.request("GET", url)
        parser = VerificationToken()
        parser.feed(reply.response.text)
        if not parser.value:
            raise CatalogError("The public catalog page did not provide a guest verification token", halt=True)
        return {
            "Accept": "application/json",
            "Origin": ORIGIN,
            "Referer": url,
            "X-Requested-With": "XMLHttpRequest",
            "__IsGuestUser": "true",
            "__RequestVerificationToken": parser.value,
        }

    def options(self):
        headers = self.guest_headers({"terms": [], "subjects": [], "locations": []})
        result = self.request("GET", ADVANCED_SEARCH, headers=headers).json()
        return {key: result.get(key) for key in ("Terms", "Subjects", "Locations")}

    def fetch_page(self, scope, headers, number, *, strict=True):
        criteria = {
            **scope,
            "searchResultsView": "SectionListing",
            "quantityPerPage": PAGE_SIZE,
            "sortOn": 2,
            "sortDirection": 0,
            "pageNumber": number,
        }
        reply = self.request("POST", SEARCH_CRITERIA, json=criteria, headers=headers)
        data = reply.json()
        items = data.get("Sections")
        meta = page_meta(data)
        if data.get("TypeOfSearchResultView") != "SectionListing" or not isinstance(items, list):
            raise CatalogError("Unexpected section listing view", halt=True)
        if meta["page_size"] != PAGE_SIZE or meta["total_items"] is None or meta["total_pages"] is None:
            raise CatalogError("Unexpected section listing fields or search error", halt=True)
        if data.get("ErrorMessage"):
            raise CatalogError(f"Catalog search error: {data['ErrorMessage']}", halt=True)
        if strict:
            total = meta["total_items"]
            expected_pages = max(1, ceil(total / PAGE_SIZE))
            expected_items = min(PAGE_SIZE, max(0, total - (number - 1) * PAGE_SIZE))
            if (len(items) != expected_items or number > expected_pages
                    or (total > 0 and (meta["total_pages"] != expected_pages or meta["current_page"] != number))
                    or (total == 0 and (meta["total_pages"] > 1 or meta["current_page"] not in (0, 1)))):
                raise CatalogError("Pagination changed during the scan")
        rows = []
        anomalies = []
        seen = set()
        for source_row in items:
            row, row_anomalies = normalize_section(source_row, reply.observed_at, scope)
            if row["section_id"] in seen:
                raise CatalogError("A section appeared twice during the scan", halt=True)
            seen.add(row["section_id"])
            rows.append(row)
            anomalies.extend(row_anomalies)
        return Page(number, rows, reply.timing(number, len(rows)), meta, anomalies)

    def iter_pages(self, scope, progress=None, *, headers=None):
        """Yield each page as soon as it is received; no full-sweep barrier."""
        if headers is None:
            headers = self.guest_headers(scope)
        total = None
        seen = set()
        number = 1
        while True:
            page = self.fetch_page(scope, headers, number)
            if total is None:
                total = page.meta["total_items"]
            elif page.meta["total_items"] != total:
                raise CatalogError("Total item count changed during the scan")
            # fetch_page checks duplicates inside one page; a shifted index can
            # repeat an id on a later page, so check across pages as well before
            # the page is handed to the caller and committed.
            for row in page.rows:
                if row["section_id"] in seen:
                    raise CatalogError("A section appeared twice across pages", halt=True)
                seen.add(row["section_id"])
            if progress:
                progress(number, page.meta["total_pages"], len(seen), total)
            yield page
            if number >= page.meta["total_pages"]:
                break
            number += 1

    def scan(self, scope, progress=None, on_page=None):
        rows = {}
        pages = []
        anomalies = []
        for page in self.iter_pages(scope, progress):
            for row in page.rows:
                rows[row["section_id"]] = row
            pages.append(page.timing)
            anomalies.extend(page.anomalies)
            if on_page:
                on_page(page)
        return list(rows.values()), pages, anomalies

    def pulse(self, scope):
        """Fetch a guest token and the first page for scope-level counts."""
        headers = self.guest_headers(scope)
        page = self.fetch_page(scope, headers, 1, strict=False)
        return page, headers

    def watch(self, entries):
        """Poll (name, term) pairs: one token request plus one request per section.

        The old shape fetched a fresh guest page for every name, doubling the
        request count, and silently dropped field anomalies found in the row.
        """
        terms = sorted({term for _, term in entries})
        if not terms:
            return
        scope = {"terms": terms, "subjects": [], "locations": []}
        headers = self.guest_headers(scope)
        for name, term in entries:
            criteria = {
                **scope, "terms": [term],
                "searchResultsView": "SectionListing", "quantityPerPage": PAGE_SIZE,
                "sortOn": 2, "sortDirection": 0, "pageNumber": 1, "keyword": name,
            }
            reply = self.request("POST", SEARCH_CRITERIA, json=criteria, headers=headers)
            data = reply.json()
            items = data.get("Sections")
            if not isinstance(items, list) or data.get("ErrorMessage"):
                raise CatalogError("Unexpected keyword search response", halt=True)
            row, anomalies = None, []
            for source in items:
                if not isinstance(source, dict):
                    raise CatalogError("Unexpected section row", halt=True)
                if public_text(source.get("SectionNameDisplay")) != name:
                    continue
                candidate, row_anomalies = normalize_section(source, reply.observed_at,
                                                            {"terms": [term], "subjects": [], "locations": []})
                if candidate["term"] == term:
                    row, anomalies = candidate, row_anomalies
                    break
            yield name, term, row, reply.timing(0, len(items)), anomalies


class MonitorCatalog(Catalog):
    """One guest session for the picker and all targeted requests."""

    headers = None

    def session_headers(self):
        if self.headers is None:
            self.headers = self.guest_headers({"terms": [], "subjects": [], "locations": []})
        return self.headers

    def terms(self):
        data = self.request("GET", ADVANCED_SEARCH, headers=self.session_headers()).json()
        items = data.get("Terms")
        terms = {}
        for item in items if isinstance(items, list) else ():
            if isinstance(item, dict) and (code := public_text(item.get("Item1"))):
                terms[code] = public_text(item.get("Item2")) or code
        if not terms:
            raise CatalogError("No terms returned by the catalog", halt=True)
        return list(reversed(terms.items()))

    def search(self, term, keyword):
        keyword = (keyword or "").strip()
        if not term or not keyword:
            raise ValueError("A term and a search query are required")
        # Legacy watches can contain literal section names outside the picker syntax.
        keyword = course_keyword(keyword) or keyword
        scope = {"terms": [term], "subjects": [], "locations": []}
        if re.fullmatch(SUBJECT_CODE, keyword):
            scope["subjects"] = [keyword]
        else:
            scope["keyword"] = keyword
        return [row for page in self.iter_pages(scope, headers=self.session_headers())
                for row in page.rows if course_matches(row, keyword)]

    def section_batch(self, entries):
        expected = {row["section_id"]: row["term"] for row in entries}
        if not 1 <= len(entries) <= PAGE_SIZE or len(expected) != len(entries) or not all(expected):
            raise ValueError("Expected 1–30 distinct sections")
        scope = {"terms": sorted(set(expected.values())), "subjects": [], "locations": [],
                 "sectionIds": list(expected)}
        page = self.fetch_page(scope, self.session_headers(), 1)
        if page.meta["total_pages"] > 1 or any(
                expected.get(row["section_id"]) != row["term"] for row in page.rows):
            raise CatalogError("Unexpected sections in targeted response", halt=True)
        return page
