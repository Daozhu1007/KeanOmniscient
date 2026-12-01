"""Read the public KeanWISE Section Listing, using its guest session and pagination."""

from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from math import ceil
from time import monotonic, sleep
from urllib.parse import urlencode

import requests


ORIGIN = "https://kean-ss.colleague.elluciancloud.com"
SEARCH = ORIGIN + "/Student/Courses/Search"
SEARCH_CRITERIA = ORIGIN + "/Student/Courses/PostSearchCriteria"
ADVANCED_SEARCH = ORIGIN + "/Student/Courses/GetCatalogAdvancedSearch"
PAGE_SIZE = 30
REQUEST_GAP_SECONDS = 5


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


def integer(value, *, signed=False):
    if type(value) is int and (signed or value >= 0):
        return value
    return None


def public_text(value):
    return value.strip() if isinstance(value, str) else ""


def normalize_section(section, observed_at, scope):
    if not isinstance(section, dict):
        raise CatalogError("Unexpected section row", halt=True)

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
    return {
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
        "enrolled": integer(section.get("Enrolled")) if reported else None,
        "available": integer(section.get("Available"), signed=True) if reported else None,
        "capacity": integer(section.get("Capacity")) if reported else None,
        "waitlisted": integer(section.get("Waitlisted")) if reported else None,
        "observed_at": observed_at,
    }


class Catalog:
    def __init__(self):
        self.session = requests.Session()
        self.session.trust_env = False
        self.session.headers["User-Agent"] = "KeanOmniscient/0.1 (public course catalog observer)"
        self.last_request = float("-inf")
        self.requests = 0

    def close(self):
        self.session.close()

    def request(self, method, url, **kwargs):
        sleep(max(0, self.last_request + REQUEST_GAP_SECONDS - monotonic()))
        self.last_request = monotonic()
        self.requests += 1
        started_at = utcnow()
        try:
            response = self.session.request(method, url, timeout=(8, 30), allow_redirects=False, **kwargs)
        except requests.exceptions.RequestException as exc:
            raise CatalogError(f"Catalog connection failed ({type(exc).__name__})") from None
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

    def scan(self, scope, progress):
        headers = self.guest_headers(scope)
        criteria = {
            **scope,
            "searchResultsView": "SectionListing",
            "quantityPerPage": PAGE_SIZE,
            "sortOn": 2,
            "sortDirection": 0,
            "pageNumber": 1,
        }
        rows = {}
        pages = []
        total = None
        while True:
            number = criteria["pageNumber"]
            reply = self.request("POST", SEARCH_CRITERIA, json=criteria, headers=headers)
            data = reply.json()
            items = data.get("Sections")
            size = integer(data.get("PageSize"))
            count = integer(data.get("TotalItems"))
            page_count = integer(data.get("TotalPages"))
            if (
                data.get("TypeOfSearchResultView") != "SectionListing"
                or not isinstance(items, list) or size != PAGE_SIZE or count is None
                or page_count is None or data.get("ErrorMessage")
            ):
                raise CatalogError("Unexpected section listing fields or search error", halt=True)
            expected_pages = max(1, ceil(count / size))
            if total is None:
                total = count
            expected_items = min(size, max(0, count - (number - 1) * size))
            if (
                count != total or len(items) != expected_items or number > expected_pages
                or (count > 0 and (page_count != expected_pages or data.get("CurrentPageIndex") != number))
                or (count == 0 and (page_count > 1 or data.get("CurrentPageIndex") not in (0, 1)))
            ):
                raise CatalogError("Pagination changed during the scan")

            for source_row in items:
                row = normalize_section(source_row, reply.observed_at, scope)
                section_id = row["section_id"]
                if section_id in rows:
                    raise CatalogError("A section appeared twice during the scan")
                rows[section_id] = row
            pages.append(reply.timing(number, len(items)))
            progress(number, expected_pages, len(rows), total)
            if number == expected_pages:
                break
            criteria["pageNumber"] += 1
        return list(rows.values()), pages
