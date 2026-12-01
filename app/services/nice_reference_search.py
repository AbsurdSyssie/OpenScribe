"""Optional, privacy-bounded NICE published-index search.

Only reviewed generic vocabulary labels are ever transmitted or cached.
A single shared public metadata cache serves every eligible user/team.
"""
from __future__ import annotations

import os
import re
import time
from datetime import timedelta
from html.parser import HTMLParser
from urllib.parse import urlsplit

import httpx
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.models import NiceReferenceSearchCache, utcnow
from app.services.evidence_links import (
    MAX_REFERENCES, MAX_SEARCH_TOPICS, Reference, approved_search_topic,
    normalize_topic, parse_stored_classification,
)

INDEX_URL = "https://www.nice.org.uk/guidance/published"
TTL = timedelta(hours=24)
BACKOFF = timedelta(minutes=15)
BACKOFF_KEY = "__nice_index_backoff__"
# A fixed PostgreSQL transaction lock for cache misses. Never tied to a patient.
CACHE_LOCK = 612012026
MAX_HTML_BYTES = 2_000_000
MAX_RESULTS_PER_TOPIC = 3
CODE = re.compile(r"(?:NG|CG)[0-9]{1,5}", re.IGNORECASE)
WITHDRAWN = re.compile(r"\b(?:withdrawn|superseded|replaced|terminated|in development|draft)\b", re.IGNORECASE)


class NiceSearchUnavailable(RuntimeError):
    """Safe, content-free lookup error."""


def nice_search_enabled() -> bool:
    return os.getenv("EVIDENCE_LINKS_NICE_SEARCH_ENABLED", "false").strip().lower() in {"1", "true", "yes"}


