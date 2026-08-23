"""ManyBooks - free public-domain books, served from a local table.

WHAT THIS IS
------------
158 distinct public-domain titles loaded from `data.csv` into the
`free_books` table by `ingest.py`. Unlike every other source here, the search
is local: the rows are already on disk, so this answers in single-digit
milliseconds and can never time out or degrade the fan-out.

IS IT ACTUALLY FREE? YES - TO READ, NOT TO DOWNLOAD
---------------------------------------------------
This distinction is the whole of the access-level decision, so it is worth
being precise. Measured against the live site for *The Arabian Nights
Entertainments*:

    /titles/anonetext04arne110.html   200  landing page, ~7k of text
    /book/120913/read                 200  working reader, no account needed
    /mnybks-registration-form?download_nid=120913
                                           <- every Download button goes here

So a guest **can read the whole book** in the browser, and **cannot download
a file** without registering. That maps onto:

    access_level = READ_FREE      the text really is free to read
    read_format  = FORMAT_EXTERNAL   but on manybooks.net, not in our reader
    download_url = ""             never - the Download button is a signup form
    formats      = []

`READ_FREE` + `FORMAT_EXTERNAL` is an established combination in this codebase
(dBooks uses it), and `reader.plan_reading()` already renders it as a
link-out screen rather than an embed. Setting `download_url` here would put a
Download button on the page that lands the user on a registration form, which
is exactly the dishonest-availability failure the access levels exist to
prevent - the same reason `pdfbooksworld.py` refuses to claim a PDF.

We do not re-render the text ourselves. The books are public domain, so
copyright would not stop us, but we have no copy of the text - only a link -
and fetching 158 books to rehost them would be a different project with
different bandwidth and ToS questions.

TWO URLS PER BOOK, AND WHICH ONE YOU GET
----------------------------------------
`data.csv` carries only the landing-page URL. The direct reader URL is
`/book/<nid>/read`, and that numeric `nid` appears nowhere in the CSV - it
has to be scraped from the landing page.

`flask ingest verify` probes every link once and records both facts. Measured
on the shipped file:

    158 links probed
    153 alive, and all 153 have a working reader link
      5 dead (404) - dropped at load, because a book listed as
        "Free to read" that 404s is worse than one we never showed

Among the dead is *The Count of Monte Cristo*, which happens to be the
single most-downloaded title in the set and would otherwise have sat at the
top of the free-to-read page pointing at nothing.

Verification is a separate command, not part of the load: loading is
otherwise pure local file work finishing in under a second, while probing is
158 HTTP requests. The result is cached in `data_links.json` so a reload
never needs the network.

Without that file - a fresh clone that has not run verify - every row still
works, just via the landing page, and `fetch()` upgrades one book at a time
on the detail view. That mirrors how `dbooks.py` defers its download lookup.
"""
import re
import sqlite3

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from sources import FORMAT_EXTERNAL, READ_FREE, RawBook

NAME = "mb"
LABEL = "ManyBooks"
# Behind Google and Open Library on metadata (no ISBN, no publisher, no page
# count), but its descriptions are hand-written and long, and `merge()` picks
# the longest description rather than the highest-authority one - so it still
# wins the field it deserves to win.
AUTHORITY = 6
# Local SQLite. If this is ever slow, the problem is not the network.
TIMEOUT = 0.5

BASE = "https://manybooks.net"
READER_URL = BASE + "/book/{}/read"

LICENSE = "Public domain"

# Guest reading works; the download is gated. Surfaced on the detail page so
# the user is told before they click, not after they hit a signup wall.
ACCESS_NOTE = (
    "Free to read online at ManyBooks. Downloading the file there requires a "
    "free account."
)

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.8",
}

_SESSION = requests.Session()
_SESSION.headers.update(_HEADERS)
_SESSION.mount("https://", HTTPAdapter(
    pool_connections=1, pool_maxsize=2,
    max_retries=Retry(total=0, connect=0, read=0),
))

# `<a href="/book/120913/read">` on the landing page.
_NID_RE = re.compile(r"/book/(\d+)/read")

_COLUMNS = ("id, blurb_key, title, authors, description, year, "
            "detail_url, read_url, downloads")


