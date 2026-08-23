"""dBooks.org - free open-access ebooks, via the official JSON API.

Not the GitHub repo: github.com/dbooksorg/Free-Books is a static markdown
list that goes stale. www.dbooks.org/api/* is live and structured.

Auth:       none. No key, no signup.
Rate limit: none published. Small independent service, so cache and keep
            concurrency at one connection.
Licence:    everything listed is open-access, published by the rights holder
            for free distribution (largely Springer Open, InTech, OpenStax and
            similar). Redisplaying metadata is fine; the download is served by
            dbooks itself, so we link to it rather than rehosting.
Quality:    good, clean metadata. English-language CS, maths, science,
            engineering and business titles.

SCOPE, stated plainly: this source contributes **nothing** to Hindi or Indian
textbook coverage. It is English open-access academic material. Hindi still
needs Internet Archive, and Indian textbooks still need the curated table.
That is why `aggregator._can_answer` skips it for non-English queries.

Three measured facts drive the design of this module
---------------------------------------------------

1. SEARCH IS METADATA-ONLY. `/api/search/{q}` returns exactly
   `id, title, subtitle, authors, image, url`. There is no description,
   publisher, pages, year, or download. Those exist only on `/api/book/{id}`.
   So the lazy fetch is not an optimisation - it is the only way to get them,
   and calling /api/book per search hit would be N extra requests per query.

2. DOWNLOAD URLS ARE SIGNED PER REQUEST. Two consecutive detail fetches:

       .../d/3030168778-1787332767-4905e3eafba61197/
       .../d/3030168778-1787332769-6024f60546a7cae8/

   The middle token is a unix timestamp, the last is a signature. They change
   every call. Persisting one anywhere - `search_cache`, `shelf_items` - would
   store a link that dies. `EPHEMERAL_READ_URL` marks this for the callers
   that would otherwise save it.

3. ERRORS ARE NOT JSON. A bad id returns HTTP 404 with an HTML error page, so
   `resp.json()` raises rather than returning `{"status": "error"}`. And an
   empty search returns HTTP 200 with `{"status": "ok"}` and NO `books` key at
   all. Both are handled explicitly below.
"""
import html

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from sources import FORMAT_EXTERNAL, READ_FREE, RawBook

NAME = "db"
LABEL = "dBooks"
AUTHORITY = 2          # clean metadata, ranks just behind Google
TIMEOUT = 6.0          # search measured 2.7-12.1s; often misses the deadline

# The download link is re-signed on every request, so no caller may persist it.
EPHEMERAL_READ_URL = True

BASE = "https://www.dbooks.org/api"
SEARCH_URL = BASE + "/search/{}"
BOOK_URL = BASE + "/book/{}"
RECENT_URL = BASE + "/recent"

_SESSION = requests.Session()
_SESSION.headers.update({
    "User-Agent": "BookQuest/1.0 (educational project)",
    "Accept": "application/json",
})
_SESSION.mount("https://", HTTPAdapter(
    pool_connections=1, pool_maxsize=2,
    max_retries=Retry(total=0, connect=0, read=0),
))


def _get_json(url, timeout):
    """GET returning a dict, or None.

    Guards the two failure shapes this API actually produces: an HTML error
    page on 404 (so .json() raises), and a 200 whose `status` is not "ok".
    """
    try:
        resp = _SESSION.get(url, timeout=timeout)
    except requests.exceptions.RequestException:
        return None

    if resp.status_code != 200:
        return None
    try:
        payload = resp.json()
    except ValueError:
        # HTML error page with a 200, or a truncated body.
        return None
    if not isinstance(payload, dict):
        return None
    if payload.get("status") != "ok":
        return None
    return payload


def _encode_query(text):
    """Encode a query the one way this API accepts.

    Measured, because it is not the obvious one:

        /api/search/python              -> 200, 100 results
        /api/search/python+programming  -> 200, 100 results
        /api/search/python%20programming-> 403
        /api/search/python programming  -> 403

    Percent-encoded spaces are REJECTED, so urllib's quote() - which produces
    %20 - breaks every multi-word search. Words must be joined with '+'.
    Anything that is not alphanumeric is dropped rather than escaped, since
    other punctuation also trips the 403.
    """
    words = ["".join(c for c in w if c.isalnum()) for w in str(text).split()]
    return "+".join(w for w in words if w)