class _IndexParser(HTMLParser):
    """Parse only rows in HTML tables, retaining cell text and anchor hrefs."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.rows = []
        self.table = 0
        self.row = None
        self.cell = None
        self.page_text = []
        self.header = None

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self.table += 1
        elif tag == "tr" and self.table:
            self.row = []
        elif tag in {"td", "th"} and self.row is not None:
            self.cell = {"text": [], "links": [], "header": tag == "th"}
        elif tag == "a" and self.cell is not None:
            href = dict(attrs).get("href")
            if isinstance(href, str):
                self.cell["links"].append(href)

    def handle_data(self, data):
        if self.cell is not None:
            self.cell["text"].append(data)
        self.page_text.append(data)

    def handle_endtag(self, tag):
        if tag in {"td", "th"} and self.cell is not None and self.row is not None:
            self.cell["text"] = " ".join(" ".join(self.cell["text"]).split())
            self.row.append(self.cell)
            self.cell = None
        elif tag == "tr" and self.row is not None:
            self.rows.append(self.row)
            self.row = None
            self.cell = None
        elif tag == "table":
            self.table = max(0, self.table - 1)


def _guidance_code(href: str) -> str | None:
    try:
        url = urlsplit(href)
    except ValueError:
        return None
    if url.scheme or url.netloc:
        if url.scheme != "https" or url.netloc.lower() != "www.nice.org.uk":
            return None
    if url.query or url.fragment:
        return None
    match = re.fullmatch(r"/guidance/((?:ng|cg)[0-9]{1,5})/?", url.path, re.IGNORECASE)
    return match.group(1).upper() if match else None


def _title_matches(title: str, topic: str) -> bool:
    # A conservative title check prevents a silently ignored keyword filter from
    # presenting an unrelated first page as a search match.
    haystack = normalize_topic(title)
    aliases = {
        "chronic obstructive pulmonary disease": ("copd",),
        "chronic kidney disease": ("ckd",),
        "venous thromboembolism": ("deep vein thrombosis", "pulmonary embolism"),
        "gastro-oesophageal reflux disease": ("gord", "gastro-oesophageal reflux"),
        "attention deficit hyperactivity disorder": ("adhd",),
        "back pain": ("low back pain",),
        "renal stones": ("renal and ureteric stones",),
        "nephrolithiasis": ("renal and ureteric stones", "renal stones"),
        "eczema": ("atopic eczema",),
    }
    return any(re.search(r"(?<!\w)" + re.escape(normalize_topic(term)) + r"(?!\w)", haystack)
               for term in (topic, *aliases.get(topic, ())))


def parse_published_index(html: str, topic: str) -> tuple[Reference, ...]:
    if approved_search_topic(topic) != topic:
        raise NiceSearchUnavailable("unapproved search topic")
    parser = _IndexParser()
    parser.feed(html)
    parser.close()
    heading = False
    recognized_rows = 0
    valid_guideline_rows = 0
    guideline_rows = 0
    results = {}
    for row in parser.rows:
        values = [cell["text"] for cell in row]
        lower = [value.casefold() for value in values]
        if len(lower) >= 4 and lower[:4] == ["title", "reference number", "published", "last updated"]:
            heading = True
            continue
        if not heading or len(values) < 4:
            continue
        title, code, published, updated = values[:4]
        if not re.fullmatch(r"[A-Z]{1,5}[0-9]{1,6}", code, re.IGNORECASE) or not published:
            continue
        recognized_rows += 1
        if not CODE.fullmatch(code):
            continue
        guideline_rows += 1
        if not 1 <= len(title) <= 500 or not any(_guidance_code(href) == code.upper() for href in row[0]["links"]):
            continue
        valid_guideline_rows += 1
        if WITHDRAWN.search(" ".join(values)):
            continue
        if _title_matches(title, topic):
            results.setdefault(code.upper(), Reference(code.upper(), title))
    if not heading or not recognized_rows:
        # Do not cache a CAPTCHA, block page, changed markup or generic empty
        # response. Only explicit zero results on a published-index page count.
        page_text = " ".join(" ".join(parser.page_text).split()).casefold()
        if not ("published" in page_text and re.search(r"\b(?:showing 0 (?:to 0 )?of 0|no (?:guidance|results) found|no results match)\b", page_text)):
            raise NiceSearchUnavailable("unrecognized NICE response")
    if guideline_rows and not valid_guideline_rows:
        raise NiceSearchUnavailable("unrecognized NICE guideline links")
    return tuple(results.values())[:MAX_RESULTS_PER_TOPIC]


def _download_topic(topic: str) -> tuple[Reference, ...]:
    if not nice_search_enabled() or approved_search_topic(topic) != topic:
        raise NiceSearchUnavailable("NICE search disabled or unapproved")
    try:
        deadline = time.monotonic() + 8
        with httpx.Client(timeout=httpx.Timeout(5.0, connect=3.0), follow_redirects=False,
                          trust_env=False, headers={"User-Agent": "OpenScribe reference discovery",
                                                   "Accept": "text/html"}) as client:
            with client.stream("GET", INDEX_URL, params={"q": topic, "ps": 50}) as response:
                if response.status_code != 200 or "text/html" not in response.headers.get("content-type", "").lower():
                    raise NiceSearchUnavailable("NICE search unavailable")
                data = bytearray()
                for chunk in response.iter_bytes():
                    if time.monotonic() > deadline or len(data) + len(chunk) > MAX_HTML_BYTES:
                        raise NiceSearchUnavailable("NICE response exceeded limits")
                    data.extend(chunk)
                return parse_published_index(data.decode("utf-8", errors="replace"), topic)
    except (httpx.HTTPError, ValueError, UnicodeError):
        raise NiceSearchUnavailable("NICE search unavailable") from None


def _fresh(row) -> bool:
    if row is None:
        return False
    expires = row.expires_at
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=utcnow().tzinfo)
    return expires > utcnow()


def _decode(row) -> tuple[Reference, ...]:
    refs = row.references_json
    return parse_stored_classification({
        "status": "matched" if refs else "no_matching_reference", "references": refs,
    }).references


def _write(db: Session, key: str, refs: tuple[Reference, ...], ttl: timedelta) -> None:
    row = db.get(NiceReferenceSearchCache, key, populate_existing=True)
    if row is None:
        row = NiceReferenceSearchCache(query_key=key)
    row.references_json = [{"code": ref.code, "topic": ref.topic} for ref in refs]
    row.expires_at = utcnow() + ttl
    db.add(row)


def lookup_topic(db: Session, topic: str, *, authorize) -> tuple[Reference, ...]:
    """Shared public cache with a cross-worker miss lock and global backoff."""
    if approved_search_topic(topic) != topic or not nice_search_enabled() or not authorize():
        raise NiceSearchUnavailable("lookup not authorized")
    try:
        row = db.get(NiceReferenceSearchCache, topic, populate_existing=True)
        if _fresh(row):
            result = _decode(row)
            db.commit()
            return result
        if _fresh(db.get(NiceReferenceSearchCache, BACKOFF_KEY, populate_existing=True)):
            raise NiceSearchUnavailable("NICE lookup in backoff")
        # Use a bounded transaction lock for cache misses. No user/team locks
        # are held here. Concurrent users requesting the same topic can reuse
        # the first worker's result without submitting another HTTP request.
        if db.get_bind().dialect.name != "postgresql":
            raise NiceSearchUnavailable("shared cache requires PostgreSQL")
        wait_until = time.monotonic() + 5.0
        while not db.scalar(text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": CACHE_LOCK}):
            row = db.get(NiceReferenceSearchCache, topic, populate_existing=True)
            if _fresh(row):
                result = _decode(row)
                db.commit()
                return result
            if time.monotonic() >= wait_until:
                raise NiceSearchUnavailable("NICE lookup busy")
            time.sleep(0.2)
        row = db.get(NiceReferenceSearchCache, topic, populate_existing=True)
        if _fresh(row):
            result = _decode(row)
            db.commit()
            return result
        if _fresh(db.get(NiceReferenceSearchCache, BACKOFF_KEY, populate_existing=True)):
            raise NiceSearchUnavailable("NICE lookup in backoff")
        try:
            result = _download_topic(topic)
        except NiceSearchUnavailable:
            _write(db, BACKOFF_KEY, (), BACKOFF)
            db.commit()
            raise
        _write(db, topic, result, TTL)
        db.commit()
        return result
    except Exception:
        db.rollback()
        raise


def resolve_topics(db: Session, topics: tuple[str, ...], *, authorize) -> tuple[Reference, ...]:
    if len(topics) > MAX_SEARCH_TOPICS or any(approved_search_topic(t) != t for t in topics):
        raise NiceSearchUnavailable("invalid topics")
    results = {}
    for topic in topics:
        for reference in lookup_topic(db, topic, authorize=authorize):
            results.setdefault(reference.code, reference)
    return tuple(results.values())[:MAX_REFERENCES]