def _to_raw(row):
    authors = [a.strip() for a in (row["authors"] or "").split(",") if a.strip()]
    # Prefer the resolved direct reader link; fall back to the landing page,
    # which always works and carries a Read online button.
    read_url = row["read_url"] or row["detail_url"]
    return RawBook(
        source=NAME,
        native_id=str(row["id"]),
        title=row["title"],
        authors=authors[:3],
        year=row["year"],
        language="en",
        description=row["description"] or "",
        preview_link=row["detail_url"] or "",
        access_level=READ_FREE,
        read_url=read_url,
        read_format=FORMAT_EXTERNAL,
        # Deliberately no download_url and no formats. See module docstring.
        license=LICENSE,
        # `downloads` is a real popularity figure from the source, and it is
        # the only ordering signal these rows have. Reusing ratings_count
        # lets `browse_free()` sort them without a special case.
        ratings_count=row["downloads"] or 0,
    )


def _like(text):
    """Escape LIKE wildcards so a query containing % or _ cannot match all."""
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def search(plan, limit=20, timeout=None, db=None):
    """Substring match over title and author.

    LIKE rather than FTS5, unlike `sources/local.py`: that table has 267k
    rows and is queried on every keystroke, this one has 158 and is queried
    once per search. A second virtual table would be machinery without a
    measurable payoff - the same reasoning `curated.py` documents.
    """
    if db is None:
        from db import get_db
        db = get_db()

    # No ISBNs anywhere in this dataset - public-domain books predate them.
    if getattr(plan, "kind", "") == "isbn":
        return []
    needle = (getattr(plan, "title", "") or plan.raw or "").strip()
    if not needle:
        return []

    pattern = "%{}%".format(_like(needle))
    try:
        rows = db.execute(
            "SELECT {} FROM free_books "
            "WHERE title LIKE ? ESCAPE '\\' OR authors LIKE ? ESCAPE '\\' "
            "ORDER BY downloads DESC LIMIT ?".format(_COLUMNS),
            (pattern, pattern, limit),
        ).fetchall()
    except sqlite3.Error:
        # Table absent because ingest has not been run. A missing optional
        # dataset must never break search.
        return []
    return [_to_raw(r) for r in rows]


def browse(limit=24, db=None):
    """Most-downloaded free books, for the "Free to read" page.

    `downloads` is ManyBooks' own figure and ranges from a few hundred to
    26,000+, so it separates the genuinely popular classics from the long
    tail far better than alphabetical order would.
    """
    if db is None:
        from db import get_db
        db = get_db()
    try:
        rows = db.execute(
            "SELECT {} FROM free_books ORDER BY downloads DESC, title "
            "LIMIT ?".format(_COLUMNS), (limit,),
        ).fetchall()
    except sqlite3.Error:
        return []
    return [_to_raw(r) for r in rows]


def count(db=None):
    if db is None:
        from db import get_db
        db = get_db()
    try:
        return db.execute("SELECT count(*) FROM free_books").fetchone()[0]
    except sqlite3.Error:
        return 0


def fetch(native_id, db=None, timeout=None):
    """Detail view. Upgrades the landing page to the direct reader link.

    Scraped at most once per book: the resolved URL is written back to the
    row, so the second visit is pure SQLite. A failure here is not an error -
    the landing page is a perfectly good destination, it is just one click
    further from the text.
    """
    if db is None:
        from db import get_db
        db = get_db()
    try:
        row = db.execute(
            "SELECT {} FROM free_books WHERE id = ?".format(_COLUMNS),
            (native_id,),
        ).fetchone()
    except sqlite3.Error:
        return None
    if row is None:
        return None

    book = _to_raw(row)
    if row["read_url"] or not row["detail_url"]:
        return book

    nid = _resolve_reader_id(row["detail_url"], timeout)
    if nid:
        book.read_url = READER_URL.format(nid)

    # Write back even when resolution FAILED, storing the landing page.
    # Without this the failure is never recorded, so every single view of that
    # book re-scrapes manybooks.net - measured at 550ms per page load, forever.
    # The landing page is a correct destination anyway; it is just one click
    # further from the text. `flask ingest verify` re-resolves the whole set
    # if the site comes back.
    resolved = book.read_url or row["detail_url"]
    try:
        db.execute("UPDATE free_books SET read_url = ? WHERE id = ?",
                   (resolved, row["id"]))
        db.commit()
    except sqlite3.Error:
        pass              # retry next time; not worth failing the page
    book.read_url = resolved
    return book


def _resolve_reader_id(detail_url, timeout=None):
    try:
        resp = _SESSION.get(detail_url, timeout=timeout or 6.0)
        resp.raise_for_status()
    except Exception:
        return ""
    match = _NID_RE.search(resp.text)
    return match.group(1) if match else ""