def _text(value):
    """Unescape HTML entities.

    dbooks returns escaped text in JSON - a real title comes back as
    "An Introduction to C &amp; GUI Programming". Left alone, Jinja escapes it
    a second time and the reader sees the raw "&amp;".
    """
    if not value:
        return ""
    return html.unescape(str(value)).strip()


def _split_authors(raw):
    """The API joins authors into one comma-separated string."""
    if not raw:
        return []
    return [a.strip() for a in _text(raw).split(",") if a.strip()]


def _year(value):
    try:
        year = int(str(value)[:4])
    except (TypeError, ValueError):
        return None
    return year if 1400 < year < 2200 else None


def _pages(value):
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def _to_raw(item, detail=False):
    """Map a dbooks record onto RawBook.

    `detail=False` records come from /api/search and carry no download link,
    so `read_url` points at the dbooks landing page - a real, permanent URL
    that does let a reader get the book. The detail fetch upgrades it.
    """
    book_id = str(item.get("id") or "")
    if not book_id:
        return None

    landing = item.get("url") or ""
    download = (item.get("download") or "") if detail else ""

    return RawBook(
        source=NAME,
        native_id=book_id,
        title=_text(item.get("title")) or "Untitled",
        subtitle=_text(item.get("subtitle")),
        authors=_split_authors(item.get("authors")),
        publisher=_text(item.get("publisher")),
        year=_year(item.get("year")),
        page_count=_pages(item.get("pages")),
        language="en",                 # dbooks is English-only
        description=_text(item.get("description")),
        cover_url=item.get("image") or "",
        preview_link=landing,
        # Everything on dbooks is open access, so this is unconditional.
        access_level=READ_FREE,
        # Always EXTERNAL: the download is a multi-megabyte PDF served with
        # Content-Disposition: attachment, which a browser will not render in
        # an <object> anyway, and the signed URL would expire inside an embed.
        read_url=download or landing,
        read_format=FORMAT_EXTERNAL,
        download_url=download,
        # Verified by HEAD: application/pdf, ~7.7 MB, served with
        # Content-Disposition: attachment.
        formats=([{"kind": "pdf", "label": "PDF", "url": download,
                   "note": "Full book from dBooks"}] if download else []),
        license="Open access (dBooks.org)",
    )


def search(plan, limit=20, timeout=None, language=None):
    """Metadata-only search. Deliberately does NOT resolve download links.

    Resolving them here would mean one /api/book call per result - up to 20
    extra requests per query - and the links expire, so they could not be
    cached anyway. `fetch()` gets them on the detail view instead.
    """
    budget = timeout or TIMEOUT
    if not plan.raw:
        return []

    # No ISBN index exists on this API.
    if plan.kind == "isbn":
        return []

    needle = (plan.title or plan.raw).strip()
    if not needle:
        return []

    payload = _get_json(SEARCH_URL.format(_encode_query(needle)), budget)
    if payload is None:
        return []

    # An empty result set omits `books` entirely rather than sending [].
    items = payload.get("books") or []
    books = [_to_raw(i) for i in items]
    return [b for b in books if b][:limit]


def recent(limit=24, timeout=None):
    """Newest additions - seeds the "Free to read" browse section."""
    payload = _get_json(RECENT_URL, timeout or TIMEOUT)
    if payload is None:
        return []
    books = [_to_raw(i) for i in (payload.get("books") or [])]
    return [b for b in books if b][:limit]


def fetch(native_id, timeout=None):
    """Full detail, including a freshly signed download URL.

    Called on every detail view rather than cached, because the signature is
    regenerated per request and a stored one would 403.
    """
    payload = _get_json(BOOK_URL.format(native_id), timeout or TIMEOUT)
    if payload is None:
        return None
    return _to_raw(payload, detail=True)
